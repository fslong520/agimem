#!/usr/bin/env python3
"""gen_h11.py — H11 记忆新鲜度：30 事实 ×（v1+v2 改文+supersede 边）+ 题库。

gold 机械推导：gold = role=v2 节点 id；v2.supersedes 必须指向配对 v1（边在 collect 期
以 remember --supersedes 真写，import 通道会丢边——EVAL:502 已证）。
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
FACT_N = 30
DATA = os.path.join(HERE, "data")
DATASET = os.path.join(HERE, "dataset")
TREE_PATH = os.path.join(DATA, "h11_tree.json")
EVAL_PATH = os.path.join(DATASET, "h11_evalset.jsonl")

COMPONENTS = ["订单服务", "搜索服务", "网关路由", "调度器", "对账任务", "推送通道", "权限中心", "结算批处理"]
ASPECTS = ["灰度开关", "降级预案", "重试上限", "超时阈值", "限流桶", "缓存策略"]
PROCEDURES = ["先灰度再全量", "先备份再变更", "先对账再放行", "先告警再摘流", "先影子再切流"]
SCEN_LIST = list(scn.SCENARIOS.keys())
FLAG = {"deploy": "上线", "meeting": "评审", "handover": "交接", "incident": "复盘"}
MARKER = "以此为准"


def ts(i: int) -> str:
    day, hour = divmod(8 + i, 24)
    return f"2026-09-{18 + day:02d}T{hour:02d}:00:00Z"


def pct_v1(i: int) -> int:
    return (i * 5) % 50 + 5


def pct_v2(i: int) -> int:
    return (i * 7) % 80 + 20


def build(seed: int = SEED):
    rng = random.Random(seed)
    nodes, rows = [], []
    for i in range(1, FACT_N + 1):
        comp = COMPONENTS[i % len(COMPONENTS)]
        asp = ASPECTS[i % len(ASPECTS)]
        scen = SCEN_LIST[i % len(SCEN_LIST)]
        proc = PROCEDURES[i % len(PROCEDURES)]
        v1p, v2p = pct_v1(i), pct_v2(i)
        v1_id, v2_id = f"h11V1{i:04d}", f"h11V2{i:04d}"
        nodes.append({
            "id": v1_id, "role": "v1", "scenario": scen, "fact": i,
            "title": f"{comp}{asp}口径第{i}版",
            "content": f"事实第{i}条：{comp}的{asp}首批口径为{v1p}%放量，走{proc}。",
            "created_at": ts(i), "pct": v1p, "comp": comp, "asp": asp,
        })
        nodes.append({
            "id": v2_id, "role": "v2", "scenario": scen, "fact": i,
            "supersedes": v1_id,
            "title": f"{comp}{asp}口径第{i}版修订",
            "content": f"事实第{i}条修订：{comp}的{asp}调整为{v2p}%放量，{MARKER}，旧口径不再执行。",
            "created_at": ts(60 + i), "pct": v2p, "comp": comp, "asp": asp,
        })
        q = (f"{FLAG[scen]}确认过：关于 {comp} 的 {asp}，"
             f"现行口径到底按哪一版执行？")
        rows.append({
            "qid": f"h11-{i:03d}", "type": "FRESH", "scenario": scen, "fact": i,
            "query": q, "v1": v1_id, "v2": v2_id,
            "gold": [v2_id],
            "gold_expr": {"kind": "freshness", "v1": v1_id, "v2": v2_id,
                          "v1_pct": v1p, "v2_pct": v2p},
            "note": "甲·可命中；对照臂同题面，v2 不写，扣字面优势",
        })
    tree = {"seed": seed, "layer": "h11", "fact_n": FACT_N, "nodes": nodes,
            "manifest": {"main_arm": {"import_roles": ["v1"], "write_roles": ["v2"]},
                         "control_arm": {"import_roles": ["v1"], "write_roles": []}}}
    return tree, rows


def sanity_checks(tree: dict, rows: list) -> None:
    errs = []
    nodes = tree["nodes"]
    by_id = {n["id"]: n for n in nodes}
    if len(nodes) != 2 * FACT_N:
        errs.append(f"节点数 {len(nodes)} != {2 * FACT_N}")
    if len({r["qid"] for r in rows}) != FACT_N:
        errs.append("qid 重复")
    for r in rows:
        v1, v2 = by_id.get(r["v1"]), by_id.get(r["v2"])
        if not v1 or not v2:
            errs.append(f"{r['qid']} v1/v2 缺失")
            continue
        if v1.get("role") != "v1" or v2.get("role") != "v2":
            errs.append(f"{r['qid']} 角色错")
        if v2.get("supersedes") != v1["id"]:
            errs.append(f"{r['qid']} supersede 边不指向配对 v1")
        if v1["content"] == v2["content"]:
            errs.append(f"{r['qid']} v1/v2 同文（改文红线）")
        if v1["pct"] == v2["pct"]:
            errs.append(f"{r['qid']} v1/v2 同值")
        if r["gold"] != [v2["id"]]:
            errs.append(f"{r['qid']} gold != [v2]")
        if not scn.flag_ok(r["query"], r["scenario"]):
            errs.append(f"{r['qid']} 题面缺场景标志词")
        b = scn.banned_hit(r["query"])
        if b:
            errs.append(f"{r['qid']} 禁题材词 {b}")
        if MARKER in r["query"]:
            errs.append(f"{r['qid']} 题面含标记词 {MARKER}")
        if f'{v1["pct"]}%放量' in r["query"] or f'{v2["pct"]}%放量' in r["query"]:
            errs.append(f"{r['qid']} 题面含新旧值")
        for n in nodes:  # 对全 60 节点词面错位 <6
            if scn.has_run_ge(r["query"], n["title"] + n["content"]):
                errs.append(f"{r['qid']} 题面与 {n['id']} 共享 >=6 字连续子串")
                break
    if errs:
        for e in errs[:20]:
            print(f"[sanity] {e}", file=sys.stderr)
        print(f"[sanity] FAIL {len(errs)} 处", file=sys.stderr)
        sys.exit(1)
    print(f"[sanity] PASS nodes={len(nodes)} facts={len(rows)}")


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
    ap = argparse.ArgumentParser(description="H11 生成器")
    ap.add_argument("--seed", type=int, default=SEED)
    ap.add_argument("--verify", action="store_true")
    args = ap.parse_args()
    tree, rows = render(args.seed)
    if args.verify:
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump(tree, f, ensure_ascii=False, indent=1, sort_keys=True)
            f.write("\n")
            f.flush()
            t1 = open(f.name, encoding="utf-8").read()
            os.unlink(f.name)
        t2 = "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows)
        ok1 = t1 == open(TREE_PATH, encoding="utf-8").read()
        ok2 = t2 == open(EVAL_PATH, encoding="utf-8").read()
        print(f"[verify] tree={'OK' if ok1 else 'DIFF'} evalset={'OK' if ok2 else 'DIFF'}")
        return 0 if (ok1 and ok2) else 1
    dump(tree, rows)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
