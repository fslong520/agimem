#!/usr/bin/env python3
"""h11_gold.py — H11 新鲜度的机械 gold 推导与判分（零 LLM）。

- gold 机械推导：role=v2 节点（tree 里 supersedes 必指配对 v1），verify_gold 重推对账。
- evaluate_expr 吃 hits（合成 id），返回 v2/v1 名次；对照臂 gold 视作 v1（单版本事实召回）。
- H11.b：读侧暴露 supersession 字段 → 覆盖率；无字段 → null + NO_VERSION_FIELD（F8，不记 0）。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

TYPES = ["FRESH"]


def rank_of(syn_id: str, hits: List[Dict[str, Any]]) -> Optional[int]:
    for i, h in enumerate(hits, 1):
        hid = h.get("id", "")
        if hid == syn_id or hid.startswith(syn_id) or syn_id.startswith(hid):
            return i
    return None


def evaluate_expr(expr: Dict[str, Any], hits: List[Dict[str, Any]]) -> Dict[str, Any]:
    v1, v2 = expr["v1"], expr["v2"]
    r2, r1 = rank_of(v2, hits), rank_of(v1, hits)
    top = (hits[0].get("id") if hits else None)
    return {
        "rank_v2": r2, "rank_v1": r1, "top": top,
        "hit_at_1": r2 == 1,              # 主臂判据（甲·可命中 gold=v2）
        "fact_at_1": top == v1,           # 对照臂判据（单版本事实召回）/ 主臂 stale_crown
        "stale_crown": top == v1,
        "miss": r2 is None and r1 is None,
    }


def verify_gold(dataset: List[Dict[str, Any]],
                nodes: Dict[str, Dict[str, Any]]) -> List[str]:
    errs = []
    for r in dataset:
        expr = r.get("gold_expr") or {}
        v1, v2 = nodes.get(expr.get("v1")), nodes.get(expr.get("v2"))
        if not v1 or not v2:
            errs.append(f"{r['qid']}: v1/v2 节点缺失")
            continue
        if v1.get("role") != "v1" or v2.get("role") != "v2":
            errs.append(f"{r['qid']}: 角色错")
        if v2.get("supersedes") != v1.get("id"):
            errs.append(f"{r['qid']}: supersede 边错")
        if v1.get("content") == v2.get("content"):
            errs.append(f"{r['qid']}: 改文红线（同文）")
        if r.get("gold") != [v2.get("id")]:
            errs.append(f"{r['qid']}: gold != [v2]")
        if expr.get("v1_pct") == expr.get("v2_pct"):
            errs.append(f"{r['qid']}: 新旧值相同")
    return errs
