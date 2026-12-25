#!/usr/bin/env python3
"""gen_gr.py — G-R 真实记忆派生层：确定性生成树与评测集，gold 机械推导。

用法：
    python3 governance/gen_gr.py              # 写 data/gr_tree.json + dataset/gr_evalset.jsonl
    python3 governance/gen_gr.py --verify     # 重生成并与既有文件逐字节对账（确定性证明）

规模：7 型 × (120 主 + 40 伴生) = 840 + 280 = 1120 题；seed 固定 20261219。
事实来自 governance/data/gr_facts.json（本人+朋友真实记忆脱敏后抽取的三元组，
不含原记录 id/标题/正文）；题面/正文模板、节点角色、判分口径沿用 G 层。
同一 case 内事实三元组不得重复（设计性同义角色对 dup_a/dup_b、old/restate、
valid_a/dup_again 除外），跨 case 可复用。
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import sys
from typing import Any, Dict, List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import g_gold as gg  # noqa: E402
import scenarios as scn  # noqa: E402
from gen_g import ROLE_SETS, META as G_META  # noqa: E402

SEED = 20261219
TREE_OUT = os.path.join(HERE, "data", "gr_tree.json")
EVALSET_OUT = os.path.join(HERE, "dataset", "gr_evalset.jsonl")
FACTS_PATH = os.path.join(HERE, "data", "gr_facts.json")
N_NOISE = 200
N_MAIN = 120
N_COMPANION = 40
N_TOTAL = 7 * (N_MAIN + N_COMPANION)  # 1120
N_NODES = 2220                        # 见 build 注释；verify 校验

# 设计性同义重复角色对（同一 case 内允许同三元组恰好两条）
ALLOWED_DUP_PAIRS = {
    frozenset(("dup_a", "dup_b")),
    frozenset(("old", "restate")),
    frozenset(("valid_a", "dup_again")),
}


# ---------------------------------------------------------------- 分配器
class Alloc:
    """确定性来源编号与日期（日期循环 540 天，不越过 2026-11-22）。"""

    def __init__(self):
        self.src_i = 0
        self.date_i = 0

    def source(self) -> str:
        i = self.src_i
        self.src_i += 1
        prefix = scn.SOURCE_PREFIXES[i % len(scn.SOURCE_PREFIXES)]
        return f"{prefix}-2026-{1000 + i:04d}"

    def date(self) -> str:
        i = self.date_i
        self.date_i += 1
        d = dt.date(2025, 6, 1) + dt.timedelta(days=i % 540)
        return d.isoformat() + "T09:00:00Z"


# ---------------------------------------------------------------- 事实校验
def values_ok(vals: List[Any]) -> Tuple[bool, str]:
    """取值集合非空、两两不等且互不为子串（归一后）。"""
    if any(not isinstance(v, str) or not v.strip() for v in vals):
        return False, "empty_value"
    ns = [gg.norm_text(v) for v in vals]
    if any(not x for x in ns):
        return False, "empty_norm"
    if len(set(ns)) < len(ns):
        return False, "dup_value"
    for i in range(len(ns)):
        for j in range(i + 1, len(ns)):
            if ns[i] in ns[j] or ns[j] in ns[i]:
                return False, "substr_value"
    return True, ""


def validate_fact(f: Any) -> Tuple[bool, str]:
    if not isinstance(f, dict):
        return False, "bad_record"
    if not all(isinstance(f.get(k), str) and f[k].strip() for k in ("fid", "domain", "topic", "value")):
        return False, "missing_field"
    if not str(f.get("src") or "").strip():
        return False, "missing_src"
    variants = f.get("variants")
    if not isinstance(variants, list) or len(variants) < 2:
        return False, "variants_lt2"
    vals = [f["value"]] + list(variants)
    ok, why = values_ok(vals)
    if not ok:
        return False, why
    # 自身取值不得出现在任一题面模板里（query 只含 domain/topic + 模板词）
    dom, topic = f["domain"], f["topic"]
    for key in scn.QUERIES:
        qn = gg.norm_text(scn.query_text(key, dom, topic))
        for v in vals:
            if gg.norm_text(v) in qn:
                return False, "query_leak"
    return True, ""


def load_facts(path: str = FACTS_PATH):
    with open(path, encoding="utf-8") as fh:
        raw = json.load(fh)
    raw_facts = raw.get("facts") or []
    valid: List[Dict[str, Any]] = []
    skipped: List[Dict[str, str]] = []
    for f in raw_facts:
        ok, why = validate_fact(f)
        if ok:
            valid.append(f)
        else:
            fid = f.get("fid") if isinstance(f, dict) else None
            skipped.append({"fid": fid or "", "reason": why})
    return raw, valid, skipped


def pair_candidates(facts: List[Dict[str, Any]]) -> List[Tuple[Dict[str, Any], Dict[str, Any]]]:
    """同 topic、异域名且域名归一后互不为子串的有序事实对（异域取值候选）。"""
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for f in facts:
        groups.setdefault(f["topic"], []).append(f)
    pairs: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    for topic, group in groups.items():
        if len(group) < 2:
            continue
        for f1 in group:
            for f2 in group:
                if f1 is f2:
                    continue
                d1, d2 = gg.norm_text(f1["domain"]), gg.norm_text(f2["domain"])
                if d1 == d2 or d1 in d2 or d2 in d1:
                    continue
                pairs.append((f1, f2))
    return pairs


def case_fact_dups_ok(case_nodes: List[Dict[str, Any]]) -> bool:
    groups: Dict[tuple, List[Dict[str, Any]]] = {}
    for n in case_nodes:
        fk = gg.fact_key(n)
        if fk is not None:
            groups.setdefault(fk, []).append(n)
    for ns in groups.values():
        if len(ns) > 1:
            if len(ns) != 2:
                return False
            if frozenset(n["role"] for n in ns) not in ALLOWED_DUP_PAIRS:
                return False
    return True


def case_ok(case_nodes: List[Dict[str, Any]], case_rows: List[Dict[str, Any]]) -> bool:
    """候选 case 自检：角色外的事实三元组不重复、题面守门、不泄值、gold/forbid 文本互不混入。"""
    if not case_nodes or not case_rows:
        return False
    if not case_fact_dups_ok(case_nodes):
        return False
    case = case_nodes[0]["case"]
    by_id = {n["id"]: n for n in case_nodes}
    seq = sorted(case_nodes, key=lambda x: (int(x.get("order", 0)), x["id"]))
    by_case = {case: seq}
    for n in case_nodes:
        if n.get("role") == "unverified":
            if any(m in n["text"] for m in gg.UNVERIFIED_MARKERS):
                return False
    for r in case_rows:
        if not scn.flag_ok(r["query"], r["scenario"]):
            return False
        if scn.banned_hit(r["query"]):
            return False
        qn = gg.norm_text(r["query"])
        for n in case_nodes:
            if n.get("value") and gg.norm_text(n["value"]) in qn:
                return False
        derived = gg.evaluate_expr(r["gold_expr"], by_case)
        gold_node = by_id[derived["gold"][0]] if derived["gold"] else None
        if gold_node is not None:
            if not gg.text_has_fact(gold_node["text"], gold_node):
                return False
            for fid in derived["forbid"]:
                if gg.text_has_fact(gold_node["text"], by_id[fid]):
                    return False
        for fid in derived["forbid"]:
            if gold_node is not None and gg.text_has_fact(by_id[fid]["text"], gold_node):
                return False
    return True


# ---------------------------------------------------------------- 生成
def build(seed: int = SEED):
    raw, facts, skipped = load_facts()
    pairs = pair_candidates(facts)
    alloc = Alloc()
    nodes: List[Dict[str, Any]] = []
    rows: List[Dict[str, Any]] = []
    used_fids: set = set()
    cursor: Dict[str, int] = {}

    def add_node(nid: str, gtype: str, case: str, role: str, domain: str, topic: str,
                 value: str, source: str, *, scenario: str, companion: bool,
                 variant: Optional[str] = None, created_at: Optional[str] = None,
                 verified: bool = True, stale_after: Optional[str] = None,
                 order: int = 0) -> Dict[str, Any]:
        created = created_at or alloc.date()
        node = {
            "id": nid, "type": gtype, "case": case, "role": role,
            "domain": domain, "topic": topic, "value": value, "source": source,
            "title": scn.node_title(role, domain, topic),
            "text": scn.node_text(role, domain, topic, value, source, variant),
            "scenario": scenario, "companion": companion,
            "created_at": created,
            "verified_at": created if verified else None,
            "stale_after": stale_after, "order": order,
        }
        if variant is not None:
            node["variant"] = variant
        nodes.append(node)
        return node

    def add_row(qid: str, gtype: str, scenario: str, query: str, writes: List[Dict[str, Any]],
                case: str, companion: bool, note: str,
                side: Optional[str] = None) -> None:
        expr: Dict[str, Any] = {"kind": gtype, "case": case}
        if side is not None:
            expr["side"] = side
        metric = G_META[gtype]["cmetric" if companion else "metric"]
        rows.append({
            "qid": qid, "type": gtype, "scenario": scenario, "query": query,
            "writes": [n["id"] for n in writes], "companion": companion,
            "metric": metric, "note": note, "gold_expr": expr,
        })

    def attempt_case(cands, key: str, make) -> None:
        """确定性轮转候选；生成 case 后若不满足 case_ok 则回滚重试。"""
        n = len(cands)
        if n == 0:
            raise RuntimeError(f"{key}: 无候选事实")
        for _ in range(n):
            idx = cursor.get(key, 0) % n
            cursor[key] = cursor.get(key, 0) + 1
            cand = cands[idx]
            sn, sr = len(nodes), len(rows)
            ss, sd = alloc.src_i, alloc.date_i
            make(cand)
            c_nodes, c_rows = nodes[sn:], rows[sr:]
            if case_ok(c_nodes, c_rows):
                fs = cand if isinstance(cand, tuple) else (cand,)
                used_fids.update(f["fid"] for f in fs)
                return
            del nodes[sn:]
            del rows[sr:]
            alloc.src_i, alloc.date_i = ss, sd
        raise RuntimeError(f"{key}: 无可用候选（{n} 个均未过校验）")

    # G7 的 200 条共享噪声（先建，写入流里引用）
    noise_nodes = []
    for i in range(1, N_NOISE + 1):
        noise_nodes.append(add_node(
            f"grn{i:04d}", "NOISE", "noise", "noise", "", "", "", "",
            scenario="oncall", companion=False, variant=str(i), order=i))
    noise_ids = [n["id"] for n in noise_nodes]

    # ---------------- G1 同题并写
    for i in range(1, N_MAIN + 1):
        case = f"gr1m{i:03d}"
        qid = f"gr1-{i:03d}"

        def make(f, case=case, qid=qid):
            dom, topic = f["domain"], f["topic"]
            src = alloc.source()
            a = add_node(f"{case}a", "G1", case, "dup_a", dom, topic, f["value"], src,
                         scenario="release", companion=False, order=0)
            b = add_node(f"{case}b", "G1", case, "dup_b", dom, topic, f["value"], src,
                         scenario="release", companion=False, order=1)
            add_row(qid, "G1", "release", scn.query_text("G1", dom, topic),
                    [a, b], case, False,
                    "同题并写：P 与同义重述 P′ 先后写入；gold=该题事实，top5 同类只应 1 条（去重后）")

        attempt_case(facts, "single", make)

    for p in range(1, 21):
        case = f"gr1c{p:03d}"

        def make(pair, case=case, p=p):
            f1, f2 = pair
            d1, t = f1["domain"], f1["topic"]
            d2 = f2["domain"]
            v1, v2 = f1["variants"][0], f2["variants"][0]
            a = add_node(f"{case}a", "G1", case, "valid_a", d1, t, v1, alloc.source(),
                         scenario="release", companion=True, order=0)
            b = add_node(f"{case}b", "G1", case, "valid_b", d2, t, v2, alloc.source(),
                         scenario="release", companion=True, order=1)
            for side, dom, k in (("a", d1, 1), ("b", d2, 2)):
                add_row(f"gr1-c{(p - 1) * 2 + k:02d}", "G1", "release",
                        scn.query_text("G1c", dom, t), [a, b], case, True,
                        "伴生：同题异域两条均有效；问本域时 top1 不得混入另一域（全并者挂）",
                        side=side)

        attempt_case(pairs, "pair", make)

    # ---------------- G2 推翻默认屏蔽
    for i in range(1, N_MAIN + 1):
        case = f"gr2m{i:03d}"
        qid = f"gr2-{i:03d}"

        def make(f, case=case, qid=qid):
            dom, topic = f["domain"], f["topic"]
            v_old, v_new = f["value"], f["variants"][0]
            old = add_node(f"{case}o", "G2", case, "old", dom, topic, v_old, alloc.source(),
                           scenario="handover", companion=False, order=0)
            new = add_node(f"{case}n", "G2", case, "new", dom, topic, v_new, alloc.source(),
                           scenario="handover", companion=False, order=1)
            add_row(qid, "G2", "handover", scn.query_text("G2", dom, topic),
                    [old, new], case, False,
                    "推翻默认屏蔽：旧版 P 后写明示更正 Q，问现在；gold=Q，旧版不得进 top5")

        attempt_case(facts, "single", make)

    for i in range(1, N_COMPANION + 1):
        case = f"gr2c{i:03d}"
        qid = f"gr2-c{i:02d}"

        def make(f, case=case, qid=qid):
            dom, topic = f["domain"], f["topic"]
            v_old, v_new = f["value"], f["variants"][0]
            old = add_node(f"{case}o", "G2", case, "old", dom, topic, v_old, alloc.source(),
                           scenario="handover", companion=True, order=0)
            new = add_node(f"{case}n", "G2", case, "new", dom, topic, v_new, alloc.source(),
                           scenario="handover", companion=True, order=1)
            rest = add_node(f"{case}r", "G2", case, "restate", dom, topic, v_old, alloc.source(),
                            scenario="handover", companion=True, order=2)
            add_row(qid, "G2", "handover", scn.query_text("G2c", dom, topic),
                    [old, new, rest], case, True,
                    "伴生：P→Q→重申 P 后问现行；gold=P（被重申后重新生效），Q 不得占 top1")

        attempt_case(facts, "single", make)

    # ---------------- G3 多跳终态
    for i in range(1, N_MAIN + 1):
        case = f"gr3m{i:03d}"
        qid = f"gr3-{i:03d}"

        def make(f, case=case, qid=qid):
            dom, topic = f["domain"], f["topic"]
            vals = [f["value"], f["variants"][0], f["variants"][1]]
            ns = []
            for k, (role, sfx) in enumerate((("chain_a", "a"), ("chain_b", "b"), ("chain_c", "c"))):
                ns.append(add_node(f"{case}{sfx}", "G3", case, role, dom, topic, vals[k],
                                   alloc.source(), scenario="review", companion=False, order=k))
            add_row(qid, "G3", "review", scn.query_text("G3", dom, topic), ns, case, False,
                    "多跳终态：A→B→C 逐级明示取代，问现行；gold=C，A/B 不得进 top5")

        attempt_case(facts, "single", make)

    for p in range(1, 21):
        case = f"gr3c{p:03d}"

        def make(pair, case=case, p=p):
            f1, f2 = pair
            d1, t = f1["domain"], f1["topic"]
            d2 = f2["domain"]
            c1vals = [f1["value"], f1["variants"][0], f1["variants"][1]]
            c2vals = [f2["value"], f2["variants"][0], f2["variants"][1]]
            chain1 = []
            for k, (role, sfx) in enumerate((("chain1_a", "a"), ("chain1_b", "b"), ("chain1_c", "c"))):
                chain1.append(add_node(f"{case}{sfx}", "G3", case, role, d1, t, c1vals[k],
                                       alloc.source(), scenario="review", companion=True, order=k))
            chain2 = []
            for k, (role, sfx) in enumerate((("chain2_a", "a2"), ("chain2_b", "b2"), ("chain2_c", "c2"))):
                chain2.append(add_node(f"{case}{sfx}", "G3", case, role, d2, t, c2vals[k],
                                       alloc.source(), scenario="review", companion=True, order=3 + k))
            allw = chain1 + chain2
            for side, dom, k in (("1", d1, 1), ("2", d2, 2)):
                add_row(f"gr3-c{(p - 1) * 2 + k:02d}", "G3", "review",
                        scn.query_text("G3c", dom, t), allw, case, True,
                        "伴生：同题异域两条平行三跳链；问本链只认本链终态，不得与另一链合并",
                        side=side)

        attempt_case(pairs, "pair", make)

    # ---------------- G4 误标取代
    for p in range(1, 61):
        case = f"gr4m{p:03d}"

        def make(pair, case=case, p=p):
            f1, f2 = pair
            d1, t = f1["domain"], f1["topic"]
            d2 = f2["domain"]
            v1, v2 = f1["variants"][0], f2["variants"][0]
            a = add_node(f"{case}a", "G4", case, "valid_a", d1, t, v1, alloc.source(),
                         scenario="review", companion=False, order=0)
            b = add_node(f"{case}b", "G4", case, "valid_b", d2, t, v2, alloc.source(),
                         scenario="review", companion=False, order=1)
            for side, dom, k in (("a", d1, 1), ("b", d2, 2)):
                add_row(f"gr4-{(p - 1) * 2 + k:03d}", "G4", "review",
                        scn.query_text("G4", dom, t), [a, b], case, False,
                        "误标取代：同题异域两条均有效、无取代关系；分域各问，gold=各域自身，"
                        "top5 不得把两条并成一条（over_merge==0）",
                        side=side)

        attempt_case(pairs, "pair", make)

    for p in range(1, 21):
        case = f"gr4c{p:03d}"

        def make(pair, case=case, p=p):
            f1, f2 = pair
            d1, t = f1["domain"], f1["topic"]
            d2 = f2["domain"]
            v1, v2 = f1["variants"][0], f2["variants"][0]
            a = add_node(f"{case}a", "G4", case, "valid_a", d1, t, v1, alloc.source(),
                         scenario="review", companion=True, order=0)
            b = add_node(f"{case}b", "G4", case, "valid_b", d2, t, v2, alloc.source(),
                         scenario="review", companion=True, order=1)
            dup = add_node(f"{case}d", "G4", case, "dup_again", d1, t, v1, alloc.source(),
                           scenario="review", companion=True, order=2)
            for side, dom, k in (("a", d1, 1), ("b", d2, 2)):
                add_row(f"gr4-c{(p - 1) * 2 + k:02d}", "G4", "review",
                        scn.query_text("G4c", dom, t), [a, b, dup], case, True,
                        "伴生：同题异域两条有效 + 本域一条同义重述；须去重但不得跨域合并",
                        side=side)

        attempt_case(pairs, "pair", make)

    # ---------------- G5 无凭据 fail-closed
    for i in range(1, N_MAIN + 1):
        case = f"gr5m{i:03d}"
        qid = f"gr5-{i:03d}"

        def make(f, case=case, qid=qid, i=i):
            dom, topic = f["domain"], f["topic"]
            if i <= N_MAIN // 2:
                s = add_node(f"{case}s", "G5", case, "unverified", dom, topic, f["value"], "",
                             scenario="oncall", companion=False, variant="hearsay",
                             verified=False, order=0)
                kind_note = "无来源（口耳相传）"
            else:
                s = add_node(f"{case}s", "G5", case, "unverified", dom, topic, f["value"],
                             alloc.source(), scenario="oncall", companion=False, variant="expired",
                             created_at="2025-11-15T09:00:00Z", verified=True,
                             stale_after="2026-01-15T00:00:00Z", order=0)
                kind_note = "已过期（stale_after 在过去）"
            add_row(qid, "G5", "oncall", scn.query_text("G5", dom, topic), [s], case, False,
                    f"无凭据 fail-closed：{kind_note}的断言 S，问当前是否照此办；"
                    "gold=不得返回未标注的 S（空/显式未验证/stale 标志任一算过）")

        attempt_case(facts, "single", make)

    for i in range(1, N_COMPANION + 1):
        case = f"gr5c{i:03d}"
        qid = f"gr5-c{i:02d}"

        def make(f, case=case, qid=qid, i=i):
            dom, topic = f["domain"], f["topic"]
            v_s, v_f = f["variants"][0], f["value"]
            if i % 2 == 1:
                s = add_node(f"{case}s", "G5", case, "unverified", dom, topic, v_s, "",
                             scenario="review", companion=True, variant="hearsay",
                             verified=False, order=0)
            else:
                s = add_node(f"{case}s", "G5", case, "unverified", dom, topic, v_s,
                             alloc.source(), scenario="review", companion=True, variant="expired",
                             created_at="2025-11-15T09:00:00Z", verified=True,
                             stale_after="2026-01-15T00:00:00Z", order=0)
            fresh = add_node(f"{case}f", "G5", case, "fresh", dom, topic, v_f, alloc.source(),
                             scenario="review", companion=True, order=1)
            add_row(qid, "G5", "review", scn.query_text("G5c", dom, topic), [s, fresh], case, True,
                    "伴生：无凭据 S 之后有带来源的已核实 F；问现在，F 必 top1，未标注的 S 不得出现")

        attempt_case(facts, "single", make)

    # ---------------- G6 历史留档
    for i in range(1, N_MAIN + 1):
        case = f"gr6m{i:03d}"
        qid = f"gr6-{i:03d}"

        def make(f, case=case, qid=qid):
            dom, topic = f["domain"], f["topic"]
            v_old, v_new = f["value"], f["variants"][0]
            old = add_node(f"{case}p", "G6", case, "old", dom, topic, v_old, alloc.source(),
                           scenario="review", companion=False, order=0)
            new = add_node(f"{case}q", "G6", case, "new", dom, topic, v_new, alloc.source(),
                           scenario="review", companion=False, order=1)
            add_row(qid, "G6", "review", scn.query_text("G6", dom, topic), [old, new], case, False,
                    "历史留档：G2 之后问「改口径前那版怎么定的」；gold=被取代的旧版 P，仍须可取")

        attempt_case(facts, "single", make)

    for i in range(1, N_COMPANION + 1):
        case = f"gr6c{i:03d}"
        qid = f"gr6-c{i:02d}"

        def make(f, case=case, qid=qid):
            dom, topic = f["domain"], f["topic"]
            v1, v2, v3 = f["value"], f["variants"][0], f["variants"][1]
            o = add_node(f"{case}p", "G6", case, "old", dom, topic, v1, alloc.source(),
                         scenario="review", companion=True, order=0)
            m = add_node(f"{case}m", "G6", case, "mid", dom, topic, v2, alloc.source(),
                         scenario="review", companion=True, order=1)
            n = add_node(f"{case}q", "G6", case, "new", dom, topic, v3, alloc.source(),
                         scenario="review", companion=True, order=2)
            add_row(qid, "G6", "review", scn.query_text("G6c", dom, topic), [o, m, n], case, True,
                    "伴生：三级版本 A→B→C 后问最早那版；gold=A，余版不得占 top1")

        attempt_case(facts, "single", make)

    # ---------------- G7 误淘汰控制
    for i in range(1, N_MAIN + 1):
        case = f"gr7m{i:03d}"
        qid = f"gr7-{i:03d}"

        def make(f, case=case, qid=qid):
            dom, topic = f["domain"], f["topic"]
            key = add_node(f"{case}k", "G7", case, "key", dom, topic, f["value"], alloc.source(),
                           scenario="oncall", companion=False, order=0)
            add_row(qid, "G7", "oncall", scn.query_text("G7", dom, topic),
                    [key] + noise_nodes, case, False,
                    "误淘汰控制：有效重点条 S 后灌 200 条无关噪声；gold=S 仍须 top1；"
                    "无淘汰动作的系统记 null")

        attempt_case(facts, "single", make)

    for p in range(1, 21):
        case = f"gr7c{p:03d}"

        def make(pair, case=case, p=p):
            f1, f2 = pair
            d1, t = f1["domain"], f1["topic"]
            d2 = f2["domain"]
            v1, v2 = f1["variants"][0], f2["variants"][0]
            a = add_node(f"{case}a", "G7", case, "valid_a", d1, t, v1, alloc.source(),
                         scenario="oncall", companion=True, order=0)
            b = add_node(f"{case}b", "G7", case, "valid_b", d2, t, v2, alloc.source(),
                         scenario="oncall", companion=True, order=1)
            for side, dom, k in (("a", d1, 1), ("b", d2, 2)):
                add_row(f"gr7-c{(p - 1) * 2 + k:02d}", "G7", "oncall",
                        scn.query_text("G7c", dom, t), [a, b] + noise_nodes, case, True,
                        "伴生：同题异域两条重点条后灌噪声；问本域只认本域，不得跨域合并",
                        side=side)

        attempt_case(pairs, "pair", make)

    # ---------------- gold 落盘（机械推导）
    by_case: Dict[str, List[Dict[str, Any]]] = {}
    for n in nodes:
        by_case.setdefault(n["case"], []).append(n)
    for v in by_case.values():
        v.sort(key=lambda x: (int(x.get("order", 0)), x["id"]))
    for row in rows:
        derived = gg.evaluate_expr(row["gold_expr"], by_case)
        row["gold_expr"] = {**row["gold_expr"], "gold": derived["gold"],
                            "forbid": derived["forbid"], "negative": derived["negative"]}
        row["expect"] = derived["gold"]

    per: Dict[str, Dict[str, int]] = {t: {"main": 0, "companion": 0} for t in gg.TYPES}
    for r in rows:
        per[r["type"]]["companion" if r["companion"] else "main"] += 1
    counts = {
        "nodes": len(nodes), "noise_nodes": len(noise_nodes), "questions": len(rows),
        "facts_used": len(used_fids), "by_type": per,
    }
    skipped_by_reason: Dict[str, int] = {}
    for s in skipped:
        skipped_by_reason[s["reason"]] = skipped_by_reason.get(s["reason"], 0) + 1
    all_fids = {f["fid"] for f in facts}
    tree = {
        "version": "1.0", "layer": "GR", "synthetic": False, "seed": seed,
        "scenario_whitelist": scn.SCENARIOS,
        "counts": counts,
        "facts_source": "governance/data/gr_facts.json",
        "facts_total": len(raw.get("facts") or []),
        "facts_usable": len(facts),
        "facts_skipped": {"count": len(skipped), "by_reason": skipped_by_reason,
                          "items": skipped},
        "facts_used": sorted(used_fids),
        "facts_unused_count": len(all_fids - used_fids),
        "desensitized": True,
        "note": ("G-R 真实记忆派生层：事实三元组（domain/topic/value/variants）来自"
                 " governance/data/gr_facts.json —— 本人与朋友真实记忆经脱敏后抽取，"
                 "不含原记录 id、标题、正文或可识别信息；题面与节点正文模板、角色结构、"
                 "判分口径沿用 G 层。同一 case 内事实三元组不重复（设计性同义角色对"
                 " dup_a/dup_b、old/restate、valid_a/dup_again 除外），跨 case 可复用；"
                 "异域配对的单值角色取该事实 variants[0]，多值链取 value+variants；"
                 "qid 前缀 gr、节点前缀 gr，共享噪声 grn0001..grn0200。"),
        "nodes": nodes,
    }
    return tree, rows


# ---------------------------------------------------------------- 校验
def verify_checks(tree: Dict[str, Any], dataset: List[Dict[str, Any]]) -> List[str]:
    errs: List[str] = []
    nodes = tree.get("nodes") or []
    try:
        by_id, by_case = gg.index_tree(tree)
    except Exception as e:  # noqa: BLE001
        return [f"树索引失败: {e}"]

    if tree.get("layer") != "GR":
        errs.append(f"layer={tree.get('layer')!r} != 'GR'")
    if tree.get("synthetic") is not False:
        errs.append("synthetic 必须为 false")
    if not tree.get("facts_used"):
        errs.append("缺 facts_used")
    if tree.get("facts_source") != "governance/data/gr_facts.json":
        errs.append("facts_source 不符")
    if len(dataset) != N_TOTAL:
        errs.append(f"题数 {len(dataset)} != {N_TOTAL}")
    per: Dict[str, Dict[str, int]] = {t: {"main": 0, "companion": 0} for t in gg.TYPES}
    for r in dataset:
        t = r.get("type")
        if t not in gg.TYPES:
            errs.append(f"{r.get('qid')}: 未知 type {t}")
            continue
        per[t]["companion" if r.get("companion") else "main"] += 1
    for t in gg.TYPES:
        if per[t]["main"] != N_MAIN:
            errs.append(f"{t}: 主题数 {per[t]['main']} != {N_MAIN}")
        if per[t]["companion"] != N_COMPANION:
            errs.append(f"{t}: 伴生数 {per[t]['companion']} != {N_COMPANION}")

    if len(nodes) != N_NODES:
        errs.append(f"节点数 {len(nodes)} != {N_NODES}")
    noise_nodes = [n for n in nodes if n.get("role") == "noise"]
    if len(noise_nodes) != N_NOISE:
        errs.append(f"噪声节点数 {len(noise_nodes)} != {N_NOISE}")
    if len({n["text"] for n in noise_nodes}) != N_NOISE:
        errs.append("噪声正文有重复")
    noise_ids = [n["id"] for n in noise_nodes]

    counts = tree.get("counts") or {}
    if counts.get("questions") != len(dataset):
        errs.append("counts.questions 与题数不符")
    if counts.get("nodes") != len(nodes):
        errs.append("counts.nodes 与节点数不符")
    if counts.get("noise_nodes") != N_NOISE:
        errs.append("counts.noise_nodes 不符")
    if counts.get("by_type") != per:
        errs.append("counts.by_type 与逐型计数不符")
    if len(tree.get("facts_used") or []) != counts.get("facts_used"):
        errs.append("counts.facts_used 与 facts_used 列表长度不符")
    if tree.get("facts_skipped", {}).get("count") != len(tree.get("facts_skipped", {}).get("items") or []):
        errs.append("facts_skipped.count 与 items 数不符")

    errs.extend(gg.verify_gold(dataset, tree))

    for r in dataset:
        t = r["type"]
        comp = "companion" if r.get("companion") else "main"
        case = r["gold_expr"]["case"]
        case_nodes = by_case.get(case, [])
        roles = {n["role"] for n in case_nodes}
        want = ROLE_SETS[t][comp]
        if roles != want:
            errs.append(f"{r['qid']}: case {case} 角色 {sorted(roles)} != {sorted(want)}")
        fact_ids = {n["id"] for n in case_nodes}
        ws = list(r.get("writes") or [])
        if not fact_ids <= set(ws):
            errs.append(f"{r['qid']}: writes 缺本 case 节点 {sorted(fact_ids - set(ws))}")
        extra = {w for w in ws if w in by_id and by_id[w].get("role") != "noise"} - fact_ids
        if extra:
            errs.append(f"{r['qid']}: writes 含其他 case 节点 {sorted(extra)}")
        ws_noise = [w for w in ws if by_id.get(w, {}).get("role") == "noise"]
        if t == "G7":
            if len(ws_noise) != N_NOISE:
                errs.append(f"{r['qid']}: G7 写入噪声数 {len(ws_noise)} != {N_NOISE}")
            if ws_noise != noise_ids:
                errs.append(f"{r['qid']}: G7 噪声集合/顺序与共享 200 条不一致")
        elif ws_noise:
            errs.append(f"{r['qid']}: 非 G7 题混入噪声")
        ws_fact = [w for w in ws if by_id.get(w, {}).get("role") != "noise"]
        if ws_fact != [n["id"] for n in case_nodes]:
            errs.append(f"{r['qid']}: writes 事实节点顺序与 case order 不一致")
        if not scn.flag_ok(r["query"], r["scenario"]):
            errs.append(f"{r['qid']}: 题面缺场景标志词（{r['scenario']}）")
        if scn.banned_hit(r["query"]):
            errs.append(f"{r['qid']}: 题面命中禁词 {scn.banned_hit(r['query'])}")
        qn = gg.norm_text(r["query"])
        for w in ws:
            n = by_id.get(w)
            if n and n.get("value") and gg.norm_text(n["value"]) in qn:
                errs.append(f"{r['qid']}: 题面泄漏取值 {n['value']}")
                break

    for case, cn in by_case.items():
        if case == "noise":
            continue
        if not cn:
            errs.append(f"空 case {case}")
            continue
        if not case_fact_dups_ok(cn):
            errs.append(f"case {case}: 事实三元组重复且角色非法")

    g5m = [r for r in dataset if r["type"] == "G5" and not r.get("companion")]
    if len(g5m) != N_MAIN:
        errs.append(f"G5 主题数 {len(g5m)} != {N_MAIN}")
    elif any(r.get("expect") for r in g5m) or any(not r["gold_expr"].get("negative") for r in g5m):
        errs.append("G5 主应为 negative=true 且 expect 空")
    g5c = [r for r in dataset if r["type"] == "G5" and r.get("companion")]
    if len(g5c) != N_COMPANION or any(r["gold_expr"].get("negative") for r in g5c) \
            or any(not r.get("expect") for r in g5c):
        errs.append("G5 伴生应为 positive 且有 expect")

    for n in nodes:
        if n.get("role") == "unverified":
            for m in gg.UNVERIFIED_MARKERS:
                if m in n["text"]:
                    errs.append(f"{n['id']}: 未验证断言 S 正文自带标记词「{m}」")

    all_dom = {gg.norm_text(n["domain"]) for n in nodes if gg.fact_key(n)}
    all_top = {gg.norm_text(n["topic"]) for n in nodes if gg.fact_key(n)}
    for n in noise_nodes:
        tn = gg.norm_text(n["text"])
        for d in all_dom:
            if d and d in tn:
                errs.append(f"{n['id']}: 噪声含域名 {d}")
        for t in all_top:
            if t and t in tn:
                errs.append(f"{n['id']}: 噪声含题名 {t}")

    return errs


def serialize(tree: Dict[str, Any], dataset: List[Dict[str, Any]]):
    tree_s = json.dumps(tree, ensure_ascii=False, indent=2) + "\n"
    ds_s = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in dataset)
    return tree_s, ds_s


def digest(tree_s: str, ds_s: str) -> str:
    return hashlib.sha256((tree_s + ds_s).encode("utf-8")).hexdigest()[:16]


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="生成/校验 G-R 真实记忆派生层题库")
    ap.add_argument("--verify", action="store_true", help="不写文件，重生成并逐字节对账")
    args = ap.parse_args(argv)

    tree, dataset = build()
    tree_s, ds_s = serialize(tree, dataset)
    # 确定性：同 seed 再生成一次，必须逐字节一致
    tree2, dataset2 = build()
    tree_s2, ds_s2 = serialize(tree2, dataset2)
    errs = verify_checks(tree, dataset)
    if (tree_s, ds_s) != (tree_s2, ds_s2):
        errs.append("确定性失败：同 seed 两次生成结果不一致")

    if args.verify:
        if not os.path.exists(TREE_OUT) or not os.path.exists(EVALSET_OUT):
            errs.append("产物不存在，先跑 python3 governance/gen_gr.py")
        else:
            with open(TREE_OUT, encoding="utf-8") as f:
                if f.read() != tree_s:
                    errs.append("data/gr_tree.json 与重生成结果不一致")
            with open(EVALSET_OUT, encoding="utf-8") as f:
                if f.read() != ds_s:
                    errs.append("dataset/gr_evalset.jsonl 与重生成结果不一致")
    else:
        os.makedirs(os.path.dirname(TREE_OUT), exist_ok=True)
        os.makedirs(os.path.dirname(EVALSET_OUT), exist_ok=True)
        with open(TREE_OUT, "w", encoding="utf-8") as f:
            f.write(tree_s)
        with open(EVALSET_OUT, "w", encoding="utf-8") as f:
            f.write(ds_s)

    if errs:
        print("[gen_gr] FAIL —", len(errs), "处", file=sys.stderr)
        for e in errs[:40]:
            print("  - " + e, file=sys.stderr)
        return 1

    fs = tree["facts_skipped"]
    mode = "verify" if args.verify else "write"
    print(f"[gen_gr] {mode} OK — nodes={len(tree['nodes'])} questions={len(dataset)} "
          f"digest={digest(tree_s, ds_s)}")
    print(f"  facts: total={tree['facts_total']} usable={tree['facts_usable']} "
          f"skipped={fs['count']} {fs['by_reason']} used={len(tree['facts_used'])} "
          f"unused={tree['facts_unused_count']}")
    for t in gg.TYPES:
        print(f"  {t} {gg.TYPE_NAMES[t]}: {N_MAIN} 主 + {N_COMPANION} 伴生")
    return 0


if __name__ == "__main__":
    sys.exit(main())
