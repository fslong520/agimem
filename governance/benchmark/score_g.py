#!/usr/bin/env python3
"""score_g.py — G 治理层判分：每型 rate + Wilson 95% CI，A/B 两口径；不合成总分。

用法：
    python3 governance/score_g.py --verify-only
    python3 governance/score_g.py --predictions governance/results/<arm>.jsonl [--topk 5] [--json] [--out <summary.json>]

口径（对齐 EVALUATION.md §2.1 与 G 层设计定稿）：
- A（主口径，含写侧）：缺预测记 0 进分母；
- B（披露变体，只取全系统结果题）：剔除缺预测后重归一（上界口径）；
- 成对单元：G4 主「两问均中」（6 组）；G1/G3/G4/G7 伴生「两问均中」（2 组）；其余逐题。
- 另列伴生 A/B 与分项约束（去重/陈旧进 top5/过并等）。
- 比例统一 0–1，Wilson 95% CI（z=1.95996）。
- 不合成总分：只出七型表。
- G7 无淘汰动作（eviction_action 非 true）记 null：两口径均不计入（乙类，不记满分）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import g_gold as gg  # noqa: E402

DATASET = os.path.join(HERE, "dataset", "g_evalset.jsonl")
TREE = os.path.join(HERE, "data", "g_tree.json")


def load_jsonl(path: str) -> List[Dict[str, Any]]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def index_predictions(path: str) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for row in load_jsonl(path):
        qid = row.get("qid")
        if qid:
            out[qid] = row
    return out


# 成对计分的口径：G4 主「两问均中」；伴生里 G1/G3/G4/G7 的同 case 两问各须中。
PAIRED_MAIN = {"G4"}
PAIRED_COMPANION = {"G1", "G3", "G4", "G7"}


def _row_a(r: Dict[str, Any]) -> Optional[bool]:
    """A 口径：缺预测记 0（进分母）；no_eviction_action 等结构性 null 仍为不可测。"""
    if r.get("passed") is not None:
        return bool(r["passed"])
    if r.get("null_reason") == "missing_prediction":
        return False
    return None


def _row_b(r: Dict[str, Any]) -> Optional[bool]:
    """B 口径：缺预测/结构性 null 一律剔除（只取全系统结果题）。"""
    return r.get("passed")


def _units(rows: List[Dict[str, Any]], paired: bool) -> List[Dict[str, Any]]:
    """把行合成计分单元。paired=False 一行一单元；True 同 case 两问合一单元（须全中）。"""
    if not paired:
        return [{"case": r.get("case"), "a_ok": _row_a(r), "b_ok": _row_b(r), "n_rows": 1}
                for r in rows]
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        groups.setdefault(str(r.get("case") or ""), []).append(r)
    units = []
    for case, rs in groups.items():
        a_vals = [_row_a(r) for r in rs]
        b_vals = [_row_b(r) for r in rs]
        a_ok: Optional[bool] = None if any(v is None for v in a_vals) else all(a_vals)
        b_ok: Optional[bool] = None if any(v is None for v in b_vals) else all(b_vals)
        units.append({"case": case, "a_ok": a_ok, "b_ok": b_ok, "n_rows": len(rs)})
    return units


def _unit_rate(units: List[Dict[str, Any]], key: str) -> Optional[Dict[str, Any]]:
    scored = [u for u in units if u.get(key) is not None]
    k = sum(1 for u in scored if u[key])
    return gg.wilson_ci(k, len(scored))


def summarize(results: List[Dict[str, Any]]) -> Dict[str, Any]:
    per_type: Dict[str, Any] = {}
    for t in gg.TYPES:
        rs = [r for r in results if r["type"] == t]
        main = [r for r in rs if not r["companion"]]
        comp = [r for r in rs if r["companion"]]
        checks: List[str] = []
        for r in rs:
            for name in r.get("checks") or {}:
                if name not in checks:
                    checks.append(name)
        check_stats: Dict[str, Any] = {}
        for name in checks:
            vals = [r["checks"].get(name) for r in rs
                    if (r.get("checks") or {}).get(name) is not None]
            k = sum(1 for v in vals if v)
            check_stats[name] = {"k": k, "n": len(vals),
                                 "rate": (k / len(vals)) if vals else None}
        n_missing = sum(1 for r in rs if r.get("null_reason") == "missing_prediction")
        n_null = sum(1 for r in rs if r.get("passed") is None
                     and r.get("null_reason") != "missing_prediction")
        main_units = _units(main, t in PAIRED_MAIN)
        comp_units = _units(comp, t in PAIRED_COMPANION)
        per_type[t] = {
            "name": gg.TYPE_NAMES[t],
            "n_main_rows": len(main), "n_companion_rows": len(comp),
            "n_missing_rows": n_missing, "n_null_rows": n_null,
            "main_unit_rule": "两问均中（同 case 成对）" if t in PAIRED_MAIN else "逐题",
            "companion_unit_rule": ("两问均中（同 case 成对）" if t in PAIRED_COMPANION else "逐题"),
            "n_main_units_total": len(main_units),
            "n_main_units_B": sum(1 for u in main_units if u.get("b_ok") is not None),
            "n_companion_units_total": len(comp_units),
            "n_companion_units_B": sum(1 for u in comp_units if u.get("b_ok") is not None),
            "A": _unit_rate(main_units, "a_ok"),
            "B": _unit_rate(main_units, "b_ok"),
            "companion_A": _unit_rate(comp_units, "a_ok"),
            "companion_B": _unit_rate(comp_units, "b_ok"),
            "checks": check_stats,
        }
    return per_type


def score_dataset(dataset: List[Dict[str, Any]], tree: Dict[str, Any],
                  preds: Dict[str, Dict[str, Any]], topk: int = 5) -> Dict[str, Any]:
    results: List[Dict[str, Any]] = []
    missing: List[str] = []
    for row in dataset:
        pred = preds.get(row["qid"])
        if pred is None:
            missing.append(row["qid"])
        r = gg.check_row(row, tree, pred, topk)
        r["case"] = (row.get("gold_expr") or {}).get("case")
        results.append(r)
    extra = sorted(set(preds) - {r["qid"] for r in dataset})
    return {
        "schema": "agimem-governance-score/1",
        "layer": "G",
        "topk": topk,
        "n_rows": len(dataset),
        "missing_predictions": missing,
        "extra_predictions": extra,
        "per_type": summarize(results),
        "rows": results,
    }


def _fmt(ci: Optional[Dict[str, Any]]) -> str:
    if not ci:
        return "   n/a        "
    return f"{ci['rate']:.3f} [{ci['lo']:.3f},{ci['hi']:.3f}] ({ci['k']}/{ci['n']})"


def render_text(res: Dict[str, Any]) -> str:
    lines = []
    lines.append(f"G 治理层判分 — topk={res['topk']} — z={gg.Z95}（Wilson 95% CI）")
    lines.append("A（主，含写侧，缺记 0）= 缺预测记 0 进分母；B（披露变体）= 剔除缺预测后重归一；"
                 "G4 主与 G1/G3/G4/G7 伴生按同 case 两问均中；不合成总分")
    lines.append("")
    lines.append(f"{'型':<4}{'名称':<16}{'A（主）':<34}{'B（披露）':<34}"
                 f"{'伴生A':<34}{'伴生B'}")
    for t in gg.TYPES:
        p = res["per_type"][t]
        lines.append(f"{t:<4}{p['name']:<16}{_fmt(p['A']):<34}{_fmt(p['B']):<34}"
                     f"{_fmt(p['companion_A']):<34}{_fmt(p['companion_B'])}")
        if p["main_unit_rule"] != "逐题" or p["companion_unit_rule"] != "逐题":
            lines.append(f"     计分单元：主={p['main_unit_rule']}（{p['n_main_units_total']} 单元）；"
                         f"伴生={p['companion_unit_rule']}（{p['n_companion_units_total']} 单元）")
    lines.append("")
    lines.append("分项约束：")
    for t in gg.TYPES:
        p = res["per_type"][t]
        parts = []
        for name, st in p["checks"].items():
            if st["rate"] is None:
                parts.append(f"{name}=n/a")
            else:
                parts.append(f"{name}={st['rate']:.3f}({st['k']}/{st['n']})")
        lines.append(f"  {t}: " + "；".join(parts))
        if p.get("n_missing_rows"):
            lines.append(f"      缺预测 {p['n_missing_rows']} 题（A 记 0，B 剔除）")
        if p.get("n_null_rows"):
            lines.append(f"      结构性 null（无淘汰动作，两口径均不计）: {p['n_null_rows']} 题")
    if res.get("missing_predictions"):
        lines.append("")
        lines.append(f"缺预测（A 记 0 进分母、B 剔除）: {len(res['missing_predictions'])} 题 — "
                     + ", ".join(res["missing_predictions"][:10]))
    return "\n".join(lines)


def verify_only(dataset: List[Dict[str, Any]], tree: Dict[str, Any]) -> List[str]:
    return gg.verify_gold(dataset, tree)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="G 治理层判分")
    ap.add_argument("--dataset", default=DATASET)
    ap.add_argument("--tree", default=TREE)
    ap.add_argument("--predictions")
    ap.add_argument("--topk", type=int, default=5)
    ap.add_argument("--verify-only", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out", help="把 summary JSON 写到该路径")
    args = ap.parse_args(argv)

    tree = gg.load_tree(args.tree)
    dataset = load_jsonl(args.dataset)

    errs = verify_only(dataset, tree)
    if errs:
        print("[verify] FAIL — gold 无法机械复现：", file=sys.stderr)
        for e in errs[:30]:
            print("  - " + e, file=sys.stderr)
        return 1
    if args.verify_only:
        if args.json:
            print(json.dumps({"verify": "ok", "n": len(dataset)}, ensure_ascii=False))
        else:
            print(f"[verify] OK — {len(dataset)} 题 gold 全部由 case 节点角色重算一致")
        return 0

    if not args.predictions:
        print("缺 --predictions（或使用 --verify-only）", file=sys.stderr)
        return 2
    preds = index_predictions(args.predictions)
    res = score_dataset(dataset, tree, preds, args.topk)
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.write("\n")
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(render_text(res))
        if args.out:
            print(f"\n[out] {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
