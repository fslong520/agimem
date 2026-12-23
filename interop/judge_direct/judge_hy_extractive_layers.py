#!/usr/bin/env python3
"""T102 · 摘录式判官臂测 H6 / H9（Hy）——为比值提供独立分子

背景：T101 里 H6/H9 的 hit@5（0.2991 / 0.1848）已被撤回——同一批 top5 文本只改匹配方法
与阈值就能跨 50pp，故 id 式 hit@k 对 Hy 不是能力读数。要算 `hit@5 / ceiling_v2`，
分子必须来自**独立通道**：摘录式判官臂（逐段判 can_answer + 逐字 quote），与事实级分母
互不依赖（这正是 H8 的 1.019 为什么可信）。

prompt：同 T98 摘录式，并显式带上 v2 四规则（属性精确 / 编号锚定 / 时效核对 / 同实体多记录择一）。
max_tokens = 1200（F11）。一题一次调用判五段。

用法：python3 judge_hy_extractive_layers.py H6 [--limit 20]
红线：不改题库/判分器/T89/predictions/id 臂 score、不重跑灌库、真库禁碰、UUID 0、不 push。
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.expanduser("~"), "Documents", "agimem", "locomo"))

BENCH = os.path.join(os.path.expanduser("~"), "Documents", "respire", "respire-benchmark")
AGIMEM = os.path.join(os.path.expanduser("~"), "Documents", "agimem")
HY_IN = os.path.join(BENCH, "results/campaign-20261111/hy/judge-input")

import judge_direct as jd          # noqa: E402
import run_e2e as e2e              # noqa: E402

MAX_TOKENS = 1200
EXCERPT_MAX = 700
LAYERS = {
    "H6": {"jsonl": os.path.join(HY_IN, "h6.jsonl"),
           "evalset": os.path.join(AGIMEM, "humanlike2/dataset/h6_evalset.jsonl"),
           "out": "judge-arm-H6-hy-extractive.json"},
    "H9": {"jsonl": os.path.join(HY_IN, "h9.jsonl"),
           "evalset": os.path.join(AGIMEM, "h9/dataset/h9_evalset.jsonl"),
           "out": "judge-arm-H9-hy-extractive.json"},
}

SYS = """You are auditing whether a memory system's search results actually contain the answer to a question.

You will see one question and five candidate passages (numbered 1 to 5). For EACH passage independently, decide whether that passage alone lets you answer the question, and if so, quote the exact sentence that carries the answer.

Hard rules, apply to every passage:
1. Topical relevance is NOT enough. If the passage talks about the same project, service, person or theme but does not give the specific value, time, number, identifier or version the question asks for, set can_answer to false.
2. The answer must match the attribute asked for, and the same subject / component / batch as the question. A passage about a different subject or a different record does not answer the question.
3. If the asked attribute never appears in the passage, do not substitute a neighbouring attribute from the same record (for example an image version in place of an image tag, or a release ticket in place of a rollback point). Set can_answer to false.
4. Numbered anchors. If the question names a numbered item (for example "observation No. 4", "batch 7") and the passage does not carry that number or is not unmistakably that same record, set can_answer to false.
5. Current status. If the question asks whether an older conclusion still holds, or what is currently in effect, a passage that only reports the old value without stating the current status does not suffice. Set can_answer to false.
6. Several records of the same entity. If the question asks for the current value, prefer the passage stating the latest or most authoritative value; a passage giving a superseded or hearsay value ("a colleague said...", "an archived doc says...") does not answer it. Set can_answer to false for those.
7. The quote MUST be copied verbatim from the passage, character for character, in the passage's original language, and must cover EVERY element the answer needs — if the answer spans clauses separated by semicolons or commas, quote the whole span. Never paraphrase, translate, merge or complete it. If you cannot copy an exact span, set can_answer to false.

Return ONLY a JSON array with exactly five objects, one per passage, in order:
[{"idx": 1, "can_answer": true|false, "quote": "<verbatim span, or empty string>", "missing": "<one short clause: what is missing, only when false>"}, ...]"""


def prompt(question: str, passages: List[str]) -> List[Dict[str, str]]:
    body = "\n\n".join(f"[{i}] {p}" for i, p in enumerate(passages, 1))
    return [{"role": "system", "content": SYS},
            {"role": "user", "content": f"Question: {question}\n\nPassages:\n\n{body}\n\nJSON:"}]


ARR_RE = re.compile(r"\[.*\]", re.S)
OBJ_RE = re.compile(r"\{[^{}]*\}", re.S)


def parse_arr(text: str):
    m = ARR_RE.search(text or "")
    if not m:
        return [], "no_array"
    body = m.group(0)
    try:
        got = json.loads(body)
    except Exception:  # noqa: BLE001
        got = []
        for o in OBJ_RE.finditer(body):
            try:
                got.append(json.loads(o.group(0)))
            except Exception:  # noqa: BLE001
                continue
        if len(got) < 5:
            return [], "truncated_or_invalid"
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
        out.append({"idx": idx, "can_answer": bool(ca), "quote": str(x.get("quote") or ""),
                    "missing": str(x.get("missing") or "")})
    if not out:
        return [], "empty_objects"
    if len(out) < 5:
        return out, "partial_items"
    return out, ""


def norm(s: str) -> str:
    return re.sub(r"[\s\u3000,，。；;：:！!？?“”\"'（）()\[\]【】、]+", "", (s or "").lower())


def quote_verbatim(q: str, passage: str) -> bool:
    a, b = norm(q), norm(passage)
    return bool(a) and a in b


def load_jsonl(p: str) -> List[dict]:
    return [json.loads(x) for x in open(p, encoding="utf-8") if x.strip()]


def run(layer: str, limit: int = 0) -> Dict[str, Any]:
    cfg = LAYERS[layer]
    ds = {q["qid"]: q for q in load_jsonl(cfg["evalset"])}
    hy = [r for r in load_jsonl(cfg["jsonl"]) if r["qid"] in ds and ds[r["qid"]].get("expect")]
    hy.sort(key=lambda r: r["qid"])
    if limit:
        hy = hy[:limit]
    print(f"[{layer}/hy extractive] 题 {len(hy)}", flush=True)

    def work(rec: Dict[str, Any]) -> Dict[str, Any]:
        q = ds[rec["qid"]]
        cand = rec.get("top5") or []
        passages = [(p.get("text") or "")[:EXCERPT_MAX] for p in cand]
        out: Dict[str, Any] = {"qid": rec["qid"], "type": q.get("type"),
                               "kind": (q.get("gold_expr") or {}).get("kind"),
                               "system": "hy", "caliber": "snapshot",
                               "structurally_reachable": rec.get("structurally_reachable"),
                               "n_passages": len(passages),
                               "n_empty_passage": sum(1 for p in passages if not p.strip()),
                               "n_truncated": sum(1 for p in cand if len(p.get("text") or "") > EXCERPT_MAX)}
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
        items, perr = parse_arr(raw)
        if perr and not items:
            out.update({"items": [], "judge_err": perr or err, "parse_err": perr,
                        "can_answer_idx": [], "hit@1": None, "hit@5": None, "raw": raw[:400]})
            return out
        for x in items:
            if x["can_answer"] and 1 <= x["idx"] <= len(passages):
                x["quote_verbatim"] = quote_verbatim(x["quote"], passages[x["idx"] - 1])
            else:
                x["quote_verbatim"] = None
        ca = [x["idx"] for x in items if x["can_answer"]]
        out.update({"items": items, "parse_err": perr, "judge_err": [err] if err else [],
                    "can_answer_idx": ca, "raw": raw[:400],
                    "hit@1": 1.0 if 1 in ca else 0.0,
                    "hit@5": 1.0 if ca else 0.0})
        return out

    t0 = time.time()
    rows: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=3) as ex:
        for i, r in enumerate(ex.map(work, hy), 1):
            rows.append(r)
            if i % 20 == 0 or i == len(hy):
                print(f"  {i}/{len(hy)} {time.time()-t0:.0f}s", flush=True)

    ok = [r for r in rows if r.get("hit@5") is not None]
    errs = [r for r in rows if r.get("hit@5") is None]
    if not ok:
        raise SystemExit(f"[{layer}] 全部失败：{errs[0].get('parse_err') if errs else '?'}")
    n = len(ok)
    k1 = sum(1 for r in ok if r["hit@1"] == 1.0)
    k5 = sum(1 for r in ok if r["hit@5"] == 1.0)
    q_total = sum(1 for r in ok for x in r["items"] if x["can_answer"])
    q_verb = sum(1 for r in ok for x in r["items"] if x["can_answer"] and x.get("quote_verbatim"))
    res = {
        "schema": "judge-direct/extractive/2",
        "layer": layer, "system": "hy", "caliber": "snapshot",
        "note": "Hy 判官臂分数为一次快照，不具重跑可复现性",
        "form": "逐段问答式（extractive）：每段独立判 can_answer + 逐字 quote；prompt = T98 摘录式 + v2 四规则",
        "prompt_version": "T98-extractive + v2 rules (attribute precision / numbered anchor / current status / same-entity recency)",
        "judge_model": jd.MODEL, "temperature": 0.0, "max_tokens": MAX_TOKENS,
        "calls_per_question": 1, "judge_calls": n,
        "n_questions": n,
        "arm_hit@1": {"k": k1, "n": n, "rate": round(k1 / n, 6), "wilson": jd.wilson(k1, n)},
        "arm_hit@5": {"k": k5, "n": n, "rate": round(k5 / n, 6), "wilson": jd.wilson(k5, n)},
        "quote_verbatim": {"quotes": q_total, "verbatim": q_verb,
                           "rate": round(q_verb / q_total, 6) if q_total else None},
        "judge_errors": len(errs),
        "judge_error_qids": [r["qid"] for r in errs],
        "hygiene": {"empty_passage_total": sum(r.get("n_empty_passage") or 0 for r in rows),
                    "truncated_total": sum(r.get("n_truncated") or 0 for r in rows),
                    "n_passages_per_q": sorted({r.get("n_passages") for r in rows})},
        "elapsed_s": round(time.time() - t0, 1),
        "rows": rows,
    }
    json.dump(res, open(os.path.join(HERE, cfg["out"]), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print(f"[{layer}] out={cfg['out']} hit@1={res['arm_hit@1']['rate']} ({k1}/{n}) "
          f"hit@5={res['arm_hit@5']['rate']} ({k5}/{n}) err={len(errs)} "
          f"quote_verbatim={q_verb}/{q_total}", flush=True)
    return res


if __name__ == "__main__":
    layer = sys.argv[1] if len(sys.argv) > 1 else "H6"
    lim = 0
    if "--limit" in sys.argv:
        lim = int(sys.argv[sys.argv.index("--limit") + 1])
    run(layer, lim)
