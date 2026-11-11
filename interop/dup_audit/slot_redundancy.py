#!/usr/bin/env python3
"""T95 · 槽位冗余审计（top-k 内归一文本去重后的有效证据条数 k_eff）

背景：T92/T93 已证题库存在同文本不同 id 的重复节点，致 id 臂假阴性。第二个后果是
**同一文本的多份副本同时占 top-k 槽位**——top-5 的「5 个槽」不等于「5 条不同证据」。

本脚本只读 predictions + evalset + dup_report，统计：
  1. 逐题 k_eff（top-5 内归一文本去重后的条数）、每层平均 k_eff / k_eff<5 占比 / 分布
  2. 影响评估：gold（textnorm 扩展后）未命中 ∧ k_eff<5 的题数；并单列
     「gold 未命中 ∧ k_eff<5 ∧ gold 在 rank5–rank9（紧邻 top-5 之外）」——这是
     去重后最可能翻正的边缘集，也是 hit@5 被重复结构影响的近似上界
  3. 去重成本：各层删节点数 = 落在重复组内的节点数 − 重复组数（每组留 1 条）

只算不写回：不读也不写任何既有 score；不改题库；不重跑检索。
"""
from __future__ import annotations

import json
import os
import sys
from collections import Counter
from typing import Any, Dict, List

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import recompute_by_text as R  # noqa: E402  复用 EVALSETS / PRED / load_hits / load_gold / rank_of

OUT = os.path.join(HERE, "slot_redundancy.json")
K = 5


def dist_counter(c: Counter) -> Dict[str, int]:
    return {str(k): c[k] for k in sorted(c)}


def main() -> int:
    dup = json.load(open(os.path.join(HERE, "dup_report.json"), encoding="utf-8"))["layers"]
    res: Dict[str, Any] = {
        "schema": "slot-redundancy/1",
        "rule": (f"k_eff = top-{K} 命中 id 按 (title+content) 归一文本去重后的条数；"
                 "同文本多副本共占槽位即 k_eff < k；gold 判定用 T93 的 textnorm 扩展口径"),
        "k": K,
        "layers": {},
        "skipped": {},
        "dedup_cost": {},
    }

    for (layer, system), pred_path in R.PRED.items():
        if not os.path.exists(pred_path):
            res["skipped"][f"{layer}/{system}"] = "predictions 不存在"
            continue
        hits = R.load_hits(pred_path)
        gold = R.load_gold(layer)
        id2key = dup.get(layer, {}).get("id_to_text_key") or {}
        t2i = dup.get(layer, {}).get("text_to_ids") or {}

        def expand(g: List[str]) -> set:
            s = set(g)
            for x in g:
                key = id2key.get(x)
                if key:
                    s.update(t2i.get(key) or [])
            return s

        n = 0
        sum_k = sum_keff = 0
        n_keff_lt_k = 0
        dist = Counter()
        n_hit5_tn = 0
        miss_and_redundant = 0
        edge_5_9 = 0
        gold_multi_slot = 0
        rep_key_dist: Dict[str, int] = {}
        detail_miss: List[Dict[str, Any]] = []
        detail_edge: List[Dict[str, Any]] = []

        for qid, h in hits.items():
            g = gold.get(qid) or []
            if not g:
                continue
            n += 1
            hs = h[:K]
            keys = [id2key.get(x, "id:" + x) for x in hs]
            k = len(hs)
            k_eff = len(set(keys))
            sum_k += k
            sum_keff += k_eff
            dist[k_eff] += 1
            if k_eff < k:
                n_keff_lt_k += 1

            gx = expand(g)
            r5 = R.rank_of(h, gx, K)
            hit5 = r5 is not None
            n_hit5_tn += hit5

            # 重复键（同一文本多副本同占槽）且该文本属于 gold 文本集合
            gold_keys = {id2key.get(x, "id:" + x) for x in gx}
            rep = [kk for kk, c in Counter(keys).items() if c >= 2]
            if rep and any(kk in gold_keys for kk in rep):
                gold_multi_slot += 1
            if rep:
                for kk in rep:
                    rep_key_dist[kk] = rep_key_dist.get(kk, 0) + 1

            if (not hit5) and k_eff < k:
                miss_and_redundant += 1
                detail_miss.append({"qid": qid, "k": k, "k_eff": k_eff,
                                    "hit_keys": keys})
                # gold 是否紧邻 top-5 之外（rank 5..9），去重后最可能翻正
                deep = R.rank_of(h, gx, K + 5)
                if deep is not None and deep >= K:
                    edge_5_9 += 1
                    detail_edge.append({"qid": qid, "k_eff": k_eff, "gold_rank": deep})

        def pct(x):
            return round(x / n, 6) if n else None

        res["layers"][f"{layer}/{system}"] = {
            "n": n,
            "mean_k_echo": round(sum_k / n, 4) if n else None,
            "mean_k_eff": round(sum_keff / n, 4) if n else None,
            "mean_slots_wasted": round((sum_k - sum_keff) / n, 4) if n else None,
            "pct_k_eff_lt_k": pct(n_keff_lt_k),
            "n_k_eff_lt_k": n_keff_lt_k,
            "k_eff_dist": dist_counter(dist),
            "textnorm_hit@5": pct(n_hit5_tn),
            "n_q_repeat_key_in_gold": gold_multi_slot,
            "repeat_key_occurrences": dict(sorted(rep_key_dist.items(), key=lambda kv: -kv[1])[:10]),
            "impact": {
                "n_gold_miss_and_k_eff_lt_k": miss_and_redundant,
                "pct_gold_miss_and_k_eff_lt_k": pct(miss_and_redundant),
                "n_gold_miss_and_redundant_edge_rank5_9": edge_5_9,
                "miss_qids": detail_miss[:30],
                "edge_qids": detail_edge[:30],
            },
        }
        r = res["layers"][f"{layer}/{system}"]
        print(f"{layer}/{system}: n={n} k_eff 均值 {r['mean_k_eff']}（槽位 {r['mean_k_echo']}）"
              f" | k_eff<{K} 占 {r['pct_k_eff_lt_k']} ({n_keff_lt_k}/{n})"
              f" | 分布 {dict(sorted(dist.items()))}"
              f" | textnorm hit@5 {r['textnorm_hit@5']}"
              f" | gold 未命中∧冗余 {miss_and_redundant}，其中 gold 在 rank5-9 边缘 {edge_5_9}"
              f" | gold 自身多槽命中 {gold_multi_slot}")

    for layer, v in dup.items():
        groups = v.get("n_dup_groups") or 0
        in_groups = v.get("n_nodes_in_dup_groups") or 0
        res["dedup_cost"][layer] = {
            "n_nodes": v.get("n_nodes"),
            "n_unique_texts": v.get("n_unique_texts"),
            "n_dup_groups": groups,
            "n_nodes_in_dup_groups": in_groups,
            "nodes_to_delete": max(0, in_groups - groups),
            "dup_rate_nodes": v.get("dup_rate_nodes"),
        }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    print(f"[out] {OUT}")
    print("去重成本：", {k: v["nodes_to_delete"] for k, v in res["dedup_cost"].items()})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
