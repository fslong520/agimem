#!/usr/bin/env python3
"""T89 · 判官直读臂（judge_direct）

不做 id 绑定：把召回的前 5 条文本按位次编号直接喂 LLM 判官，让它选「第几位可答 / NONE」。

输入
  层 predictions（召回 id 列表）+ 层 evalset（题面 + expect gold id）+ gold 文本表
  文本表复用 interop/semantic_binding/calibrate.py 的 build_gold_texts()（九层已全；
  盘上的 gold_texts.json 只存层→节点数，故此处直接调函数取正文）。

判官（原样复用 H1 e2e）
  模型 magpie `commandcode/z-ai/glm-5.3-flash`，网关与 chat() 从 locomo/run_e2e.py 直接导入；
  一题两判（--judges 2）+ temperature 0.0，逐判给 0/1 分后取均值（与 e2e 的
  `row["score"] = sum(scores)/len(scores)` 同规则）。
  判据：第 N 位（N≤5）→ 该判 1 分；NONE → 0 分。
  hit@1 = 均值 == 1.0（两判都选第 1 位）；hit@5 = 均值 > 0（至少一判选中前 5 位）。

校准（先于采信）
  逐题比「判官说答对 ⇔ gold id 在 top-k」，逐层给一致率；判据 ≥ 90%。

红线：id 臂产物与判分器零改动；题库不改；真库禁碰；UUID 0；不 push。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

AGIMEM = os.path.join(os.path.expanduser("~"), "Documents", "agimem")
BENCH = os.path.join(os.path.expanduser("~"), "Documents", "respire", "respire-benchmark")
HERE = os.path.dirname(os.path.abspath(__file__))

sys.path.insert(0, os.path.join(AGIMEM, "interop", "semantic_binding"))
sys.path.insert(0, os.path.join(AGIMEM, "locomo"))
sys.path.insert(0, os.path.join(BENCH, "scripts", "locomo"))

import calibrate as cal  # noqa: E402  build_gold_texts() 复用，只读
import run_e2e as e2e  # noqa: E402  复用 chat()/_magpie()/mean_ci()，不跑 main

MODEL = e2e.DEFAULT_MODEL
Z95 = 1.959963984540054
EXCERPT_MAX = 700  # 每段候选文本截断，控制 token

# 层 → (predictions 相对路径模板, evalset 路径)
LAYERS = {
    "H4": dict(
        evalset=os.path.join(AGIMEM, "tricky/dataset/tricky_evalset.jsonl"),
        pred={"rsrs": "campaign-20261111/rsrs/h4-predictions.jsonl",
              "mem0": "campaign-20261111/mem0/h4/h4-predictions.jsonl"},
    ),
    "H6": dict(
        evalset=os.path.join(AGIMEM, "humanlike2/dataset/h6_evalset.jsonl"),
        pred={"rsrs": "campaign-20261111/rsrs/h6-isolated-predictions.jsonl",
              "mem0": "campaign-20261111/mem0/h6/h6-predictions.jsonl"},
    ),
    "H8": dict(
        evalset=os.path.join(AGIMEM, "h8/dataset/h8_evalset.jsonl"),
        pred={"rsrs": "campaign-20261111/rsrs/h8-predictions.jsonl",
              "mem0": "campaign-20261111/mem0/h8/h8-predictions.jsonl"},
    ),
    "H9": dict(
        evalset=os.path.join(AGIMEM, "h9/dataset/h9_evalset.jsonl"),
        pred={"rsrs": "campaign-20261111/rsrs/h9-predictions.jsonl",
              "mem0": "campaign-20261111/mem0/h9/h9-predictions.jsonl"},
    ),
}

POS_SYS = (
    "You are grading a retrieval result for a question about a long memory of past work events. "
    "You will see the question and five candidate passages, numbered 1 to 5. Decide which single "
    "passage, if any, contains the information needed to answer the question. "
    "Only the passage's own text matters; do not use outside knowledge. "
    "Return ONLY a JSON object: {\"position\": 1|2|3|4|5|null, \"reason\": \"...\"} "
    "where position is the number of the first passage that suffices, or null if none of them "
    "contains the needed information."
)


def pos_prompt(question: str, passages: List[str]) -> List[Dict[str, str]]:
    body = "\n\n".join(
        f"[{i}] {p}" for i, p in enumerate(passages, 1)
    )
    return [
        {"role": "system", "content": POS_SYS},
        {"role": "user", "content": f"Question: {question}\n\nPassages:\n\n{body}\n\nJSON:"},
    ]


POS_RE = re.compile(r'"position"\s*:\s*(null|\d+)', re.I)


def parse_pos(text: str) -> Optional[int]:
    """判官原始回包 → 位次（1..5）或 None。"""
    m = POS_RE.search(text or "")
    if m:
        v = m.group(1).lower()
        if v == "null":
            return None
        try:
            n = int(v)
        except ValueError:
            return None
        return n if 1 <= n <= 5 else None
    if re.search(r"\bNONE\b", text or "", re.I):
        return None
    m2 = re.search(r"\b([1-5])\b", text or "")
    return int(m2.group(1)) if m2 else None


def chat_retry(messages, tries: int = 2, wait_s: int = 20) -> str:
    """429/超时：等 20 秒重试一次；两次失败抛错由上层停批。"""
    last = None
    for i in range(tries):
        try:
            return e2e.chat(messages, model=MODEL, max_tokens=256, temperature=0.0, retries=0)
        except urllib.error.HTTPError as e:  # noqa: PERF203
            last = f"HTTP {e.code}"
            if e.code == 429 and i + 1 < tries:
                time.sleep(wait_s)
                continue
            raise RuntimeError(last) from e
        except Exception as e:  # noqa: BLE001
            last = f"{type(e).__name__}: {e}"
            if i + 1 < tries:
                time.sleep(wait_s)
                continue
            raise RuntimeError(last) from e
    raise RuntimeError(last or "chat failed")


def wilson(k: int, n: int) -> Dict[str, Any]:
    if not n:
        return {"n": 0, "k": 0, "point": None, "lo": None, "hi": None, "method": "wilson"}
    p = k / n
    d = 1 + Z95 * Z95 / n
    c = p + Z95 * Z95 / (2 * n)
    r = Z95 * ((p * (1 - p) / n + Z95 * Z95 / (4 * n * n)) ** 0.5)
    return {"n": n, "k": k, "point": round(p, 6),
            "lo": round((c - r) / d, 6), "hi": round((c + r) / d, 6),
            "method": "wilson", "z": Z95}


def load_jsonl(p: str) -> List[Dict[str, Any]]:
    out = []
    with open(p, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def gold_ids_of(row: Dict[str, Any]) -> List[str]:
    exp = row.get("expect")
    if isinstance(exp, list):
        return [str(x) for x in exp]
    if exp:
        return [str(exp)]
    g = (row.get("gold_expr") or {}).get("gold")
    return [str(g)] if g else []


def load_positions_file(path: str) -> Dict[str, Dict[str, List[Optional[int]]]]:
    """外部位置文件 → {"<层>/<系统>": {qid: [pos1, pos2]}}。

    兼容两种形态：
      A) {"H9/rsrs": {"r1-001": [4, null], ...}, ...}
      B) [{"layer": "H9", "system": "rsrs", "qid": "r1-001", "positions": [4, null]}, ...]
      C) {"items": [...同 B...]}
    """
    d = json.load(open(path, encoding="utf-8"))
    out: Dict[str, Dict[str, List[Optional[int]]]] = {}
    if isinstance(d, dict) and isinstance(d.get("items"), list):
        d = d["items"]
    if isinstance(d, list):
        for it in d:
            key = f"{str(it['layer']).upper()}/{it['system']}"
            pos = [int(x) if x is not None else None for x in (it.get("positions") or [])]
            out.setdefault(key, {})[str(it["qid"])] = pos
        return out
    for key, v in d.items():
        if not isinstance(v, dict):
            continue
        for qid, pos in v.items():
            out.setdefault(key, {})[str(qid)] = [int(x) if x is not None else None
                                                 for x in (pos or [])]
    return out


def rows_from_positions(layer: str, sysname: str, texts: Dict[str, str],
                        positions: Dict[str, List[Optional[int]]],
                        topk: int = 5) -> List[Dict[str, Any]]:
    """不调判官：predictions + evalset + 外部位置 → 与 run_layer 同构的 rows。"""
    cfg = LAYERS[layer]
    pred_path = os.path.join(BENCH, "results", cfg["pred"][sysname])
    ds = load_jsonl(cfg["evalset"])
    preds = {r["qid"]: r for r in load_jsonl(pred_path)}
    rows = []
    for q in ds:
        if q["qid"] not in preds or q["qid"] not in positions:
            continue
        p = preds[q["qid"]]
        hit_ids = [str(h.get("id")) for h in (p.get("hits") or [])][:topk]
        keep = [i for i in hit_ids if i in texts]
        golds = gold_ids_of(q)
        ps = list(positions[q["qid"]])[:2]
        while len(ps) < 2:
            ps.append(None)
        rows.append({
            "qid": q["qid"], "type": q.get("type"), "gold": golds,
            "hit_ids": hit_ids, "n_passages": len(keep),
            "id_top1": bool(hit_ids) and hit_ids[0] in golds,
            "id_topk": any(i in golds for i in hit_ids[:topk]),
            "missing_text": len(hit_ids) - len(keep),
            "positions": ps, "judge_raw": [], "judge_err": [],
            "source": "external_positions_file",
            "arm": {"hit@1": sum(1 for x in ps if x == 1) / 2.0,
                    "hit@5": sum(1 for x in ps if x) / 2.0},
        })
    return rows


def run_layer(layer: str, sysname: str, texts: Dict[str, str], judges: int,
              workers: int, limit: int = 0, topk: int = 5) -> Dict[str, Any]:
    cfg = LAYERS[layer]
    pred_path = os.path.join(BENCH, "results", cfg["pred"][sysname])
    ds = load_jsonl(cfg["evalset"])
    preds = {r["qid"]: r for r in load_jsonl(pred_path)}
    rows = [q for q in ds if q["qid"] in preds]
    if limit:
        rows = rows[:limit]
    print(f"[{layer}/{sysname}] q={len(rows)} pred={len(preds)} judges={judges}", flush=True)

    def work(q: Dict[str, Any]) -> Dict[str, Any]:
        p = preds[q["qid"]]
        hit_ids = [str(h.get("id")) for h in (p.get("hits") or [])][:topk]
        keep = [i for i in hit_ids if i in texts]
        passages = [texts[i][:EXCERPT_MAX] for i in keep]
        golds = gold_ids_of(q)
        rec: Dict[str, Any] = {
            "qid": q["qid"], "type": q.get("type"), "gold": golds,
            "hit_ids": hit_ids, "n_passages": len(passages),
            "id_top1": bool(hit_ids) and hit_ids[0] in golds,
            "id_topk": any(i in golds for i in hit_ids[:topk]),
            "missing_text": len(hit_ids) - len(keep),
        }
        if not passages:
            rec.update({"positions": [], "judge_err": "no_passage_text"})
            rec["arm"] = {"hit@1": 0.0, "hit@5": 0.0}
            return rec
        poss, errs, raws = [], [], []
        for _ in range(max(1, judges)):
            try:
                txt = chat_retry(pos_prompt(q["query"], passages))
                poss.append(parse_pos(txt))
                raws.append(txt[:200])
            except Exception as e:  # noqa: BLE001
                errs.append(str(e))
                poss.append(None)
                raws.append(f"__error__ {e}")
        s1 = [1.0 if x == 1 else 0.0 for x in poss]
        s5 = [1.0 if x else 0.0 for x in poss]
        rec.update({
            "positions": poss, "judge_raw": raws, "judge_err": errs,
            "arm": {"hit@1": sum(s1) / len(s1), "hit@5": sum(s5) / len(s5)},
            "arm_pos": next((x for x in poss if x), None),
        })
        return rec

    t0 = time.time()
    out_rows: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for i, r in enumerate(ex.map(work, rows), 1):
            out_rows.append(r)
            if i % 25 == 0 or i == len(rows):
                print(f"  {i}/{len(rows)} {time.time()-t0:.0f}s", flush=True)

    errs = [r for r in out_rows if r.get("judge_err")]
    if errs and len(errs) == len(out_rows):
        raise SystemExit(f"[{layer}/{sysname}] 全部判官调用失败，停批：{errs[0]['judge_err']}")

    n = len(out_rows)
    a1 = [r["arm"]["hit@1"] for r in out_rows]
    a5 = [r["arm"]["hit@5"] for r in out_rows]
    # 离散化（Wilson 用）：两判都选第 1 位 / 至少一判选中前 5 位
    k1 = sum(1 for v in a1 if v == 1.0)
    k5 = sum(1 for v in a5 if v > 0.0)
    # 校准：判官说答对 ⇔ gold 在 top-k
    agree1 = sum(1 for r in out_rows if (r["arm"]["hit@1"] == 1.0) == r["id_top1"])
    agree5 = sum(1 for r in out_rows if (r["arm"]["hit@5"] > 0.0) == r["id_topk"])
    # 翻转题
    flip1 = [r["qid"] for r in out_rows if (r["arm"]["hit@1"] == 1.0) != r["id_top1"]]
    flip5 = [r["qid"] for r in out_rows if (r["arm"]["hit@5"] > 0.0) != r["id_topk"]]
    pos_hist: Dict[str, int] = {}
    for r in out_rows:
        for x in r.get("positions") or []:
            pos_hist["NONE" if x is None else str(x)] = pos_hist.get("NONE" if x is None else str(x), 0) + 1
    res = {
        "layer": layer, "system": sysname,
        "pred_path": os.path.relpath(pred_path, BENCH),
        "evalset": os.path.relpath(cfg["evalset"], AGIMEM),
        "n_questions": n, "topk": topk, "judges_per_question": judges,
        "judge_model": MODEL, "llm_gateway": "http://127.0.0.1:3425/v1 (magpie)",
        "excerpt_max_chars": EXCERPT_MAX,
        "arm_hit@1": {"point": round(sum(a1) / n, 6) if n else None, "discrete_wilson": wilson(k1, n),
                      "rule": "两判都选第 1 位",
                      "mean_wilson": e2e.mean_ci(a1)},
        "arm_hit@5": {"point": round(sum(a5) / n, 6) if n else None, "discrete_wilson": wilson(k5, n),
                      "rule": "至少一判选中前 5 位",
                      "mean_wilson": e2e.mean_ci(a5)},
        "position_hist": pos_hist,
        "judge_errors": len(errs),
        "calibration": {
            "hit@1_agree": round(agree1 / n, 6) if n else None,
            "hit@5_agree": round(agree5 / n, 6) if n else None,
            "flip_qids_hit@1": flip1, "flip_qids_hit@5": flip5,
            "basis": "判官说答对 ⇔ gold id 在 top-k",
        },
        "id_arm": {
            "hit@1": round(sum(1 for r in out_rows if r["id_top1"]) / n, 6) if n else None,
            "hit@5": round(sum(1 for r in out_rows if r["id_topk"]) / n, 6) if n else None,
            "note": "由同一份 predictions + expect gold 现算，未读 score 文件",
        },
        "elapsed_s": round(time.time() - t0, 1),
        "rows": out_rows,
    }
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description="T89 判官直读臂")
    ap.add_argument("--layers", default="H4,H6,H8,H9")
    ap.add_argument("--systems", default="rsrs,mem0")
    ap.add_argument("--judges", type=int, default=2)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out-dir", default=HERE)
    ap.add_argument("--positions-file", default="",
                    help="外部给定的位置文件：给了就走离线重算，一次判官都不调")
    args = ap.parse_args()

    os.makedirs(args.out_dir, exist_ok=True)
    texts_all = cal.build_gold_texts()
    print("[texts] 层→节点数:", {k: len(v) for k, v in texts_all.items()}, flush=True)

    ext = load_positions_file(args.positions_file) if args.positions_file else None
    if ext is not None:
        print(f"[positions] 外部位置文件 {args.positions_file}："
              f"{len(ext)} 个层/系统键，共 {sum(len(v) for v in ext.values())} 题", flush=True)
        import rescore as rs
        written = []
        for key in sorted(ext):
            layer, sysname = key.split("/", 1)
            layer = layer.upper()
            if layer not in LAYERS:
                print(f"[skip] {key} 不在本批层表", flush=True)
                continue
            rows = rows_from_positions(layer, sysname, texts_all.get(layer, {}), ext[key])
            if not rows:
                print(f"[skip] {key} 无交集题", flush=True)
                continue
            doc = {
                "schema": "judge-direct/1", "layer": layer, "system": sysname,
                "pred_path": os.path.relpath(
                    os.path.join(BENCH, "results", LAYERS[layer]["pred"][sysname]), BENCH),
                "evalset": os.path.relpath(LAYERS[layer]["evalset"], AGIMEM),
                "n_questions": len(rows), "topk": 5, "judges_per_question": 2,
                "judge_model": "(external positions — 未调用判官)",
                "positions_source": os.path.basename(args.positions_file),
                "rows": rows, "elapsed_s": 0.0,
            }
            out = os.path.join(args.out_dir, f"judge-arm-{layer}-{sysname}.json")
            with open(out, "w", encoding="utf-8") as f:
                json.dump(doc, f, ensure_ascii=False, indent=1)
            res = rs.rescore_layer(out)
            with open(out, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=1)
            written.append(out)
            s1 = res["calibration"]["A_existence_agree"]["value"]
            s2 = res["calibration"]["B_exact_position"]["value"]
            s3 = res["calibration"]["C_judge_disagree"]["value"]
            print(f"[offline] {layer}/{sysname} n={res['n_questions']} "
                  f"arm@1={res['arm_hit@1']['point']} arm@5={res['arm_hit@5']['point']} "
                  f"id@1={res['id_arm']['hit@1']} id@5={res['id_arm']['hit@5']} | "
                  f"A={s1} B={s2} C={s3} {'PASS' if res['calibration']['all_pass'] else 'FAIL'}",
                  flush=True)
        print(f"[done] 离线重算 {len(written)} 个层/系统，未调用一次判官", flush=True)
        return 0

    summary = {"judge_model": MODEL, "judges_per_question": args.judges,
               "gateway": "http://127.0.0.1:3425/v1 (magpie)",
               "noise_note": "判官臂含 LLM 采样噪声，与 id 臂不可混读",
               "layers": {}}
    for layer in args.layers.split(","):
        layer = layer.strip().upper()
        if layer not in LAYERS:
            print(f"[skip] {layer} 不在本批范围", flush=True)
            continue
        summary["layers"][layer] = {}
        for sysname in args.systems.split(","):
            sysname = sysname.strip()
            res = run_layer(layer, sysname, texts_all.get(layer, {}),
                            args.judges, args.workers, args.limit)
            path = os.path.join(args.out_dir, f"judge-arm-{layer}-{sysname}.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(res, f, ensure_ascii=False, indent=1)
            summary["layers"][layer][sysname] = {
                "n": res["n_questions"],
                "arm_hit@1": res["arm_hit@1"]["point"],
                "arm_hit@5": res["arm_hit@5"]["point"],
                "id_hit@1": res["id_arm"]["hit@1"],
                "id_hit@5": res["id_arm"]["hit@5"],
                "agree_hit@1": res["calibration"]["hit@1_agree"],
                "agree_hit@5": res["calibration"]["hit@5_agree"],
                "flips_hit@1": len(res["calibration"]["flip_qids_hit@1"]),
                "flips_hit@5": len(res["calibration"]["flip_qids_hit@5"]),
                "judge_errors": res["judge_errors"],
                "elapsed_s": res["elapsed_s"],
                "file": os.path.basename(path),
            }
            s = summary["layers"][layer][sysname]
            print(f"[done] {layer}/{sysname} n={s['n']} arm@1={s['arm_hit@1']} arm@5={s['arm_hit@5']} "
                  f"id@1={s['id_hit@1']} id@5={s['id_hit@5']} "
                  f"agree@1={s['agree_hit@1']} agree@5={s['agree_hit@5']}", flush=True)
            with open(os.path.join(args.out_dir, "judge-arm-summary.json"), "w",
                      encoding="utf-8") as f:
                json.dump(summary, f, ensure_ascii=False, indent=1)
    print("[out]", os.path.join(args.out_dir, "judge-arm-summary.json"), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
