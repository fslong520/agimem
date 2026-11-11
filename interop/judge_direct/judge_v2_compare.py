#!/usr/bin/env python3
"""T104 裁断一：1200 版 vs 512 版判官臂逐行对照

比对两批产物：`judge-arm-v2-<层>-<系统>.json`（1200，官方口径）
        ／`judge-arm-v2-<层>-<系统>-512tok-legacy.json`（512，留档踩坑证据）。
输出：①逐题位置变化 ②A/B/C（甲/全）差异 ③负控伪阳性率差异 ④judge_err 与截断统计
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import judge_direct as jd            # noqa: E402
import judge_v2_analyze as an       # noqa: E402


def load(path: str) -> Dict[str, Dict[str, Any]]:
    if not os.path.exists(path):
        return {}
    d = json.load(open(path, encoding="utf-8"))
    return {r["qid"]: r for r in d.get("rows") or []}


def sig(row: Dict[str, Any]) -> Optional[List[Any]]:
    return row.get("positions")


def main() -> int:
    meta_all = an.class_maps()
    out: Dict[str, Any] = {"schema": "judge-v2-1200-vs-512/1", "combos": {}}
    tot_rows = tot_changed = tot_judg = tot_judg_changed = 0
    for layer in ("H4", "H6", "H8", "H9"):
        for sysname in ("rsrs", "mem0"):
            key = f"{layer}/{sysname}"
            new = load(os.path.join(HERE, f"judge-arm-v2-{layer}-{sysname}.json"))
            old = load(os.path.join(HERE, f"judge-arm-v2-{layer}-{sysname}-512tok-legacy.json"))
            if not new or not old:
                print(f"[skip] {key} 缺一批")
                continue
            changed, judg, judg_changed = [], 0, 0
            for q, rn in new.items():
                ro = old.get(q)
                if not ro:
                    changed.append((q, sig(ro), sig(rn)))
                    continue
                pn, po = sig(rn) or [], sig(ro) or []
                for i in range(max(len(pn), len(po))):
                    judg += 1
                    a = pn[i] if i < len(pn) else None
                    b = po[i] if i < len(po) else None
                    if a != b:
                        judg_changed += 1
                if pn != po:
                    changed.append((q, po, pn))
            tot_rows += len(new)
            tot_changed += len(changed)
            tot_judg += judg
            tot_judg_changed += judg_changed

            def abc(rows: Dict[str, Dict[str, Any]], den: str) -> Dict[str, Any]:
                r = an.analyse_combo(layer, sysname, meta_all[layer], {"rows": list(rows.values())}, None)
                return r["abc_v2"][den]

            an_new = abc(new, "A")
            an_old = abc(old, "A")
            fu_new = abc(new, "full")
            fu_old = abc(old, "full")

            def neg(rows: Dict[str, Dict[str, Any]], cls: str) -> Optional[float]:
                qids = [q for q, m in meta_all[layer].items() if m["neg"] == cls]
                if not qids:
                    return None
                fp = sum(1 for q in qids if q in rows and any(p is not None for p in (rows[q].get("positions") or [])))
                return round(fp / len(qids), 6)

            negs = {}
            for cls in an.NEG_CLASSES:
                a, b = neg(new, cls), neg(old, cls)
                if a is not None:
                    negs[cls] = {"1200": a, "512": b}
            out["combos"][key] = {
                "n_rows": len(new), "n_changed_rows": len(changed),
                "n_judgements": judg, "n_changed_judgements": judg_changed,
                "changed_examples": changed[:6],
                "A_甲": {"1200": [an_new["A"]["k"], an_new["A"]["n"], an_new["A"]["point"]],
                         "512": [an_old["A"]["k"], an_old["A"]["n"], an_old["A"]["point"]]},
                "A_full": {"1200": [fu_new["A"]["k"], fu_new["A"]["n"], fu_new["A"]["point"]],
                           "512": [fu_old["A"]["k"], fu_old["A"]["n"], fu_old["A"]["point"]]},
                "B_甲": {"1200": [an_new["B"]["k"], an_new["B"]["n"]], "512": [an_old["B"]["k"], an_old["B"]["n"]]},
                "C_甲": {"1200": an_new["C"]["point"], "512": an_old["C"]["point"]},
                "negative_control": negs,
            }
            c = out["combos"][key]
            print(f"{key}: 题 {len(new)}，位置有变 {len(changed)}，判次变 {judg_changed}/{judg} | "
                  f"A甲 {an_old['A']['k']}/{an_old['A']['n']}→{an_new['A']['k']}/{an_new['A']['n']} | "
                  f"neg {json.dumps(negs, ensure_ascii=False)}")
            for q, po, pn in changed[:3]:
                print(f"    {q}: {po} → {pn}")
    out["totals"] = {"rows": tot_rows, "changed_rows": tot_changed,
                     "judgements": tot_judg, "changed_judgements": tot_judg_changed}
    with open(os.path.join(HERE, "judge-v2-1200-vs-512.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(f"\n合计：题 {tot_rows}，位置有变 {tot_changed}，判次变 {tot_judg_changed}/{tot_judg}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
