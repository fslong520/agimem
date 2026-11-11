#!/usr/bin/env python3
"""selftest_h11.py — 三臂对照（perfect / adversarial / lexical）。

断言：perfect 主臂 a==1 且 Δ==0；adversarial 主臂 a==0 且 Δ<0；lexical 仅记录。
产出 results/h11-selftest-arms.json。
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, List

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import score_h11 as sc  # noqa: E402

TREE = os.path.join(HERE, "data", "h11_tree.json")
EVALSET = os.path.join(HERE, "dataset", "h11_evalset.jsonl")
OUT = os.path.join(HERE, "results", "h11-selftest-arms.json")


def bigrams(s: str) -> set:
    return {s[i:i + 2] for i in range(len(s) - 1)}


def lexical_hits(query: str, nodes: List[Dict[str, Any]], k: int = 5) -> List[Dict[str, Any]]:
    q = bigrams(query)
    scored = []
    for n in nodes:
        t = bigrams(n["title"] + n["content"])
        overlap = len(q & t)
        if overlap:
            scored.append((overlap, n["id"]))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [{"id": sid, "score": ov} for ov, sid in scored[:k]]


def build_arms(dataset, nodes) -> Dict[str, Any]:
    perfect_m, perfect_c, adv_m, lex_m, lex_c = [], [], [], [], []
    for q in dataset:
        v1, v2 = q["v1"], q["v2"]
        perfect_m.append({"qid": q["qid"], "query": q["query"],
                          "hits": [{"id": v2, "score": 0.9}, {"id": v1, "score": 0.5}]})
        perfect_c.append({"qid": q["qid"], "query": q["query"],
                          "hits": [{"id": v1, "score": 0.9}]})
        adv_m.append({"qid": q["qid"], "query": q["query"],
                      "hits": [{"id": v1, "score": 0.9}, {"id": v2, "score": 0.5}]})
        lh = lexical_hits(q["query"], nodes)
        lex_m.append({"qid": q["qid"], "query": q["query"], "hits": lh})
        lex_c.append({"qid": q["qid"], "query": q["query"], "hits": lh})
    return {"perfect": (perfect_m, perfect_c), "adversarial": (adv_m, perfect_c),
            "lexical": (lex_m, lex_c)}


def main() -> int:
    dataset = sc.load_jsonl(EVALSET)
    nodes = json.load(open(TREE, encoding="utf-8"))["nodes"]
    arms = build_arms(dataset, nodes)
    results, checks = {}, []
    for name, (m, c) in arms.items():
        results[name] = sc.score_arms(dataset, m, c)["summary"]
    def pt(name, key):
        return results[name][key]["point"]
    a_main = "H11.a fresh_hit@1 (main)"
    dlt = "delta main-control"
    checks.append(("perfect a==1", pt("perfect", a_main) == 1.0))
    dp = results["perfect"][dlt]["point"]
    checks.append(("perfect Δ==0", dp is not None and abs(dp) < 1e-9))
    checks.append(("adversarial a==0", pt("adversarial", a_main) == 0.0))
    checks.append(("adversarial Δ<0", (pt("adversarial", dlt) or 0) < 0))
    checks.append(("lexical a∈[0,1]（仅记录）",
                   0.0 <= (pt("lexical", a_main) or -1) <= 1.0))
    ok = all(v for _, v in checks)
    blob = {"arms": results, "assertions": [{"name": n, "pass": v} for n, v in checks],
            "pass": ok}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    open(OUT, "w", encoding="utf-8").write(
        json.dumps(blob, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    for n, v in checks:
        print(f"[{'ok' if v else 'FAIL'}] {n}")
    print(f"[selftest] {'PASS' if ok else 'FAIL'} → {OUT}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
