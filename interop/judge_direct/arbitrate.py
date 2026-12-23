#!/usr/bin/env python3
"""T91 · 三角盲判仲裁（arbitration）v3

做判断不做跑批：抽 40 题，用**与 T89 判官无关的模型**盲判「五位里第几位能答题 / 都没有」，
再与 T89 判官共识位次、id 臂 gold rank 三方比对。R1 处方题专项（8 题，rsrs/mem0 各 4）。

盲的硬约束
  盲判只喂：题面 + 按位次编号的 5 段候选正文。
  不给 judge_pos、不给 gold id、不给系统名、不给层名、不给 failure_kind、不给 query_subject。
  盲判 prompt 与 T89 judge_direct.py 的 POS_SYS/pos_prompt **逐字相同**，只换模型——
  否则一致率差异分不清是模型差还是 prompt 差。一版定，不重跑。

盲判模型：cursor/grok-4.7@256k（xAI 系；既非 T89 的 glm-5.3-flash，也非执行体模型），temp 0。

抽样池：`a-档不符题清单.json` 新版（81 行，12:10 重导，judge_unavailable 已剔）
  构成按首辅 2026-11-11 更新：幻觉类 20 + 漏判类 12 + R1 专项 8，四层全覆盖。

口径修正（首辅更正）：R1 gold 16/16 含处方句，非「金标不可答」；真实问题是主体跨场景。
  故「d 金标不贴合」类不成立，改报 R1 跨主体迁移统计。

判据（新）：A 档用 Wilson 95% CI 三档判定（下界 ≥0.90 通过 / 上界 <0.90 不通过 / 跨 0.90 不确定）。
  所有一致率同时报 点估计 + CI + n，不只报点估计。

红线：不改 T89 任何产物与判分器；不跑 Hy；题库不改；真库禁碰；UUID 0；不 push。
"""
from __future__ import annotations

import collections
import json
import math
import os
import re
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "a-档不符题清单.json")
SAMPLE = os.path.join(HERE, "arbitration-sample.json")
KEY = os.path.join(HERE, "arbitration-key.json")
OUT = os.path.join(HERE, "arbitration-result.json")

GATEWAY = "http://127.0.0.1:3425/v1/chat/completions"
BLIND_MODEL = "cursor/grok-4.7@256k"
T89_JUDGE_MODEL = "commandcode/z-ai/glm-5.3-flash"
TEMP = 0.0
EXCERPT_MAX = 700  # 与 T89 同截断

AGIMEM = os.path.join(os.path.expanduser("~"), "Documents", "agimem")
LAYER_EVALSET = {
    "H4": os.path.join(AGIMEM, "tricky/dataset/tricky_evalset.jsonl"),
    "H6": os.path.join(AGIMEM, "humanlike2/dataset/h6_evalset.jsonl"),
    "H8": os.path.join(AGIMEM, "h8/dataset/h8_evalset.jsonl"),
    "H9": os.path.join(AGIMEM, "h9/dataset/h9_evalset.jsonl"),
}


def load_jsonl(path: str) -> List[dict]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]
Z95 = 1.959963984540054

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
    body = "\n\n".join(f"[{i}] {p}" for i, p in enumerate(passages, 1))
    return [
        {"role": "system", "content": POS_SYS},
        {"role": "user", "content": f"Question: {question}\n\nPassages:\n\n{body}\n\nJSON:"},
    ]


POS_RE = re.compile(r'"position"\s*:\s*(null|\d+)', re.I)
REASON_RE = re.compile(r'"reason"\s*:\s*"(.*?)"\s*\}?\s*$', re.I | re.S)


def parse_pos(text: str) -> Optional[int]:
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


def parse_reason(text: str) -> str:
    m = REASON_RE.search((text or "").strip())
    if m:
        return m.group(1)[:500]
    return (text or "").strip().replace("\n", " ")[:500]


def chat(messages: List[Dict[str, str]], tries: int = 3) -> str:
    last: Optional[Exception] = None
    for i in range(tries):
        try:
            req = urllib.request.Request(
                GATEWAY,
                data=json.dumps({"model": BLIND_MODEL, "messages": messages,
                                 "temperature": TEMP, "stream": False}).encode(),
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=180) as f:
                return json.load(f)["choices"][0]["message"]["content"]
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(5 * (i + 1))
    raise RuntimeError(f"blind judge failed: {type(last).__name__}: {last}")


def wilson(k: int, n: int) -> Dict[str, Any]:
    if n == 0:
        return {"n": 0, "k": 0, "point": None, "lo": None, "hi": None}
    p = k / n
    d = 1 + Z95 ** 2 / n
    c = p + Z95 ** 2 / (2 * n)
    m = Z95 * math.sqrt(p * (1 - p) / n + Z95 ** 2 / (4 * n * n))
    return {"n": n, "k": k, "point": round(p, 6),
            "lo": round((c - m) / d, 6), "hi": round((c + m) / d, 6),
            "method": "wilson", "z": Z95}


def tier(ci: Dict[str, Any], thr: float = 0.90) -> str:
    if ci["n"] == 0:
        return "无样本"
    if ci["lo"] >= thr:
        return "通过"
    if ci["hi"] < thr:
        return "不通过"
    return "不确定-样本不足"


def systematic(pool: List[dict], k: int) -> List[dict]:
    pool = sorted(pool, key=lambda x: (x["layer"], x["system"], x["qid"]))
    n = len(pool)
    if k >= n:
        return pool
    step = n / k
    return [pool[min(n - 1, int(step * (i + 0.5)))] for i in range(k)]


def main() -> int:
    src = json.load(open(SRC, encoding="utf-8"))
    items = [x for x in src["items"] if not x.get("judge_err")]
    print(f"[pool] {len(items)} 行（已剔 judge_err；源 n_items={src.get('n_items')}）", flush=True)

    # 机制三分类（首辅 T91 更新）：no_answer 取自 evalset gold_expr.kind；跨段= T5/C2/C4；R1 单列
    evalset_kind: Dict[tuple, str] = {}
    for lay, path in LAYER_EVALSET.items():
        for q in load_jsonl(path):
            ge = q.get("gold_expr") or {}
            evalset_kind[(lay, q.get("qid"))] = ge.get("kind") or ""
    for x in items:
        k = evalset_kind.get((x["layer"], x["qid"]), "")
        if x["type"] == "R1":
            x["mclass"] = "r1"
        elif k == "no_answer":
            x["mclass"] = "no_answer"
        elif x["type"] in ("T5", "C2", "C4"):
            x["mclass"] = "cross_segment"
        else:
            x["mclass"] = "decoy"
    print("[classes]", dict(collections.Counter(x["mclass"] for x in items)), flush=True)

    hall = [x for x in items if x["failure_kind"] == "hallucinated_position"]
    miss = [x for x in items if x["failure_kind"] == "missed_position"]
    miss_nonr1 = [x for x in miss if x["type"] != "R1"]

    # ── 按机制四类配额抽样（首辅 2026-11-11 更新）──
    def pool_of(cls):
        return [x for x in items if x["mclass"] == cls]

    # R1 ≥8（有效池 rsrs 5 / mem0 3；mem0 2 题 judge_unavailable 已剔，故按总量 8 取，分布如实记）
    r1_picks: List[dict] = []
    for s in ("rsrs", "mem0"):
        r1_picks += systematic([x for x in pool_of("r1") if x["system"] == s], 4)
    if len(r1_picks) < 8:
        have = {(x["layer"], x["system"], x["qid"]) for x in r1_picks}
        spare = [x for x in pool_of("r1") if (x["layer"], x["system"], x["qid"]) not in have]
        r1_picks += systematic(spare, 8 - len(r1_picks))

    noa_picks = systematic(pool_of("no_answer"), 6)
    cross_picks = systematic(pool_of("cross_segment"), 4)
    decoy_picks = systematic(pool_of("decoy"), 14)

    picked = r1_picks + noa_picks + cross_picks + decoy_picks
    used = {(x["layer"], x["system"], x["qid"]) for x in picked}
    # 余量 8：幻诱饵池优先补，保证四层都覆盖
    spare = [x for x in pool_of("decoy") if (x["layer"], x["system"], x["qid"]) not in used]
    need = 40 - len(picked)
    extra = systematic(spare, need) if need > 0 else []
    picked += extra
    picks = picked
    assert len(picks) == 40, len(picks)
    assert len({(x["layer"], x["system"], x["qid"]) for x in picks}) == 40, "重复抽样"
    print(f"[sample] " + json.dumps(dict(collections.Counter(x['mclass'] for x in picks)), ensure_ascii=False)
          + f" layers={sorted({x['layer'] for x in picks})} "
          f"r1_by_sys={dict(collections.Counter(x['system'] for x in picks if x['mclass']=='r1'))}", flush=True)

    blind_items, key_items = [], []
    for idx, it in enumerate(picks, 1):
        blind_items.append({"sample_id": idx, "question": it["query"],
                            "passages": [{"pos": p["pos"], "text": p["text"]} for p in it["passages"]]})
        key_items.append({"sample_id": idx, "layer": it["layer"], "system": it["system"],
                          "qid": it["qid"], "type": it["type"], "judge_pos": it["judge_pos"],
                          "gold_ids": it["gold_ids"], "gold_rank": it["gold_rank1based"],
                          "id_topk": it["gold_rank1based"] is not None,
                          "failure_kind": it["failure_kind"], "mclass": it["mclass"],
                          "query_subject": it.get("query_subject"),
                          "gold_record_subject": it.get("gold_record_subject")})
    json.dump({"schema": "judge-direct/arbitration-sample/1",
               "note": "盲件：只含题面与编号正文；无 id/系统名/判官结论/层名/主体名",
               "blind_model": BLIND_MODEL, "n": len(blind_items), "items": blind_items},
              open(SAMPLE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    json.dump({"schema": "judge-direct/arbitration-key/1",
               "note": "真值表：分析用，绝不进盲判 prompt", "items": key_items},
              open(KEY, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    def one(b: dict) -> dict:
        raw = chat(pos_prompt(b["question"], [p["text"] for p in b["passages"]]))
        return {"sample_id": b["sample_id"], "raw": raw,
                "position": parse_pos(raw), "reason": parse_reason(raw)}

    t0 = time.time()
    results: List[dict] = []
    with ThreadPoolExecutor(max_workers=3) as ex:
        for r in ex.map(one, blind_items):
            results.append(r)
            print(f"  #{r['sample_id']:02d} -> {r['position']}", flush=True)
    print(f"[blind] {len(results)} 题 {round(time.time()-t0,1)}s", flush=True)

    def has(p):
        return p is not None

    def consensus(jp):
        if len(jp) >= 2 and jp[0] != jp[1]:
            return None, False
        return (jp[0] if jp else None), True

    rows = []
    for b, k, r in zip(blind_items, key_items, results):
        cpos, ok = consensus(k["judge_pos"])
        rows.append({**k, "question": b["question"],
                     "passages": [p["text"] for p in b["passages"]],
                     "blind_pos": r["position"], "blind_reason": r["reason"], "blind_raw": r["raw"],
                     "judge_consensus": cpos, "judge_is_consensus": ok, "id_has": k["id_topk"]})

    def rate(pairs) -> Dict[str, Any]:
        n = len(pairs); k = sum(1 for a, b_ in pairs if a == b_)
        return wilson(k, n)

    cons = [x for x in rows if x["judge_is_consensus"]]
    bj = rate([(has(x["blind_pos"]), has(x["judge_consensus"])) for x in cons])
    bi = rate([(has(x["blind_pos"]), x["id_has"]) for x in rows])
    ji = rate([(has(x["judge_consensus"]), x["id_has"]) for x in cons])
    bj_exact = rate([(x["blind_pos"], x["judge_consensus"]) for x in cons
                     if x["blind_pos"] is not None and x["judge_consensus"] is not None])
    bi_exact = rate([(x["blind_pos"], x["gold_rank"]) for x in rows
                     if x["blind_pos"] is not None and x["gold_rank"] is not None])

    for x in rows:
        b_has, j_has = has(x["blind_pos"]), has(x["judge_consensus"])
        if not x["judge_is_consensus"]:
            x["class"], x["class_zh"] = "c", "判定散（判官两判分歧，无共识）"
        elif b_has == j_has and b_has != x["id_has"]:
            x["class"], x["class_zh"] = "a", "判官对（盲判＝判官，A 档失败归因 id 口径机械）"
        elif b_has == j_has:
            x["class"], x["class_zh"] = "a", "三方一致（判官与 id 同时成立/同时否定）"
        elif b_has == x["id_has"]:
            x["class"], x["class_zh"] = "b", "判官错（盲判＝id 臂，与判官相反）"
        else:
            x["class"], x["class_zh"] = "c", "主客观散（盲判与两方都不同）"

    for x in rows:
        if x["type"] != "R1":
            continue
        if x["blind_pos"] is None:
            x["r1_adopt"] = "none"
        elif x["gold_rank"] is not None and x["blind_pos"] == x["gold_rank"]:
            x["r1_adopt"] = "gold"
        else:
            x["r1_adopt"] = "other"

    # 按机制四类分别算一致率（首辅要求：总一致率会把难度与判官缺陷混成一锅）
    by_mclass = {}
    for mc in ("decoy", "r1", "no_answer", "cross_segment"):
        sub = [x for x in rows if x["mclass"] == mc]
        subc = [x for x in sub if x["judge_is_consensus"]]
        by_mclass[mc] = {
            "n": len(sub), "n_judge_consensus": len(subc),
            "blind_vs_judge": rate([(has(x["blind_pos"]), has(x["judge_consensus"])) for x in subc]),
            "blind_vs_id": rate([(has(x["blind_pos"]), x["id_has"]) for x in sub]),
            "judge_vs_id": rate([(has(x["judge_consensus"]), x["id_has"]) for x in subc]),
            "blind_none": sum(1 for x in sub if x["blind_pos"] is None),
            "judge_none": sum(1 for x in subc if x["judge_consensus"] is None),
        }

    # A 档三档判（Wilson CI）：全量与剔 judge_err 两版并列
    a_by_combo = {}
    for lay in ("H4", "H6", "H8", "H9"):
        for s in ("rsrs", "mem0"):
            arm = json.load(open(os.path.join(HERE, f"judge-arm-{lay}-{s}.json"), encoding="utf-8"))
            allr = arm["rows"]
            okr = [r for r in allr if not r.get("judge_err")]

            def agr(rs):
                k = sum(1 for r in rs if (all(p is not None for p in r["positions"])
                                          == bool(r["id_topk"])))
                return wilson(k, len(rs))
            ci_all, ci_ok = agr(allr), agr(okr)
            a_by_combo[f"{lay}/{s}"] = {
                "n_all": len(allr), "n_err": len(allr) - len(okr),
                "A_all": ci_all, "A_all_tier": tier(ci_all),
                "A_excl_err": ci_ok, "A_excl_err_tier": tier(ci_ok),
            }

    out = {
        "schema": "judge-direct/arbitration-result/3",
        "purpose": "T91 三角盲判仲裁：40 题定「可答性」真值；判 A 档失败是判官错、id 机械，还是判官调用噪声",
        "blind_model": BLIND_MODEL, "t89_judge_model": T89_JUDGE_MODEL,
        "temperature": TEMP, "judges_per_question": 1, "passage_excerpt_max": EXCERPT_MAX,
        "prompt": "与 T89 judge_direct.py 的 POS_SYS / pos_prompt 逐字相同，只换模型；一版定、未重跑",
        "sample": {"n": 40,
                   "source": "a-档不符题清单.json 新版（81 行，12:10 重导，judge_unavailable 已剔）",
                   "method": "分层系统抽样（layer+system+qid 排序后等距取中点）；R1 每系统 4，幻觉类 20（H6 9/H8 6/H4 4/H9 1），漏判类非 R1 12；未挑题",
                   "by_class": dict(collections.Counter(x["mclass"] for x in rows)),
                   "r1": sum(1 for x in rows if x["type"] == "R1"),
                   "hallucinated": sum(1 for x in rows if x["failure_kind"] == "hallucinated_position"),
                   "missed": sum(1 for x in rows if x["failure_kind"] == "missed_position"),
                   "layers": dict(collections.Counter(x["layer"] for x in rows))},
        "agreement": {
            "blind_vs_judge_existence": {**bj, "tier_at_0.85": tier(bj, 0.85)},
            "blind_vs_judge_exact_position": bj_exact,
            "blind_vs_id_existence": {**bi, "tier_at_0.85": tier(bi, 0.85)},
            "blind_vs_id_exact_position": bi_exact,
            "judge_vs_id_existence": {**ji, "tier_at_0.90": tier(ji, 0.90)},
            "excluded": {"judge_err_in_sample": 0,
                         "judge_disagree": sum(1 for x in rows if not x["judge_is_consensus"]),
                         "note": "样本已排除 judge_err 行；判官两判分歧按 T89 规则不入判官分母"},
        },
        "class_counts": dict(collections.Counter(x["class"] for x in rows)),
        "by_mclass": by_mclass,
        "a_tier_recompute": a_by_combo,
        "r1_transfer": {
            "note": "R1 考规矩跨场景迁移；首辅已更正：gold 16/16 含处方句，非「金标不可答」，是主体错配",
            "n": sum(1 for x in rows if x["type"] == "R1"),
            "adopt_gold": sum(1 for x in rows if x["type"] == "R1" and x["r1_adopt"] == "gold"),
            "adopt_other": sum(1 for x in rows if x["type"] == "R1" and x["r1_adopt"] == "other"),
            "adopt_none": sum(1 for x in rows if x["type"] == "R1" and x["r1_adopt"] == "none"),
            "subject_mismatch": sum(1 for x in rows if x["type"] == "R1"
                                    and x.get("query_subject") and x.get("gold_record_subject")
                                    and x["query_subject"] != x["gold_record_subject"]),
            "items": [{"sample_id": x["sample_id"], "system": x["system"], "qid": x["qid"],
                       "query": x["question"], "query_subject": x.get("query_subject"),
                       "gold_record_subject": x.get("gold_record_subject"),
                       "blind_pos": x["blind_pos"], "adopt": x["r1_adopt"],
                       "judge_pos": x["judge_pos"], "gold_rank": x["gold_rank"],
                       "reason": x["blind_reason"]}
                      for x in rows if x["type"] == "R1"],
        },
        "rows": rows,
    }
    json.dump(out, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("[agreement] blind-judge", json.dumps(bj, ensure_ascii=False),
          "| blind-id", json.dumps(bi, ensure_ascii=False),
          "| judge-id", json.dumps(ji, ensure_ascii=False), flush=True)
    print("[class]", out["class_counts"], flush=True)
    for mc, v in by_mclass.items():
        print(f"  {mc}: n={v['n']} blind-judge={json.dumps(v['blind_vs_judge'], ensure_ascii=False)}", flush=True)
    print("[R1]", json.dumps({k: v for k, v in out["r1_transfer"].items() if k != "items"}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
