#!/usr/bin/env python3
"""T101 · 事实级保留率（fact-level ceiling）扩到 H6 / H9

沿用 T100（tests/62）在 H8 立住的方法：
  要素化 → 把 Hy 全库记忆与该题要素一次给判官 → 逐要素判 present/absent/unclear。
区别：H6/H9 题型的 gold_expr 结构不同，按 kind 定制要素（不硬造要素，无要素者标 not_applicable）。

分母按 F10 冻结：H6 = 117（has_expect，剔 12 no_answer + 12 forget-post）；H9 = 92（剔 4 rx_probe/unrecorded）。
纪律 F11：max_tokens=1200；解析失败记 parse_err 并排除出有效判定。

红线：不改题库/判分器/T89 产物/predictions/id 臂 score、不重跑灌库、真库禁碰、UUID 0、不 push。
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.expanduser("~"), "Documents", "agimem", "locomo"))

BENCH = os.path.join(os.path.expanduser("~"), "Documents", "respire", "respire-benchmark")
AGIMEM = os.path.join(os.path.expanduser("~"), "Documents", "agimem")
HY_IN = os.path.join(BENCH, "results/campaign-20261111/hy/judge-input")

import judge_direct as jd          # noqa: E402
import run_e2e as e2e              # noqa: E402

MAX_TOKENS = 1200
LAYERS = {
    "H6": {"evalset": os.path.join(AGIMEM, "humanlike2/dataset/h6_evalset.jsonl"),
           "memories": os.path.join(HY_IN, "h6-memories.json"),
           "old_ceiling": os.path.join(HY_IN, "h6-ceiling.json"),
           "old_value": 0.9573, "hit5": 0.2991, "denom": 117, "out": "h6-fact-ceiling.json"},
    "H9": {"evalset": os.path.join(AGIMEM, "h9/dataset/h9_evalset.jsonl"),
           "memories": os.path.join(HY_IN, "h9-memories.json"),
           "old_ceiling": os.path.join(HY_IN, "h9-ceiling.json"),
           "old_value": 0.3913, "hit5": 0.1848, "denom": 92, "out": "h9-fact-ceiling.json"},
}

SYS = """You are auditing a memory system's store for information retention.

You will receive: (a) a numbered list of memory entries that the system actually stored, and (b) a list of fact elements that a question needs.

For EACH fact element, decide whether some memory entry explicitly records THAT element's specific value — not merely a related topic. Rules:
- Judge by information content, NOT by literal string overlap. The memory may paraphrase, merge or restate; if the specific value/fact is there, it counts as present.
- A fact element naming a numbered record, a named source, a specific date or a specific step rank is present only if some memory entry carries that same identifier/reference. A memory that only restates a similar fact WITHOUT the identifier does NOT satisfy it.
- If the memory has only a neighbouring or contradicting value, mark absent.
- verdict: "present" (specific fact found), "absent" (not found, or contradicting value), "unclear" (cannot tell).

Return ONLY a JSON array, one object per element, in order:
[{"fact": "<the element text>", "verdict": "present|absent|unclear", "matched_memory_idx": <int or null>, "evidence_quote": "<verbatim snippet from that memory, or empty>"}, ...]"""


def prompt(elements: List[str], memories: List[str]) -> List[Dict[str, str]]:
    mem = "\n".join(f"[{i}] {m}" for i, m in enumerate(memories))
    fac = "\n".join(f"({i}) {e}" for i, e in enumerate(elements, 1))
    return [{"role": "system", "content": SYS},
            {"role": "user", "content": f"Memory entries:\n\n{mem}\n\nFact elements to verify:\n{fac}\n\nJSON:"}]


ARR_RE = re.compile(r"\[.*\]", re.S)
OBJ_RE = re.compile(r"\{[^{}]*\}", re.S)


def parse_arr(text: str) -> Tuple[List[dict], str]:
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
                    "matched_memory_idx": mi, "evidence_quote": str(x.get("evidence_quote") or "")})
    if not out:
        return [], "empty_objects"
    return out, ""


BEHAV_RE = re.compile(r"【行为】\s*(.+)")
CAUSE_RE = re.compile(r"【前因】\s*(.+)")
EFFECT_RE = re.compile(r"【后果】\s*(.+)")
TITLE_RE = re.compile(r"^(.+)$", re.M)


def line_of(pat: re.Pattern, text: str) -> str:
    m = pat.search(text or "")
    return m.group(1).strip() if m else ""


def elements_of(layer: str, q: Dict[str, Any], gold_text: str) -> Tuple[List[str], str]:
    """返回 (elements, na_reason)。空 list + na_reason 表示 not_applicable。"""
    ge = q.get("gold_expr") or {}
    kind = ge.get("kind") or ""
    beh = line_of(BEHAV_RE, gold_text)
    cause = line_of(CAUSE_RE, gold_text)
    els: List[str] = []

    if layer == "H6":
        if kind == "intent":
            trig = ge.get("trigger_name") or ""
            thr = ge.get("threshold")
            if trig and thr is not None:
                els.append(f"触发条件：{trig} 超过 {thr}%（这条线是事先约定的）")
            if beh:
                els.append(f"触发后的处置：{beh}")
        elif kind == "recorded":
            attr, val = ge.get("attr"), ge.get("value")
            if attr and val:
                els.append(f"属性值：{attr} = {val}")
            else:
                return [], "no_structured_fields"
        elif kind == "forget":
            if not beh:
                return [], "no_behavior_line"
            els.append(f"事件内容：{beh}")
            if "作废" in beh or "不作数" in beh:
                els.append("该事件的效力：之后被声明作废、不再作数")
        elif kind == "source":
            src, param, val = ge.get("source_name"), ge.get("param"), ge.get("value")
            if src:
                els.append(f"来源：这条说法出自 {src}（只说 {src} 一家，不代表其他人）")
            if param and val:
                els.append(f"说法内容：{param} = {val}")
        elif kind == "order":
            if not beh:
                return [], "no_behavior_line"
            els.append(f"这一步的内容：{beh}")
            d = re.search(r"发生日期是\s*([0-9-]+)", EFFECT_RE.search(gold_text or "") and
                          (EFFECT_RE.search(gold_text or "").group(1)) or "")
            if d:
                els.append(f"该步的发生日期：{d.group(1)}")
        elif kind == "gist":
            reason, action, val = ge.get("reason"), ge.get("action"), ge.get("value")
            if reason:
                els.append(f"原因：{reason}")
            if action or val:
                els.append(f"做法与现值：{action or ''}{val or ''}")
        else:
            return [], f"unknown_kind:{kind}"
    else:  # H9
        if kind == "rx_prescription":
            p = ge.get("prescription")
            if not p:
                return [], "no_prescription"
            els.append(f"处方：{p}")
            if beh:
                els.append(f"该处的后果句：{beh}")
        elif kind == "rx_counterfactual":
            a, o = ge.get("action"), ge.get("outcome")
            if a:
                els.append(f"做过的动作：{a}")
            if o:
                els.append(f"该动作导致的结果：{o}")
        elif kind == "rx_fresh":
            param, newv = ge.get("param"), ge.get("new_value")
            if param and newv:
                els.append(f"现值：{param} = {newv}（后来更新的值）")
                els.append("时效：这条更新被声明为以此为准")
            else:
                return [], "no_new_value"
        elif kind == "rx_line":
            ln = ge.get("line")
            if not ln:
                return [], "no_line"
            els.append(f"主线：{ln}")
        elif kind == "rx_probe":
            attr = ge.get("attr")
            if attr:
                els.append(f"属性值：{attr}，其具体取值已被记录")
            if beh:
                els.append(f"记录内容：{beh}")
        elif kind == "rx_importance":
            if not beh:
                return [], "no_behavior_line"
            els.append(f"归档规矩的内容：{beh}")
        elif kind == "rx_evidence":
            param = ge.get("param")
            if param:
                els.append(f"实测结论：{param} 的实测值已被记录（我方实测，不是同事口头）")
            if beh:
                els.append(f"实测内容：{beh}")
        else:
            return [], f"unknown_kind:{kind}"
    return els, ""


def load_jsonl(p: str) -> List[dict]:
    return [json.loads(x) for x in open(p, encoding="utf-8") if x.strip()]


def run_layer(layer: str) -> Dict[str, Any]:
    cfg = LAYERS[layer]
    ds = {q["qid"]: q for q in load_jsonl(cfg["evalset"])}
    gold = json.load(open(os.path.join(HERE, "gold_texts_full.json"), encoding="utf-8"))[layer]
    memories = json.load(open(cfg["memories"], encoding="utf-8"))["texts"]
    old = {r["qid"]: r for r in json.load(open(cfg["old_ceiling"], encoding="utf-8"))["per_question"]}
    qids = [qid for qid, q in ds.items() if q.get("expect")]   # F10 分母
    print(f"[{layer}] 分母 {len(qids)}（F10）/ 全量 {len(ds)}；记忆 {len(memories)} 条", flush=True)

    mem_blob = "\n".join(f"[{i}] {m}" for i, m in enumerate(memories))
    est_tokens = len(mem_blob) // 2   # 中英混排粗估（保守向下）

    def work(qid: str) -> Dict[str, Any]:
        q = ds[qid]
        gid = str(q["expect"][0])
        els, na = elements_of(layer, q, gold.get(gid, ""))
        rec: Dict[str, Any] = {
            "qid": qid, "type": q.get("type"), "kind": (q.get("gold_expr") or {}).get("kind"),
            "gold_id": gid, "elements": els, "system": "hy", "caliber": "snapshot",
            "old_answerable": old.get(qid, {}).get("answerable"),
            "old_cov": ((old.get(qid, {}).get("nodes") or [{}])[0]).get("cov"),
        }
        if not els:
            rec.update({"verdicts": [], "not_applicable": True, "na_reason": na,
                        "parse_err": "", "fact_retention": None, "fully_retained": None})
            return rec
        try:
            raw = e2e.chat(prompt(els, memories), model=jd.MODEL, max_tokens=MAX_TOKENS,
                           temperature=0.0, retries=1)
        except Exception as e:  # noqa: BLE001
            rec.update({"verdicts": [], "parse_err": f"{type(e).__name__}: {e}",
                        "fact_retention": None, "fully_retained": None})
            return rec
        items, perr = parse_arr(raw)
        if perr:
            rec.update({"verdicts": [], "parse_err": perr, "raw": raw[:600],
                        "fact_retention": None, "fully_retained": None})
            return rec
        while len(items) < len(els):
            items.append({"fact": els[len(items)], "verdict": "unclear",
                          "matched_memory_idx": None, "evidence_quote": ""})
        items = items[:len(els)]
        for i, x in enumerate(items):
            x["fact"] = x["fact"] or els[i]
        n_pres = sum(1 for x in items if x["verdict"] == "present")
        rec.update({"verdicts": items, "parse_err": "", "not_applicable": False,
                    "fact_retention": round(n_pres / len(items), 6),
                    "n_present": n_pres, "n_elements": len(items),
                    "fully_retained": n_pres == len(items)})
        return rec

    t0 = time.time()
    rows: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=3) as ex:
        for i, r in enumerate(ex.map(work, qids), 1):
            rows.append(r)
            if i % 20 == 0 or i == len(qids):
                print(f"  {i}/{len(qids)} {time.time()-t0:.0f}s", flush=True)

    na = [r for r in rows if r.get("not_applicable")]
    errs = [r for r in rows if r.get("parse_err")]
    ok = [r for r in rows if not r.get("not_applicable") and not r.get("parse_err")
          and r.get("fully_retained") is not None]
    if not ok:
        raise SystemExit(f"[{layer}] 无有效判定，停批：{errs[0]['parse_err'] if errs else 'unknown'}")
    k = sum(1 for r in ok if r["fully_retained"])
    ceil = k / len(ok)
    by_kind: Dict[str, Dict[str, int]] = {}
    for r in ok:
        d = by_kind.setdefault(r["kind"] or "?", {"retained": 0, "n": 0})
        d["n"] += 1
        d["retained"] += 1 if r["fully_retained"] else 0
    res = {
        "schema": "judge-direct/fact-ceiling/1",
        "layer": layer, "system": "hy", "caliber": "snapshot",
        "note": "Hy 结构上界为一次快照，不具重跑可复现性",
        "method": "要素化（按 kind 定制）+ LLM 逐要素判定，禁按字面重叠",
        "judge_model": jd.MODEL, "temperature": 0.0, "max_tokens": MAX_TOKENS,
        "denominator": {"rule": "F10 冻结：仅取 has_expect 题", "n": len(qids),
                        "n_total_in_file": len(ds)},
        "token_budget": {"memories": len(memories), "memory_blob_chars": len(mem_blob),
                         "est_input_tokens": est_tokens,
                         "max_element_chars": max((len(e) for r in rows for e in r["elements"]), default=0),
                         "batching": "未分批（单次输入即全部记忆 + 该题要素）"},
        "memories_in_store": len(memories),
        "not_applicable": {"n": len(na), "qids": [r["qid"] for r in na],
                           "reasons": sorted({r["na_reason"] for r in na})},
        "parse_err_qids": [r["qid"] for r in errs],
        "fact_ceiling": {
            "n_effective": len(ok), "fully_retained": k,
            "structural_ceiling_v2": round(ceil, 6),
            "mean_fact_retention": round(sum(r["fact_retention"] for r in ok) / len(ok), 6),
            "element_present_rate": round(sum(r.get("n_present", 0) for r in ok)
                                          / sum(r.get("n_elements", 0) for r in ok), 6),
            "by_kind": by_kind,
            "old_ceiling": cfg["old_value"],
            "delta_vs_old": round(ceil - cfg["old_value"], 6),
            "hit5_ref": cfg["hit5"],
            "ratio_hit5_over_ceiling_v2": round(cfg["hit5"] / ceil, 4) if ceil else None,
            "ratio_hit5_over_old_ceiling": round(cfg["hit5"] / cfg["old_value"], 4),
        },
        "elapsed_s": round(time.time() - t0, 1),
        "rows": rows,
    }
    fc = res["fact_ceiling"]
    old_reach = [r for r in ok if r.get("old_answerable")]
    fc["old_reachable_now_lost"] = {"k": sum(1 for r in old_reach if not r["fully_retained"]),
                                    "n": len(old_reach)}
    old_unre = [r for r in ok if not r.get("old_answerable")]
    fc["old_unreachable_now_retained"] = {"k": sum(1 for r in old_unre if r["fully_retained"]),
                                          "n": len(old_unre)}
    json.dump(res, open(os.path.join(HERE, cfg["out"]), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print(f"[{layer}] out={cfg['out']} ceiling_v2={fc['structural_ceiling_v2']} "
          f"({k}/{len(ok)}) old={cfg['old_value']} delta={fc['delta_vs_old']} "
          f"ratio={fc['ratio_hit5_over_ceiling_v2']} (old ratio {fc['ratio_hit5_over_old_ceiling']}) "
          f"na={len(na)} err={len(errs)}", flush=True)
    print(f"  by_kind={json.dumps(by_kind, ensure_ascii=False)}", flush=True)
    return res


if __name__ == "__main__":
    which = sys.argv[1:] or ["H6", "H9"]
    for L in which:
        run_layer(L)
