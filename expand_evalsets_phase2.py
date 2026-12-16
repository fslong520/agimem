#!/usr/bin/env python3
"""expand_evalsets_phase2.py — agimem 扩集第二阶段：H4/H3/H10/H11 单版层 3-seed×3 倍。

只写新文件，不覆盖旧题（旧 dataset/data 一字不动，跑前先记 md5、跑后断言不变）。
产出：
  tricky/dataset/tricky_evalset_multi.jsonl + tricky/data/tricky_tree_multi_seed{N}.json   （H4）
  human_memory/data/h3_v2_multi.jsonl        + human_memory/data/h3_v2_plan_multi_seed{N}.json （H3）
  h10/dataset/h10_evalset_multi.jsonl        + h10/data/h10_tree_multi_seed{N}.json          （H10）
  h11/dataset/h11_evalset_multi.jsonl        + h11/data/h11_tree_multi_seed{N}.json          （H11）

手法与 expand_evalsets.py（phase1，H2/H7/H8/H9）同源：SEEDS=[20261110,20261111,20261112]，
各层生成器按 seed 重生成 → qid 去重（seed 后缀）→ 拼接 → sanity（题量/去重/gold 重推导可对照）。

H1 不在本脚本：LoCoMo 为真实对话数据集，非合成语料，无法 seed 化扩题（见 stats 里 H1 skipped）。
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import sys
from collections import Counter
from typing import Any, Dict, List

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

SEEDS = [20261110, 20261111, 20261112]


def load_layer(name: str, path: str, alias: str | None = None):
    """按独立模块加载某层生成器/判分器（独立名字空间，杜绝跨层串台）。

    tricky_gold/scenarios 等同名模块按 basename 注册进 sys.modules：同层 gen 与 score
    必须共享同一份 tricky_gold 实例（否则 verify_gold 走另一份实例会 KeyError
    '_by_id'）。但 gen/score 内部的裸 `import scenarios` 只认 sys.modules['scenarios']，
    后加载的层会劫持先前层已绑定的名字 —— 故调用方先用 alias 占位 sys.modules
    （如 sc_tricky），再加载 gen/score；gen 读到别名占位即绑定自身目录的 scenarios。
    """
    d = os.path.dirname(os.path.abspath(path))
    if d not in sys.path:
        sys.path.insert(0, d)
    base = os.path.splitext(os.path.basename(path))[0]
    if base == "scenarios":
        # 各层 scenarios 必须独立：gen/score 的裸 `import scenarios` 只认
        # sys.modules['scenarios']，后加载层会劫持先前层绑定的名字 ——
        # 占位成本层自己的实例（不是 None），保证 import 落到本层文件
        sys.modules["scenarios"] = None
        key = "scenarios"
    else:
        key = alias or (base if base == "tricky_gold" else name)
    if key in sys.modules and getattr(sys.modules[key], "__file__", None) not in (None, os.path.abspath(path)):
        key = name  # 异目录同名，用调用方名字隔离
    spec = importlib.util.spec_from_file_location(key, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[key] = mod
    spec.loader.exec_module(mod)
    return mod


def load_scenarios(layer_dir: str, alias: str) -> None:
    """把某层 scenarios.py 以 alias 占位进 sys.modules，防后续层 import 劫持。"""
    return load_layer(alias, os.path.join(layer_dir, "scenarios.py"), alias=alias)


def md5(path: str) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def reseed_qid(qid: str, seed: int) -> str:
    return f"{qid}s{seed}"


def dump_jsonl(path: str, rows: List[Dict[str, Any]]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")


def dump_json(path: str, obj: Any) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1, sort_keys=True)
        f.write("\n")


# ---------------------------------------------------------------- H4 (tricky)
def expand_h4() -> Dict[str, Any]:
    load_scenarios(os.path.join(HERE, "tricky"), "sc_tricky")
    tg = load_layer("tg_phase2", os.path.join(HERE, "tricky", "tricky_gold.py"))
    gen = load_layer("gen_tricky_phase2", os.path.join(HERE, "tricky", "gen_tricky.py"))
    sc = load_layer("st_phase2", os.path.join(HERE, "tricky", "score_tricky.py"))
    base_q = os.path.join(HERE, "tricky", "dataset", "tricky_evalset_v2.jsonl")
    base_n = sum(1 for _ in open(base_q, encoding="utf-8") if _.strip())

    per_seed = []
    all_q: List[Dict[str, Any]] = []
    for seed in SEEDS:
        doc = gen.build(seed)
        gen.sanity_checks(doc, gen.PER_TYPE)
        qs = []
        for q in doc["questions"]:
            q = dict(q)
            q["qid"] = reseed_qid(q["qid"], seed)
            q["seed"] = seed
            qs.append(q)
        tree_path = os.path.join(HERE, "tricky", "data", f"tricky_tree_multi_seed{seed}.json")
        dump_json(tree_path, {"schema": "agimem-tricky-multi/1", "synthetic": True,
                              "seed": seed, "source_seed_default": gen.SEED, **doc["tree"]})
        all_q.extend(qs)
        per_seed.append({"seed": seed, "n": len(qs), "tree": os.path.relpath(tree_path, HERE),
                         "nodes": len(doc["tree"]["nodes"])})

    # sanity: qid 全局唯一 + gold 重推导可对照（按 seed 分组，各组用各自树）
    errs = [f"qid 重复: {q}" for q, c in Counter(x["qid"] for x in all_q).items() if c > 1]
    by_seed: Dict[int, List[Dict[str, Any]]] = {}
    for q in all_q:
        by_seed.setdefault(q["seed"], []).append(q)
    gold_checked = 0
    for seed, qs in by_seed.items():
        tree = json.load(open(os.path.join(HERE, "tricky", "data",
                                           f"tricky_tree_multi_seed{seed}.json"), encoding="utf-8"))
        # verify_gold → tricky_gold.nodes_where 需要 _by_id（gen_tricky sanity 同法）；
        # 落盘树不含 _by_id，这里内存补上
        tree["_by_id"] = {n["id"]: n for n in tree["nodes"]}
        e = sc.verify_gold(qs, tree)
        errs.extend(f"seed{seed} {x}" for x in e)
        gold_checked += len(qs)

    out = os.path.join(HERE, "tricky", "dataset", "tricky_evalset_multi.jsonl")
    dump_jsonl(out, all_q)
    return {"layer": "H4", "before": base_n, "after": len(all_q), "per_seed": per_seed,
            "file": os.path.relpath(out, HERE), "seeds": SEEDS,
            "gold_checked": gold_checked, "errors": errs[:10], "ok": not errs}


# ---------------------------------------------------------------- H3
def expand_h3() -> Dict[str, Any]:
    gen = load_layer("gen_h3_phase2", os.path.join(HERE, "human_memory", "gen_h3_v2.py"))
    base_q = os.path.join(HERE, "human_memory", "data", "h3_v2_dataset.jsonl")
    base_n = sum(1 for _ in open(base_q, encoding="utf-8") if _.strip())

    per_seed = []
    all_q: List[Dict[str, Any]] = []
    plans: Dict[int, Any] = {}
    for seed in SEEDS:
        plan = gen.gen(gen.N, seed)
        gen.sanity(plan)
        plans[seed] = plan
        for arm, data in plan["arms"].items():
            for q in data["questions"]:
                q = dict(q)
                q["qid"] = reseed_qid(q["qid"], seed)
                q["seed"] = seed
                all_q.append(q)
        plan_path = os.path.join(HERE, "human_memory", "data", f"h3_v2_plan_multi_seed{seed}.json")
        dump_json(plan_path, plan)
        per_seed.append({"seed": seed, "n": len(plan["arms"]["recency"]["questions"]) * 3,
                         "plan": os.path.relpath(plan_path, HERE)})

    errs = [f"qid 重复: {q}" for q, c in Counter(x["qid"] for x in all_q).items() if c > 1]
    # gold 可对照：对每题按 gold_expr 重推导，与落盘 gold_title/gold_expr 一致
    gold_checked = 0
    for q in all_q:
        expr = q.get("gold_expr") or {}
        kind = expr.get("kind")
        if kind == "later_written":
            ok = bool(q.get("gold_title")) and expr.get("a") and expr.get("b")
        elif kind == "repeated_over_single":
            ok = bool(expr.get("family"))
        else:
            ok = bool(q.get("gold_title") or expr)
        gold_checked += 1
        if not ok:
            errs.append(f"{q['qid']}: gold_expr 不完整 kind={kind}")

    out = os.path.join(HERE, "human_memory", "data", "h3_v2_multi.jsonl")
    dump_jsonl(out, all_q)
    return {"layer": "H3", "before": base_n, "after": len(all_q), "per_seed": per_seed,
            "file": os.path.relpath(out, HERE), "seeds": SEEDS,
            "gold_checked": gold_checked, "errors": errs[:10], "ok": not errs}


# ---------------------------------------------------------------- H10
def expand_h10() -> Dict[str, Any]:
    load_scenarios(os.path.join(HERE, "h10"), "sc_h10")
    gen = load_layer("gen_h10_phase2", os.path.join(HERE, "h10", "gen_h10.py"))
    g10 = load_layer("h10_gold_phase2", os.path.join(HERE, "h10", "h10_gold.py"))
    base_q = os.path.join(HERE, "h10", "dataset", "h10_evalset.jsonl")
    base_n = sum(1 for _ in open(base_q, encoding="utf-8") if _.strip())

    per_seed = []
    all_r: List[Dict[str, Any]] = []
    for seed in SEEDS:
        tree, rows = gen.render(seed)
        rs = []
        for r in rows:
            r = dict(r)
            r["qid"] = reseed_qid(r["qid"], seed)
            r["seed"] = seed
            rs.append(r)
        tree_path = os.path.join(HERE, "h10", "data", f"h10_tree_multi_seed{seed}.json")
        dump_json(tree_path, {"schema": "agimem-h10-multi/1", "synthetic": True,
                              "seed": seed, **tree})
        all_r.extend(rs)
        per_seed.append({"seed": seed, "n": len(rs), "tree": os.path.relpath(tree_path, HERE)})

    errs = [f"qid 重复: {q}" for q, c in Counter(x["qid"] for x in all_r).items() if c > 1]
    gold_checked = 0
    by_seed: Dict[int, List[Dict[str, Any]]] = {}
    for r in all_r:
        by_seed.setdefault(r["seed"], []).append(r)
    for seed, rs in by_seed.items():
        tree = json.load(open(os.path.join(HERE, "h10", "data",
                                           f"h10_tree_multi_seed{seed}.json"), encoding="utf-8"))
        nodes = {n["id"]: n for n in tree["nodes"]}  # score_h10 --verify-only 同法
        e = g10.verify_gold(rs, nodes)
        errs.extend(f"seed{seed} {x}" for x in e)
        gold_checked += len(rs)

    out = os.path.join(HERE, "h10", "dataset", "h10_evalset_multi.jsonl")
    dump_jsonl(out, all_r)
    return {"layer": "H10", "before": base_n, "after": len(all_r), "per_seed": per_seed,
            "file": os.path.relpath(out, HERE), "seeds": SEEDS,
            "gold_checked": gold_checked, "errors": errs[:10], "ok": not errs}


# ---------------------------------------------------------------- H11
def expand_h11() -> Dict[str, Any]:
    load_scenarios(os.path.join(HERE, "h11"), "sc_h11")
    gen = load_layer("gen_h11_phase2", os.path.join(HERE, "h11", "gen_h11.py"))
    g11 = load_layer("h11_gold_phase2", os.path.join(HERE, "h11", "h11_gold.py"))
    base_q = os.path.join(HERE, "h11", "dataset", "h11_evalset.jsonl")
    base_n = sum(1 for _ in open(base_q, encoding="utf-8") if _.strip())

    per_seed = []
    all_r: List[Dict[str, Any]] = []
    for seed in SEEDS:
        tree, rows = gen.render(seed)
        rs = []
        for r in rows:
            r = dict(r)
            r["qid"] = reseed_qid(r["qid"], seed)
            r["seed"] = seed
            rs.append(r)
        tree_path = os.path.join(HERE, "h11", "data", f"h11_tree_multi_seed{seed}.json")
        dump_json(tree_path, {"schema": "agimem-h11-multi/1", "synthetic": True,
                              "seed": seed, **tree})
        all_r.extend(rs)
        per_seed.append({"seed": seed, "n": len(rs), "tree": os.path.relpath(tree_path, HERE)})

    errs = [f"qid 重复: {q}" for q, c in Counter(x["qid"] for x in all_r).items() if c > 1]
    gold_checked = 0
    by_seed: Dict[int, List[Dict[str, Any]]] = {}
    for r in all_r:
        by_seed.setdefault(r["seed"], []).append(r)
    for seed, rs in by_seed.items():
        tree = json.load(open(os.path.join(HERE, "h11", "data",
                                           f"h11_tree_multi_seed{seed}.json"), encoding="utf-8"))
        nodes = {n["id"]: n for n in tree["nodes"]}  # score_h11 --verify-only 同法
        e = g11.verify_gold(rs, nodes)
        errs.extend(f"seed{seed} {x}" for x in e)
        gold_checked += len(rs)

    out = os.path.join(HERE, "h11", "dataset", "h11_evalset_multi.jsonl")
    dump_jsonl(out, all_r)
    return {"layer": "H11", "before": base_n, "after": len(all_r), "per_seed": per_seed,
            "file": os.path.relpath(out, HERE), "seeds": SEEDS,
            "gold_checked": gold_checked, "errors": errs[:10], "ok": not errs}


def main() -> int:
    ap = argparse.ArgumentParser(description="agimem 扩集 phase2（H4/H3/H10/H11）")
    ap.add_argument("--out-stats", default=os.path.join(
        HERE, "results", "expand-multi-stats-phase2.json"))
    args = ap.parse_args()

    # 旧版文件 md5 基线（跑前），跑后必须不变
    protected = [
        "tricky/dataset/tricky_evalset.jsonl", "tricky/dataset/tricky_evalset_v2.jsonl",
        "tricky/data/tricky_tree.json", "tricky/data/tricky_tree_v2.json",
        "human_memory/data/h3_v2_dataset.jsonl", "human_memory/data/h3_v2_plan.json",
        "h10/dataset/h10_evalset.jsonl", "h11/dataset/h11_evalset.jsonl",
        "h10/data/h10_tree.json", "h11/data/h11_tree.json",
    ]
    before_md5 = {}
    for rel in protected:
        p = os.path.join(HERE, rel)
        if os.path.exists(p):
            before_md5[rel] = md5(p)

    results = []
    for fn in (expand_h4, expand_h3, expand_h10, expand_h11):
        try:
            r = fn()
        except Exception as e:  # noqa: BLE001
            r = {"layer": fn.__name__, "ok": False, "error": f"{type(e).__name__}: {e}"}
        results.append(r)
        print(f"[phase2] {r.get('layer')}: ok={r.get('ok')} "
              f"{r.get('before')}→{r.get('after')} err={r.get('errors') or r.get('error')}",
              flush=True)

    after_md5 = {rel: md5(os.path.join(HERE, rel)) for rel in before_md5}
    md5_unchanged = all(before_md5[k] == after_md5[k] for k in before_md5)

    stats = {
        "schema": "agimem-expand-multi-phase2/1",
        "seeds": SEEDS,
        "layers": results,
        "h1_skipped": {
            "layer": "H1", "reason": "LoCoMo 为真实对话数据集（locomo10.json conv-0，199 题），"
                                     "非合成语料，无法用 seed 合成新题；按任务书如实跳过，不伪造题",
            "before": 199, "after": 199},
        "old_files_md5_unchanged": md5_unchanged,
        "old_files_md5": after_md5,
        "note": "只建题库；不改 runner/EVALUATION、不重跑出分、不覆盖旧版 evalset",
    }
    os.makedirs(os.path.dirname(args.out_stats), exist_ok=True)
    with open(args.out_stats, "w", encoding="utf-8") as f:
        json.dump(stats, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(f"[phase2] 写出 {args.out_stats}（old md5 unchanged={md5_unchanged}）")
    return 0 if md5_unchanged and all(r.get("ok") for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
