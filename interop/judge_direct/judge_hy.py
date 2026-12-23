#!/usr/bin/env python3
"""T93 · 判官臂首次判非 id 系统（Hy）——只跑 H8 验证链路

输入：results/campaign-20261111/hy/judge-input/h8.jsonl（64 行，每题 qid + top5 文本；Hy 无源 id）
题面：h8/dataset/h8_evalset.jsonl（只读）
判官：复用 judge_direct.py 的 v1 prompt（POS_SYS/pos_prompt 逐字不改）、parse_pos、wilson
      模型 commandcode/z-ai/glm-5.3-flash、两判、temperature 0、**max_tokens=512**
      （256 是 T89 那 81 次 empty content 的根因，这里必须 512）

口径：
  textnorm —— 参照 gold 用「文本归一后比对」，同文本不同 id 视为同一 gold 集合。
  Hy 候选本来就是文本、无 id，故直接用「候选文本 ≈ 某条 gold 文本」判 id 臂式的
  gold-in-top5（仅作对照列，不与 rsrs/mem0 的 id 臂混算）。
  归一：去空白、去全半角差异、去中英文标点、小写；比较用「互相包含」判定（Hy 抽取会截断/增写）。

快照声明：Hy 侧抽取有随机性，T90 实测 temperature 0 串行五遍条数 7/6/8/8/8、文本零重合，
  故本轮分数是**一次快照**，不具重跑可复现性。

红线：不改 T89 任何产物与判分器、不改题库、不重跑 Hy 灌库、不碰真库、UUID 0、不 push。
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.expanduser("~"), "Documents", "agimem", "locomo"))

BENCH = os.path.join(os.path.expanduser("~"), "Documents", "respire", "respire-benchmark")
AGIMEM = os.path.join(os.path.expanduser("~"), "Documents", "agimem")
HY_IN = os.path.join(BENCH, "results/campaign-20261111/hy/judge-input")
OUT = os.path.join(HERE, "judge-arm-H8-hy.json")

import judge_direct as jd          # noqa: E402  v1 prompt 原样复用
import run_e2e as e2e              # noqa: E402  chat()

MAX_TOKENS = 512                   # 必须 512
JUDGES = 2
EXCERPT_MAX = jd.EXCERPT_MAX       # 700，与 T89 同
CEILING = 0.6094                   # h8-ceiling.json: structural_ceiling
_ = jd.POS_SYS                     # 明确引用 v1 prompt 常量，不改


# ── textnorm ──
PUNCT_RE = re.compile(r"[\s\u3000-\u303f\uff00-\uffef!-/:-@\[-`{-~]+")


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "").lower()
    return PUNCT_RE.sub("", s)


def text_match(cand: str, gold: str) -> bool:
    """候选文本是否就是这条 gold（互相包含即算；Hy 抽取会截断/加头）。"""
    c, g = norm(cand), norm(gold)
    if not c or not g:
        return False
    short, long_ = (c, g) if len(c) <= len(g) else (g, c)
    return short in long_ and len(short) >= max(12, int(0.5 * len(long_)))


def load_jsonl(p: str) -> List[dict]:
    return [json.loads(x) for x in open(p, encoding="utf-8") if x.strip()]


def chat512(messages) -> str:
    return e2e.chat(messages, model=jd.MODEL, max_tokens=MAX_TOKENS,
                    temperature=0.0, retries=1)


def main() -> int:
    ds = {q["qid"]: q for q in load_jsonl(os.path.join(AGIMEM, "h8/dataset/h8_evalset.jsonl"))}
    gold_texts = json.load(open(os.path.join(HERE, "gold_texts_full.json"), encoding="utf-8"))["H8"]
    hy = load_jsonl(os.path.join(HY_IN, "h8.jsonl"))
    print(f"[H8/hy] 题 {len(hy)}，evalset {len(ds)}，gold 文本 {len(gold_texts)}", flush=True)

    def work(rec: Dict[str, Any]) -> Dict[str, Any]:
        q = ds.get(rec["qid"]) or {}
        golds = [str(g) for g in (q.get("expect") or [])]
        cand = rec.get("top5") or []
        passages = [(p.get("text") or "")[:EXCERPT_MAX] for p in cand]
        n_empty = sum(1 for p in cand if not (p.get("text") or "").strip())
        truncated = sum(1 for p in cand if len(p.get("text") or "") > EXCERPT_MAX)
        # textnorm 口径的「gold 文本在第几位」（无 id 可比，用文本等比）
        gtexts = [gold_texts.get(g, "") for g in golds]
        rank = None
        for i, p in enumerate(cand, 1):
            if any(text_match(p.get("text") or "", gt) for gt in gtexts if gt):
                rank = i
                break
        out: Dict[str, Any] = {
            "qid": rec["qid"], "type": q.get("type"), "subtype": q.get("subtype"),
            "system": "hy", "caliber": "snapshot",
            "gold_ids": golds, "n_returned": rec.get("n_returned"),
            "n_passages": len(cand), "n_empty_passage": n_empty,
            "n_truncated": truncated,
            "textnorm_gold_rank": rank, "textnorm_gold_top5": rank is not None,
        }
        if not any(p.strip() for p in passages):
            out.update({"positions": [], "judge_raw": [], "judge_err": "no_passage_text",
                        "arm": {"hit@1": 0.0, "hit@5": 0.0}})
            return out
        poss, raws, errs = [], [], []
        for _ in range(JUDGES):
            try:
                txt = chat512(jd.pos_prompt(q.get("query", ""), passages))
                poss.append(jd.parse_pos(txt))
                raws.append(txt[:200])
            except Exception as e:  # noqa: BLE001
                errs.append(f"{type(e).__name__}: {e}")
                poss.append(None)
                raws.append(f"__error__ {e}")
        s1 = [1.0 if x == 1 else 0.0 for x in poss]
        s5 = [1.0 if x else 0.0 for x in poss]
        out.update({"positions": poss, "judge_raw": raws, "judge_err": errs,
                    "arm": {"hit@1": sum(s1) / len(s1), "hit@5": sum(s5) / len(s5)}})
        return out

    t0 = time.time()
    rows: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=3) as ex:
        for i, r in enumerate(ex.map(work, hy), 1):
            rows.append(r)
            if i % 16 == 0 or i == len(hy):
                print(f"  {i}/{len(hy)} {time.time()-t0:.0f}s", flush=True)

    n = len(rows)
    err_rows = [r for r in rows if r.get("judge_err")]
    if err_rows and len(err_rows) == n:
        raise SystemExit(f"[H8/hy] 全部失败，停批：{err_rows[0]['judge_err']}")

    a1 = [r["arm"]["hit@1"] for r in rows]
    a5 = [r["arm"]["hit@5"] for r in rows]
    k1 = sum(1 for v in a1 if v == 1.0)
    k5 = sum(1 for v in a5 if v > 0.0)
    hist: Dict[str, int] = {}
    for r in rows:
        for x in r.get("positions") or []:
            hist["NONE" if x is None else str(x)] = hist.get("NONE" if x is None else str(x), 0) + 1
    n_calls = sum(len(r.get("positions") or []) for r in rows)
    n_disagree = sum(1 for r in rows
                     if len(r.get("positions") or []) >= 2
                     and r["positions"][0] != r["positions"][1])
    consensus = [r for r in rows
                 if len(r.get("positions") or []) >= 2 and r["positions"][0] == r["positions"][1]]
    hit5 = round(sum(a5) / n, 6) if n else None
    hit1 = round(sum(a1) / n, 6) if n else None

    res = {
        "schema": "judge-direct/arm/1",
        "layer": "H8", "system": "hy", "caliber": "snapshot",
        "note": "Hy 判官臂分数为一次快照，不具重跑可复现性",
        "snapshot_evidence": "T90 实测：temperature 0 串行五遍抽取条数 7/6/8/8/8、文本零重合",
        "input": os.path.relpath(os.path.join(HY_IN, "h8.jsonl"), BENCH),
        "input_note": "Hy 无源 id，只存 top5 文本；判分不需要 id，这正是判官臂存在的意义",
        "evalset": "h8/dataset/h8_evalset.jsonl",
        "n_questions": n, "topk": 5, "judges_per_question": JUDGES,
        "judge_model": jd.MODEL, "llm_gateway": "http://127.0.0.1:3425/v1 (magpie)",
        "max_tokens": MAX_TOKENS, "temperature": 0.0, "excerpt_max_chars": EXCERPT_MAX,
        "prompt": "v1 原样（judge_direct.POS_SYS/pos_prompt 逐字未改）",
        "gold_caliber": "textnorm（同文本不同 id 视为同一 gold；Hy 候选为文本，用归一化互含比对）",
        "arm_hit@1": {"point": hit1, "k": k1, "n": n, "wilson": jd.wilson(k1, n),
                      "rule": "两判都选第 1 位"},
        "arm_hit@5": {"point": hit5, "k": k5, "n": n, "wilson": jd.wilson(k5, n),
                      "rule": "至少一判选中前 5 位"},
        "position_hist": hist,
        "judge_calls": n_calls, "judge_errors": sum(len(r.get("judge_err") or []) for r in rows),
        "judge_error_qids": [r["qid"] for r in err_rows],
        "judge_disagree": {"k": n_disagree, "n": n,
                           "rate": round(n_disagree / n, 6) if n else None},
        "structural_ceiling": CEILING,
        "ratio_hit5_over_ceiling": round(hit5 / CEILING, 6) if hit5 is not None else None,
        "ceiling_note": ("Hy 抽取把节点压到约 1/4，h8 的 64 题里仅 39 题全部 gold 节点仍在库中"
                         "（structural_ceiling 0.6094）；四成题结构上不可达，"
                         "不与 ceiling 比就会低估它"),
        "textnorm_gold_arm": {
            "hit@1": round(sum(1 for r in rows if r.get("textnorm_gold_rank") == 1) / n, 6) if n else None,
            "hit@5": round(sum(1 for r in rows if r.get("textnorm_gold_top5")) / n, 6) if n else None,
            "note": "按 textnorm 文本比对算的「gold 在不在 top5」，仅作对照列；Hy 无 id，不与 rsrs/mem0 的 id 臂混算",
        },
        "not_mixed_with": "rsrs/mem0 的 id 臂（本栏单列）",
        "hygiene": {
            "empty_passage_total": sum(r.get("n_empty_passage") or 0 for r in rows),
            "truncated_passage_total": sum(r.get("n_truncated") or 0 for r in rows),
            "n_passages_per_q": sorted({r.get("n_passages") for r in rows}),
        },
        "consensus_n": len(consensus),
        "elapsed_s": round(time.time() - t0, 1),
        "rows": rows,
    }
    json.dump(res, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"[out] {OUT}")
    print(f"  hit@1={hit1} ({k1}/{n})  hit@5={hit5} ({k5}/{n})  "
          f"ratio={res['ratio_hit5_over_ceiling']}  judge_err={res['judge_errors']}  "
          f"disagree={n_disagree}/{n}", flush=True)
    print(f"  textnorm gold: hit@1={res['textnorm_gold_arm']['hit@1']} "
          f"hit@5={res['textnorm_gold_arm']['hit@5']}  hist={hist}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
