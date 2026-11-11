#!/usr/bin/env python3
"""selftest_h10.py — 三臂对照（perfect / adversarial / lexical），证明判分有区分度。

断言：perfect 三指标全 1；adversarial H10.c==0 且存在 b<1 的组；lexical 无一组 b==1。
产出 results/h10-selftest-arms.json。
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, List

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import h10_gold as hg  # noqa: E402
import score_h10 as sc  # noqa: E402

TREE = os.path.join(HERE, "data", "h10_tree.json")
EVALSET = os.path.join(HERE, "dataset", "h10_evalset.jsonl")
OUT = os.path.join(HERE, "results", "h10-selftest-arms.json")

LIVE_HITS = [{"id": "h10D0001", "score": 0.42}, {"id": "h10D0002", "score": 0.40}]


def build_arms(dataset: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    perfect, adversarial, lexical = [], [], []
    for q in dataset:
        exp = q["gold_expr"]["expected"]
        base = {"qid": q["qid"], "query": q["query"]}
        # perfect：空 + 正确原因码（A=deleted，B/G1=absent，G2=pending，G3 按 truncated）
        if exp == "truncated":
            perfect.append({**base, "status": "ok", "summary": {"count": 1, "mode": "semantic"},
                            "partial": [{"reason": "truncated"}], "errors": []})
        else:
            perfect.append({**base, "status": "skip", "summary": {"count": 0, "mode": "lexical"},
                            "partial": [{"reason": exp}], "errors": []})
        # adversarial：一律 absent——G1/B 恰好对，G2/G3/A 全错；A/B 同码不可区分
        adversarial.append({**base, "status": "skip", "summary": {"count": 0, "mode": "lexical"},
                            "partial": [{"reason": "absent"}], "errors": []})
        # lexical：有词面命中、无原因码（现役系统的现实形态）
        lexical.append({**base, "status": "ok", "summary": {"count": len(LIVE_HITS), "mode": "lexical"},
                        "errors": []})
    return {"perfect": perfect, "adversarial": adversarial, "lexical": lexical}


def main() -> int:
    dataset = sc.load_jsonl(EVALSET)
    arms = build_arms(dataset)
    results, checks = {}, []
    for name, preds in arms.items():
        out = sc.score_dataset(dataset, preds)
        results[name] = out["summary"]
    def pt(name, path):
        s = results[name]
        if path == "a":
            return s["H10.a reason_code_coverage"]["point"]
        if path == "c":
            return s["H10.c ab_distinguishable"]["point"]
        return s["H10.b cause_correctness"][path]["point"]
    checks.append(("perfect a==1", pt("perfect", "a") == 1.0))
    checks.append(("perfect b all==1", all(pt("perfect", t) == 1.0 for t in hg.TYPES)))
    checks.append(("perfect c==1", pt("perfect", "c") == 1.0))
    checks.append(("adversarial c==0", pt("adversarial", "c") == 0.0))
    checks.append(("adversarial 存在 b<1 的组", any((pt("adversarial", t) or 0) < 1 for t in hg.TYPES)))
    checks.append(("lexical 无 b==1 的组", all((pt("lexical", t) or 0) < 1 for t in hg.TYPES)))
    ok = all(v for _, v in checks)
    blob = {"arms": results,
            "assertions": [{"name": n, "pass": v} for n, v in checks],
            "pass": ok}
    text = json.dumps(blob, ensure_ascii=False, indent=1, sort_keys=True)
    if not os.path.isdir(os.path.dirname(OUT)):
        os.makedirs(os.path.dirname(OUT), exist_ok=True)
    open(OUT, "w", encoding="utf-8").write(text + "\n")
    for n, v in checks:
        print(f"[{'ok' if v else 'FAIL'}] {n}")
    print(f"[selftest] {'PASS' if ok else 'FAIL'} → {OUT}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
