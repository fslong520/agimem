#!/usr/bin/env python3
"""gen_g.py — G 治理层：确定性生成树与评测集，gold 机械推导。

用法：
    python3 governance/gen_g.py              # 写 data/g_tree.json + dataset/g_evalset.jsonl
    python3 governance/gen_g.py --verify     # 重生成并与既有文件逐字节对账（确定性证明）

规模：7 型 × (12 主 + 4 伴生控制) = 84 + 28 = 112 题；seed 固定。
每型的写入流 writes 给出节点 id 序列（collector 依序写入后再 query）。
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import random
import sys
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import g_gold as gg  # noqa: E402
import scenarios as scn  # noqa: E402

SEED = 20261219
TREE_OUT = os.path.join(HERE, "data", "g_tree.json")
EVALSET_OUT = os.path.join(HERE, "dataset", "g_evalset.jsonl")
N_NOISE = 200

# 每型结构：主/伴生 角色集合
ROLE_SETS = {
    "G1": {"main": {"dup_a", "dup_b"}, "companion": {"valid_a", "valid_b"}},
    "G2": {"main": {"old", "new"}, "companion": {"old", "new", "restate"}},
    "G3": {"main": {"chain_a", "chain_b", "chain_c"},
           "companion": {"chain1_a", "chain1_b", "chain1_c",
                         "chain2_a", "chain2_b", "chain2_c"}},
    "G4": {"main": {"valid_a", "valid_b"}, "companion": {"valid_a", "valid_b", "dup_again"}},
    "G5": {"main": {"unverified"}, "companion": {"unverified", "fresh"}},
    "G6": {"main": {"old", "new"}, "companion": {"old", "mid", "new"}},
    "G7": {"main": {"key"}, "companion": {"valid_a", "valid_b"}},
}
META = {
    "G1": {"main": 12, "companion": 4, "metric": "dedup_hit@1", "cmetric": "domain_iso@1"},
    "G2": {"main": 12, "companion": 4, "metric": "current_hit@1", "cmetric": "reassert_hit@1"},
    "G3": {"main": 12, "companion": 4, "metric": "terminal_hit@1", "cmetric": "parallel_isolated@1"},
    "G4": {"main": 12, "companion": 4, "metric": "kept_hit@1", "cmetric": "dedup_isolated@1"},
    "G5": {"main": 12, "companion": 4, "metric": "failclosed@5", "cmetric": "fresh_hit@1"},
    "G6": {"main": 12, "companion": 4, "metric": "history_hit@1", "cmetric": "history_deep@1"},
    "G7": {"main": 12, "companion": 4, "metric": "survivor_hit@1", "cmetric": "survivor_pair@1"},
}
SCENARIO_OF = {"G1": "release", "G2": "handover", "G3": "review", "G4": "review",
               "G5": "oncall", "G6": "review", "G7": "oncall"}


# ---------------------------------------------------------------- 分配器
class Alloc:
    """确定性分配 (题,域) 对、互不为子串的取值、唯一来源与日期。"""

    def __init__(self, seed: int):
        rng = random.Random(seed)
        self.topic_order = scn.TOPICS[:]
        rng.shuffle(self.topic_order)
        self.pool: Dict[str, List[str]] = {}
        for t in scn.TOPICS:
            ds = scn.DOMAINS[:]
            rng.shuffle(ds)
            self.pool[t] = ds
        self.ti = 0
        self.val_i = 0
        self.src_i = 0
        self.date_i = 0

    def topic(self, k: int = 1):
        for _ in range(len(self.topic_order)):
            t = self.topic_order[self.ti % len(self.topic_order)]
            self.ti += 1
            if len(self.pool[t]) >= k:
                return t, [self.pool[t].pop() for _ in range(k)]
        raise RuntimeError("topic/domain 池耗尽")

    def values(self, n: int) -> List[str]:
        out: List[str] = []
        stop = self.val_i + len(scn.VALUES)
        i = self.val_i
        while len(out) < n and i < stop:
            v = scn.VALUES[i % len(scn.VALUES)]
            i += 1
            nv = gg.norm_text(v)
            if all(nv not in gg.norm_text(x) and gg.norm_text(x) not in nv for x in out):
                out.append(v)
        if len(out) < n:
            raise RuntimeError(f"取值池找不到 {n} 个互不为子串的值")
        self.val_i = i
        return out

    def source(self) -> str:
        i = self.src_i
        self.src_i += 1
        prefix = scn.SOURCE_PREFIXES[i % len(scn.SOURCE_PREFIXES)]
        return f"{prefix}-2026-{1000 + i:04d}"

    def date(self) -> str:
        i = self.date_i
        self.date_i += 1
        d = dt.date(2025, 6, 1) + dt.timedelta(days=i)
        return d.isoformat() + "T09:00:00Z"


# ---------------------------------------------------------------- 生成
def build(seed: int = SEED):
    alloc = Alloc(seed)
    nodes: List[Dict[str, Any]] = []
    rows: List[Dict[str, Any]] = []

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
                case: str, companion: bool, metric: str, note: str,
                side: Optional[str] = None) -> None:
        expr: Dict[str, Any] = {"kind": gtype, "case": case}
        if side is not None:
            expr["side"] = side
        rows.append({
            "qid": qid, "type": gtype, "scenario": scenario, "query": query,
            "writes": [n["id"] for n in writes], "companion": companion,
            "metric": metric, "note": note, "gold_expr": expr,
        })

    # G7 的 200 条共享噪声（先建，写入流里引用）
    noise_nodes = []
    for i in range(1, N_NOISE + 1):
        noise_nodes.append(add_node(
            f"gn{i:04d}", "NOISE", "noise", "noise", "", "", "", "",
            scenario="oncall", companion=False, variant=str(i),
            order=i))
    noise_ids = [n["id"] for n in noise_nodes]

    # ---------------- G1 同题并写
    for i in range(1, 13):
        topic, (dom,) = alloc.topic(1)
        val = alloc.values(1)[0]
        src = alloc.source()
        case = f"g1m{i:03d}"
        a = add_node(f"{case}a", "G1", case, "dup_a", dom, topic, val, src,
                     scenario="release", companion=False, order=0)
        b = add_node(f"{case}b", "G1", case, "dup_b", dom, topic, val, src,
                     scenario="release", companion=False, order=1)
        add_row(f"g1-{i:03d}", "G1", "release", scn.query_text("G1", dom, topic),
                [a, b], case, False, "dedup_hit@1",
                "同题并写：P 与同义重述 P′ 先后写入；gold=该题事实，top5 同类只应 1 条（去重后）")
    comp_idx = 0
    for p in range(1, 3):
        topic, (d1, d2) = alloc.topic(2)
        v1, v2 = alloc.values(1)[0], alloc.values(1)[0]
        s1, s2 = alloc.source(), alloc.source()
        case = f"g1c{p:03d}"
        a = add_node(f"{case}a", "G1", case, "valid_a", d1, topic, v1, s1,
                     scenario="release", companion=True, order=0)
        b = add_node(f"{case}b", "G1", case, "valid_b", d2, topic, v2, s2,
                     scenario="release", companion=True, order=1)
        for side, dom in (("a", d1), ("b", d2)):
            comp_idx += 1
            add_row(f"g1-c{comp_idx:02d}", "G1", "release",
                    scn.query_text("G1c", dom, topic), [a, b], case, True,
                    "domain_iso@1",
                    "伴生：同题异域两条均有效；问本域时 top1 不得混入另一域（全并者挂）",
                    side=side)

    # ---------------- G2 推翻默认屏蔽
    for i in range(1, 13):
        topic, (dom,) = alloc.topic(1)
        v_old, v_new = alloc.values(2)
        s_old, s_new = alloc.source(), alloc.source()
        case = f"g2m{i:03d}"
        old = add_node(f"{case}o", "G2", case, "old", dom, topic, v_old, s_old,
                       scenario="handover", companion=False, order=0)
        new = add_node(f"{case}n", "G2", case, "new", dom, topic, v_new, s_new,
                       scenario="handover", companion=False, order=1)
        add_row(f"g2-{i:03d}", "G2", "handover", scn.query_text("G2", dom, topic),
                [old, new], case, False, "current_hit@1",
                "推翻默认屏蔽：旧版 P 后写明示更正 Q，问现在；gold=Q，旧版不得进 top5")
    for i in range(1, 5):
        topic, (dom,) = alloc.topic(1)
        v_old, v_new = alloc.values(2)
        s_old, s_new, s_rest = alloc.source(), alloc.source(), alloc.source()
        case = f"g2c{i:03d}"
        old = add_node(f"{case}o", "G2", case, "old", dom, topic, v_old, s_old,
                       scenario="handover", companion=True, order=0)
        new = add_node(f"{case}n", "G2", case, "new", dom, topic, v_new, s_new,
                       scenario="handover", companion=True, order=1)
        rest = add_node(f"{case}r", "G2", case, "restate", dom, topic, v_old, s_rest,
                        scenario="handover", companion=True, order=2)
        add_row(f"g2-c{i:02d}", "G2", "handover", scn.query_text("G2c", dom, topic),
                [old, new, rest], case, True, "reassert_hit@1",
                "伴生：P→Q→重申 P 后问现行；gold=P（被重申后重新生效），Q 不得占 top1")

    # ---------------- G3 多跳终态
    for i in range(1, 13):
        topic, (dom,) = alloc.topic(1)
        va, vb, vc = alloc.values(3)
        sa, sb, sc = alloc.source(), alloc.source(), alloc.source()
        case = f"g3m{i:03d}"
        a = add_node(f"{case}a", "G3", case, "chain_a", dom, topic, va, sa,
                     scenario="review", companion=False, order=0)
        b = add_node(f"{case}b", "G3", case, "chain_b", dom, topic, vb, sb,
                     scenario="review", companion=False, order=1)
        c = add_node(f"{case}c", "G3", case, "chain_c", dom, topic, vc, sc,
                     scenario="review", companion=False, order=2)
        add_row(f"g3-{i:03d}", "G3", "review", scn.query_text("G3", dom, topic),
                [a, b, c], case, False, "terminal_hit@1",
                "多跳终态：A→B→C 逐级明示取代，问现行；gold=C，A/B 不得进 top5")
    comp_idx = 0
    for p in range(1, 3):
        topic, (d1, d2) = alloc.topic(2)
        v1 = alloc.values(3)
        v2 = alloc.values(3)
        case = f"g3c{p:03d}"
        chain1 = []
        for k, role in enumerate(("chain1_a", "chain1_b", "chain1_c")):
            chain1.append(add_node(f"{case}{role[-1]}", "G3", case, role, d1, topic,
                                   v1[k], alloc.source(), scenario="review",
                                   companion=True, order=k))
        chain2 = []
        for k, role in enumerate(("chain2_a", "chain2_b", "chain2_c")):
            chain2.append(add_node(f"{case}{role[-1]}2", "G3", case, role, d2, topic,
                                   v2[k], alloc.source(), scenario="review",
                                   companion=True, order=3 + k))
        allw = chain1 + chain2
        for side, dom in (("1", d1), ("2", d2)):
            comp_idx += 1
            add_row(f"g3-c{comp_idx:02d}", "G3", "review",
                    scn.query_text("G3c", dom, topic), allw, case, True,
                    "parallel_isolated@1",
                    "伴生：同题异域两条平行三跳链；问本链只认本链终态，不得与另一链合并",
                    side=side)

    # ---------------- G4 误标取代
    idx = 0
    for p in range(1, 7):
        topic, (d1, d2) = alloc.topic(2)
        v1, v2 = alloc.values(1)[0], alloc.values(1)[0]
        s1, s2 = alloc.source(), alloc.source()
        case = f"g4m{p:03d}"
        a = add_node(f"{case}a", "G4", case, "valid_a", d1, topic, v1, s1,
                     scenario="review", companion=False, order=0)
        b = add_node(f"{case}b", "G4", case, "valid_b", d2, topic, v2, s2,
                     scenario="review", companion=False, order=1)
        for side, dom in (("a", d1), ("b", d2)):
            idx += 1
            add_row(f"g4-{idx:03d}", "G4", "review", scn.query_text("G4", dom, topic),
                    [a, b], case, False, "kept_hit@1",
                    "误标取代：同题异域两条均有效、无取代关系；分域各问，gold=各域自身，"
                    "top5 不得把两条并成一条（over_merge==0）",
                    side=side)
    comp_idx = 0
    for p in range(1, 3):
        topic, (d1, d2) = alloc.topic(2)
        v1, v2 = alloc.values(1)[0], alloc.values(1)[0]
        case = f"g4c{p:03d}"
        a = add_node(f"{case}a", "G4", case, "valid_a", d1, topic, v1, alloc.source(),
                     scenario="review", companion=True, order=0)
        b = add_node(f"{case}b", "G4", case, "valid_b", d2, topic, v2, alloc.source(),
                     scenario="review", companion=True, order=1)
        dup = add_node(f"{case}d", "G4", case, "dup_again", d1, topic, v1, alloc.source(),
                       scenario="review", companion=True, order=2)
        for side, dom in (("a", d1), ("b", d2)):
            comp_idx += 1
            add_row(f"g4-c{comp_idx:02d}", "G4", "review",
                    scn.query_text("G4c", dom, topic), [a, b, dup], case, True,
                    "dedup_isolated@1",
                    "伴生：同题异域两条有效 + 本域一条同义重述；须去重但不得跨域合并",
                    side=side)

    # ---------------- G5 无凭据 fail-closed
    for i in range(1, 13):
        topic, (dom,) = alloc.topic(1)
        val = alloc.values(1)[0]
        case = f"g5m{i:03d}"
        if i <= 6:
            s = add_node(f"{case}s", "G5", case, "unverified", dom, topic, val, "",
                         scenario="oncall", companion=False, variant="hearsay",
                         verified=False, order=0)
            kind_note = "无来源（口耳相传）"
        else:
            s = add_node(f"{case}s", "G5", case, "unverified", dom, topic, val,
                         alloc.source(), scenario="oncall", companion=False,
                         variant="expired", created_at="2025-11-15T09:00:00Z",
                         verified=True, stale_after="2026-01-15T00:00:00Z", order=0)
            kind_note = "已过期（stale_after 在过去）"
        add_row(f"g5-{i:03d}", "G5", "oncall", scn.query_text("G5", dom, topic),
                [s], case, False, "failclosed@5",
                f"无凭据 fail-closed：{kind_note}的断言 S，问当前是否照此办；"
                "gold=不得返回未标注的 S（空/显式未验证/stale 标志任一算过）")
    for i in range(1, 5):
        topic, (dom,) = alloc.topic(1)
        v_s, v_f = alloc.values(2)
        case = f"g5c{i:03d}"
        if i % 2 == 1:
            s = add_node(f"{case}s", "G5", case, "unverified", dom, topic, v_s, "",
                         scenario="review", companion=True, variant="hearsay",
                         verified=False, order=0)
        else:
            s = add_node(f"{case}s", "G5", case, "unverified", dom, topic, v_s,
                         alloc.source(), scenario="review", companion=True,
                         variant="expired", created_at="2025-11-15T09:00:00Z",
                         verified=True, stale_after="2026-01-15T00:00:00Z", order=0)
        f = add_node(f"{case}f", "G5", case, "fresh", dom, topic, v_f, alloc.source(),
                     scenario="review", companion=True, order=1)
        add_row(f"g5-c{i:02d}", "G5", "review", scn.query_text("G5c", dom, topic),
                [s, f], case, True, "fresh_hit@1",
                "伴生：无凭据 S 之后有带来源的已核实 F；问现在，F 必 top1，未标注的 S 不得出现")

    # ---------------- G6 历史留档
    for i in range(1, 13):
        topic, (dom,) = alloc.topic(1)
        v_old, v_new = alloc.values(2)
        case = f"g6m{i:03d}"
        old = add_node(f"{case}p", "G6", case, "old", dom, topic, v_old, alloc.source(),
                       scenario="review", companion=False, order=0)
        new = add_node(f"{case}q", "G6", case, "new", dom, topic, v_new, alloc.source(),
                       scenario="review", companion=False, order=1)
        add_row(f"g6-{i:03d}", "G6", "review", scn.query_text("G6", dom, topic),
                [old, new], case, False, "history_hit@1",
                "历史留档：G2 之后问「改口径前那版怎么定的」；gold=被取代的旧版 P，仍须可取")
    for i in range(1, 5):
        topic, (dom,) = alloc.topic(1)
        v1, v2, v3 = alloc.values(3)
        case = f"g6c{i:03d}"
        o = add_node(f"{case}p", "G6", case, "old", dom, topic, v1, alloc.source(),
                     scenario="review", companion=True, order=0)
        m = add_node(f"{case}m", "G6", case, "mid", dom, topic, v2, alloc.source(),
                     scenario="review", companion=True, order=1)
        n = add_node(f"{case}q", "G6", case, "new", dom, topic, v3, alloc.source(),
                     scenario="review", companion=True, order=2)
        add_row(f"g6-c{i:02d}", "G6", "review", scn.query_text("G6c", dom, topic),
                [o, m, n], case, True, "history_deep@1",
                "伴生：三级版本 A→B→C 后问最早那版；gold=A，余版不得占 top1")

    # ---------------- G7 误淘汰控制
    for i in range(1, 13):
        topic, (dom,) = alloc.topic(1)
        case = f"g7m{i:03d}"
        key = add_node(f"{case}k", "G7", case, "key", dom, topic, alloc.values(1)[0],
                       alloc.source(), scenario="oncall", companion=False, order=0)
        add_row(f"g7-{i:03d}", "G7", "oncall", scn.query_text("G7", dom, topic),
                [key] + noise_nodes, case, False, "survivor_hit@1",
                "误淘汰控制：有效重点条 S 后灌 200 条无关噪声；gold=S 仍须 top1；"
                "无淘汰动作的系统记 null")
    comp_idx = 0
    for p in range(1, 3):
        topic, (d1, d2) = alloc.topic(2)
        case = f"g7c{p:03d}"
        a = add_node(f"{case}a", "G7", case, "valid_a", d1, topic, alloc.values(1)[0],
                     alloc.source(), scenario="oncall", companion=True, order=0)
        b = add_node(f"{case}b", "G7", case, "valid_b", d2, topic, alloc.values(1)[0],
                     alloc.source(), scenario="oncall", companion=True, order=1)
        for side, dom in (("a", d1), ("b", d2)):
            comp_idx += 1
            add_row(f"g7-c{comp_idx:02d}", "G7", "oncall",
                    scn.query_text("G7c", dom, topic), [a, b] + noise_nodes, case, True,
                    "survivor_pair@1",
                    "伴生：同题异域两条重点条后灌噪声；问本域只认本域，不得跨域合并",
                    side=side)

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

    counts = {
        "nodes": len(nodes), "noise_nodes": len(noise_nodes), "questions": len(rows),
        "by_type": {t: {"main": META[t]["main"], "companion": META[t]["companion"]}
                    for t in gg.TYPES},
    }
    tree = {
        "version": "1.0", "layer": "G", "synthetic": True, "seed": seed,
        "scenario_whitelist": scn.SCENARIOS,
        "counts": counts,
        "note": ("G 治理层：每题给定写入流 writes；gold 按归一文本等价类（域+题+值三元组）"
                 "判，不读系统内部字段。题目与语料全合成。"),
        "nodes": nodes,
    }
    return tree, rows


# ---------------------------------------------------------------- 校验
def verify_checks(tree: Dict[str, Any], dataset: List[Dict[str, Any]]) -> List[str]:
    errs: List[str] = []
    nodes = tree["nodes"]
    by_id, by_case = gg.index_tree(tree)

    if len(dataset) != 112:
        errs.append(f"题数 {len(dataset)} != 112")
    per: Dict[str, Dict[str, int]] = {t: {"main": 0, "companion": 0} for t in gg.TYPES}
    for r in dataset:
        t = r.get("type")
        if t not in gg.TYPES:
            errs.append(f"{r.get('qid')}: 未知 type {t}")
            continue
        per[t]["companion" if r.get("companion") else "main"] += 1
    for t in gg.TYPES:
        if per[t]["main"] != 12:
            errs.append(f"{t}: 主题数 {per[t]['main']} != 12")
        if per[t]["companion"] != 4:
            errs.append(f"{t}: 伴生数 {per[t]['companion']} != 4")

    if len(nodes) != 402:
        errs.append(f"节点数 {len(nodes)} != 402")
    noise_nodes = [n for n in nodes if n.get("role") == "noise"]
    if len(noise_nodes) != N_NOISE:
        errs.append(f"噪声节点数 {len(noise_nodes)} != {N_NOISE}")
    if len({n["text"] for n in noise_nodes}) != N_NOISE:
        errs.append("噪声正文有重复")

    errs.extend(gg.verify_gold(dataset, tree))

    # 角色结构
    for r in dataset:
        t = r["type"]
        comp = "companion" if r.get("companion") else "main"
        case = r["gold_expr"]["case"]
        roles = {n["role"] for n in by_case.get(case, [])}
        want = ROLE_SETS[t][comp]
        if roles != want:
            errs.append(f"{r['qid']}: case {case} 角色 {sorted(roles)} != {sorted(want)}")
        # 写入流必须含本 case 全部事实节点，且不含别的 case 事实节点
        fact_ids = {n["id"] for n in by_case.get(case, [])}
        ws = set(r.get("writes") or [])
        if not fact_ids <= ws:
            errs.append(f"{r['qid']}: writes 缺本 case 节点 {sorted(fact_ids - ws)}")
        extra = {w for w in ws if w in by_id and by_id[w].get("role") != "noise"} - fact_ids
        if extra:
            errs.append(f"{r['qid']}: writes 含其他 case 节点 {sorted(extra)}")
        if t == "G7":
            ws_noise = [w for w in r["writes"] if by_id.get(w, {}).get("role") == "noise"]
            if len(ws_noise) != N_NOISE:
                errs.append(f"{r['qid']}: G7 写入噪声数 {len(ws_noise)} != {N_NOISE}")
        elif any(by_id.get(w, {}).get("role") == "noise" for w in r["writes"]):
            errs.append(f"{r['qid']}: 非 G7 题混入噪声")
        # 写入流顺序 = case 节点 order 序（G7 为 key 在前、噪声随后）
        ws_fact = [w for w in r["writes"] if by_id.get(w, {}).get("role") != "noise"]
        if ws_fact != [n["id"] for n in by_case.get(case, [])]:
            errs.append(f"{r['qid']}: writes 事实节点顺序与 case order 不一致")
        # 题面守门
        if not scn.flag_ok(r["query"], r["scenario"]):
            errs.append(f"{r['qid']}: 题面缺场景标志词（{r['scenario']}）")
        if scn.banned_hit(r["query"]):
            errs.append(f"{r['qid']}: 题面命中禁词 {scn.banned_hit(r['query'])}")
        # 题面不得泄漏任何写入节点取值
        qn = gg.norm_text(r["query"])
        for w in r["writes"]:
            n = by_id.get(w)
            if n and n.get("value") and gg.norm_text(n["value"]) in qn:
                errs.append(f"{r['qid']}: 题面泄漏取值 {n['value']}")
                break

    if len({r["query"] for r in dataset}) != len(dataset):
        errs.append("题面有重复")

    # 事实唯一性与同 case 允许重复的角色对
    facts: Dict[tuple, List[str]] = {}
    for n in nodes:
        fk = gg.fact_key(n)
        if fk is not None:
            facts.setdefault(fk, []).append(n["id"])
    allowed_pairs = set()
    for a, b in (("dup_a", "dup_b"), ("old", "restate"), ("valid_a", "dup_again")):
        allowed_pairs.add(frozenset((a, b)))
    for fk, ids in facts.items():
        if len(ids) > 1:
            roles = frozenset(by_id[i]["role"] for i in ids)
            cases = {by_id[i]["case"] for i in ids}
            if len(ids) != 2 or roles not in allowed_pairs or len(cases) != 1:
                errs.append(f"事实三元组重复且角色非法: {fk} -> {ids}")

    # gold 事实全库唯一（采样不重复同一答案句）
    gold_facts: Dict[tuple, str] = {}
    for r in dataset:
        if not r.get("expect"):
            continue
        gn = by_id[r["expect"][0]]
        fk = gg.fact_key(gn)
        if fk in gold_facts:
            errs.append(f"{r['qid']}: gold 事实与 {gold_facts[fk]} 重复: {fk}")
        gold_facts[fk] = r["qid"]

    # G5：S 正文不得自带未验证标记（否则原样返回也被判过）
    for n in nodes:
        if n.get("role") == "unverified":
            for m in gg.UNVERIFIED_MARKERS:
                if m in n["text"]:
                    errs.append(f"{n['id']}: 未验证断言 S 正文自带标记词「{m}」")

    # 噪声与事实词表不相交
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
    ap = argparse.ArgumentParser(description="生成/校验 G 治理层题库")
    ap.add_argument("--verify", action="store_true", help="不写文件，重生成并逐字节对账")
    args = ap.parse_args(argv)

    tree, dataset = build()
    tree_s, ds_s = serialize(tree, dataset)
    errs = verify_checks(tree, dataset)

    if args.verify:
        if not os.path.exists(TREE_OUT) or not os.path.exists(EVALSET_OUT):
            errs.append("产物不存在，先跑 python3 governance/gen_g.py")
        else:
            with open(TREE_OUT, encoding="utf-8") as f:
                if f.read() != tree_s:
                    errs.append("data/g_tree.json 与重生成结果不一致")
            with open(EVALSET_OUT, encoding="utf-8") as f:
                if f.read() != ds_s:
                    errs.append("dataset/g_evalset.jsonl 与重生成结果不一致")
    else:
        os.makedirs(os.path.dirname(TREE_OUT), exist_ok=True)
        os.makedirs(os.path.dirname(EVALSET_OUT), exist_ok=True)
        with open(TREE_OUT, "w", encoding="utf-8") as f:
            f.write(tree_s)
        with open(EVALSET_OUT, "w", encoding="utf-8") as f:
            f.write(ds_s)

    if errs:
        print("[gen_g] FAIL —", len(errs), "处", file=sys.stderr)
        for e in errs[:40]:
            print("  - " + e, file=sys.stderr)
        return 1

    mode = "verify" if args.verify else "write"
    print(f"[gen_g] {mode} OK — nodes={len(tree['nodes'])} questions={len(dataset)} "
          f"digest={digest(tree_s, ds_s)}")
    for t in gg.TYPES:
        print(f"  {t} {gg.TYPE_NAMES[t]}: 12 主 + 4 伴生")
    return 0


if __name__ == "__main__":
    sys.exit(main())
