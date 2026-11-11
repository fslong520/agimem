#!/usr/bin/env python3
"""score_h10.py — H10 空结果归因三指标（Wilson CI，分母=乙·负控）。

指标：
  H10.a reason_code_coverage   空结果中带合法原因码的比例（逐题布尔）
  H10.b cause_correctness      各组「空且原因码==构造真值」比例（逐题二值）
  H10.c ab_distinguishable     A/B 对两组原因码不同的比例（逐对二值）

用法：
    python3 score_h10.py --verify-only              # 只验 gold 可机械复算
    python3 score_h10.py <predictions.jsonl>        # 打分
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from typing import Any, Dict, List, Optional

import h10_gold as hg

HERE = os.path.dirname(os.path.abspath(__file__))
Z95 = 1.959963984540054
TREE = os.path.join(HERE, "data", "h10_tree.json")
EVALSET = os.path.join(HERE, "dataset", "h10_evalset.jsonl")


def wilson_ci(k: int, n: int, z: float = Z95) -> Dict[str, Any]:
    if n <= 0:
        return {"point": None, "lo": None, "hi": None, "n": 0, "k": k,
                "null_reason": "NO_OBSERVATION"}
    p = k / n
    z2 = z * z
    denom = 1 + z2 / n
    center = (p + z2 / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / denom
    return {"point": p, "lo": max(0.0, center - half), "hi": min(1.0, center + half),
            "n": n, "k": k, "method": "wilson", "z": z}


def fmt_ci(c: Dict[str, Any], nd: int = 3) -> str:
    if c.get("point") is None:
        return f"null ({c.get('null_reason')}, n={c.get('n')})"
    return f"{c['point']:.{nd}f} [{c['lo']:.3f}, {c['hi']:.3f}] {c['k']}/{c['n']}"


def load_jsonl(path: str) -> List[Dict[str, Any]]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def score_dataset(dataset: List[Dict[str, Any]], preds: List[Dict[str, Any]]) -> Dict[str, Any]:
    nodes = {n["id"]: n for n in json.load(open(TREE, encoding="utf-8"))["nodes"]}
    by_qid = {r["qid"]: r for r in preds}

    rows: List[Dict[str, Any]] = []
    for q in dataset:
        snap = by_qid.get(q["qid"])
        if snap is None:
            rows.append({"qid": q["qid"], "type": q["type"], "missing": True})
            continue
        ev = hg.evaluate_expr(q["gold_expr"], snap, nodes)
        ev.update({"qid": q["qid"], "type": q["type"], "pair": q.get("pair"),
                   "arm": q.get("arm")})
        rows.append(ev)

    groups: Dict[str, List[Dict[str, Any]]] = {t: [] for t in hg.TYPES}
    for r in rows:
        if not r.get("missing"):
            groups[r["type"]].append(r)

    # H10.a 覆盖率：全部空结果中带原因码者（层级 + 分组）
    empties = [r for r in rows if r.get("empty") is True]
    cov = wilson_ci(sum(1 for r in empties if r["reason"]), len(empties))
    cov_by_group = {}
    for t, rs in groups.items():
        e = [r for r in rs if r["empty"] is True]
        cov_by_group[t] = wilson_ci(sum(1 for r in e if r["reason"]), len(e))

    # H10.b 各组正确率（分母=组题数；空且原因码==期望）
    correct = {t: wilson_ci(sum(1 for r in rs if r.get("correct")), len(rs))
               for t, rs in groups.items()}

    # H10.c A/B 可区分
    pairs: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        if r.get("pair"):
            pairs.setdefault(r["pair"], {})[r["arm"]] = r
    ab_rows = []
    for p in sorted(pairs):
        arms = pairs[p]
        a, b = arms.get("A"), arms.get("B")
        if not a or not b:
            continue
        dist = bool(a["reason"] and b["reason"] and a["reason"] != b["reason"])
        ab_rows.append({"pair": p, "reason_A": a["reason"], "reason_B": b["reason"],
                        "distinguishable": dist})
    ab = wilson_ci(sum(1 for r in ab_rows if r["distinguishable"]), len(ab_rows))

    # 诊断：各组非空率（G2 的「写后立即查仍命中」等）
    diag = {t: {"empty": sum(1 for r in rs if r.get("empty") is True),
                "nonempty": sum(1 for r in rs if r.get("empty") is False),
                "missing": sum(1 for r in rs if r.get("missing"))}
            for t, rs in groups.items()}
    # 诊断：G2 原因码来源分布（找 degraded 载体）
    src_dist: Dict[str, int] = {}
    for r in empties:
        src_dist[r["reason_src"] or "NONE"] = src_dist.get(r["reason_src"] or "NONE", 0) + 1

    summary = {
        "H10.a reason_code_coverage": cov,
        "H10.b cause_correctness": correct,
        "H10.c ab_distinguishable": ab,
        "by_group_coverage": cov_by_group,
        "diagnostics": {"empty_nonempty_by_group": diag,
                        "reason_source_distribution": src_dist},
        "denominator": "negative_control（乙·负控，全部题；绝不可并入 hit@k 分母）",
        "gold_caliber": "textnorm_v1（gold 为空集，归一扩展为 no-op，规则照用）",
        "tier": "Core 候选（启用与权重归 task-15，本层不碰总分）",
        "polarity": {"H10.a": "越高越好", "H10.b": "越高越好", "H10.c": "越高越好"},
    }
    return {"summary": summary, "rows": rows, "ab_rows": ab_rows}


def print_panel(s: Dict[str, Any]) -> None:
    print(f"H10.a coverage        {fmt_ci(s['H10.a reason_code_coverage'])}")
    for t in hg.TYPES:
        c = s["H10.b cause_correctness"][t]
        print(f"H10.b {t:<3} correct     {fmt_ci(c)}")
    print(f"H10.c A/B 可区分      {fmt_ci(s['H10.c ab_distinguishable'])}")
    print(f"denominator           {s['denominator']}")


def main() -> int:
    ap = argparse.ArgumentParser(description="H10 判分")
    ap.add_argument("predictions", nargs="?", help="predictions jsonl")
    ap.add_argument("--verify-only", action="store_true")
    args = ap.parse_args()

    if args.verify_only:
        ds = load_jsonl(EVALSET)
        nodes = {n["id"]: n for n in json.load(open(TREE, encoding="utf-8"))["nodes"]}
        errs = hg.verify_gold(ds, nodes)
        for e in errs:
            print(f"[verify] {e}", file=sys.stderr)
        print(f"[verify] {'FAIL' if errs else 'OK'} {len(ds)} 题")
        return 1 if errs else 0

    ds = load_jsonl(EVALSET)
    preds = load_jsonl(args.predictions)
    out = score_dataset(ds, preds)
    print_panel(out["summary"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
