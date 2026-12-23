#!/usr/bin/env python3
"""T100 · 事实级保留率（fact-level retention）替代字符 3-gram 覆盖率

背景：T96 证明字符覆盖率对改写式系统失效（含答案题 0.1186–0.2727 vs 判官松题
0.1094–0.2899，区间完全重叠），而它是 Hy 结构上界 structural_ceiling=0.6094 的来源。
本脚本改判「信息是否存在」而非「字面是否重叠」。

流程：
  1. 要素化：从 evalset 的 gold_expr + gold 正文提取可核验事实要素
     - generalize（观察记录第 N 号）：编号锚 + 主体（同批的 X） + 规矩内容
     - aged（Nd 前的约定）：时间锚 + 主体 + 属性值（attr=value）
  2. 判定：把 Hy 抽取后的**整个记忆库**（H8 仅 50 条、3191 字）与该题要素一并给判官，
     逐要素问「是否有某条记忆记录了这个要素的具体值」，输出 present/absent/unclear
     + matched_memory_idx + evidence_quote。**禁止按字面重叠判定**。
  3. fact_retention = present 要素数 / 总要素数；fully_retained = 全部 present
     structural_ceiling_v2 = fully_retained 题占比

先标定 T96 已人工核实的 10 题：5 题含答案应 fully_retained=True，5 题判官松应为 False。
关键测试 q029（字符覆盖 0.1333 却含答案）必须判 present。
预登记红线：标定 <8/10 → 方法不可用；≥9/10 → 替换 ceiling。

纪律：判官类结构化输出 max_tokens ≥1200；解析失败记 parse_err，**不得记成有效判定（全 false）**。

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
OUT = os.path.join(HERE, os.environ.get("FACT_OUT", "h8-fact-ceiling.json"))

import judge_direct as jd          # noqa: E402  MODEL / wilson
import run_e2e as e2e              # noqa: E402  chat()

MAX_TOKENS = 1200                  # 结构化输出纪律
MODE = os.environ.get("FACT_MODE", "calibrate")   # calibrate | full | c2fix

ANSWERED = ["q006", "q014", "q029", "q032", "q024"]   # T96 核实含答案
LENIENT = ["q001", "q003", "q008", "q022", "q002"]    # T96 核实判官松

SYS = """You are auditing a memory system's store for information retention.

You will receive: (a) a numbered list of memory entries that the system actually stored, and (b) a list of fact elements that a question needs.

For EACH fact element, decide whether some memory entry explicitly records THAT element's specific value — not merely a related topic. Rules:
- Judge by information content, NOT by literal string overlap. The memory may paraphrase, merge or restate; if the specific value/fact is there, it counts as present.
- A fact element naming a numbered record (e.g. "observation No. 6") is present only if some memory entry actually carries that number or is unmistakably that same record. A memory that only restates a similar rule WITHOUT the number does NOT satisfy a numbered element.
- A fact element naming a time anchor (e.g. "1 day ago", "30 days ago") is present only if a memory entry carries that same time reference or the same date.
- If the memory has only a neighbouring or contradictory value, mark absent.
- verdict: "present" (specific fact found), "absent" (not found, or contradicting value), "unclear" (cannot tell).

Return ONLY a JSON array, one object per element, in order:
[{"fact": "<the element text>", "verdict": "present|absent|unclear", "matched_memory_idx": <int or null>, "evidence_quote": "<verbatim snippet from that memory, or empty>"}, ...]"""


def prompt(elements: List[str], memories: List[str]) -> List[Dict[str, str]]:
    mem = "\n".join(f"[{i}] {m}" for i, m in enumerate(memories))
    fac = "\n".join(f"({i}) {e}" for i, e in enumerate(elements, 1))
    return [
        {"role": "system", "content": SYS},
        {"role": "user", "content": f"Memory entries:\n\n{mem}\n\nFact elements to verify:\n{fac}\n\nJSON:"},
    ]


ARR_RE = re.compile(r"\[.*\]", re.S)
OBJ_RE = re.compile(r"\{[^{}]*\}", re.S)


def parse_arr(text: str) -> tuple[List[dict], str]:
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
        if not got:
            return [], "json_invalid"
        if len(got) < 2:
            return [], "truncated"
    out = []
    for x in got if isinstance(got, list) else []:
        if not isinstance(x, dict):
            continue
        v = str(x.get("verdict") or "").strip().lower()
        if v not in ("present", "absent", "unclear"):
            v = "unclear"
        mi = x.get("matched_memory_idx")
        try:
            mi = int(mi) if mi is not None else None
        except Exception:  # noqa: BLE001
            mi = None
        out.append({"fact": str(x.get("fact") or ""), "verdict": v,
                    "matched_memory_idx": mi,
                    "evidence_quote": str(x.get("evidence_quote") or "")})
    if not out:
        return [], "empty_objects"
    return out, ""


# ── 要素化 ──
NUM_RE = re.compile(r"观察记录第\s*(\d+)\s*号")
SUBJ_BATCH_RE = re.compile(r"同批的\s*([^都]+?)\s*都照这条处理")
AGED_RE = re.compile(r"(.+?)那次\s*(.+?)上，(.+?)定为\s*(.+)")


def elements_of(q: Dict[str, Any], gold_text: str) -> List[str]:
    ge = q.get("gold_expr") or {}
    kind = ge.get("kind")
    els: List[str] = []
    if kind == "generalize":
        m = NUM_RE.search(gold_text)
        num = m.group(1) if m else None
        rule = gold_text.split("\n", 1)[0].split("：", 1)[-1].strip() if gold_text else ""
        sub = SUBJ_BATCH_RE.search(gold_text)
        if num:
            els.append(f"编号锚：这是「观察记录第 {num} 号」那一条（问的（第 {num} 号观察）就是它）")
        if sub:
            els.append(f"主体：同批的 {sub.group(1).strip()} 按此规矩处理")
        if rule:
            els.append(f"规矩内容：{rule}")
    elif kind == "aged":
        age = ge.get("age") or ""
        attr = ge.get("attr") or ""
        val = ge.get("value") or ""
        created = ge.get("created_at") or ""
        title_sub = re.search(r"（(.+?)）", gold_text.split("\n", 1)[0]) if gold_text else None
        subj = title_sub.group(1) if title_sub else (ge.get("comp") or "")
        if age:
            if os.environ.get("FACT_ANCHOR_MODE") == "relaxed":
                els.append(f"时间锚：约 {age} 前的那一次记录（对应日期约为 {created[:10]}，或相邻一天；"
                           f"只要某条记忆写了「{age} 前」或该日期附近的时间引用即可）")
            else:
                els.append(f"时间锚：{age} 前那一次的记录（{created[:10]}）")
        if subj:
            els.append(f"主体：{subj}")
        if attr and val:
            els.append(f"属性值：{attr} = {val}")
        if "沿用至今" in gold_text:
            els.append("时效：当时没改，沿用至今")
    else:  # 兜底：用 gold 首行
        head = gold_text.split("\n", 1)[0].strip()
        if head:
            els.append(f"事实：{head}")
    return els


def load_jsonl(p: str) -> List[dict]:
    return [json.loads(x) for x in open(p, encoding="utf-8") if x.strip()]


def main() -> int:
    ds = {q["qid"]: q for q in load_jsonl(os.path.join(AGIMEM, "h8/dataset/h8_evalset.jsonl"))}
    gold = json.load(open(os.path.join(HERE, "gold_texts_full.json"), encoding="utf-8"))["H8"]
    memories = json.load(open(os.path.join(HY_IN, "h8-memories.json"), encoding="utf-8"))["texts"]
    old = {r["qid"]: r for r in json.load(open(os.path.join(HY_IN, "h8-ceiling.json"),
                                               encoding="utf-8"))["per_question"]}
    if MODE == "calibrate":
        qids = ANSWERED + LENIENT
    elif MODE == "c2fix":
        qids = [q for q in sorted(ds) if (ds[q].get("type") == "C2")]
    else:
        qids = sorted(ds)
    print(f"[fact-ceiling] mode={MODE} 题 {len(qids)} 记忆 {len(memories)} 条", flush=True)

    def work(qid: str) -> Dict[str, Any]:
        q = ds[qid]
        gid = str((q.get("expect") or [""])[0])
        els = elements_of(q, gold.get(gid, ""))
        rec: Dict[str, Any] = {"qid": qid, "type": q.get("type"), "subtype": q.get("subtype"),
                               "gold_id": gid, "elements": els, "system": "hy",
                               "caliber": "snapshot",
                               "anchor": ("answered" if qid in ANSWERED
                                          else "lenient" if qid in LENIENT else None),
                               "old_ceiling_cov": (old.get(qid, {}).get("nodes") or [{}])[0].get("cov"),
                               "old_answerable": old.get(qid, {}).get("answerable")}
        if not els:
            rec.update({"verdicts": [], "parse_err": "no_elements", "fact_retention": None,
                        "fully_retained": None})
            return rec
        try:
            raw = e2e.chat(prompt(els, memories), model=jd.MODEL, max_tokens=MAX_TOKENS,
                           temperature=0.0, retries=1)
        except Exception as e:  # noqa: BLE001
            rec.update({"verdicts": [], "parse_err": f"{type(e).__name__}: {e}",
                        "fact_retention": None, "fully_retained": None, "raw": ""})
            return rec
        items, perr = parse_arr(raw)
        if perr:
            rec.update({"verdicts": [], "parse_err": perr, "raw": raw[:600],
                        "fact_retention": None, "fully_retained": None})
            return rec
        # 元素数对齐
        while len(items) < len(els):
            items.append({"fact": els[len(items)], "verdict": "unclear",
                          "matched_memory_idx": None, "evidence_quote": ""})
        items = items[:len(els)]
        for i, x in enumerate(items):
            x["fact"] = x["fact"] or els[i]
        n_pres = sum(1 for x in items if x["verdict"] == "present")
        rec.update({"verdicts": items, "parse_err": "",
                    "fact_retention": round(n_pres / len(items), 6),
                    "n_present": n_pres, "n_elements": len(items),
                    "fully_retained": n_pres == len(items)})
        return rec

    t0 = time.time()
    rows: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=3) as ex:
        for i, r in enumerate(ex.map(work, qids), 1):
            rows.append(r)
            if i % 16 == 0 or i == len(qids):
                print(f"  {i}/{len(qids)} {time.time()-t0:.0f}s", flush=True)

    ok = [r for r in rows if not r.get("parse_err")]
    errs = [r for r in rows if r.get("parse_err")]
    if errs and not ok:
        raise SystemExit(f"全部失败，停批：{errs[0]['parse_err']}")

    result: Dict[str, Any] = {
        "schema": "judge-direct/fact-ceiling/1",
        "layer": "H8", "system": "hy", "caliber": "snapshot",
        "note": "Hy 结构上界为一次快照，不具重跑可复现性",
        "method": "要素化 + LLM 逐要素判定（present/absent/unclear），禁按字面重叠",
        "judge_model": jd.MODEL, "temperature": 0.0, "max_tokens": MAX_TOKENS,
        "memories_in_store": len(memories),
        "old_ceiling": {"structural_ceiling": 0.6094,
                        "method": "字符 3-gram 覆盖率 ≥0.3",
                        "status": "T96 已证明对改写式系统失效"},
        "parse_err_qids": [r["qid"] for r in errs],
        "parse_err_note": "解析失败记 parse_err，不计入有效判定（纪律：判官类结构化输出 max_tokens ≥1200）",
        "elapsed_s": round(time.time() - t0, 1),
        "rows": rows,
    }

    if MODE == "calibrate":
        ans = [r for r in rows if r["anchor"] == "answered" and not r.get("parse_err")]
        len_ = [r for r in rows if r["anchor"] == "lenient" and not r.get("parse_err")]
        correct = 0
        detail = []
        for r in ans:
            good = bool(r.get("fully_retained"))
            correct += 1 if good else 0
            detail.append({"qid": r["qid"], "expect": "retained", "got": r.get("fully_retained"),
                           "fact_retention": r.get("fact_retention"), "ok": good})
        for r in len_:
            good = not bool(r.get("fully_retained"))
            correct += 1 if good else 0
            detail.append({"qid": r["qid"], "expect": "not_retained", "got": r.get("fully_retained"),
                           "fact_retention": r.get("fact_retention"), "ok": good})
        n = len(ans) + len(len_)
        result["calibration"] = {
            "n": n, "correct": correct,
            "accuracy": round(correct / n, 6) if n else None,
            "detail": detail,
            "q029_key_test": next(({"fact_retention": r.get("fact_retention"),
                                    "fully_retained": r.get("fully_retained"),
                                    "old_cov": r.get("old_ceiling_cov"),
                                    "verdicts": [x["verdict"] for x in (r.get("verdicts") or [])]}
                                   for r in rows if r["qid"] == "q029"), None),
            "redline": {"lt_8_of_10_unusable": (correct < 8) if n == 10 else None,
                        "ge_9_of_10_replace": (correct >= 9) if n == 10 else None},
        }
    else:
        full = [r for r in ok if r.get("fully_retained") is not None]
        ceil = sum(1 for r in full if r["fully_retained"]) / len(full) if full else None
        result["fact_ceiling"] = {
            "n_questions": len(full),
            "fully_retained": sum(1 for r in full if r["fully_retained"]),
            "structural_ceiling_v2": round(ceil, 6) if ceil is not None else None,
            "mean_fact_retention": round(sum(r["fact_retention"] for r in full) / len(full), 6) if full else None,
            "element_present_rate": (round(sum(r.get("n_present", 0) for r in full)
                                          / sum(r.get("n_elements", 0) for r in full), 6)
                                     if full else None),
            "delta_vs_old": round(ceil - 0.6094, 6) if ceil is not None else None,
            "old_fully_reachable": 39,
        }
        unre = [r for r in full if not old.get(r["qid"], {}).get("answerable")]
        result["fact_ceiling"]["old_unreachable_now_retained"] = {
            "k": sum(1 for r in unre if r["fully_retained"]), "n": len(unre),
            "note": "旧 ceiling 判「不可达」但事实级判「要素齐全」的题数——这就是旧方法漏掉的部分",
        }

    json.dump(result, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"[out] {OUT}")
    if MODE == "calibrate":
        print(f"  calibration {result['calibration']['correct']}/{result['calibration']['n']} "
              f"-> {result['calibration']['accuracy']}", flush=True)
        print(f"  q029: {json.dumps(result['calibration']['q029_key_test'], ensure_ascii=False)[:300]}", flush=True)
        for d in result["calibration"]["detail"]:
            print(f"   {d['qid']} expect={d['expect']} got={d['got']} fr={d['fact_retention']} ok={d['ok']}", flush=True)
    else:
        print(f"  {json.dumps(result['fact_ceiling'], ensure_ascii=False)}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
