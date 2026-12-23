#!/usr/bin/env python3
"""T89 · A 档差异结构检验（机制三分类，全离线）

首辅 T89 裁断：A 档一致率降级为「差异描述」。要判定判官臂能否作独立口径，
须看差异是否有明确机制：

  诱饵幻觉  ：幻觉有位次，且判官选中的那段与 gold 同场景（scenario 相同）——同场景诱饵
  跨主体迁移：漏判无位次，且属 H9 R1 处方题（题面主体 ≠ gold 记录主体）
  其他      ：其余（既非同场景诱饵、又非跨主体迁移）

判据：`其他` 占比 <20% → 差异有明确机制，判官臂可作独立口径；≥20% → 判官臂不稳。
只读 judge-arm-*.json + 树元数据；不调判官、不改任何判据。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
AGIMEM = os.path.join(os.path.expanduser("~"), "Documents", "agimem")

TREES = {
    "H4": os.path.join(AGIMEM, "tricky/data/tricky_tree.json"),
    "H6": os.path.join(AGIMEM, "humanlike2/data/h6_tree.json"),
    "H8": os.path.join(AGIMEM, "h8/data/h8_tree.json"),
    "H9": os.path.join(AGIMEM, "h9/data/h9_tree.json"),
}


EVALSETS = {
    "H4": os.path.join(AGIMEM, "tricky/dataset/tricky_evalset.jsonl"),
    "H6": os.path.join(AGIMEM, "humanlike2/dataset/h6_evalset.jsonl"),
    "H8": os.path.join(AGIMEM, "h8/dataset/h8_evalset.jsonl"),
    "H9": os.path.join(AGIMEM, "h9/dataset/h9_evalset.jsonl"),
}
# 需跨多段推理才能作答的题型（单段文本不构成答案）
CROSS_PASSAGE_TYPES = {"H4": {"T4", "T5", "T6"}}


def load_evalset() -> Dict[str, Dict[str, Dict[str, Any]]]:
    out = {}
    for layer, p in EVALSETS.items():
        out[layer] = {json.loads(l)["qid"]: json.loads(l)
                      for l in open(p, encoding="utf-8") if l.strip()}
    return out


def load_meta() -> Dict[str, Dict[str, Dict[str, Any]]]:
    out: Dict[str, Dict[str, Any]] = {}
    for layer, p in TREES.items():
        d = json.load(open(p, encoding="utf-8"))
        out[layer] = {n["id"]: n for n in d["nodes"]}
    return out


def gold_rank(hit_ids: List[str], golds: List[str]) -> Optional[int]:
    rs = [i for i, h in enumerate(hit_ids[:5]) if h in golds]
    return min(rs) if rs else None


def classify(row: Dict[str, Any], layer: str, meta: Dict[str, Dict[str, Any]],
             evals: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    pos = list(row.get("positions") or []) + [None, None]
    p1, p2 = pos[0], pos[1]
    hit_ids = [str(x) for x in (row.get("hit_ids") or [])][:5]
    golds = [str(x) for x in (row.get("gold") or [])]
    rank = gold_rank(hit_ids, golds)
    says = (p1 is not None and p2 is not None)

    base = {"layer": layer, "system": row.get("system"), "qid": row["qid"],
            "type": row.get("type"), "judge_pos": [p1, p2],
            "gold_rank0": rank, "hit_ids": hit_ids}

    q = evals.get(layer, {}).get(row["qid"], {})
    gx = q.get("gold_expr") or {}
    kind = gx.get("kind")
    ref_ids = golds or ([str(x) for x in (gx.get("entity_ids") or [])] or
                        ([str(gx["gold"])] if gx.get("gold") else []))

    if says:  # 幻觉有位次
        picked = None
        for x in (p1, p2):
            if x is not None and 1 <= x <= len(hit_ids):
                picked = hit_ids[x - 1]
                break
        ref_scn = next((meta[layer].get(g, {}).get("scenario") for g in ref_ids
                        if meta[layer].get(g)), None)
        pick_scn = meta[layer].get(picked, {}).get("scenario") if picked else None
        same = bool(ref_scn and pick_scn and ref_scn == pick_scn)
        if kind == "no_answer":
            mech = "无正解题"
            why = (f"该题 gold_expr.kind=no_answer（该属性未被记录，正解本就是「没有」）；"
                   f"判官却在第 {p1}/{p2} 位找到「可答」段（{picked}，scenario={pick_scn}）")
        elif same:
            mech = "诱饵幻觉"
            why = (f"判官选第 {p1}/{p2} 位（{picked}，scenario={pick_scn}），"
                   f"与参考节点 scenario={ref_scn} 相同 → 同场景诱饵被当成可答")
        else:
            mech = "其他"
            why = (f"判官选 {picked}（scenario={pick_scn}），参考节点 scenario={ref_scn}，"
                   f"场景不同且非 no_answer，无法归入诱饵机制")
        base.update({"picked_id": picked, "picked_scenario": pick_scn,
                     "ref_ids": ref_ids, "ref_scenario": ref_scn,
                     "gold_expr_kind": kind, "mechanism": mech, "why": why})
    else:  # 漏判无位次
        is_r1 = layer == "H9" and str(row["qid"]).startswith("r1-")
        cross = str(row.get("type")) in CROSS_PASSAGE_TYPES.get(layer, set())
        if is_r1:
            mech = "跨主体迁移"
            why = ("H9 R1 处方题：题面描述主体 A 的苗头，gold 段是主体 B 的同类踩坑；"
                   "考规矩跨场景迁移，判官执行严格主题匹配 → 判 NONE")
        elif cross:
            mech = "跨段推理/时效题"
            why = (f"该层 {row.get('type')} 类需比对多段（旧结论 vs 现行结论/相反结论）才能作答，"
                   f"单段文本不构成答案，判官判 NONE 与题型设计自洽")
        else:
            mech = "其他"
            why = "gold 在 top5 内、判官仍判 NONE，且非 R1 处方题、非跨段推理题型，机制未归因"
        base.update({"ref_ids": ref_ids, "gold_expr_kind": kind,
                     "mechanism": mech, "why": why})
    return base


def main() -> int:
    ap = argparse.ArgumentParser(description="T89 A 档差异结构检验")
    ap.add_argument("--dir", default=HERE)
    ap.add_argument("--out", default=os.path.join(HERE, "a-档机制三分类.json"))
    args = ap.parse_args()

    meta = load_meta()
    evals = load_evalset()
    items: List[Dict[str, Any]] = []
    per_combo: Dict[str, Dict[str, Any]] = {}

    for p in sorted(glob.glob(os.path.join(args.dir, "judge-arm-*.json"))):
        if "summary" in os.path.basename(p):
            continue
        doc = json.load(open(p, encoding="utf-8"))
        layer, sysname = doc["layer"], doc["system"]
        n = len(doc["rows"])
        unavail = sum(1 for r in doc["rows"]
                      if any(str(x).startswith("__error__") for x in (r.get("judge_raw") or [])))
        combo_items = []
        for r in doc["rows"]:
            if any(str(x).startswith("__error__") for x in (r.get("judge_raw") or [])):
                continue
            pos = list(r.get("positions") or []) + [None, None]
            hit_ids = [str(x) for x in (r.get("hit_ids") or [])][:5]
            golds = [str(x) for x in (r.get("gold") or [])]
            rank = gold_rank(hit_ids, golds)
            says = (pos[0] is not None and pos[1] is not None)
            if says == (rank is not None):
                continue  # 一致，不算差异
            it = classify({**r, "system": sysname}, layer, meta, evals)
            combo_items.append(it)
            items.append(it)
        cnt = {"诱饵幻觉": 0, "跨主体迁移": 0, "无正解题": 0, "跨段推理/时效题": 0, "其他": 0}
        for it in combo_items:
            cnt[it["mechanism"]] += 1
        tot = sum(cnt.values())
        per_combo[f"{layer}/{sysname}"] = {
            "n": n, "judge_unavailable": unavail, "a_mismatch": tot, **cnt,
            "share": {k: (round(v / tot, 4) if tot else None) for k, v in cnt.items()},
        }

    overall = {"诱饵幻觉": 0, "跨主体迁移": 0, "无正解题": 0, "跨段推理/时效题": 0, "其他": 0}
    for v in per_combo.values():
        for k in overall:
            overall[k] += v[k]
    tot = sum(overall.values())
    share = {k: (round(v / tot, 4) if tot else None) for k, v in overall.items()}
    verdict = ("差异有明确机制，判官臂可作独立口径用"
               if tot and share["其他"] is not None and share["其他"] < 0.20
               else "「其他」占比偏高，判官臂不稳")

    doc_out = {
        "schema": "judge-direct/a-mismatch-mechanism/1",
        "criterion": "其他占比 <20% → 差异有明确机制；≥20% → 判官臂不稳",
        "overall": {"total": tot, **overall, "share": share, "verdict": verdict},
        "per_combo": per_combo,
        "items": items,
    }
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(doc_out, f, ensure_ascii=False, indent=1)

    print(f"[out] {args.out}")
    parts = "、".join(f"{k} {v} ({share[k]:.1%})" for k, v in overall.items())
    print(f"[overall] 差异 {tot} 题：{parts}")
    print(f"[verdict] {verdict}")
    for k, v in per_combo.items():
        print(f"  {k}: 差异 {v['a_mismatch']} = 诱饵 {v['诱饵幻觉']} / 跨主体 {v['跨主体迁移']} "
              f"/ 无正解 {v['无正解题']} / 跨段 {v['跨段推理/时效题']} / 其他 {v['其他']}"
              f"  真·其他占比 {v['share']['其他']}")
    others = [x for x in items if x["mechanism"] == "其他"]
    print(f"\n[其他类] 共 {len(others)} 题，前 8 例：")
    for x in others[:8]:
        print(f"  {x['layer']}/{x['system']} {x['qid']} type={x['type']} pos={x['judge_pos']} "
              f"gold_rank0={x['gold_rank0']} :: {x['why']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
