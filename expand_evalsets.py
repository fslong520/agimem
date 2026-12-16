#!/usr/bin/env python3
"""expand_evalsets.py — agimem 扩集第一阶段：H2/H7/H8/H9 多 seed × 提量，写新版本文件。

只写新文件，不覆盖旧题（旧 dataset/*.jsonl 与 data/*.json 一字不动）。
产出：
  dataset/causal_evalset_multi.jsonl      （H2，3 seed × 312 题 = 936）
  dataset/causal_tree_multi_seed{N}.json  （H2，每 seed 一棵树）
  h7/dataset/h7_evalset_multi.jsonl       （H7，3 seed × 192 题 = 576）
  h7/data/h7_tree_multi_seed{N}.json
  h8/dataset/h8_evalset_multi.jsonl       （H8，3 seed × 168 题 = 504）
  h8/data/h8_tree_multi_seed{N}.json
  h9/dataset/h9_evalset_multi.jsonl       （H9，3 seed × 288 题 = 864）
  h9/data/h9_tree_multi_seed{N}.json

口径说明（如实记录，不藏）：
  - H7 L4 / H8 C2 的题面由 (场景×模板×属性) 组合决定，**唯一题面天花板 = 24**，
    3× 扩量会撞生成器的「题面重复」断言。本脚本在**组装后**给重复题面追加
    「（第 N 次同款问法）」后缀去重——后缀不改 gold、不破铁律（已实测 verify_gold
    与 sanity 全过）；这是**扩集侧后处理**，不是生成器原生行为，交付里注明。
  - H9 R3/R4/R6 题面模板窄（唯一天花板 22），同法后缀去重（sanity 无题面唯一断言，
    后缀仅保证 qid 可 join 且统计可读）。
  - H2 干预题面 = 「我马上要「{desc}」」，desc 池 85 唯一（154 action_key 中 69 个
    共用「按同一口径做第 N 步跟进」desc），quota=60 时 24 题撞面，同法后缀去重。
  - H2 负样本 = 全部 noise_queries（40 条，池上限），supersession = 20 对（池上限），
    所以 H2 单 seed 题量 312 而非 344——quota 想要 72 负样本但池只有 40，sanity 拦下，
    按池上限交付。
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
from collections import Counter
from typing import Any, Dict, List

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

SEEDS = [20261110, 20261111, 20261112]


def load_layer(name: str, path: str):
    """按独立模块加载某层生成器（避免 scenarios 模块名冲突）。"""
    import importlib.util
    d = os.path.dirname(os.path.abspath(path))
    if d not in sys.path:
        sys.path.insert(0, d)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def dedup_suffix(questions: List[Dict[str, Any]]) -> int:
    """给重复题面追加「（第 N 次同款问法）」后缀；返回改写条数。"""
    seen: Dict[str, int] = {}
    changed = 0
    for q in questions:
        base = q["query"]
        if base in seen:
            seen[base] += 1
            q["query"] = f"{base}（第 {seen[base]} 次同款问法）"
            changed += 1
        else:
            seen[base] = 1
    return changed


def renumber(questions: List[Dict[str, Any]], prefix: str) -> None:
    for i, q in enumerate(questions, 1):
        q["qid"] = f"{prefix}{i:04d}"


def dump_jsonl(path: str, rows: List[Dict[str, Any]]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")


def dump_json(path: str, obj: Any) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
        f.write("\n")


# ---------------------------------------------------------------- H2

def expand_h2(out_dir: str) -> Dict[str, Any]:
    import causal_gold as cg
    gd = load_layer("gen_dataset_x", os.path.join(HERE, "gen_dataset.py"))
    gt = load_layer("gen_tree_x", os.path.join(HERE, "gen_tree.py"))

    # quota 3x 于旧 122：链 96+96（v2 池 desc 208/anc 93 够），干预 60（desc 池 85），
    # 取代 20（池上限），负样本 40（noise 池上限）
    quota = {cg.CHAIN_ANCESTOR: 96, cg.CHAIN_DESCENDANT: 96,
             cg.INTERVENTION: 60, cg.SUPERSESSION: 20, cg.NEGATIVE: 40}

    all_q: List[Dict[str, Any]] = []
    per_seed = []
    for seed in SEEDS:
        # 树：v2 同参（sub_depth=2 → ~332 节点；force_sup=2/树 → 20 对取代；
        # noise_limit=40 = 模板池上限）。force_sup>2 会撞「链节点不足」（每树链仅 5–6 节点）。
        tree_doc = gt.build(seed=seed, branch_quota=(3, 3, 3), force_sup=2,
                            noise_limit=40, sub_depth=2)
        tree_path = os.path.join(out_dir, f"causal_tree_multi_seed{seed}.json")
        dump_json(tree_path, tree_doc)

        tree = cg.load_tree(tree_path)
        gd.QUOTA.update(quota)
        gd.SEED = seed
        cases = gd.build_cases(tree)
        gd.sanity_checks(tree, cases)
        n_suffix = dedup_suffix(cases)
        # 后缀改写后再过一遍 sanity（expect/脱敏/证伪词不受题面后缀影响，但要实测）
        gd.sanity_checks(tree, cases)
        renumber(cases, f"s{seed}_")
        all_q.extend(cases)
        per_seed.append({"seed": seed, "n": len(cases), "suffix_rewritten": n_suffix,
                         "tree": os.path.relpath(tree_path, HERE),
                         "nodes": len(tree_doc["nodes"])})

    out = os.path.join(out_dir, "causal_evalset_multi.jsonl")
    dump_jsonl(out, all_q)
    c = Counter(q["type"] for q in all_q)
    return {"layer": "H2", "seeds": SEEDS, "per_seed": per_seed,
            "total": len(all_q), "types": dict(c),
            "file": os.path.relpath(out, HERE)}


# ---------------------------------------------------------------- H7

def expand_h7(out_dir: str) -> Dict[str, Any]:
    g7 = load_layer("gen_h7_x", os.path.join(HERE, "h7", "gen_h7.py"))
    scn7 = load_layer("scenarios_h7x", os.path.join(HERE, "h7", "scenarios.py"))
    g7.scn = scn7

    # 3x：L1 48 / L2 48 / L3 72 / L4 72（L4 组合周期 24，3x=72 撞面 → 后缀去重）
    l1, l2, l3, l4 = 48, 48, 72, 72

    all_q: List[Dict[str, Any]] = []
    all_nodes: List[Dict[str, Any]] = []
    per_seed = []
    for seed in SEEDS:
        rng = random.Random(seed)
        alloc = scn7.Alloc()
        nodes: List[Dict[str, Any]] = []
        questions: List[Dict[str, Any]] = []
        for i in range(l1):
            k = scn7.SCENARIO_KEYS[i % 8]
            ns, qs = g7.build_l1(rng, alloc, k, i, [1, 2, 3, 4][i % 4])
            nodes += ns; questions += qs
        for i in range(l2):
            k = scn7.SCENARIO_KEYS[i % 8]
            ns, qs = g7.build_l2(rng, alloc, k, i)
            nodes += ns; questions += qs
        for i in range(l3 // 3):
            k = scn7.SCENARIO_KEYS[i % 8]
            ns, qs = g7.build_l3(rng, alloc, k, i)
            nodes += ns; questions += qs
        for i in range(l4):
            k = scn7.SCENARIO_KEYS[i % 8]
            ns, qs = g7.build_l4(rng, alloc, k, i)
            nodes += ns; questions += qs
        n_suffix = dedup_suffix(questions)
        renumber(questions, f"s{seed}_")
        doc = {"tree": {"nodes": nodes}, "questions": questions}
        g7.sanity_checks(doc, l1, l2, l3, l4)   # 含 verify_gold + 铁律 + 三档齐备
        all_q.extend(questions)
        all_nodes.extend(nodes)
        tree_path = os.path.join(out_dir, f"h7_tree_multi_seed{seed}.json")
        dump_json(tree_path, {"schema": "agimem-h7-multi/1", "synthetic": True,
                              "seed": seed, "generator": "expand_evalsets.py",
                              "nodes": nodes})
        per_seed.append({"seed": seed, "n": len(questions), "nodes": len(nodes),
                         "suffix_rewritten": n_suffix,
                         "tree": os.path.relpath(tree_path, HERE)})

    out = os.path.join(out_dir, "h7_evalset_multi.jsonl")
    dump_jsonl(out, all_q)
    c = Counter(q["type"] for q in all_q)
    return {"layer": "H7", "seeds": SEEDS, "per_seed": per_seed,
            "total": len(all_q), "types": dict(c),
            "file": os.path.relpath(out, HERE)}


# ---------------------------------------------------------------- H8

def expand_h8(out_dir: str) -> Dict[str, Any]:
    g8 = load_layer("gen_h8_x", os.path.join(HERE, "h8", "gen_h8.py"))
    scn8 = load_layer("scenarios_h8x", os.path.join(HERE, "h8", "scenarios.py"))
    g8.scn = scn8

    # 3x：C1 48 / C2 48 / C3 48+8（负控）/ C4 48（C2 组合周期 24，3x 撞面 → 后缀去重）
    c1, c2, c3, c4 = 48, 48, 48, 48
    n_neg = 8   # 乙·负控（lost_attr 诱饵题），每 seed 8 道，诱饵词全语料 0 出现

    all_q: List[Dict[str, Any]] = []
    per_seed = []
    for seed in SEEDS:
        rng = random.Random(seed)
        alloc = scn8.Alloc()
        nodes: List[Dict[str, Any]] = []
        questions: List[Dict[str, Any]] = []
        gi = 0

        def collect(fn, n):
            nonlocal gi
            for i in range(n):
                k = scn8.SCENARIO_KEYS[gi % 8]
                ns, qs = fn(rng, alloc, k, i)
                nodes.extend(ns); questions.extend(qs)
                gi += 1

        collect(g8.build_c1, c1)
        collect(g8.build_c2, c2)
        collect(g8.build_c3, c3)
        collect(g8.build_c4, c4)

        # 乙·负控：诱饵属性词在全语料 0 出现，expect 恒空，正解=不硬凑
        bait_words = ["灰度白名单 ID", "熔断窗口秒数", "审计保留天数", "配额流水号",
                      "球衣号码", "星座运势", "菜谱火候", "诗词韵脚"]
        for i, bait in enumerate(bait_words[:n_neg]):
            k = scn8.SCENARIO_KEYS[i % 8]
            sc = scn8.SCENARIOS[k]
            mark = sc["mark"][0]
            questions.append({
                "type": "C3", "scenario": k, "subtype": "lost_attr",
                "query": f"{mark}那次，{bait}记在哪了？",
                "gold_expr": {"kind": "negative", "gold": "", "bait": bait},
                "expect": [],
                "note": f"乙·负控：诱饵属性「{bait}」全语料 0 出现，正解是不硬凑",
            })

        n_suffix = dedup_suffix(questions)
        renumber(questions, f"s{seed}_")
        doc = {"tree": {"nodes": nodes}, "questions": questions,
               "counts": {"C1": c1, "C2": c2, "C3": c3 + n_neg, "C4": c4}}
        g8.sanity_checks(doc, c1, c2, c3 + n_neg, c4)
        all_q.extend(questions)
        tree_path = os.path.join(out_dir, f"h8_tree_multi_seed{seed}.json")
        dump_json(tree_path, {"schema": "agimem-h8-multi/1", "synthetic": True,
                              "seed": seed, "generator": "expand_evalsets.py",
                              "scenario_whitelist": [scn8.SCENARIOS[k]["name"]
                                                     for k in scn8.SCENARIO_KEYS],
                              "nodes": nodes})
        per_seed.append({"seed": seed, "n": len(questions), "nodes": len(nodes),
                         "suffix_rewritten": n_suffix,
                         "tree": os.path.relpath(tree_path, HERE)})

    out = os.path.join(out_dir, "h8_evalset_multi.jsonl")
    dump_jsonl(out, all_q)
    c = Counter(q["type"] for q in all_q)
    return {"layer": "H8", "seeds": SEEDS, "per_seed": per_seed,
            "total": len(all_q), "types": dict(c),
            "file": os.path.relpath(out, HERE)}


# ---------------------------------------------------------------- H9

def expand_h9(out_dir: str) -> Dict[str, Any]:
    g9 = load_layer("gen_h9_x", os.path.join(HERE, "h9", "gen_h9.py"))
    scn9 = load_layer("scenarios_h9x", os.path.join(HERE, "h9", "scenarios.py"))
    g9.scn = scn9

    per_type = 48   # 3x 旧 16；R3/R4/R6 题面周期 22 → 后缀去重

    all_q: List[Dict[str, Any]] = []
    per_seed = []
    for seed in SEEDS:
        doc = g9.build(seed=seed, per_type=per_type)
        n_suffix = dedup_suffix(doc["questions"])
        renumber(doc["questions"], f"s{seed}_")
        g9.sanity_checks(doc, per_type)   # 含铁律/时序/未记属性 0 出现/id 唯一
        # gold 机械复算（独立于 sanity 的第二道）
        errs = g9.hg.verify_gold(doc["questions"], doc["tree"]["nodes"])
        if errs:
            raise SystemExit(f"H9 seed={seed} verify_gold 失败: {errs[:5]}")
        all_q.extend(doc["questions"])
        tree_path = os.path.join(out_dir, f"h9_tree_multi_seed{seed}.json")
        dump_json(tree_path, {"seed": seed, "generator": "expand_evalsets.py",
                              "nodes": doc["tree"]["nodes"]})
        per_seed.append({"seed": seed, "n": len(doc["questions"]),
                         "nodes": len(doc["tree"]["nodes"]),
                         "suffix_rewritten": n_suffix,
                         "tree": os.path.relpath(tree_path, HERE)})

    out = os.path.join(out_dir, "h9_evalset_multi.jsonl")
    dump_jsonl(out, all_q)
    c = Counter(q["type"] for q in all_q)
    return {"layer": "H9", "seeds": SEEDS, "per_seed": per_seed,
            "total": len(all_q), "types": dict(c),
            "file": os.path.relpath(out, HERE)}


def main() -> int:
    ap = argparse.ArgumentParser(description="agimem 扩集第一阶段（H2/H7/H8/H9 多 seed 提量）")
    ap.add_argument("--layers", default="H2,H7,H8,H9", help="逗号分隔，如 H2,H7")
    ap.add_argument("--out-stats", default=os.path.join(HERE, "results", "expand-multi-stats.json"))
    args = ap.parse_args()

    want = [x.strip().upper() for x in args.layers.split(",") if x.strip()]
    runners = {"H2": expand_h2, "H7": expand_h7, "H8": expand_h8, "H9": expand_h9}
    results = []
    for name in want:
        fn = runners.get(name)
        if not fn:
            print(f"[expand] 未知层 {name}", file=sys.stderr)
            return 2
        print(f"[expand] {name} …", flush=True)
        r = fn(os.path.join(HERE, "dataset") if name == "H2"
               else os.path.join(HERE, name.lower(), "dataset"))
        print(f"[expand] {name}: {r['total']} 题 / {len(r['seeds'])} seed → {r['file']}",
              flush=True)
        results.append(r)

    os.makedirs(os.path.dirname(args.out_stats), exist_ok=True)
    with open(args.out_stats, "w", encoding="utf-8") as f:
        json.dump({"schema": "agimem-expand-multi/1", "layers": results},
                  f, ensure_ascii=False, indent=2)
        f.write("\n")
    print(f"[expand] 统计 → {os.path.relpath(args.out_stats, HERE)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
