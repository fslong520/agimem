#!/usr/bin/env python3
"""T89 · 导出 A 档不符题清单（供 T91 三角盲判仲裁抽样）

读取 judge-arm-<层>-<系统>.json 的逐题 rows，筛出 A 档（存在性）不符题：
  [HAS(pos1) 且 HAS(pos2)] ≠ [gold 在 top5]

每行给：层、系统、qid、题面、命中位次文本（5 段，带 id 便于复核）、gold 行号与文本、
判官两判位置、gold rank、以及失败形态（幻觉有位次 / 漏判无位次）。

另单列 H9 R1 处方题（r1-*）全部题，附「gold 段语义与题面问法是否匹配」的机器可核证据
（题面问法关键词、gold 段是否含该问法指向的答案要素）。

只读 judge-arm-*.json 与 evalset/gold 文本；不调判官、不动任何判据。
红线：id 臂产物与判分器零改动；题库不改；真库禁碰；UUID 0；不 push。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
AGIMEM = os.path.join(os.path.expanduser("~"), "Documents", "agimem")

EVALSETS = {
    "H4": os.path.join(AGIMEM, "tricky/dataset/tricky_evalset.jsonl"),
    "H6": os.path.join(AGIMEM, "humanlike2/dataset/h6_evalset.jsonl"),
    "H8": os.path.join(AGIMEM, "h8/dataset/h8_evalset.jsonl"),
    "H9": os.path.join(AGIMEM, "h9/dataset/h9_evalset.jsonl"),
}

# R1 处方题的问法特征（用于给「题面问法」与「gold 段语义」是否匹配提供可核证据）
ASK_PATTERNS = {
    "按规矩该怎么办": r"该怎么办|该做什么|该按|按当初|按预先|定下的规矩|规矩是",
    "该不该/能不能": r"能不能|该不该|是否可以|能不能动",
}


def load_jsonl(p: str) -> List[Dict[str, Any]]:
    out = []
    with open(p, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def gold_rank(hit_ids: List[str], golds: List[str], topk: int = 5) -> Optional[int]:
    ranks = [i for i, h in enumerate(hit_ids[:topk]) if h in golds]
    return min(ranks) if ranks else None


def main() -> int:
    ap = argparse.ArgumentParser(description="T89 导出 A 档不符题清单")
    ap.add_argument("--dir", default=HERE)
    ap.add_argument("--out", default=os.path.join(HERE, "a-档不符题清单.json"))
    args = ap.parse_args()

    texts = json.load(open(os.path.join(HERE, "gold_texts_full.json"), encoding="utf-8"))
    evalsets = {k: {r["qid"]: r for r in load_jsonl(p)} for k, p in EVALSETS.items()}

    items: List[Dict[str, Any]] = []
    r1_items: List[Dict[str, Any]] = []
    per_combo: Dict[str, Dict[str, int]] = {}

    for path in sorted(glob.glob(os.path.join(args.dir, "judge-arm-*.json"))):
        if "summary" in os.path.basename(path):
            continue
        doc = json.load(open(path, encoding="utf-8"))
        layer, sysname = doc["layer"], doc["system"]
        layer_texts = texts.get(layer, {})
        ds = evalsets.get(layer, {})
        stat = {"n": len(doc["rows"]), "a_mismatch": 0, "hallucinated": 0, "missed": 0,
                "q_err_affected": sum(1 for r in doc["rows"] if r.get("judge_err")),
                "err_calls": sum(len(r.get("judge_err") or []) for r in doc["rows"])}
        for r in doc["rows"]:
            qid = r["qid"]
            pos = list(r.get("positions") or []) + [None, None]
            p1, p2 = pos[0], pos[1]
            hit_ids = [str(x) for x in (r.get("hit_ids") or [])][:5]
            golds = [str(x) for x in (r.get("gold") or [])]
            rank = gold_rank(hit_ids, golds)
            judge_says = (p1 is not None and p2 is not None)
            truth = rank is not None
            q = ds.get(qid, {})
            base = {
                "layer": layer, "system": sysname, "qid": qid,
                "type": r.get("type"),
                "query": q.get("query"),
                "judge_pos": [p1, p2],
                "gold_ids": golds,
                "gold_rank0": rank,
                "gold_rank1based": None if rank is None else rank + 1,
                "hit_ids": hit_ids,
                "passages": [
                    {"pos": i + 1, "id": hid,
                     "text": layer_texts.get(hid, ""),
                     "is_gold": hid in golds}
                    for i, hid in enumerate(hit_ids)
                ],
                "gold_texts": {g: layer_texts.get(g, "") for g in golds},
                "gold_text_found": all(g in layer_texts for g in golds),
                "judge_err": r.get("judge_err") or [],
                "error_affected": bool(r.get("judge_err")),
                "error_note": ("该题至少一判调用失败（记 NONE）；A 档归因须扣除该项" if r.get("judge_err") else None),
                "query_subject": (q.get("query") or "").split("这次")[0].strip()[:40],
                "gold_record_subject": (layer_texts.get(golds[0], "").split("【")[0].strip()[:40] if golds else None),
            }
            if judge_says != truth:
                stat["a_mismatch"] += 1
                kind = "hallucinated_position" if judge_says else "missed_position"
                stat["hallucinated" if judge_says else "missed"] += 1
                base["failure_kind"] = kind
                base["failure_kind_zh"] = "幻觉有位次（判官说可答、gold 不在 top5）" if judge_says \
                    else "漏判无位次（判官说 NONE、gold 在 top5）"
                items.append(base)

            # H9 R1 处方题：全部单列（不论 A 档是否不符）
            if layer == "H9" and str(qid).startswith("r1-"):
                ask_hits = {k: bool(re.search(v, q.get("query") or ""))
                            for k, v in ASK_PATTERNS.items()}
                gold_text = " ".join(layer_texts.get(g, "") for g in golds)
                r1_items.append({
                    "system": sysname, "qid": qid, "type": r.get("type"),
                    "query": q.get("query"),
                    "judge_pos": [p1, p2],
                    "judge_says_answerable": judge_says,
                    "gold_ids": golds, "gold_rank0": rank,
                    "a_mismatch": judge_says != truth,
                    "failure_kind_zh": (None if judge_says == truth else
                                        ("幻觉有位次" if judge_says else "漏判无位次")),
                    "ask_patterns_hit": ask_hits,
                    "gold_text_len": len(gold_text),
                    "gold_text": gold_text,
                    "prescription_in_gold_expr": (q.get("gold_expr") or {}).get("prescription"),
                    "prescription_in_gold_text": ("后来定下规矩：" in gold_text),
                    "query_subject": (q.get("query") or "").split("这次")[0].strip()[:40],
                    "gold_record_subject": gold_text.split("【")[0].strip()[:40],
                    "subject_match": ((q.get("query") or "").split("这次")[0].strip()[:40]
                                      == gold_text.split("【")[0].strip()[:40]),
                    "judge_err": r.get("judge_err") or [],
                    "gold_expr_kind": (q.get("gold_expr") or {}).get("kind"),
                    "gold_expr_keys": sorted((q.get("gold_expr") or {}).keys()),
                    "note": "题面问法 + gold 段语义 + gold_expr 三者并列，供判断金标是否贴合题面",
                })
        per_combo[f"{layer}/{sysname}"] = stat

    # R1 汇总
    r1_by_sys: Dict[str, Dict[str, Any]] = {}
    for it in r1_items:
        s = r1_by_sys.setdefault(it["system"], {"n": 0, "judge_none": 0, "a_mismatch": 0,
                                                "dnf": [], "with_prescription_field": 0,
                                                "with_prescription_in_text": 0,
                                                "subject_mismatch": 0,
                                                "judge_err_affected": 0})
        s["n"] += 1
        if not it["judge_says_answerable"]:
            s["judge_none"] += 1
        if it["a_mismatch"]:
            s["a_mismatch"] += 1
            if not it["judge_says_answerable"]:
                s["dnf"].append(it["qid"])
        if it["prescription_in_gold_expr"]:
            s["with_prescription_field"] += 1
        if it["prescription_in_gold_text"]:
            s["with_prescription_in_text"] += 1
        if not it["subject_match"]:
            s["subject_mismatch"] += 1
        if it["judge_err"]:
            s["judge_err_affected"] += 1

    doc = {
        "schema": "judge-direct/a-mismatch/1",
        "purpose": "T91 三角盲判仲裁抽样材料；A 档 = 存在性一致率不符题",
        "a_criterion": "[HAS(pos1) 且 HAS(pos2)] ⇔ [gold_rank < 5]",
        "judge_call_errors": {
            "_note": "判官调用失败（empty content 等）记 NONE，会让 A 档偏向『漏判』；归因须先扣除。",
            **{k: {"n_questions": v["n"], "q_affected": v.get("q_err_affected", 0)}
               for k, v in per_combo.items()},
        },
        "per_combo": per_combo,
        "n_items": len(items),
        "items": items,
        "h9_r1_prescription": {
            "note": "H9 R1 处方题（r1-*）全部题单列：题面问「按当初踩坑定下的规矩该怎么办」，"
                    "gold 段是踩坑记录本身。若 gold 段不含处方句而 gold_expr 有 prescription 字段，"
                    "则金标贴合的是「从记录推出规矩」，不是「记录本身可答」——这是 id 口径与语义可答性的口径差。",
            "by_system": r1_by_sys,
            "items": r1_items,
        },
    }
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
    print(f"[out] {args.out}  A 档不符题 {len(items)} 行；H9 r1-* {len(r1_items)} 行")
    for k, v in per_combo.items():
        print(f"  {k}: n={v['n']} A不符={v['a_mismatch']} (幻觉={v['hallucinated']} 漏判={v['missed']}) "
              f"判官错误题={v['q_err_affected']} 错误调用={v['err_calls']}")
    for s, v in r1_by_sys.items():
        print(f"  H9 r1-*/{s}: n={v['n']} 判官NONE={v['judge_none']} A不符={v['a_mismatch']} "
              f"gold_expr带prescription={v['with_prescription_field']} "
              f"正文含『后来定下规矩』={v['with_prescription_in_text']} "
              f"题面主体≠gold记录主体={v['subject_mismatch']} 判官错误题={v['judge_err_affected']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
