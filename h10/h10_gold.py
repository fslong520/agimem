#!/usr/bin/env python3
"""h10_gold.py — H10 期望原因码的机械推导与判分（零 LLM）。

期望原因由**节点角色**推导，无任何人工标注：
  target 无节点            → absent
  role=g2_pending          → pending
  role=dense               → truncated
  role=a_deleted           → deleted

判分吃 collect 落盘的**响应快照**（不是 id 命中——本层全部乙·负控）：
  empty           : 空结果（status=skip 或 count=0）
  reason          : 原因码（partial[].reason > reason > summary.reason > errors→error；skip/count=0 不算）
  correct(逐题)   = reason == expected 且 (empty 或 expected==truncated)
  coverage(层)    = 带原因码的空结果数 / 空结果总数
  A/B 可区分(对)  = reason(A) 非空 且 reason(B) 非空 且两者不同
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

TYPES = ["G1", "G2", "G3", "A", "B"]
CAUSES = ["absent", "pending", "truncated", "deleted"]
REASON_SOURCES = ("partial", "reason", "summary.reason", "errors")


def derive_expected(target: str, nodes: Dict[str, Dict[str, Any]]) -> Optional[str]:
    n = nodes.get(target)
    if n is None:
        return "absent"
    return {"dense": "truncated", "a_deleted": "deleted",
            "g2_pending": "pending"}.get(n.get("role"))


def extract_reason(resp: Dict[str, Any]):
    """按固定优先级抽原因码；返回 (code|None, source|None)。"""
    if not isinstance(resp, dict):
        return None, None
    part = resp.get("partial")
    if isinstance(part, list) and part:
        rs = [p.get("reason") for p in part if isinstance(p, dict) and p.get("reason")]
        if rs:
            return "+".join(sorted(set(rs))), "partial"
    if resp.get("reason"):
        return str(resp["reason"]), "reason"
    summ = resp.get("summary") or {}
    if isinstance(summ, dict) and summ.get("reason"):
        return str(summ["reason"]), "summary.reason"
    if resp.get("errors"):
        return "error", "errors"
    return None, None


def is_empty(resp: Dict[str, Any]) -> bool:
    summ = resp.get("summary") or {}
    if resp.get("status") == "skip":
        return True
    cnt = summ.get("count") if isinstance(summ, dict) else None
    if cnt is None:
        cnt = resp.get("count")
    if cnt is not None:
        return int(cnt) == 0
    det = resp.get("details")
    return not (isinstance(det, list) and det)


def evaluate_expr(expr: Dict[str, Any], resp: Dict[str, Any],
                  nodes: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """判一条响应快照。返回逐题二值 + 过程字段。"""
    expected = expr.get("expected") or derive_expected(expr.get("target", ""), nodes)
    empty = is_empty(resp)
    reason, src = extract_reason(resp)
    # truncated 组不要求空（limit=1 下返回 1 条是常态）；其余三组必须空且码对
    ok = (reason == expected) and (empty or expected == "truncated")
    return {
        "expected": expected,
        "empty": empty,
        "reason": reason,
        "reason_src": src,
        "correct": bool(ok),
    }


def verify_gold(dataset: List[Dict[str, Any]],
                nodes: Dict[str, Dict[str, Any]]) -> List[str]:
    """重跑推导与落盘 gold_expr 比对；返回不一致清单。"""
    errs = []
    for r in dataset:
        expr = r.get("gold_expr") or {}
        derived = derive_expected(r.get("target", ""), nodes)
        if expr.get("kind") != "cause":
            errs.append(f"{r['qid']}: kind != cause")
        if expr.get("expected") != derived:
            errs.append(f"{r['qid']}: expected {expr.get('expected')} != derived {derived}")
        if r.get("gold"):
            errs.append(f"{r['qid']}: 负控题不得带 gold 命中集")
    return errs
