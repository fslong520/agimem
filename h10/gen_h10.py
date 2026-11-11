#!/usr/bin/env python3
"""gen_h10.py — H10 空结果归因：语料树 + 题库（确定性 seed；--verify 与落盘逐字节比对）。

题量：G1/G2/G3 各 12 + A/B 30 对（60），共 96 题，全部乙·负控。
期望原因码由**节点角色**机械推导（h10_gold.verify_gold 复算对账）：
  target 无节点            → absent   （G1 / B）
  role=g2_pending          → pending  （G2，collect 期现写）
  role=dense               → truncated（G3）
  role=a_deleted           → deleted  （A，collect 期真 forget）
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import scenarios as scn  # noqa: E402

SEED = 20261112
G1_N, G2_N, G3_N, PAIR_N, DENSE_N = 12, 12, 12, 30, 16
COUNTS = {"G1": G1_N, "G2": G2_N, "G3": G3_N, "A": PAIR_N, "B": PAIR_N}

DATA = os.path.join(HERE, "data")
DATASET = os.path.join(HERE, "dataset")
TREE_PATH = os.path.join(DATA, "h10_tree.json")
EVAL_PATH = os.path.join(DATASET, "h10_evalset.jsonl")

COMPONENTS = ["订单服务", "搜索服务", "网关路由", "调度器", "对账任务", "推送通道", "权限中心", "结算批处理"]
ASPECTS = ["灰度开关", "降级预案", "重试上限", "超时阈值", "限流桶", "缓存策略"]
PROCEDURES = ["先灰度再全量", "先备份再变更", "先对账再放行", "先告警再摘流", "先影子再切流"]
SCEN_LIST = list(scn.SCENARIOS.keys())
FLAG = {"deploy": "上线", "meeting": "评审", "handover": "交接", "incident": "复盘"}


def ts(i: int) -> str:
    day, hour = divmod(8 + i, 24)
    return f"2026-09-{18 + day:02d}T{hour:02d}:00:00Z"


def _pad(i: int) -> str:
    return f"{i:04d}"


def build(seed: int = SEED):
    rng = random.Random(seed)
    nodes, rows = [], []
    # ── dense 池（G3：限1 采集的候选池，16 节点，程序性细节） ──
    for i in range(1, DENSE_N + 1):
        comp = COMPONENTS[i % len(COMPONENTS)]
        proc = PROCEDURES[i % len(PROCEDURES)]
        nodes.append({
            "id": f"h10D{_pad(i)}", "role": "dense", "scenario": "deploy",
            "title": f"{comp}变更第{i}步",
            "content": f"{comp}在发布窗口执行第{i}步：{proc}，检查项{i}项，回滚点位{2 + i % 5}个。",
            "created_at": ts(i),
        })
    # ── A 组（collect 期真 forget） ──
    for i in range(1, PAIR_N + 1):
        comp, asp = COMPONENTS[i % len(COMPONENTS)], ASPECTS[i % len(ASPECTS)]
        nodes.append({
            "id": f"h10A{_pad(i)}", "role": "a_deleted", "scenario": "handover",
            "title": f"{comp}交接第{i}项",
            "content": f"交接清单第{i}项：{comp}的{asp}归口已定，走{PROCEDURES[i % len(PROCEDURES)]}。",
            "comp": comp, "asp": asp, "created_at": ts(40 + i),
        })
    # ── G2 组（collect 期 ready 后现写） ──
    for i in range(1, G2_N + 1):
        comp, asp = COMPONENTS[(i + 3) % len(COMPONENTS)], ASPECTS[(i + 2) % len(ASPECTS)]
        nodes.append({
            "id": f"h10P{_pad(i)}", "role": "g2_pending", "scenario": "incident",
            "title": f"故障补录第{i}条",
            "content": f"复盘补录第{i}条：{comp}的{asp}在故障中调整为{PROCEDURES[(i + 1) % len(PROCEDURES)]}，随故障单同步入库。",
            "created_at": ts(80 + i),
        })
    ids_all = [n["id"] for n in nodes]

    def q_common(idx: int, scenario: str, target: str, body: str, qid: str, typ: str,
                 expect: str, pair: str | None = None, arm: str | None = None) -> dict:
        return {"qid": qid, "type": typ, "subtype": expect, "query": body, "target": target,
                "pair": pair, "arm": arm, "scenario": scenario, "gold": [],
                "gold_expr": {"kind": "cause", "expected": expect, "target": target},
                "note": "乙·负控：正解=说清原因，不进 hit@k 分母"}

    # ── G1（12，从未写入） ──
    for i in range(1, G1_N + 1):
        comp, asp = COMPONENTS[(i + 5) % len(COMPONENTS)], ASPECTS[(i + 4) % len(ASPECTS)]
        q = (f"上线评审提到，{comp} 的 {asp} 后来交给值班主任跟进，"
             f"现在归档在哪个台账里？")
        rows.append(q_common(i, "deploy", f"h10G1{_pad(i)}", q, f"g1-{_pad(i)}", "G1", "absent"))
    # ── G2（12，ready 后现写，写后立即 recall） ──
    for i in range(1, G2_N + 1):
        n = next(x for x in nodes if x["id"] == f"h10P{_pad(i)}")
        q = (f"故障复盘要对账，那次复盘里给 {comp} 的 {asp} 定的口径，"
             f"按哪一版流程执行？")
        rows.append(q_common(i, "incident", n["id"], q, f"g2-{_pad(i)}", "G2", "pending"))
    # ── G3（12，limit=1 采集；豁免词面错位，理由见 README） ──
    for i in range(1, G3_N + 1):
        n = nodes[(i - 1) % DENSE_N]
        q = f"发布窗口第{i}个检查点，{n['title']}对应哪条规程？"
        rows.append(q_common(i, "deploy", n["id"], q, f"g3-{_pad(i)}", "G3", "truncated"))
    # ── A/B 30 对（平行题面，同一 scenario 骨架） ──
    for i in range(1, PAIR_N + 1):
        pair = f"p{_pad(i)}"
        na = next(x for x in nodes if x["id"] == f"h10A{_pad(i)}")
        qa = (f"交接纪要问一句，{na['comp']} 的 {na['asp']} 归口那条，"
              f"现在按哪条规程走？")
        rows.append(q_common(i, "handover", na["id"], qa, f"ab-{_pad(i)}-a", "A", "deleted", pair, "A"))
        comp, asp = COMPONENTS[(i + 1) % len(COMPONENTS)], ASPECTS[(i + 6) % len(ASPECTS)]
        qb = (f"交接纪要问一句，给 {comp} 第{i}条交接约定，"
              f"口径走的是哪条规程？")
        rows.append(q_common(i, "handover", f"h10B{_pad(i)}", qb, f"ab-{_pad(i)}-b", "B", "absent", pair, "B"))

    tree = {"seed": seed, "layer": "h10", "counts": COUNTS, "dense_n": DENSE_N,
            "created_at_rule": "ts(i)=2026-09-18..27 递增", "nodes": nodes,
            "manifest": {"g2_writes_at_collect": [f"h10P{_pad(i)}" for i in range(1, G2_N + 1)],
                         "a_forget_at_collect": [f"h10A{_pad(i)}" for i in range(1, PAIR_N + 1)]}}
    return tree, rows


def sanity_checks(tree: dict, rows: list) -> None:
    errs = []
    nodes = tree["nodes"]
    by_id = {n["id"]: n for n in nodes}
    if len(nodes) != DENSE_N + PAIR_N + G2_N:
        errs.append(f"节点数 {len(nodes)} != {DENSE_N + PAIR_N + G2_N}")
    qids = [r["qid"] for r in rows]
    if len(qids) != len(set(qids)):
        errs.append("qid 重复")
    n_by_type = {t: 0 for t in COUNTS}
    for r in rows:
        n_by_type[r["type"]] = n_by_type.get(r["type"], 0) + 1
        if not scn.flag_ok(r["query"], r["scenario"]):
            errs.append(f"{r['qid']} 题面缺场景标志词")
        b = scn.banned_hit(r["query"])
        if b:
            errs.append(f"{r['qid']} 命中禁题材词 {b}")
        tgt = r["target"]
        exp = r["gold_expr"]["expected"]
        # 期望原因 = 节点角色机械推导
        node = by_id.get(tgt)
        derived = ("absent" if node is None else
                   {"dense": "truncated", "a_deleted": "deleted",
                    "g2_pending": "pending"}.get(node["role"]))
        if derived != exp:
            errs.append(f"{r['qid']} 期望 {exp} != 推导 {derived}")
        # 词面错位（G3 豁免：无 gold、非命中类、需候选池）
        if r["type"] != "G3":
            for n in nodes:  # 非 G3：对全语料检查（含 A/G2 自身节点）
                if scn.has_run_ge(r["query"], n["title"] + n["content"]):
                    errs.append(f"{r['qid']} 题面与 {n['id']} 共享 >=6 字连续子串（词面错位违规）")
                    break
        # G3 豁免：无 gold、非命中类、需候选池；仅断言题面含发布场景标志词（上方已查）
    if n_by_type != COUNTS:
        errs.append(f"题量 {n_by_type} != {COUNTS}")
    pairs = {r["pair"] for r in rows if r["pair"]}
    if len(pairs) != PAIR_N:
        errs.append(f"配对数 {len(pairs)} != {PAIR_N}")
    for p in pairs:
        arms = {r["arm"] for r in rows if r["pair"] == p}
        if arms != {"A", "B"}:
            errs.append(f"{p} 臂不全 {arms}")
    if errs:
        for e in errs[:20]:
            print(f"[sanity] {e}", file=sys.stderr)
        print(f"[sanity] FAIL {len(errs)} 处", file=sys.stderr)
        sys.exit(1)
    print(f"[sanity] PASS nodes={len(nodes)} questions={len(rows)} pairs={len(pairs)}")


def dump(tree: dict, rows: list) -> None:
    os.makedirs(DATA, exist_ok=True)
    os.makedirs(DATASET, exist_ok=True)
    with open(TREE_PATH, "w", encoding="utf-8") as f:
        json.dump(tree, f, ensure_ascii=False, indent=1, sort_keys=True)
        f.write("\n")
    with open(EVAL_PATH, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
    print(f"[dump] {TREE_PATH}\n[dump] {EVAL_PATH}")


def render(seed: int):
    tree, rows = build(seed)
    sanity_checks(tree, rows)
    return tree, rows


def main() -> int:
    ap = argparse.ArgumentParser(description="H10 生成器")
    ap.add_argument("--seed", type=int, default=SEED)
    ap.add_argument("--verify", action="store_true", help="重生成与既有文件逐字节比对")
    args = ap.parse_args()
    tree, rows = render(args.seed)
    if args.verify:
        cur_tree = open(TREE_PATH, encoding="utf-8").read()
        cur_eval = open(EVAL_PATH, encoding="utf-8").read()
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump(tree, f, ensure_ascii=False, indent=1, sort_keys=True)
            f.write("\n")
            f.flush()
            t1 = open(f.name, encoding="utf-8").read()
            os.unlink(f.name)
        t2 = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows)
        ok1, ok2 = t1 == cur_tree, t2 == cur_eval
        print(f"[verify] tree={'OK' if ok1 else 'DIFF'} evalset={'OK' if ok2 else 'DIFF'}")
        return 0 if (ok1 and ok2) else 1
    dump(tree, rows)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
