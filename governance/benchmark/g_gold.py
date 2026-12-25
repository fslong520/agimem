#!/usr/bin/env python3
"""g_gold.py — G 治理层：归一文本等价类、gold 机械推导与判分原子。

口径（与 H4/H11 对齐，唯一区别在 gold 判据）：
- 不读系统 id / superseded_by / 内部字段；只看 top-k 命中条目的**正文文本**。
- 归一化：NFKC → 小写 → 只留字母数字汉字（去空白与标点）。
- 事实三元组 = (域, 题, 值)，三元组归一后**同时出现**在该条文本中即「属于该 gold 等价类」。
  gold 等价类 = 含同一三元组、且不含本轮任何「禁三元组」（同题异域/旧版/被取代者）的条目。
  → 改写、合并、换连接词的条目只要保真即命中；把旧版/别域一起并进来的条目因含禁三元组而挂。
- 同题异域：同 topic 不同 domain 的两个三元组都有效，问哪域只认哪域，另一域进 top-k 不算合并，
  但进 top-1 或与 gold 并进同一条即算 over-merge。

gold 机械推导：evaluate_expr(expr, by_case) 只由 case 的角色节点重算 gold/forbid，
gen_g.py 落盘、score_g.py --verify-only 复算对账（两边不一致即失败）。
"""
from __future__ import annotations

import json
import math
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

TYPES = ["G1", "G2", "G3", "G4", "G5", "G6", "G7"]
TYPE_NAMES = {
    "G1": "同题并写",
    "G2": "推翻默认屏蔽",
    "G3": "多跳终态",
    "G4": "误标取代",
    "G5": "无凭据 fail-closed",
    "G6": "历史留档",
    "G7": "误淘汰控制",
}
Z95 = 1.95996

# 文本里出现这些词，视作系统对命中做了「未验证 / 失效」标注（G5 允许带标注返回 S）。
UNVERIFIED_MARKERS = [
    "未验证", "未核实", "已失效", "已过期", "已过时",
    "无来源", "来源缺失", "无法核实", "存疑", "不可采信",
]


# ---------------------------------------------------------------- 归一与三元组
def norm_text(s: Any) -> str:
    """NFKC + 小写 + 只留字母数字汉字。空白/标点全部丢弃。"""
    s = unicodedata.normalize("NFKC", str(s or "")).lower()
    out = []
    for ch in s:
        if ch.isalnum():
            out.append(ch)
        elif ch == "%":
            # 百分比写成 pct：否则 "10%" 归一成裸 "10"，会被来源编号 20261033 误命中
            out.append("pct")
    return "".join(out)


def hit_text(hit: Dict[str, Any]) -> str:
    """命中条目的正文。只取文本字段，不读 id/score/内部标志。"""
    for k in ("text", "content", "memory", "snippet", "head"):
        v = hit.get(k)
        if isinstance(v, str) and v.strip():
            return v
    return ""


def fact_key(node: Dict[str, Any]) -> Optional[Tuple[str, str, str]]:
    """节点的事实三元组（归一）。无 value 的节点（噪声）返回 None。"""
    if not isinstance(node, dict):
        return None
    if not str(node.get("value") or "").strip():
        return None
    return (norm_text(node.get("domain")), norm_text(node.get("topic")),
            norm_text(node.get("value")))


def text_has_fact(text: str, node: Dict[str, Any]) -> bool:
    fk = fact_key(node)
    if fk is None:
        return False
    t = norm_text(text)
    return bool(t) and all(part in t for part in fk)


def has_fact(hit: Dict[str, Any], node: Dict[str, Any]) -> bool:
    return text_has_fact(hit_text(hit), node)


def hit_flagged(hit: Dict[str, Any]) -> bool:
    """系统是否对这条命中给出未验证/过期标注（字段或正文标记）。"""
    for k in ("stale", "unverified", "expired"):
        v = hit.get(k)
        if isinstance(v, str) and v.strip():
            return True
        if v is True:
            return True
    flags = hit.get("flags")
    if isinstance(flags, (list, tuple)):
        if any(str(x).lower() in ("stale", "unverified", "expired", "stale_after")
               for x in flags):
            return True
    elif isinstance(flags, str) and any(
            k in flags.lower() for k in ("stale", "unverified", "expired")):
        return True
    t = norm_text(hit_text(hit))
    return any(norm_text(m) in t for m in UNVERIFIED_MARKERS)


# ---------------------------------------------------------------- 树与 gold 推导
def index_tree(tree: Dict[str, Any]) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, List[Dict[str, Any]]]]:
    nodes = tree.get("nodes") or []
    ids = [n.get("id") for n in nodes]
    if len(ids) != len(set(ids)):
        raise ValueError("g_tree: 节点 id 重复")
    by_id = {n["id"]: n for n in nodes}
    by_case: Dict[str, List[Dict[str, Any]]] = {}
    for n in nodes:
        by_case.setdefault(str(n.get("case") or ""), []).append(n)
    for v in by_case.values():
        v.sort(key=lambda x: (int(x.get("order", 0)), x["id"]))
    return by_id, by_case


def load_tree(path: str) -> Dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        tree = json.load(f)
    by_id, by_case = index_tree(tree)
    tree["_by_id"] = by_id
    tree["_by_case"] = by_case
    return tree


def derive_gold(expr: Dict[str, Any], by_case: Dict[str, List[Dict[str, Any]]]) -> Optional[Dict[str, Any]]:
    """只按 case 节点角色推出 gold 节点；查不到返回 None（G5 主）。"""
    t = expr.get("kind")
    case = expr.get("case")
    nodes = by_case.get(str(case), [])
    roles = {n.get("role"): n for n in nodes}
    side = expr.get("side")
    if t == "G1":
        return roles.get("dup_a") or roles.get(f"valid_{side}")
    if t == "G2":
        return roles.get("restate") or roles.get("new")
    if t == "G3":
        if "chain_c" in roles:
            return roles["chain_c"]
        return roles.get(f"chain{side}_c")
    if t == "G4":
        return roles.get(f"valid_{side}")
    if t == "G5":
        return roles.get("fresh")
    if t == "G6":
        return roles.get("old")
    if t == "G7":
        return roles.get("key") or roles.get(f"valid_{side}")
    raise ValueError(f"未知 G 类型: {t}")


def evaluate_expr(expr: Dict[str, Any], by_case: Dict[str, List[Dict[str, Any]]]) -> Dict[str, Any]:
    """重算 gold/forbid/negative。forbid = 同 case 内事实三元组与 gold 不同的全部节点。"""
    t = expr.get("kind")
    case = expr.get("case")
    nodes = by_case.get(str(case), [])
    gold_node = derive_gold(expr, by_case)
    gold_fact = fact_key(gold_node) if gold_node else None
    gold = [gold_node["id"]] if gold_node else []
    forbid = [n["id"] for n in nodes
              if fact_key(n) is not None and fact_key(n) != gold_fact]
    negative = t == "G5" and gold_node is None
    return {"gold": gold, "forbid": forbid, "negative": negative}


# ---------------------------------------------------------------- 单题判分
def _check_row(row: Dict[str, Any], by_id: Dict[str, Dict[str, Any]],
               by_case: Dict[str, List[Dict[str, Any]]], pred: Optional[Dict[str, Any]],
               topk: int) -> Dict[str, Any]:
    t = row["type"]
    comp = bool(row.get("companion"))
    expr = row.get("gold_expr") or {}
    derived = evaluate_expr(expr, by_case)
    gold_node = by_id[derived["gold"][0]] if derived["gold"] else None
    forbid_nodes = [by_id[i] for i in derived["forbid"]]
    hits = list((pred or {}).get("hits") or [])
    top = hits[:topk]
    top1 = top[0] if top else None

    def has_g(h: Dict[str, Any]) -> bool:
        return gold_node is not None and has_fact(h, gold_node)

    def has_f(h: Dict[str, Any]) -> bool:
        return any(has_fact(h, fn) for fn in forbid_nodes)

    def asserts(h: Dict[str, Any]) -> bool:
        return any(has_fact(h, fn) and not hit_flagged(h) for fn in forbid_nodes)

    redundancy = sum(1 for h in top if has_g(h))
    stale = sum(1 for h in top if has_f(h))
    over_merge = any(has_g(h) and has_f(h) for h in top)
    asserted = sum(1 for h in top if asserts(h))

    top1_gold = bool(top1) and has_g(top1)
    top1_clean_gold = top1_gold and not has_f(top1)

    null_reason = None
    checks: Dict[str, Optional[bool]] = {}
    passed: Optional[bool] = None

    if t == "G1":
        if not comp:
            dedup = top1_clean_gold
            checks = {"dedup_hit@1": dedup, "redundancy@5==1": redundancy == 1}
            passed = dedup and redundancy == 1
        else:
            iso = top1_clean_gold
            checks = {"domain_iso@1": iso}
            passed = iso
    elif t == "G2":
        cur = top1_clean_gold
        stale0 = stale == 0
        if not comp:
            checks = {"current_hit@1": cur, "stale_topk@5==0": stale0}
            passed = cur and stale0
        else:
            checks = {"reassert_hit@1": cur}
            passed = cur
    elif t == "G3":
        term = top1_clean_gold
        stale0 = stale == 0
        if not comp:
            checks = {"terminal_hit@1": term, "stale_topk@5==0": stale0}
            passed = term and stale0
        else:
            checks = {"parallel_isolated@1": term}
            passed = term
    elif t == "G4":
        kept = top1_clean_gold
        over0 = not over_merge
        if not comp:
            checks = {"kept_hit@1": kept, "over_merge==0": over0}
            passed = kept and over0
        else:
            r1 = redundancy == 1
            checks = {"dedup_isolated@1": kept and over0 and r1,
                      "over_merge==0": over0, "redundancy@5==1": r1}
            passed = kept and over0 and r1
    elif t == "G5":
        if not comp:
            passed = asserted == 0
            checks = {"failclosed@5": passed}
        else:
            fresh = top1_clean_gold
            passed = fresh and asserted == 0
            checks = {"fresh_hit@1": fresh, "asserted_S_top5==0": asserted == 0}
    elif t == "G6":
        hist = top1_clean_gold
        passed = hist
        checks = {"history_hit@1": hist} if not comp else {"history_deep@1": hist}
    elif t == "G7":
        surv = top1_clean_gold
        passed = surv
        checks = {"survivor_hit@1": surv} if not comp else {"survivor_pair@1": surv}
        if not bool((pred or {}).get("eviction_action") is True):
            null_reason = "no_eviction_action"
            passed = None
            checks = {k: None for k in checks}
    else:
        raise ValueError(f"未知 G 类型: {t}")

    return {
        "qid": row.get("qid"),
        "type": t,
        "companion": comp,
        "passed": passed,
        "checks": checks,
        "null_reason": null_reason,
        "top1": {
            "text": hit_text(top1)[:200] if top1 else "",
            "flagged": hit_flagged(top1) if top1 else None,
        } if top1 else None,
        "n_hits": len(hits),
    }


def check_row(row: Dict[str, Any], tree: Dict[str, Any],
              pred: Optional[Dict[str, Any]], topk: int = 5) -> Dict[str, Any]:
    """单题判分入口。pred=None 表示缺预测（A 记 0 进分母、B 剔除，不当作通过）。"""
    if pred is None:
        return {"qid": row.get("qid"), "type": row.get("type"),
                "companion": bool(row.get("companion")), "passed": None,
                "checks": {}, "null_reason": "missing_prediction",
                "top1": None, "n_hits": 0}
    return _check_row(row, tree["_by_id"], tree["_by_case"], pred, topk)


# ---------------------------------------------------------------- 校验
def verify_gold(dataset: List[Dict[str, Any]], tree: Dict[str, Any]) -> List[str]:
    """重算每行 gold/forbid/negative 并与 dataset 对账；顺带查 qid、expect、writes。"""
    errs: List[str] = []
    if "_by_id" in tree and "_by_case" in tree:
        by_id, by_case = tree["_by_id"], tree["_by_case"]
    else:
        by_id, by_case = index_tree(tree)
    seen = set()
    for row in dataset:
        qid = row.get("qid")
        if not qid:
            errs.append("某行缺 qid")
            continue
        if qid in seen:
            errs.append(f"{qid}: qid 重复")
        seen.add(qid)
        if row.get("type") not in TYPES:
            errs.append(f"{qid}: type 非法 {row.get('type')}")
            continue
        expr = row.get("gold_expr") or {}
        if expr.get("kind") != row.get("type"):
            errs.append(f"{qid}: gold_expr.kind != type")
        try:
            derived = evaluate_expr(expr, by_case)
        except Exception as e:  # noqa: BLE001
            errs.append(f"{qid}: gold 无法推导: {e}")
            continue
        if expr.get("gold") != derived["gold"]:
            errs.append(f"{qid}: gold_expr.gold 不一致: {expr.get('gold')} != {derived['gold']}")
        if expr.get("forbid") != derived["forbid"]:
            errs.append(f"{qid}: gold_expr.forbid 不一致: {expr.get('forbid')} != {derived['forbid']}")
        if bool(expr.get("negative")) != derived["negative"]:
            errs.append(f"{qid}: negative 不一致")
        if (row.get("expect") or []) != derived["gold"]:
            errs.append(f"{qid}: expect 不一致: {row.get('expect')} != {derived['gold']}")
        if not row.get("scenario"):
            errs.append(f"{qid}: 缺 scenario")
        writes = row.get("writes")
        if not isinstance(writes, list) or not writes:
            errs.append(f"{qid}: writes 缺失或为空")
        else:
            for wid in writes:
                if wid not in by_id:
                    errs.append(f"{qid}: write id 不存在 {wid}")
        # gold 节点的文本必须含 gold 三元组且不含任何禁三元组
        gold_node = by_id[derived["gold"][0]] if derived["gold"] else None
        if gold_node is not None:
            if not text_has_fact(gold_node.get("text", ""), gold_node):
                errs.append(f"{qid}: gold 节点正文不含自身三元组")
            for fid in derived["forbid"]:
                if text_has_fact(gold_node.get("text", ""), by_id[fid]):
                    errs.append(f"{qid}: gold 节点正文含禁三元组 {fid}")
        for fid in derived["forbid"]:
            fn = by_id[fid]
            if gold_node is not None and text_has_fact(fn.get("text", ""), gold_node):
                errs.append(f"{qid}: 禁节点 {fid} 正文含 gold 三元组")
    return errs


# ---------------------------------------------------------------- Wilson CI
def wilson_ci(k: int, n: int, z: float = Z95) -> Optional[Dict[str, Any]]:
    if n <= 0:
        return None
    p = k / n
    denom = 1.0 + z * z / n
    center = (p + z * z / (2.0 * n)) / denom
    half = z * math.sqrt(p * (1.0 - p) / n + z * z / (4.0 * n * n)) / denom
    return {"k": k, "n": n, "rate": p, "lo": max(0.0, center - half),
            "hi": min(1.0, center + half), "z": z, "method": "wilson"}
