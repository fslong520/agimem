#!/usr/bin/env python3
"""960 子集配对检验（McNemar 精确二项 + bootstrap CI），单元口径同官方 A。只读。

配对方向为 A → B；b = A 过而 B 不过，c = B 过而 A 不过。仅读 results 下两份 score。
"""
import json
import math
import os
import random
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
RES = os.path.join(HERE, "results")
random.seed(11)
PAIRED_MAIN = {"G4"}
PAIRED_COMP = {"G1", "G3", "G4", "G7"}
TYPES = ["G1", "G2", "G3", "G4", "G5", "G6"]


def load_units(path):
    with open(os.path.join(RES, path), encoding="utf-8") as fh:
        s = json.load(fh)
    by_t = defaultdict(list)
    for r in s["rows"]:
        by_t[r["type"]].append(r)
    units = {}
    for t, rs in by_t.items():
        main = [r for r in rs if not r["companion"]]
        comp = [r for r in rs if r["companion"]]
        out = []
        if t in PAIRED_MAIN:
            g = defaultdict(list)
            for r in main:
                g[r["case"]].append(r)
            out += [int(all(x["passed"] for x in v)) for v in g.values()]
        else:
            out += [int(bool(r["passed"])) for r in main]
        if t in PAIRED_COMP:
            g = defaultdict(list)
            for r in comp:
                g[r["case"]].append(r)
            out += [int(all(x["passed"] for x in v)) for v in g.values()]
        else:
            out += [int(bool(r["passed"])) for r in comp]
        units[t] = out
    return units


def exact_p(b, c):
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n)


def boot(d, n=4000):
    m = len(d)
    v = sorted(sum(d[random.randrange(m)] for _ in range(m)) / m for _ in range(n))
    return v[int(.025 * n)], v[int(.975 * n)]


PAIRS = [
    ("gr-subset960-mem0-score.json", "gr-mem0-gov-score.json", "mem0 暴力 → mem0+LLM 治理"),
    ("gr-subset960-gateoff-score.json", "gr-subset960-llm-arm-score.json", "respire3 暴力（gate-off） → L1 LLM 治理"),
    ("gr-subset960-http-default-bg683-score.json", "gr-subset960-compliant-bg683-score.json", "默认+679 暴力 → 机械合规+679"),
]

for a, b, name in PAIRS:
    ua, ub = load_units(a), load_units(b)
    print(f"**{name}**")
    print("| 单元 | 对照A k/n | 对照B k/n | Δ | b | c | McNemar p | bootstrap 95% CI |")
    print("|---|---|---|---|---|---|---|---|")
    alld = []
    for t in TYPES:
        x, y = ua[t], ub[t]
        bb = sum(1 for i in range(len(x)) if x[i] and not y[i])
        cc = sum(1 for i in range(len(x)) if y[i] and not x[i])
        d = [y[i] - x[i] for i in range(len(x))]
        alld += d
        lo, hi = boot(d)
        print(f"| {t} | {sum(x)}/{len(x)} | {sum(y)}/{len(y)} | {(sum(y)-sum(x))/len(x):+.3f} | {bb} | {cc} | {exact_p(bb,cc):.4g} | [{lo:+.3f},{hi:+.3f}] |")
    bb = sum(1 for v in alld if v == -1)
    cc = sum(1 for v in alld if v == 1)
    lo, hi = boot(alld, 8000)
    A = sum(sum(ua[t]) for t in TYPES)
    B = sum(sum(ub[t]) for t in TYPES)
    N = sum(len(ua[t]) for t in TYPES)
    print(f"| 合计（等权按单元） | {A}/{N} | {B}/{N} | {sum(alld)/len(alld):+.3f} | {bb} | {cc} | {exact_p(bb,cc):.3g} | [{lo:+.3f},{hi:+.3f}] |")
    print()
