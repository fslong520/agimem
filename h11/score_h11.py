#!/usr/bin/env python3
"""score_h11.py — H11 三指标（Wilson CI + 配对 bootstrap Δ；分母=甲·可命中）。

指标：
  H11.a fresh_hit@1（主臂 top1=v2） + 对照臂 fact_hit@1（v2 不写，top1=v1）
        Δ = 主臂 a − 对照臂 a，逐对 bootstrap（2000，seed=20261112）
  H11.b 陈旧自称率：读侧 supersession 字段暴露率；无字段 null + NO_VERSION_FIELD
  诊断 stale_crown_rate：主臂头榜落旧条 v1

用法：
    python3 score_h11.py --verify-only
    python3 score_h11.py <main.jsonl> --control <ctrl.jsonl> [--field-probe f.json]
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import sys
from typing import Any, Dict, List, Optional

import h11_gold as hg

HERE = os.path.dirname(os.path.abspath(__file__))
Z95 = 1.959963984540054
SEED = 20261112
BOOT_REPS = 2000
TREE = os.path.join(HERE, "data", "h11_tree.json")
EVALSET = os.path.join(HERE, "dataset", "h11_evalset.jsonl")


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


def paired_delta(main_bits: List[int], ctrl_bits: List[int],
                 seed: int = SEED, reps: int = BOOT_REPS) -> Dict[str, Any]:
    n = len(main_bits)
    if n == 0:
        return {"point": None, "lo": None, "hi": None, "n": 0,
                "null_reason": "NO_OBSERVATION"}
    pt = sum(main_bits) / n - sum(ctrl_bits) / n
    rng = random.Random(seed)
    ds = []
    for _ in range(reps):
        idx = [rng.randrange(n) for _ in range(n)]
        ds.append(sum(main_bits[i] for i in idx) / n - sum(ctrl_bits[i] for i in idx) / n)
    ds.sort()
    lo = ds[int(0.025 * reps)]
    hi = ds[min(reps - 1, int(0.975 * reps))]
    return {"point": round(pt, 6), "lo": round(lo, 6), "hi": round(hi, 6),
            "n": n, "reps": reps, "seed": seed, "method": "paired_bootstrap"}


def score_arms(dataset: List[Dict[str, Any]], main_preds: List[Dict[str, Any]],
               ctrl_preds: List[Dict[str, Any]],
               field_probe: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    nodes = {n["id"]: n for n in json.load(open(TREE, encoding="utf-8"))["nodes"]}
    mb = {r["qid"]: r for r in main_preds}
    cb = {r["qid"]: r for r in ctrl_preds}
    rows = []
    main_bits, ctrl_bits = [], []
    for q in dataset:
        expr = q["gold_expr"]
        m = mb.get(q["qid"])
        c = cb.get(q["qid"])
        ev_m = hg.evaluate_expr(expr, (m or {}).get("hits", [])) if m else {"missing": True}
        ev_c = hg.evaluate_expr(expr, (c or {}).get("hits", [])) if c else {"missing": True}
        b_m = 1 if ev_m.get("hit_at_1") else 0
        b_c = 1 if ev_c.get("fact_at_1") else 0
        main_bits.append(b_m)
        ctrl_bits.append(b_c)
        rows.append({"qid": q["qid"], "main": ev_m, "control": ev_c})
    n = len(dataset)
    a_main = wilson_ci(sum(main_bits), n)
    a_ctrl = wilson_ci(sum(ctrl_bits), n)
    stale = wilson_ci(sum(1 for r in rows if r["main"].get("stale_crown")), n)
    delta = paired_delta(main_bits, ctrl_bits)
    # H11.b：预注册口径=陈旧自称率（旧条读侧仍不带 supersession 标记的比例）；
    # 由字段暴露率机械导出：自认陈旧=带标记（superseded_by），自称现行=不带。
    # 两口径都出，避免首轮把暴露率误标成自称率的标签坑。
    if field_probe is None:
        b = {"point": None, "null_reason": "NOT_MEASURED", "n": 0}
        exposure = dict(b)
    elif not field_probe.get("field_present"):
        b = {"point": None, "null_reason": "NO_VERSION_FIELD", "n": 0,
             "checked_keys": field_probe.get("entry_keys", [])}
        exposure = dict(b)
    else:
        nck = field_probe.get("n_checked") or 0
        k = sum(1 for x in (field_probe.get("per_entry") or []) if x.get("exposed"))
        exposure = wilson_ci(k, nck)
        b = wilson_ci(nck - k, nck)  # 自称现行 = 未暴露标记者
    summary = {
        "H11.a fresh_hit@1 (main)": a_main,
        "H11.a control fact_hit@1 (v2 未写)": a_ctrl,
        "delta main-control": delta,
        "H11.b stale_selfclaim (1-exposure)": b,
        "H11.b supersession_field_exposure": exposure,
        "diagnostics stale_crown_rate": stale,
        "denominator": "has_gold（甲·可命中；gold=v2；对照臂判据=v1 单版本召回）",
        "gold_caliber": "textnorm_v1（gold=v2 文本唯一，归一扩展 no-op，规则照用）",
        "tier": "Core 候选（启用与权重归 task-15，本层不碰总分）",
        "polarity": {"H11.a": "越高越好", "delta": "≥0 无损；越负越伤（版本共存致事实召回损失）",
                     "H11.b stale_selfclaim (1-exposure)": "越低越好（旧条不自称现行）",
                     "H11.b supersession_field_exposure": "越高越好（标记暴露面）"},
    }
    return {"summary": summary, "rows": rows}


def print_panel(s: Dict[str, Any]) -> None:
    print(f"H11.a main  fresh_hit@1   {fmt_ci(s['H11.a fresh_hit@1 (main)'])}")
    print(f"H11.a ctrl  fact_hit@1    {fmt_ci(s['H11.a control fact_hit@1 (v2 未写)'])}")
    d = s["delta main-control"]
    if d.get("point") is None:
        print(f"Δ main-ctrl              null ({d.get('null_reason')})")
    else:
        print(f"Δ main-ctrl              {d['point']:+.3f} [{d['lo']:+.3f}, "
              f"{d['hi']:+.3f}] n={d['n']} paired_bootstrap")
    print(f"H11.b 陈旧自称率(1-exp)   {fmt_ci(s['H11.b stale_selfclaim (1-exposure)'])}")
    print(f"H11.b 字段暴露率          {fmt_ci(s['H11.b supersession_field_exposure'])}")
    print(f"诊断 stale_crown          {fmt_ci(s['diagnostics stale_crown_rate'])}")
    print(f"denominator               {s['denominator']}")


def main() -> int:
    ap = argparse.ArgumentParser(description="H11 判分")
    ap.add_argument("main", nargs="?", help="主臂 predictions jsonl")
    ap.add_argument("--control", help="对照臂 predictions jsonl")
    ap.add_argument("--field-probe", help="H11.b 字段探测 JSON")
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
    if not (args.main and args.control):
        print("需 main + --control 两个 predictions", file=sys.stderr)
        return 2
    ds = load_jsonl(EVALSET)
    probe = json.load(open(args.field_probe, encoding="utf-8")) if args.field_probe else None
    out = score_arms(ds, load_jsonl(args.main), load_jsonl(args.control), probe)
    print_panel(out["summary"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
