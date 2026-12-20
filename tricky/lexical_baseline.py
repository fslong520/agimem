#!/usr/bin/env python3
"""lexical_baseline.py — H4 纯词面基线（确定性 BM25，字符 bigram，零 LLM、零随机）。

用途：把 H4 每道题按「纯词面检索能否命中 gold」分类，供 score_tricky.py 的
「语义必需子集」补充轴使用（与主分口径完全独立，不改主分）：

  * 词面可达 `lexical`：BM25 字符-bigram 的 top-k 已命中 gold（tg.id_match 同判分口径）；
  * 语义必需 `semantic_required`：词面 top-k 不中 gold，**且**题面与 gold 节点文本的
    字符-bigram 重合度（query 的 bigram 有多少出现在 gold 节点 title+content）< overlap_max；
  * 其余 `lexical_miss_high_overlap`：词面 top-k 不中但题面与 gold 有明显词面重合
    （属「词面有锚点但排序难」，不算纯语义题）。

用法：
    python3 lexical_baseline.py                     # 打印汇总（当前主集，默认 1320 题）
    python3 lexical_baseline.py --json              # 打印逐题 JSON
    python3 lexical_baseline.py --out results/lexical-baseline.json
    python3 lexical_baseline.py --k 1 --overlap-max 0.20
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from collections import Counter
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DATASET = os.path.join(HERE, "dataset", "tricky_evalset.jsonl")
DEFAULT_TREE = os.path.join(HERE, "data", "tricky_tree.json")
DEFAULT_OUT = os.path.join(HERE, "results", "lexical-baseline.json")
DEFAULT_K = 5
OVERLAP_MAX = 0.20
BM25_K1 = 1.2
BM25_B = 0.75

try:
    import tricky_gold as tg
except ImportError:  # 允许从仓库根导入
    sys.path.insert(0, HERE)
    import tricky_gold as tg


def _norm(text: str) -> str:
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", text or "").lower()


def bigrams(text: str) -> List[str]:
    t = _norm(text)
    if len(t) < 2:
        return [t] if t else []
    return [t[i:i + 2] for i in range(len(t) - 1)]


def node_text(n: Dict[str, Any]) -> str:
    return (n.get("title") or "") + "\n" + (n.get("content") or "")


class Bm25Index:
    def __init__(self, nodes: List[Dict[str, Any]], k1: float = BM25_K1, b: float = BM25_B):
        self.k1, self.b = k1, b
        self.ids = [n["id"] for n in nodes]
        self.docs: List[Counter] = []
        self.lens: List[int] = []
        df: Counter = Counter()
        for n in nodes:
            toks = bigrams(node_text(n))
            tf = Counter(toks)
            self.docs.append(tf)
            self.lens.append(len(toks))
            df.update(tf.keys())
        self.n = len(nodes)
        self.avgdl = (sum(self.lens) / self.n) if self.n else 0.0
        self.idf = {t: math.log(1 + (self.n - c + 0.5) / (c + 0.5)) for t, c in df.items()}

    def rank(self, query: str) -> List[Dict[str, Any]]:
        qtf = Counter(bigrams(query))
        scored = []
        for i, tf in enumerate(self.docs):
            dl = self.lens[i] or 1
            s = 0.0
            for t in qtf:
                f = tf.get(t, 0)
                if not f:
                    continue
                s += self.idf.get(t, 0.0) * (f * (self.k1 + 1)) / (f + self.k1 * (1 - self.b + self.b * dl / self.avgdl))
            if s > 0:
                scored.append((s, self.ids[i]))
        scored.sort(key=lambda x: (-x[0], x[1]))
        return [{"id": nid, "score": round(s, 6)} for s, nid in scored]


def _first_gold_rank(ids: List[str], expect: List[str]) -> Optional[int]:
    for i, rid in enumerate(ids):
        if any(tg.id_match(rid, e) for e in expect):
            return i
    return None


def gold_overlap(query: str, expect: List[str], by_id: Dict[str, Dict[str, Any]]) -> float:
    """query 的字符-bigram 有多大比例出现在任一 gold 节点文本里（取最大）。"""
    q = set(bigrams(query))
    if not q:
        return 0.0
    best = 0.0
    for gid in expect:
        n = by_id.get(gid)
        if n is None:
            continue
        best = max(best, len(q & set(bigrams(node_text(n)))) / len(q))
    return best


def classify(dataset: List[Dict[str, Any]], tree: Dict[str, Any],
             k: int = DEFAULT_K, overlap_max: float = OVERLAP_MAX) -> Dict[str, Any]:
    nodes = tree.get("nodes") or []
    by_id = {n["id"]: n for n in nodes}
    idx = Bm25Index(nodes)
    per_question: List[Dict[str, Any]] = []
    for q in dataset:
        ranking = idx.rank(q["query"])
        ids = [r["id"] for r in ranking]
        expect = q.get("expect", [])
        rank = _first_gold_rank(ids, expect)
        hit_k = rank is not None and rank < k
        hit_1 = rank == 0
        overlap = gold_overlap(q["query"], expect, by_id)
        if hit_k:
            cat = "lexical"
        elif overlap < overlap_max:
            cat = "semantic_required"
        else:
            cat = "lexical_miss_high_overlap"
        per_question.append({
            "qid": q["qid"], "type": q["type"], "scenario": q.get("scenario"),
            "gold": list(expect), "lexical_rank": rank,
            "lexical_hit_at_k": hit_k, "lexical_hit_at_1": hit_1,
            "gold_overlap": round(overlap, 4), "category": cat,
            "top_k": ids[:k],
        })
    return summarize(per_question, k, overlap_max)


def summarize(per_question: List[Dict[str, Any]], k: int, overlap_max: float) -> Dict[str, Any]:
    n = len(per_question)
    cats = Counter(p["category"] for p in per_question)
    types = sorted({p["type"] for p in per_question})
    per_type = {}
    for t in types:
        rs = [p for p in per_question if p["type"] == t]
        per_type[t] = {
            "n": len(rs),
            "lexical_hit_at_k": sum(1 for r in rs if r["lexical_hit_at_k"]),
            "lexical_hit_at_1": sum(1 for r in rs if r["lexical_hit_at_1"]),
            "semantic_required": sum(1 for r in rs if r["category"] == "semantic_required"),
            "lexical_miss_high_overlap": sum(1 for r in rs if r["category"] == "lexical_miss_high_overlap"),
        }
    return {
        "baseline": "bm25-char-bigram", "k1": BM25_K1, "b": BM25_B,
        "params": {"k": k, "overlap_max": overlap_max},
        "n": n,
        "counts": {
            "lexical_hit_at_k": sum(1 for p in per_question if p["lexical_hit_at_k"]),
            "lexical_hit_at_1": sum(1 for p in per_question if p["lexical_hit_at_1"]),
            "lexical_miss": sum(1 for p in per_question if not p["lexical_hit_at_k"]),
            "semantic_required": cats.get("semantic_required", 0),
            "lexical_miss_high_overlap": cats.get("lexical_miss_high_overlap", 0),
        },
        "rates": {
            "lexical_hit_at_k": (sum(1 for p in per_question if p["lexical_hit_at_k"]) / n) if n else 0.0,
            "semantic_required": (cats.get("semantic_required", 0) / n) if n else 0.0,
        },
        "semantic_required_qids": [p["qid"] for p in per_question if p["category"] == "semantic_required"],
        "lexical_qids": [p["qid"] for p in per_question if p["category"] == "lexical"],
        "per_type": per_type,
        "per_question": per_question,
    }


def load_jsonl(path: str) -> List[Dict[str, Any]]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def main() -> int:
    ap = argparse.ArgumentParser(description="H4 纯词面基线（BM25 字符 bigram）逐题分类")
    ap.add_argument("--dataset", default=DEFAULT_DATASET)
    ap.add_argument("--tree", default=DEFAULT_TREE)
    ap.add_argument("--k", type=int, default=DEFAULT_K)
    ap.add_argument("--overlap-max", type=float, default=OVERLAP_MAX)
    ap.add_argument("--json", action="store_true", help="stdout 打印逐题 JSON")
    ap.add_argument("--out", default=None, help=f"写汇总 JSON（缺省 {DEFAULT_OUT} 仅在显式给出时写）")
    args = ap.parse_args()
    tree = tg.load_tree(args.tree)
    dataset = load_jsonl(args.dataset)
    res = classify(dataset, tree, k=args.k, overlap_max=args.overlap_max)
    if args.out:
        os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=2)
            f.write("\n")
        print(f"[lexical] 写出 {args.out}", file=sys.stderr)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        c = res["counts"]
        print(f"== H4 纯词面基线 BM25(char bigram) k={res['params']['k']} overlap_max={res['params']['overlap_max']} ==")
        print(f"n={res['n']}  词面可达(top-k 中 gold)={c['lexical_hit_at_k']}  词面 top1 中 gold={c['lexical_hit_at_1']}  "
              f"词面不可达={c['lexical_miss']}  其中语义必需(低重合)={c['semantic_required']}  "
              f"词面不可达但高重合={c['lexical_miss_high_overlap']}")
        print("语义必需 qids:" + (",".join(res["semantic_required_qids"]) or "（无）"))
        for t, v in res["per_type"].items():
            print(f"  {t}: n={v['n']} lexical@{res['params']['k']}={v['lexical_hit_at_k']} "
                  f"semantic_required={v['semantic_required']} miss_high_overlap={v['lexical_miss_high_overlap']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
