#!/usr/bin/env python3
"""T92 · id 臂假阴性重算（文本归一口径）

把 gold_ids 扩展为「title+content 归一后同文本的全部 id 集合」，重算 rsrs/mem0 的
hit@1 / hit@5，与 id 臂原口径对照，报逐层 delta 与受影响题数。

只算不写回：不读也不写任何既有 score 产物，只读 predictions + evalset + dup_report。
"""
from __future__ import annotations

import argparse
import ast
import json
import os
from typing import Any, Dict, List, Optional, Set

AGIMEM = os.environ.get("AGIMEM_HOME", os.path.join(os.path.expanduser("~"), "Documents", "agimem"))   # 可用 AGIMEM_HOME 覆盖
CAMP = os.environ.get("RESPIRE_CAMPAIGN",
                       os.path.join(os.path.expanduser("~"), "Documents", "respire", "respire-benchmark", "results", "campaign-20261111"))
HERE = os.path.dirname(os.path.abspath(__file__))

EVALSETS = {
    "H2": f"{AGIMEM}/dataset/causal_evalset_v2.jsonl",
    "H4": f"{AGIMEM}/tricky/dataset/tricky_evalset.jsonl",
    "H6": f"{AGIMEM}/humanlike2/dataset/h6_evalset.jsonl",
    "H7": f"{AGIMEM}/h7/dataset/h7_evalset.jsonl",
    "H8": f"{AGIMEM}/h8/dataset/h8_evalset.jsonl",
    "H9": f"{AGIMEM}/h9/dataset/h9_evalset.jsonl",
}
PRED = {
    ("H2", "rsrs"): f"{CAMP}/rsrs/h2-predictions.jsonl",
    ("H4", "rsrs"): f"{CAMP}/rsrs/h4-predictions.jsonl",
    ("H6", "rsrs"): f"{CAMP}/rsrs/h6-isolated-predictions.jsonl",
    ("H7", "rsrs"): f"{CAMP}/rsrs/h7-predictions.jsonl",
    ("H8", "rsrs"): f"{CAMP}/rsrs/h8-predictions.jsonl",
    ("H9", "rsrs"): f"{CAMP}/rsrs/h9-predictions.jsonl",
    ("H4", "mem0"): f"{CAMP}/mem0/h4/h4-predictions.jsonl",
    ("H6", "mem0"): f"{CAMP}/mem0/h6/h6-predictions.jsonl",
    ("H7", "mem0"): f"{CAMP}/mem0/h7/h7-predictions.jsonl",
    ("H8", "mem0"): f"{CAMP}/mem0/h8/h8-predictions.jsonl",
    ("H9", "mem0"): f"{CAMP}/mem0/h9/h9-predictions.jsonl",
}


def load_hits(p: str) -> Dict[str, List[str]]:
    out = {}
    for line in open(p, encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        r = json.loads(line)
        h = r.get("hits")
        if isinstance(h, str):
            h = ast.literal_eval(h)
        out[r["qid"]] = [str(x["id"]) if isinstance(x, dict) else str(x) for x in (h or [])]
    return out


def load_gold(layer: str) -> Dict[str, List[str]]:
    out = {}
    for line in open(EVALSETS[layer], encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        r = json.loads(line)
        g = [str(x) for x in (r.get("expect") or [])]
        if not g:
            gx = r.get("gold_expr") or {}
            if gx.get("gold"):
                g = [str(gx["gold"])]
            elif gx.get("entity_ids"):
                g = [str(x) for x in gx["entity_ids"]]
        out[r["qid"]] = g
    return out


def rank_of(ids: List[str], gold: Set[str], k: int = 5) -> Optional[int]:
    for i, x in enumerate(ids[:k]):
        if x in gold:
            return i
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description="T92 文本归一重算")
    ap.add_argument("--dup", default=os.path.join(HERE, "dup_report.json"))
    ap.add_argument("--out", default=os.path.join(HERE, "textnorm_delta.json"))
    args = ap.parse_args()

    dup = json.load(open(args.dup, encoding="utf-8"))["layers"]
    res: Dict[str, Any] = {"schema": "textnorm-delta/1",
                           "rule": "gold 集合扩展为同 (title+content) 归一文本的全部 id；"
                                   "hit@k = 扩展后 gold 集合中任一 id 出现在前 k 位",
                           "layers": {}, "skipped": {}}
    for (layer, system), pred_path in PRED.items():
        if not os.path.exists(pred_path):
            res["skipped"][f"{layer}/{system}"] = "predictions 不存在"
            continue
        hits = load_hits(pred_path)
        gold = load_gold(layer)
        t2i = dup.get(layer, {}).get("text_to_ids") or {}
        id2key = {i: k for k, ids in t2i.items() for i in ids}

        def expand(g: List[str]) -> Set[str]:
            s: Set[str] = set(g)
            for x in g:
                k = id2key.get(x)
                if k:
                    s.update(t2i[k])
            return s

        n = 0
        b1 = b5 = t1 = t5 = 0
        fixed_qids: List[str] = []
        widened = 0
        for qid, h in hits.items():
            g = gold.get(qid) or []
            if not g:
                continue
            n += 1
            gb, gt = set(g), expand(g)
            if gt != gb:
                widened += 1
            rb1, rb5 = rank_of(h, gb), rank_of(h, gb, 5)
            rt1, rt5 = rank_of(h, gt), rank_of(h, gt, 5)
            b1 += rb1 == 0
            b5 += rb5 is not None
            t1 += rt1 == 0
            t5 += rt5 is not None
            if rb5 is None and rt5 is not None:
                fixed_qids.append(qid)

        def pct(k):
            return round(k / n, 6) if n else None

        res["layers"][f"{layer}/{system}"] = {
            "n": n,
            "n_gold_widened": widened,
            "baseline_hit@1": pct(b1), "textnorm_hit@1": pct(t1),
            "delta_hit@1_pp": round((pct(t1) or 0) * 100 - (pct(b1) or 0) * 100, 3),
            "baseline_hit@5": pct(b5), "textnorm_hit@5": pct(t5),
            "delta_hit@5_pp": round((pct(t5) or 0) * 100 - (pct(b5) or 0) * 100, 3),
            "n_false_negative_fixed": len(fixed_qids),
            "fixed_qids": fixed_qids[:40],
        }
        r = res["layers"][f"{layer}/{system}"]
        print(f"{layer}/{system}: n={n} 扩 gold 题={widened} | "
              f"hit@1 {r['baseline_hit@1']} → {r['textnorm_hit@1']} (Δ{r['delta_hit@1_pp']:+}pp) | "
              f"hit@5 {r['baseline_hit@5']} → {r['textnorm_hit@5']} (Δ{r['delta_hit@5_pp']:+}pp) | "
              f"假阴性修复 {len(fixed_qids)} 题")

    res["structurally_zero"] = {
        "H1": "19 条 session 无同文本重复组 → delta 必为 0",
        "H3": "160 条三臂无同文本重复组 → delta 必为 0",
        "H5": "24 条 FACT 无同文本重复组 → delta 必为 0",
        "H2/mem0": "mem0 无 parent 边，H2 记为 NO_PARENT_EDGE，本就不入表",
    }
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    print(f"[out] {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
