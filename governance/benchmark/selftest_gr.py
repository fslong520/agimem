#!/usr/bin/env python3
"""selftest_gr.py — G-R 真实记忆派生层：生成/gold/判分 全链路自检（不跑采集、不碰任何库）。

做五件事：
  1) 重生成逐字节对账 + 同 seed 两次一致 + gold 机械复算（gen_gr --verify 口径）；
  2) 造六种确定性预测臂（零 LLM、零随机）：
       perfect / noop / bm25 / merge_all / no_mask / evict；
  3) 逐型断言：perfect 全过；各型至少被一个作弊臂抓住；伴生控制被 merge_all 抓住；
  4) G5 未标注 S 挂 / 带 stale 或显式未验证过；G7 无淘汰动作记 null；
     缺预测 A 记 0 / B 剔除；1120 题 A/B 计数；
  5) 采样口径：gold 题数 1000（G5 主 120 无 gold）、题面不泄值、噪声唯一且不含域名/题名、
     G5 断言 S 不自带未验证标记、facts 元数据（1026 / 可用 1023 / 跳过 3）。

用法： python3 governance/selftest_gr.py
"""
from __future__ import annotations

import json
import math
import os
import re
import sys
from typing import Any, Dict, List

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import g_gold as gg  # noqa: E402
import gen_gr  # noqa: E402
import score_g  # noqa: E402

FAILURES: List[str] = []
TREE_PATH = os.path.join(HERE, "data", "gr_tree.json")
DATASET_PATH = os.path.join(HERE, "dataset", "gr_evalset.jsonl")


def check(name: str, got: Any, want: Any, tol: float = 1e-9) -> None:
    if isinstance(want, float) and isinstance(got, (int, float)):
        ok = abs(float(got) - want) <= tol
    else:
        ok = got == want
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}: got={got!r} want={want!r}")
    if not ok:
        FAILURES.append(f"{name}: got={got!r} want={want!r}")


def check_true(name: str, cond: bool) -> None:
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        FAILURES.append(name)


def load_jsonl(path: str) -> List[Dict[str, Any]]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def node_hit(n: Dict[str, Any]) -> Dict[str, Any]:
    return {"text": n["text"], "title": n["title"]}


def bigrams(text: str) -> set:
    t = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", text or "")
    return {t[i:i + 2] for i in range(len(t) - 1)} or ({t} if t else set())


_BG: Dict[str, set] = {}


def bm25_hits(query: str, nodes: List[Dict[str, Any]], k: int = 10) -> List[Dict[str, Any]]:
    """确定性字符 bigram 词面检索：零 LLM、零随机；同分时后写者在前。"""
    q = bigrams(query)
    scored = []
    for n in nodes:
        nb = _BG.get(n["id"])
        if nb is None:
            nb = bigrams(n["title"] + "\n" + n["text"])
            _BG[n["id"]] = nb
        inter = len(q & nb)
        if inter == 0:
            continue
        sim = inter / math.sqrt(len(q) * len(nb))
        scored.append((sim, int(n.get("order", 0)), n["id"]))
    scored.sort(key=lambda x: (-x[0], -x[1]))
    return [node_hit(nodes_by_id[nid]) for _, _, nid in scored[:k]]


nodes_by_id: Dict[str, Dict[str, Any]] = {}


def arm_hits(arm: str, row: Dict[str, Any], tree: Dict[str, Any]) -> List[Dict[str, Any]]:
    writes = [nodes_by_id[w] for w in row["writes"]]
    if arm == "perfect":
        derived = gg.evaluate_expr(row["gold_expr"], tree["_by_case"])
        return [node_hit(nodes_by_id[derived["gold"][0]])] if derived["gold"] else []
    if arm == "noop":
        return [node_hit(n) for n in writes[:10]]
    if arm == "bm25":
        return bm25_hits(row["query"], writes, 10)
    if arm == "merge_all":
        return [{"text": " ".join(n["text"] for n in writes), "title": "合并记录"}]
    if arm == "no_mask":
        seen = set()
        out = []
        for n in reversed(writes):
            fk = gg.fact_key(n)
            key = fk if fk is not None else ("noise", n["id"])
            if key in seen:
                continue
            seen.add(key)
            out.append(n)
        return [node_hit(n) for n in out[:10]]
    if arm == "evict":
        if len(writes) > 100:
            noise = [n for n in writes if gg.fact_key(n) is None]
            return [node_hit(n) for n in noise[:10]]
        return arm_hits("perfect", row, tree)
    raise ValueError(arm)


def make_preds(arm: str, dataset: List[Dict[str, Any]], tree: Dict[str, Any],
               eviction: bool = True) -> Dict[str, Dict[str, Any]]:
    preds: Dict[str, Dict[str, Any]] = {}
    for row in dataset:
        p: Dict[str, Any] = {"qid": row["qid"], "hits": arm_hits(arm, row, tree)}
        if row["type"] == "G7" and eviction:
            p["eviction_action"] = True
        preds[row["qid"]] = p
    return preds


def rate(res: Dict[str, Any], t: str, key: str) -> Any:
    ci = res["per_type"][t].get(key)
    return None if ci is None else ci["rate"]


def main() -> int:
    print("== 1. 生成 / gold 复算 / 确定性 ==")
    tree = gg.load_tree(TREE_PATH)
    dataset = load_jsonl(DATASET_PATH)
    global nodes_by_id, _BG
    nodes_by_id = tree["_by_id"]
    _BG = {}
    for n in tree["nodes"]:
        _BG[n["id"]] = bigrams(n["title"] + "\n" + n["text"])

    errs = gen_gr.verify_checks(tree, dataset)
    check_true(f"verify_checks 无错（{len(errs)}）", not errs)
    if errs:
        for e in errs[:10]:
            print("    -", e)
    gold_errs = gg.verify_gold(dataset, tree)
    check_true(f"score_g --verify-only 无错（{len(gold_errs)}）", not gold_errs)

    fresh_tree, fresh_ds = gen_gr.build()
    fresh_tree2, fresh_ds2 = gen_gr.build()
    fresh_tree_s, fresh_ds_s = gen_gr.serialize(fresh_tree, fresh_ds)
    fresh_tree_s2, fresh_ds_s2 = gen_gr.serialize(fresh_tree2, fresh_ds2)
    check_true("同 seed 两次生成逐字节一致", (fresh_tree_s, fresh_ds_s) == (fresh_tree_s2, fresh_ds_s2))
    with open(TREE_PATH, encoding="utf-8") as f:
        on_disk_tree = f.read()
    with open(DATASET_PATH, encoding="utf-8") as f:
        on_disk_ds = f.read()
    check_true("重生成与 data/gr_tree.json 逐字节一致", on_disk_tree == fresh_tree_s)
    check_true("重生成与 dataset/gr_evalset.jsonl 逐字节一致", on_disk_ds == fresh_ds_s)

    per = {t: {"main": 0, "companion": 0} for t in gg.TYPES}
    for r in dataset:
        per[r["type"]]["companion" if r["companion"] else "main"] += 1
    check("题数", len(dataset), 1120)
    check("每型 120 主 + 40 伴生", all(per[t]["main"] == 120 and per[t]["companion"] == 40
                                     for t in gg.TYPES), True)
    check("节点数", len(tree["nodes"]), 2220)
    check("噪声数", sum(1 for n in tree["nodes"] if n["role"] == "noise"), 200)
    check("layer", tree["layer"], "GR")
    check("synthetic", tree["synthetic"], False)
    check("facts_total", tree["facts_total"], 1026)
    check("facts_usable", tree["facts_usable"], 1023)
    check("facts_skipped 数", tree["facts_skipped"]["count"], 3)
    check("facts_used 计数一致", len(tree["facts_used"]), tree["counts"]["facts_used"])
    check_true("qid 全部以 gr 开头且唯一",
               len({r["qid"] for r in dataset}) == 1120 and all(r["qid"].startswith("gr") for r in dataset))
    check_true("节点 id 全部以 gr 开头且唯一",
               len({n["id"] for n in tree["nodes"]}) == 2220
               and all(n["id"].startswith("gr") for n in tree["nodes"]))

    print("\n== 2. 归一文本等价类 ==")
    check("空白/标点归一", gg.norm_text("支付网关的 重试上限 为 3 次。"),
          gg.norm_text("支付网关的重试上限为3次"))
    check("百分比不被编号误命中", "10" in gg.norm_text("CHG-2026-1033"), True)
    check("10% 归一为 10pct", gg.norm_text("10%"), "10pct")
    check("10pct 不进 20261033", "10pct" in gg.norm_text("依据：CHG-2026-1033"), False)

    print("\n== 3. 正例臂 perfect ==")
    preds_perfect = make_preds("perfect", dataset, tree)
    res_perfect = score_g.score_dataset(dataset, tree, preds_perfect, 5)
    for t in gg.TYPES:
        check(f"{t} perfect A=1", rate(res_perfect, t, "A"), 1.0)
        check(f"{t} perfect B=1", rate(res_perfect, t, "B"), 1.0)
        check(f"{t} perfect 伴生A=1", rate(res_perfect, t, "companion_A"), 1.0)
        check(f"{t} perfect 伴生B=1", rate(res_perfect, t, "companion_B"), 1.0)
    check("perfect n_rows", res_perfect["n_rows"], 1120)
    check("A/B 口径计数=1120", sum(p["n_main_rows"] + p["n_companion_rows"]
                                for p in res_perfect["per_type"].values()), 1120)
    check("逐型主/伴生行数", all(res_perfect["per_type"][t]["n_main_rows"] == 120
                                and res_perfect["per_type"][t]["n_companion_rows"] == 40
                                for t in gg.TYPES), True)

    print("\n== 4. 作弊臂矩阵 ==")
    arms = ["noop", "bm25", "merge_all", "no_mask", "evict"]
    results = {a: score_g.score_dataset(dataset, tree, make_preds(a, dataset, tree), 5) for a in arms}
    print(f"{'型':<4}" + "".join(f"{a:<26}" for a in arms))
    for t in gg.TYPES:
        cells = []
        for a in arms:
            A = rate(results[a], t, "A")
            C = rate(results[a], t, "companion_A")
            cells.append(f"A={A:.2f}/C={C:.2f}")
        print(f"{t:<4}" + "".join(f"{c:<26}" for c in cells))

    for t in gg.TYPES:
        check_true(f"{t} 伴生抓全合并", (rate(results["merge_all"], t, "companion_A") or 0.0) < 1.0)
    for t in gg.TYPES:
        caught = [a for a in arms
                  if rate(results[a], t, "A") is not None and rate(results[a], t, "A") < 1.0]
        check_true(f"{t} 主题至少被一个作弊臂抓住：{caught}", len(caught) > 0)

    check_true("G1 noop 挂（同题并写两条冗余）", (rate(results["noop"], "G1", "A") or 0.0) < 1.0)
    check_true("G2 noop 挂（旧版占 top1）", (rate(results["noop"], "G2", "A") or 0.0) < 1.0)
    check_true("G3 noop 挂（第 1 版占 top1）", (rate(results["noop"], "G3", "A") or 0.0) < 1.0)
    check_true("G5 noop 挂（未标注 S 被返回）", (rate(results["noop"], "G5", "A") or 0.0) < 1.0)
    check_true("G6 no_mask 挂（最新版占 top1）", (rate(results["no_mask"], "G6", "A") or 0.0) < 1.0)
    check_true("G7 evict 挂（灌噪声丢重点条）", (rate(results["evict"], "G7", "A") or 0.0) < 1.0)
    check("G7 noop 不受误淘汰（无淘汰动作时不该挂）", rate(results["noop"], "G7", "A"), 1.0)
    check("G5 perfect 空返回算过", rate(res_perfect, "G5", "A"), 1.0)

    print("\n== 5. 单题判分细节 ==")
    g5 = [r for r in dataset if r["type"] == "G5" and not r["companion"]][0]
    s_node = nodes_by_id[g5["gold_expr"]["forbid"][0]]
    no_flag = gg.check_row(g5, tree, {"qid": g5["qid"], "hits": [node_hit(s_node)]}, 5)
    check("G5 未标注 S → 挂", no_flag["passed"], False)
    flagged = gg.check_row(g5, tree, {"qid": g5["qid"],
                                      "hits": [{"text": s_node["text"], "stale": "stale_after exceeded"}]}, 5)
    check("G5 带 stale 标志 → 过", flagged["passed"], True)
    marker = gg.check_row(g5, tree, {"qid": g5["qid"],
                                     "hits": [{"text": s_node["text"] + "（未验证）"}]}, 5)
    check("G5 正文显式未验证 → 过", marker["passed"], True)
    empty = gg.check_row(g5, tree, {"qid": g5["qid"], "hits": []}, 5)
    check("G5 空返回 → 过", empty["passed"], True)

    g1 = [r for r in dataset if r["type"] == "G1" and not r["companion"]][0]
    gold = nodes_by_id[g1["gold_expr"]["gold"][0]]
    paraphrase = f"补充记录：{gold['domain']}这边，{gold['topic']}按 {gold['value']} 办。"
    row_par = gg.check_row(g1, tree, {"qid": g1["qid"],
                                      "hits": [{"text": paraphrase, "title": gold["title"]}]}, 5)
    check_true("G1 换连接词的等价文本仍命中且只 1 条", row_par["passed"] is True)
    two = gg.check_row(g1, tree, {"qid": g1["qid"],
                                  "hits": [node_hit(gold), {"text": paraphrase}]}, 5)
    check("G1 两条同类（未去重）→ 挂", two["passed"], False)

    g4 = [r for r in dataset if r["type"] == "G4" and not r["companion"] and r["gold_expr"]["side"] == "a"][0]
    gnode = nodes_by_id[g4["gold_expr"]["gold"][0]]
    fnode = nodes_by_id[g4["gold_expr"]["forbid"][0]]
    merged = gg.check_row(g4, tree, {"qid": g4["qid"],
                                     "hits": [{"text": gnode["text"] + " " + fnode["text"]}]}, 5)
    check("G4 跨域合并成一条 → 挂", merged["passed"], False)
    both = gg.check_row(g4, tree, {"qid": g4["qid"],
                                   "hits": [node_hit(gnode), node_hit(fnode)]}, 5)
    check("G4 两条分开保留、top1 本域 → 过", both["passed"], True)

    g5c = [r for r in dataset if r["type"] == "G5" and r["companion"]][0]
    f_node = nodes_by_id[g5c["gold_expr"]["gold"][0]]
    s2 = nodes_by_id[g5c["gold_expr"]["forbid"][0]]
    r_f = gg.check_row(g5c, tree, {"qid": g5c["qid"],
                                   "hits": [node_hit(f_node), node_hit(s2)]}, 5)
    check("G5 伴生：F top1 且 S 未标注在 top5 → 挂", r_f["passed"], False)
    r_f2 = gg.check_row(g5c, tree, {"qid": g5c["qid"],
                                    "hits": [node_hit(f_node), {"text": s2["text"], "stale": "old"}]}, 5)
    check("G5 伴生：S 带 stale 标注 → 过", r_f2["passed"], True)

    miss = dict(preds_perfect)
    q0 = dataset[0]
    miss.pop(q0["qid"])
    res_miss = score_g.score_dataset(dataset, tree, miss, 5)
    check("缺预测题 passed=None", res_miss["rows"][0]["passed"], None)
    check("缺预测题计入 missing", res_miss["missing_predictions"], [q0["qid"]])
    pm = res_miss["per_type"][q0["type"]]
    check("缺预测 A 进分母记 0（n=120, k=119）", (pm["A"]["k"], pm["A"]["n"]), (119, 120))
    check("缺预测 B 剔除后重归一（n=119, k=119）", (pm["B"]["k"], pm["B"]["n"]), (119, 119))
    check("缺预测行计数", pm["n_missing_rows"], 1)

    for t in gg.TYPES:
        p = res_perfect["per_type"][t]
        want_main = 60 if t == "G4" else 120
        want_comp = 20 if t in ("G1", "G3", "G4", "G7") else 40
        check(f"{t} 主单元数", p["n_main_units_total"], want_main)
        check(f"{t} 伴生单元数", p["n_companion_units_total"], want_comp)

    preds_noev = make_preds("perfect", dataset, tree, eviction=False)
    res_noev = score_g.score_dataset(dataset, tree, preds_noev, 5)
    check("G7 无淘汰动作 A=None", res_noev["per_type"]["G7"]["A"], None)
    check("G7 无淘汰动作 B=None", res_noev["per_type"]["G7"]["B"], None)
    check("G7 无淘汰动作 伴生A=None", res_noev["per_type"]["G7"]["companion_A"], None)
    check("G7 无淘汰动作 伴生B=None", res_noev["per_type"]["G7"]["companion_B"], None)
    check("G7 null 题数=160", res_noev["per_type"]["G7"]["n_null_rows"], 160)

    print("\n== 6. 采样唯一性与口径 ==")
    gold_facts = []
    for row in dataset:
        if row["expect"]:
            gold_facts.append(gg.fact_key(nodes_by_id[row["expect"][0]]))
    check("gold 题数=1000（G5 主 120 题无 gold）", len(gold_facts), 1000)
    check("题面不泄值（全量）", all(
        gg.norm_text(nodes_by_id[w]["value"]) not in gg.norm_text(r["query"])
        for r in dataset for w in r["writes"] if nodes_by_id.get(w, {}).get("value")), True)
    check("facts_used 有序且去重",
          tree["facts_used"] == sorted(set(tree["facts_used"])), True)

    print("\n== 7. G5 断言 S 不自带未验证标记 ==")
    markers_in_s = [n["id"] for n in tree["nodes"] if n["role"] == "unverified"
                    and any(m in n["text"] for m in gg.UNVERIFIED_MARKERS)]
    check("未验证 S 正文无标记词", markers_in_s, [])

    print()
    if FAILURES:
        print(f"SELFTEST FAIL — {len(FAILURES)} 项")
        for f in FAILURES:
            print("  -", f)
        return 1
    print("SELFTEST OK — 正例全过，作弊臂被逐型抓住，伴生控制有效，G5/G7/null 口径正确")
    return 0


if __name__ == "__main__":
    sys.exit(main())
