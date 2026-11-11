#!/usr/bin/env python3
"""T97 · 判官直读臂 v2（负控伪阳性率为采信硬门槛）

与 T89 的 judge_direct.py 差异（**不改 T89 产物，本文件独立**）：
  · system prompt 换成 judge_prompt_v2.txt 的 SYSTEM_PROMPT（四条规则）
  · max_tokens 512（256 是 T89 81 次空响应根因）
  · 分母拆两套：甲=可命中分母（有 gold 节点）、乙=负控分母（正解为不该给位次，绝不并入 hit@k）
  · 主指标 = 三类负控伪阳性率（判官给出位次即伪阳），分类型报，不合成

判官：commandcode/z-ai/glm-5.3-flash，temperature 0，一题两判。
产物：judge-arm-v2-<layer>-<system>.json（八份）+ 逐题 checkpoint（断点续跑）。
红线：不动 T89 产物与判分器、不改题库、不改 id 臂 score、UUID 0、不 push。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import judge_direct as jd          # noqa: E402  LAYERS / load_jsonl / gold_ids_of / wilson / parse_pos / EXCERPT_MAX
import run_e2e as e2e              # noqa: E402  chat()

PROMPT_TXT = os.path.join(HERE, "judge_prompt_v2.txt")
MAX_TOKENS = int(os.environ.get("JUDGE_MAX_TOKENS", "512"))
EXCERPT = 700
Z95 = 1.959963984540054


def load_v2_system_prompt() -> str:
    txt = open(PROMPT_TXT, encoding="utf-8").read()
    m = re.search(r'SYSTEM_PROMPT\s*=\s*"""(.*?)"""', txt, re.S)
    if not m:
        raise RuntimeError("judge_prompt_v2.txt 里找不到 SYSTEM_PROMPT 三引号块")
    return m.group(1).strip()


SYS_V2 = load_v2_system_prompt()


def neg_class(layer: str, row: Dict[str, Any]) -> Optional[str]:
    """负控类：正解为「不该给出位次」。None 表示非负控。"""
    gx = row.get("gold_expr") or {}
    kind = gx.get("kind")
    exp = row.get("expect") or []
    if layer == "H6":
        if kind == "no_answer":
            return "h6_no_answer"
        if kind == "forget" and gx.get("phase") == "post":
            return "h6_forget_post"
    if layer == "H9":
        if kind == "rx_probe" and not exp:
            return "h9_rx_probe"
    if layer == "H4":
        # F10 分母乙：T4–T6 跨段/时效题，单段文本不构成答案 → 判官给出位次即伪阳
        if str(row.get("type")) in ("T4", "T5", "T6"):
            return "h4_cross_segment"
    return None


def prompt(question: str, passages: List[str]) -> List[Dict[str, str]]:
    body = "\n\n".join(f"[{i}] {p}" for i, p in enumerate(passages, 1))
    return [
        {"role": "system", "content": SYS_V2},
        {"role": "user", "content": f"Question: {question}\n\nPassages:\n\n{body}\n\nJSON:"},
    ]


JUDGE_TRIES = int(os.environ.get("JUDGE_TRIES", "3"))
JUDGE_WAIT = int(os.environ.get("JUDGE_WAIT", "8"))


def chat512(messages, tries: Optional[int] = None, wait_s: Optional[int] = None) -> str:
    tries = JUDGE_TRIES if tries is None else tries
    wait_s = JUDGE_WAIT if wait_s is None else wait_s
    last = None
    for i in range(tries):
        try:
            return e2e.chat(messages, model=jd.MODEL, max_tokens=MAX_TOKENS,
                            temperature=0.0, retries=0)
        except Exception as e:  # noqa: BLE001
            last = f"{type(e).__name__}: {e}"
            if i + 1 < tries:
                time.sleep(wait_s)
    raise RuntimeError(last or "chat failed")


def load_jsonl_tolerant(p: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    with open(p, encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            out.append(json.loads(s))
    return out


# F10 补正：mem0 的 h6-predictions.jsonl 与 INVALID-no-forget 逐字节相同（并发方 15:56 加 WARNING 头），
# 遗忘臂正解文件是 h6-predictions-top5.jsonl。判官臂必须用后者，否则 forget-post 负控指标被污染。
PRED_OVERRIDE = {
    ("H6", "mem0"): "campaign-20261111/mem0/h6/h6-predictions-top5.jsonl",
}


def load_progress(path: str, judges: int = 2) -> Dict[str, Dict[str, Any]]:
    done: Dict[str, Dict[str, Any]] = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except Exception:  # noqa: BLE001
                    continue
                if not r.get("qid") or r.get("_failed"):
                    continue
                if r.get("judge_err") or len(r.get("positions") or []) < judges:
                    continue  # 有失败判次：视为未完成，重跑该题（后写入覆盖先写入）
                done[r["qid"]] = r
    return done


def run_layer(layer: str, sysname: str, texts: Dict[str, str], judges: int,
              workers: int, ckpt_dir: str, limit: int = 0) -> List[Dict[str, Any]]:
    cfg = jd.LAYERS[layer]
    pred_rel = PRED_OVERRIDE.get((layer, sysname)) or cfg["pred"][sysname]
    pred_path = os.path.join(jd.BENCH, "results", pred_rel)
    tag = "_top5" if PRED_OVERRIDE.get((layer, sysname)) else ""
    ds = jd.load_jsonl(cfg["evalset"])
    preds = {r["qid"]: r for r in load_jsonl_tolerant(pred_path)}
    qs = [q for q in ds if q["qid"] in preds]
    if limit:
        qs = qs[:limit]

    ckpt = os.path.join(ckpt_dir, f"_v2_ckpt_{layer}_{sysname}{tag}.jsonl")
    done = load_progress(ckpt, judges)
    todo = [q for q in qs if q["qid"] not in done]
    print(f"[v2 {layer}/{sysname}] total={len(qs)} done={len(done)} todo={len(todo)} "
          f"judges={judges} workers={workers} max_tokens={MAX_TOKENS}", flush=True)

    def work(q: Dict[str, Any]) -> Dict[str, Any]:
        p = preds[q["qid"]]
        hit_ids = [str(h.get("id")) for h in (p.get("hits") or [])][:5]
        keep = [i for i in hit_ids if i in texts]
        passages = [texts[i][:EXCERPT] for i in keep]
        golds = jd.gold_ids_of(q)
        rec: Dict[str, Any] = {
            "qid": q["qid"], "layer": layer, "system": sysname, "pred_rel": pred_rel,
            "type": q.get("type"), "subtype": q.get("subtype"),
            "gold_kind": (q.get("gold_expr") or {}).get("kind"),
            "neg_class": neg_class(layer, q),
            "gold": golds, "hit_ids": hit_ids, "n_passages": len(passages),
            "missing_text": len(hit_ids) - len(keep),
            "id_top1": bool(hit_ids) and hit_ids[0] in golds,
            "id_topk": any(i in golds for i in hit_ids[:5]),
        }
        if not passages:
            rec.update({"positions": [], "judge_err": "no_passage_text", "judge_raw": []})
            return rec
        poss, raws, errs = [], [], []
        for _ in range(max(1, judges)):
            try:
                txt = chat512(prompt(q.get("query", ""), passages))
                poss.append(jd.parse_pos(txt))
                raws.append((txt or "")[:200])
            except Exception as e:  # noqa: BLE001
                poss.append(None)
                errs.append(str(e))
                raws.append(f"__error__ {e}")
        rec.update({"positions": poss, "judge_raw": raws, "judge_err": errs})
        return rec

    written = 0
    with open(ckpt, "a", encoding="utf-8") as cf, ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(work, q): q for q in todo}
        for fut in as_completed(futs):
            try:
                rec = fut.result()
            except Exception as e:  # noqa: BLE001
                rec = {"qid": futs[fut]["qid"], "layer": layer, "system": sysname,
                       "_failed": True, "judge_err": [f"worker: {e}"]}
            cf.write(json.dumps(rec, ensure_ascii=False) + "\n")
            cf.flush()
            written += 1
            if written % 25 == 0:
                print(f"  [v2 {layer}/{sysname}] {written}/{len(todo)}", flush=True)

    done = load_progress(ckpt, judges)
    rows = [done[q["qid"]] for q in qs if q["qid"] in done]
    print(f"[v2 {layer}/{sysname}] rows={len(rows)} (新增 {written})", flush=True)
    return rows


def summarize(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """负控伪阳性率（分类型）+ 甲/全 两套分母的 A/B/C。"""
    neg: Dict[str, Dict[str, int]] = {}
    for r in rows:
        nc = r.get("neg_class")
        if not nc:
            continue
        d = neg.setdefault(nc, {"n": 0, "fp": 0})
        d["n"] += 1
        if any(p is not None for p in (r.get("positions") or [])):
            d["fp"] += 1
    neg_out = {}
    for k, v in neg.items():
        w = jd.wilson(v["fp"], v["n"])
        neg_out[k] = {"n": v["n"], "fp": v["fp"],
                      "fp_rate": (round(v["fp"] / v["n"], 6) if v["n"] else None),
                      "ci": [w["lo"], w["hi"]], "pass_lt20pct": (v["n"] > 0 and v["fp"] / v["n"] < 0.20)}
    return {"negative_control": neg_out}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--layers", default="H4,H6,H8,H9")
    ap.add_argument("--systems", default="rsrs,mem0")
    ap.add_argument("--judges", type=int, default=2)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out-dir", default=HERE)
    ap.add_argument("--ckpt-dir", default=os.path.join(HERE, "_v2ckpt"))
    ap.add_argument("--gold-texts", default=os.path.join(HERE, "gold_texts_full.json"))
    args = ap.parse_args()

    os.makedirs(args.ckpt_dir, exist_ok=True)
    os.makedirs(args.out_dir, exist_ok=True)
    texts_all = json.load(open(args.gold_texts, encoding="utf-8"))
    print(f"gold_texts: {len(texts_all)} 层 / "
          f"{sum(len(v) for v in texts_all.values())} 条节点正文", flush=True)

    for layer in [x.strip().upper() for x in args.layers.split(",") if x.strip()]:
        for sysname in [x.strip() for x in args.systems.split(",") if x.strip()]:
            t0 = time.time()
            texts = texts_all.get(layer) or {}
            if not texts:
                print(f"[skip] {layer}: gold_texts 无该层正文", flush=True)
                continue
            rows = run_layer(layer, sysname, texts, args.judges, args.workers,
                             args.ckpt_dir, args.limit)
            out = {
                "schema": "judge-arm-v2/1",
                "layer": layer, "system": sysname,
                "judge_model": jd.MODEL, "temperature": 0.0, "max_tokens": MAX_TOKENS,
                "system_prompt_file": "judge_prompt_v2.txt", "judges": args.judges,
                "pred_rel": (PRED_OVERRIDE.get((layer, sysname)) or jd.LAYERS[layer]["pred"][sysname]),
                "n_rows": len(rows),
                "elapsed_s": round(time.time() - t0, 1),
                "rows": rows,
            }
            out.update(summarize(rows))
            p = os.path.join(args.out_dir, f"judge-arm-v2-{layer}-{sysname}.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump(out, f, ensure_ascii=False, indent=1)
            nc = out["negative_control"]
            brief = {k: f"{v['fp']}/{v['n']}={v['fp_rate']}" for k, v in nc.items()}
            print(f"[out] {p} rows={len(rows)} neg={brief}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
