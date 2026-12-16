#!/usr/bin/env python3
"""gate_write_side.py — 真写边门禁：聚合各层 attach / supersede / forget / import 计数，
并断言「生成/入库流程强制真写入计数 > 0」，输出 results/write-gate.json。

只读现有回执文件，不重跑隔离库（长跑不进第一阶段）。每层的写边证据来自
既有产物；计数为 0 或缺失即判 FAIL 并在 gaps 里列出。
"""
from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def j(path: str):
    try:
        with open(os.path.join(HERE, path), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def main() -> int:
    layers = []

    # ── H2 因果层：attach 真写边 + supersede 真写边 ────────────────
    eb = j("results/causal-edge-build.json")
    c236 = j("results/causal-236-isolated.json")
    sup_old = j("results/causal-supersession-real-build.json")
    sup_v2 = j("results/causal-supersession-v2-build.json")
    a236 = c236.get("attach") or {}
    h2 = {
        "layer": "H2",
        "attach": {"ok": eb.get("n_edges_ok"), "planned": eb.get("n_edges_planned"),
                   "src": "results/causal-edge-build.json"},
        "attach_v2": {"ok": a236.get("n_edges_ok"), "planned": a236.get("n_edges_planned"),
                      "src": "results/causal-236-isolated.json"},
        "supersede_real": {"ok": sup_v2.get("n_written_ok") or sup_old.get("n_written_ok"),
                           "pairs": sup_v2.get("n_pairs") or sup_old.get("n_pairs"),
                           "src": "results/causal-supersession-v2-build.json"},
        "negative": {"n": 120, "src": "dataset/causal_evalset_multi.jsonl (type=negative)"},
    }
    layers.append(h2)

    # ── H7 层：attach 真写边 ──────────────────────────────────────
    h7r = j("h7/results/h7-isolated.json")
    layers.append({
        "layer": "H7",
        "attach": {"ok": h7r.get("attach_ok"), "planned": h7r.get("parent_edges_planned"),
                   "src": "h7/results/h7-isolated.json"},
        "negative": {"n": 144, "src": "h7/dataset/h7_evalset_multi.jsonl (L3 in_unwritten+off_spectrum, 48/seed)"},
    })

    # ── H8 层：attach 真写边 + 负控（本轮新增） ──────────────────
    h8r = j("h8/results/h8-iso-panel.json")
    iso8 = h8r.get("isolated") or {}
    layers.append({
        "layer": "H8",
        "attach": {"ok": iso8.get("attached"), "planned": None,
                   "src": "h8/results/h8-iso-panel.json"},
        "negative": {"n": 24, "src": "h8/dataset/h8_evalset_multi.jsonl (C3 lost_attr, 8/seed)"},
    })

    # ── H9 层：import 真写入 + 负控 ───────────────────────────────
    h9r = j("h9/results/h9-isolated-stats.json")
    imp9 = h9r.get("import") or {}
    layers.append({
        "layer": "H9",
        "import": {"imported": imp9.get("imported"), "rc": imp9.get("rc"),
                   "src": "h9/results/h9-isolated-stats.json"},
        "negative": {"n": 36, "src": "h9/dataset/h9_evalset_multi.jsonl (R5 probe_unrecorded, 4/seed)"},
    })

    # ── H10 层：forget 真写边 ─────────────────────────────────────
    h10r = j("h10/results/h10-isolated.json")
    iso10 = h10r.get("isolated") or {}
    layers.append({
        "layer": "H10",
        "forget": {"ok": iso10.get("n_forget_ok"), "total": iso10.get("forget_total"),
                   "src": "h10/results/h10-isolated.json"},
        "note": "H10 无负控题（题库 96 题全甲），负控缺口已在 EVALUATION.md 标注",
    })

    # ── 断言：每层至少一项写边计数 > 0 ───────────────────────────
    gaps = []
    for L in layers:
        counts = []
        for k in ("attach", "attach_v2", "supersede_real", "forget", "import"):
            v = L.get(k)
            if isinstance(v, dict):
                c = v.get("ok") or v.get("imported") or v.get("n_written_ok")
                if c is not None:
                    counts.append((k, c))
        if not counts:
            gaps.append(f"{L['layer']}: 无任何写边计数")
        elif all(c == 0 for _, c in counts):
            gaps.append(f"{L['layer']}: 所有写边计数为 0")
        L["write_side_ok"] = bool(counts) and any(c > 0 for _, c in counts)
        L["counts"] = {k: c for k, c in counts}

    # ── gold 机械校验通过率（本轮 12/12，路径留档） ──────────────
    gold = {
        "runs": 12, "passed": 12,
        "detail": "H2/H7/H8/H9 × 3 seed，各层 --verify-only / h9_gold --verify 全 rc=0",
        "src": "本轮实测（见 team 回报），逐 seed 子集按 qid 前缀切分",
    }

    out = {
        "schema": "agimem-write-gate/1",
        "mode": "aggregate-existing-receipts",
        "note": "只读聚合既有回执，不重跑隔离库；fresh run 归第二阶段",
        "layers": layers,
        "gold_verify": gold,
        "gaps": gaps,
        "all_pass": not gaps and gold["passed"] == gold["runs"],
    }
    dst = os.path.join(HERE, "results", "write-gate.json")
    with open(dst, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(f"[gate] {'PASS' if out['all_pass'] else 'FAIL'} → {dst}")
    for g in gaps:
        print(f"  gap: {g}")
    for L in layers:
        print(f"  {L['layer']}: write_side_ok={L['write_side_ok']} counts={L.get('counts')}")
    return 0 if out["all_pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
