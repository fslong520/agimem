#!/usr/bin/env python3
"""T98 · 答案摘录式判据（extractive judging）——Hy H8 试点

位次式判官（v1）的提问形式奖励「话题相关」而非「信息到位」：T96 已核实的 5 题里，
q001 规定相反、q003 顺序写反、q008 段内无回滚版本内容，判官仍给了位次。
故改为**逐段问答式**：对每段独立判 can_answer，并要求**逐字摘录**依据原句。

三条约束写死（来自 T96 结论与 v2 批准稿）：
  1) 话题相关但未给出所问的具体值/时间/编号/版本 → 必须 false；
  2) 回答须与题目所问的属性、主体、批次逐一对应；
  3) 若某属性在段中从未出现，不得用同段相邻字段顶替。

输入：results/campaign-20261111/hy/judge-input/h8.jsonl（64 题，qid + top5 文本 + structurally_reachable）
题面：h8/dataset/h8_evalset.jsonl（只读）
判官：commandcode/z-ai/glm-5.3-flash，temperature 0，max_tokens 512，一题一次调用（一次判 5 段）

锚点（T96 已人工核实的 10 题）：
  判官松 5 题（伪阳性率，目标 <20%）：q001 q003 q008 q022 q002
  含答案 5 题（真阳性保持，目标 >80%）：q006 q014 q029 q032 q024
  预登记红线：松 5 题 can_answer=true ≥50% → 形式救不了判官；含答案 5 题 quote 一致 <50% → 摘不准，不可用。

红线：不改 v1 判官与 T89 产物、不改题库、不重跑灌库、不动 id 臂 score、真库禁碰、UUID 0、不 push。
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.expanduser("~"), "Documents", "agimem", "locomo"))

BENCH = os.path.join(os.path.expanduser("~"), "Documents", "respire", "respire-benchmark")
AGIMEM = os.path.join(os.path.expanduser("~"), "Documents", "agimem")
HY_IN = os.path.join(BENCH, "results/campaign-20261111/hy/judge-input")
OUT = os.path.join(HERE, os.environ.get("EXTRACTIVE_OUT", "judge-arm-H8-hy-extractive.json"))

import judge_direct as jd          # noqa: E402  MODEL / wilson 复用，不改
import run_e2e as e2e              # noqa: E402  chat()

MAX_TOKENS = int(os.environ.get("EXTRACTIVE_MAX_TOKENS", "512"))  # 512 会截断 5 段 JSON（实测 8/64），正式版用 1200
EXCERPT_MAX = 700

# T96 锚点
LENIENT = ["q001", "q003", "q008", "q022", "q002"]      # 判官松：段里没有答案
ANSWERED = ["q006", "q014", "q029", "q032", "q024"]     # 含答案：段里有答案
# 每题 gold 关键事实（供 quote 抽检）；取自 gold 正文
GOLD_FACT = {
    "q006": ["回灌前先抽样比对"],
    "q014": ["回灌前先抽样比对"],
    "q029": ["自然周"],
    "q032": ["组长加 DBA", "组长加DBA"],
    "q024": ["7天", "7 天"],
}

SYS = """You are auditing whether a memory system's search results actually contain the answer to a question.

You will see one question and five candidate passages (numbered 1 to 5). For EACH passage independently, decide whether that passage alone lets you answer the question, and if so, quote the exact sentence that carries the answer.

Hard rules, apply to every passage:
1. Topical relevance is NOT enough. If the passage talks about the same project, service, person or theme but does not give the specific value, time, number, identifier or version the question asks for, set can_answer to false.
2. The answer must match the attribute asked for, and the same subject / component / batch as the question. A passage about a different subject or a different record does not answer the question.
3. If the asked attribute never appears in the passage, do not substitute a neighbouring attribute from the same record (for example an image version in place of an image tag, or a release ticket in place of a rollback point). Set can_answer to false.
4. If two passages state contradictory values, only the one that the question's own anchoring (batch number, date, environment, named person) points to can answer it; the others are false.
5. The quote MUST be copied verbatim from the passage, character for character, in the passage's original language. Never paraphrase, translate, merge or complete it. If you cannot copy an exact sentence, set can_answer to false.

Return ONLY a JSON array with exactly five objects, one per passage, in order:
[{"idx": 1, "can_answer": true|false, "quote": "<verbatim sentence, or empty string>", "missing": "<one short clause: what is missing, only when false>"}, ...]"""


def prompt(question: str, passages: List[str]) -> List[Dict[str, str]]:
    body = "\n\n".join(f"[{i}] {p}" for i, p in enumerate(passages, 1))
    return [
        {"role": "system", "content": SYS},
        {"role": "user", "content": f"Question: {question}\n\nPassages:\n\n{body}\n\nJSON:"},
    ]


ARR_RE = re.compile(r"\[.*\]", re.S)


def parse_arr(text: str) -> List[dict]:
    m = ARR_RE.search(text or "")
    if not m:
        return []
    try:
        got = json.loads(m.group(0))
    except Exception:  # noqa: BLE001
        # 容错：逐个对象抠
        got = []
        for obj in re.finditer(r"\{[^{}]*\}", m.group(0)):
            try:
                got.append(json.loads(obj.group(0)))
            except Exception:  # noqa: BLE001
                continue
    out = []
    for x in got if isinstance(got, list) else []:
        if not isinstance(x, dict):
            continue
        try:
            idx = int(x.get("idx"))
        except Exception:  # noqa: BLE001
            continue
        ca = x.get("can_answer")
        if isinstance(ca, str):
            ca = ca.strip().lower() == "true"
        out.append({"idx": idx, "can_answer": bool(ca),
                    "quote": str(x.get("quote") or ""),
                    "missing": str(x.get("missing") or "")})
    return out


def norm(s: str) -> str:
    s = (s or "").lower()
    return re.sub(r"[\s\u3000,，。；;：:！!？?“”\"'（）()\[\]【】]+", "", s)


def quote_verbatim(quote: str, passage: str) -> bool:
    """quote 是否为该段的逐字子串（去标点空白后比对，避免标点差异误杀）。"""
    q, p = norm(quote), norm(passage)
    return bool(q) and q in p


def load_jsonl(p: str) -> List[dict]:
    return [json.loads(x) for x in open(p, encoding="utf-8") if x.strip()]


def main() -> int:
    ds = {q["qid"]: q for q in load_jsonl(os.path.join(AGIMEM, "h8/dataset/h8_evalset.jsonl"))}
    hy = load_jsonl(os.path.join(HY_IN, "h8.jsonl"))
    print(f"[H8/hy extractive] 题 {len(hy)}", flush=True)

    def work(rec: Dict[str, Any]) -> Dict[str, Any]:
        q = ds.get(rec["qid"]) or {}
        cand = rec.get("top5") or []
        passages = [(p.get("text") or "")[:EXCERPT_MAX] for p in cand]
        out: Dict[str, Any] = {
            "qid": rec["qid"], "type": q.get("type"), "subtype": q.get("subtype"),
            "system": "hy", "caliber": "snapshot",
            "structurally_reachable": bool(rec.get("structurally_reachable")),
            "gold_ids": [str(g) for g in (q.get("expect") or [])],
            "anchor": ("lenient" if rec["qid"] in LENIENT
                       else "answered" if rec["qid"] in ANSWERED else None),
        }
        if not any(p.strip() for p in passages):
            out.update({"items": [], "judge_err": "no_passage_text",
                        "can_answer_idx": [], "hit@1": 0.0, "hit@5": 0.0})
            return out
        try:
            raw = e2e.chat(prompt(q.get("query", ""), passages), model=jd.MODEL,
                           max_tokens=MAX_TOKENS, temperature=0.0, retries=1)
            err = ""
        except Exception as e:  # noqa: BLE001
            raw, err = "", f"{type(e).__name__}: {e}"
        items = parse_arr(raw)
        ca_idx = [x["idx"] for x in items if x["can_answer"]]
        # quote 是否逐字（逐段核）
        for x in items:
            if x["can_answer"]:
                x["quote_verbatim"] = quote_verbatim(x["quote"], passages[x["idx"] - 1]
                                                     if 1 <= x["idx"] <= len(passages) else "")
                g = GOLD_FACT.get(rec["qid"], [])
                x["quote_hits_gold_fact"] = bool(g) and any(
                    norm(f) in norm(x["quote"]) or norm(x["quote"]) in norm(pgt)
                    for f in g for pgt in [f]) if g else None
        out.update({"items": items, "judge_err": [err] if err else [],
                    "can_answer_idx": ca_idx, "raw": raw[:600],
                    "hit@1": 1.0 if 1 in ca_idx else 0.0,
                    "hit@5": 1.0 if ca_idx else 0.0})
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
        raise SystemExit(f"全部失败，停批：{err_rows[0]['judge_err']}")

    def ratio(rs, key):
        k = sum(1 for r in rs if r[key] > 0)
        return {"k": k, "n": len(rs), "rate": round(k / len(rs), 6) if rs else None,
                "wilson": jd.wilson(k, len(rs))}

    # ── 伪阳性：判官松 5 题里 can_answer=true 的比例（逐题逐段）──
    len_rows = [r for r in rows if r["anchor"] == "lenient"]
    fp_true = sum(1 for r in len_rows for x in r["items"] if x["can_answer"])
    fp_all = sum(len(r["items"]) for r in len_rows)
    fp_q = sum(1 for r in len_rows if r["can_answer_idx"])

    # ── 真阳性：含答案 5 题里 can_answer=true 且 quote 命中 gold 事实 ──
    ans_rows = [r for r in rows if r["anchor"] == "answered"]
    tp_ok, tp_any, tp_quote = 0, 0, 0
    for r in ans_rows:
        if r["can_answer_idx"]:
            tp_any += 1
        hit = [x for x in r["items"] if x["can_answer"] and x.get("quote_hits_gold_fact")]
        if hit:
            tp_ok += 1
        if [x for x in r["items"] if x["can_answer"] and x.get("quote_verbatim")]:
            tp_quote += 1

    # quote 逐字率（全 64 题）
    q_total = sum(1 for r in rows for x in r["items"] if x["can_answer"])
    q_verb = sum(1 for r in rows for x in r["items"] if x["can_answer"] and x.get("quote_verbatim"))

    v5 = ratio(rows, "hit@5")
    v1 = ratio(rows, "hit@1")
    reach = [r for r in rows if r["structurally_reachable"]]
    unre = [r for r in rows if not r["structurally_reachable"]]

    verdict = {
        "false_positive_on_lenient_5": {"questions_with_any_true": fp_q, "n_questions": len(len_rows),
                                        "rate_by_question": round(fp_q / len(len_rows), 6) if len_rows else None,
                                        "passages_true": fp_true, "passages_total": fp_all,
                                        "rate_by_passage": round(fp_true / fp_all, 6) if fp_all else None},
        "true_positive_on_answered_5": {"any_true": tp_any, "quote_hits_gold_fact": tp_ok,
                                        "quote_verbatim": tp_quote, "n_questions": len(ans_rows),
                                        "quote_hits_gold_fact_rate": round(tp_ok / len(ans_rows), 6) if ans_rows else None},
        "redlines": {
            "lenient_ge_50pct_triggered": (fp_q / len(len_rows) >= 0.5) if len_rows else None,
            "answered_quote_lt_50pct_triggered": (tp_ok / len(ans_rows) < 0.5) if ans_rows else None,
        },
    }
    verdict["conclusion"] = (
        "两红线均未触发 → 该形式可作为 Hy 正式口径" if not any(
            v for k, v in verdict["redlines"].items() if isinstance(v, bool))
        else "红线触发 → 该形式不可作为 Hy 正式口径（详见 redlines）")

    res = {
        "schema": "judge-direct/extractive/1",
        "layer": "H8", "system": "hy", "caliber": "snapshot",
        "note": "Hy 判官臂分数为一次快照，不具重跑可复现性",
        "form": "逐段问答式（extractive）：每位候选独立判 can_answer + 逐字摘录 quote",
        "judge_model": jd.MODEL, "temperature": 0.0, "max_tokens": MAX_TOKENS,
        "calls_per_question": 1, "judge_calls": n,
        "input": os.path.relpath(os.path.join(HY_IN, "h8.jsonl"), BENCH),
        "anchors_from_T96": {"lenient": LENIENT, "answered": ANSWERED},
        "arm_hit@1": v1, "arm_hit@5": v5,
        "reachable_split": {"reachable": ratio(reach, "hit@5"), "unreachable": ratio(unre, "hit@5")},
        "quote_verbatim": {"quotes": q_total, "verbatim": q_verb,
                           "rate": round(q_verb / q_total, 6) if q_total else None},
        "judge_errors": len(err_rows),
        "judge_error_qids": [r["qid"] for r in err_rows],
        "verdict": verdict,
        "compare_position_form": {"position_hit@1": 0.804688, "position_hit@5": 0.921875,
                                  "position_unreachable_hit@5": 0.92,
                                  "extractive_hit@1": v1["rate"], "extractive_hit@5": v5["rate"],
                                  "extractive_unreachable_hit@5": (ratio(unre, "hit@5") or {}).get("rate")},
        "elapsed_s": round(time.time() - t0, 1),
        "rows": rows,
    }
    json.dump(res, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"[out] {OUT}")
    print(f"  hit@1={v1['rate']} ({v1['k']}/{v1['n']})  hit@5={v5['rate']} ({v5['k']}/{v5['n']})", flush=True)
    print(f"  lenient5 any-true={fp_q}/{len(len_rows)}  answered5 quote-hits-gold={tp_ok}/{len(ans_rows)}"
          f"  quote_verbatim={q_verb}/{q_total}", flush=True)
    print(f"  redlines={verdict['redlines']} -> {verdict['conclusion']}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
