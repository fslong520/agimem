#!/usr/bin/env python3
"""collect_mem0_gov.py — G/GR 治理层 mem0+LLM 配对臂（与 M1 暴力臂同存储口径，与 L1 同治理口径）。

存储/检索口径（与 collect_g.collect_mem0（M1 臂）逐项对齐）：
  mem0 OSS + bge-m3 ONNX 嵌入（interop/mem0/m3_embedder）+ chroma 本地目录，每题空库重建；
  add(text, user_id, infer=False) 纯逐条嵌入（无 LLM）；查询 search(query, top_k, filters=user_id)。
  与 M1 的唯一差别：bge-m3 模型目录已迁到 ~/.rsrs/accounts/<USER>/models/bge-m3
  （m3_embedder.DEFAULT_M3_DIR 仍指旧路径），本脚本在 register() 前预置 _CORE 覆盖，不改源码。

治理口径（与 collect_g_llm（L1 臂）逐项对齐）：
  同一份 AGENTS.md 治理段 prompt（prompt_sha256 必须等于 L1 的 4bdb86d8…，否则报错停）、
  同一 LLM（mimo-v2.6-flash，effort=none）、同一 judge_write（含候选为空也判一次）、
  同一 classify_history（LLM+正则兜底，或关系）。
  每条 write：add(infer=False) → search(query=title+text, top_k=5) 取 related 候选（mem0 uuid）
  → LLM 判 supersede|attach|unverified|none + old_id → 执行：
    supersede → mem0.update(old_id, metadata={"superseded_by": nid})；
                现行视图查询时 Python 侧滤掉 metadata.superseded_by 非空的条目
                （mem0 原生不滤；历史题不过滤）。
    attach    → mem0.update(old_id, metadata={"attached_to": nid})（mem0 无 parent 边，等价标记）。
    unverified→ mem0.update(nid, metadata={"unverified": True})（metadata-only，不改嵌入）。
    none      → 不动。
  过期变体（gr_tree 中 80 个 stale_after 节点）：metadata-only 标记，
    本臂写入时 metadata={"stale_after": <值>}（查询结果不因之隐藏）；
    mem0 原生 expiration_date 不设——设了会把条目从 search 里隐藏，
    G5 主「asserted==0」会因「不可见」假过（与 R1 空返回同类风险）。

查询：mem0.search(query, top_k=--topk, filters={"user_id": "g-"+qid}) → 现行视图
  （superseded 过滤）→ 组 hits{text,title,score,unverified?}；predictions 逐行追加。

隐私：predictions/trace 只含合成 id（qid/节点 id/动作/耗时），mem0 uuid 不落 predictions；
  trace 若落 uuid 也已脱敏（本脚本 trace 不写 uuid）。

用法：
  python3 governance/collect_mem0_gov.py --yes-isolated --workers 6 \
    --out governance/results/gr-mem0-gov-predictions.jsonl
  # 冒烟 7 题：--qids gr1-001,gr2-001,gr3-001,gr4-001,gr5-001,gr6-001,gr7-001 --out …-smoke.jsonl
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import shutil
import sys
import threading
import time
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
AGI = os.path.dirname(HERE)
for p in (HERE, AGI):
    if p not in sys.path:
        sys.path.insert(0, p)

import g_gold as gg                     # noqa: E402
import collect_g as cg                  # noqa: E402
import collect_g_llm as cgl             # noqa: E402

log = cg.log

GR_DATASET = os.path.join(HERE, "dataset", "gr_evalset.jsonl")
GR_TREE = os.path.join(HERE, "data", "gr_tree.json")
def _default_m3_dir() -> str:
    env = os.environ.get("AGIMEM_M3_DIR")
    if env:
        return env
    base = os.path.expanduser("~/.rsrs/accounts")
    account = os.environ.get("AGIMEM_ACCOUNT") or os.environ.get("RSRS_ACCOUNT")
    if not account and os.path.isdir(base):
        cands = [d for d in sorted(os.listdir(base))
                 if os.path.isdir(os.path.join(base, d, "models", "bge-m3"))]
        account = cands[0] if len(cands) == 1 else ""
    if not account:
        account = os.environ.get("USER", "")
    return os.path.join(base, account, "models", "bge-m3")


M3_DIR = _default_m3_dir()
L1_PROMPT_SHA = "4bdb86d857062a0cceed5161659fe83164a6cde944fe03d7937e60d70d1bdf7a"
DEFAULT_STORE_ROOT = "/tmp/agimem-mem0-gov"


def bootstrap_mem0(m3_dir: str = M3_DIR):
    """预置 bge-m3 核心再 register；不改 m3_embedder 源码（DEFAULT_M3_DIR 指旧路径）。"""
    mem0_dir = os.path.join(AGI, "interop", "mem0")
    if mem0_dir not in sys.path:
        sys.path.insert(0, mem0_dir)
    os.environ.setdefault("MEM0_TELEMETRY", "False")
    import m3_embedder as m3  # noqa: E402
    from mem0 import Memory  # noqa: E402
    if not (os.path.isfile(os.path.join(m3_dir, "tokenizer.json"))
            and os.path.isfile(os.path.join(m3_dir, "onnx", "model_quantized.onnx"))):
        raise SystemExit(f"bge-m3 模型缺失: {m3_dir}")
    if m3._CORE is None:
        m3._CORE = m3.M3OnnxEmbedder(m3_dir)
    m3.register()
    return Memory


def mem0_cfg(store: str, qid: str) -> Dict[str, Any]:
    return {
        "embedder": {"provider": "m3onnx"},
        "vector_store": {"provider": "chroma",
                         "config": {"collection_name": f"g_{qid}", "path": store}},
        "llm": {"provider": "openai", "config": {"api_key": "unused-infer-false"}},
    }


def add_meta(n: Dict[str, Any]) -> Dict[str, Any]:
    """写入时随条目落的 metadata（role/scenario/case 同 M1；stale_after 变体本臂额外标注）。"""
    md: Dict[str, Any] = {"role": n.get("role", ""), "scenario": n.get("scenario", ""),
                          "case": n.get("case", "")}
    if n.get("stale_after"):
        md["stale_after"] = n.get("stale_after") or ""
    return md


def hit_flagged(md: Optional[Dict[str, Any]]) -> bool:
    """现行视图条目是否带未验证/过期标注（读回 metadata 判，供 predictions 回填）。"""
    if not md:
        return False
    for k in ("stale", "unverified", "expired", "stale_after"):
        v = md.get(k)
        if v is True or (isinstance(v, str) and v.strip()):
            return True
    return False


def current_hits(mem: Any, query: str, topk: int, uid: str,
                 include_superseded: bool = False) -> List[Dict[str, Any]]:
    """现行视图：mem0.search topk+超额取回 → 滤掉 superseded_by 非空（历史题不过滤）→ 组 hits。

    include_superseded=True 对齐 L1 历史题口径（respire /recall?include_superseded=1）：
      G6 等历史题须能取回被取代的旧版；非历史题仍滤 superseded（现行视图）。
    """
    d = mem.search(query, top_k=max(topk * 3, 30), filters={"user_id": uid}, threshold=0.0)
    items = d.get("results") if isinstance(d, dict) else (d or [])
    out: List[Dict[str, Any]] = []
    for it in items:
        md = it.get("metadata") or {}
        if not include_superseded and md.get("superseded_by"):
            continue                      # 已被取代，不属现行视图
        hit: Dict[str, Any] = {
            "text": it.get("memory") or it.get("text") or "",
            "title": md.get("title") or "",
            "score": it.get("score"),
        }
        if hit_flagged(md):
            hit["unverified"] = True       # g_gold.hit_flagged 认此字段
        out.append(hit)
        if len(out) >= topk:
            break
    return out


def candidates_from(mem: Any, node: Dict[str, Any], uid: str, nid: str) -> List[Dict[str, Any]]:
    """related 候选：add 之后按「新条目原文」检索 top5，剔除自身（nid）。

    与 L1（respire /remember related）对齐：related 不含刚写入的自身条目。
    （本臂曾把自身列为候选 → LLM 判 supersede(self) → 新条目被滤 → G1/G4/G5/G7 空命中。）
    """
    q = (node.get("title", "") + " " + node.get("text", "")).strip()
    d = mem.search(q, top_k=5, filters={"user_id": uid}, threshold=0.0)
    items = d.get("results") if isinstance(d, dict) else (d or [])
    return [{"id": it.get("id"), "title": (it.get("metadata") or {}).get("title") or "",
             "snippet": (it.get("memory") or "")[:60], "score": it.get("score")}
            for it in items if it.get("id") and it.get("id") != nid]


def apply_action(mem: Any, action: str, old_id: str, nid: str) -> None:
    if action == "supersede":
        mem.update(old_id, metadata={"superseded_by": nid})
    elif action == "attach":
        mem.update(old_id, metadata={"attached_to": nid})
    elif action == "unverified":
        mem.update(nid, metadata={"unverified": True})


def process_row(Memory: Any, row: Dict[str, Any], by_id: Dict[str, Dict[str, Any]],
                ctx: Dict[str, Any]) -> tuple:
    qid = row["qid"]
    t0 = time.time()
    llm: cgl.Llm = ctx["llm"]
    sys_prompt: str = ctx["sys_prompt"]
    store = os.path.join(ctx["store_root"], f"w{ctx['worker']}", qid)
    shutil.rmtree(store, ignore_errors=True)
    os.makedirs(store, exist_ok=True)
    mem = Memory.from_config(mem0_cfg(store, qid))
    uid = "g-" + qid
    trace: List[Dict[str, Any]] = []
    actions = {a: 0 for a in cgl.ACTIONS}
    invalid = 0
    writes = 0
    llm_calls = 0
    llm_ms = 0.0
    try:
        for wi, wid in enumerate(row["writes"]):
            n = by_id[wid]
            r = mem.add(n["text"], user_id=uid, infer=False, metadata=add_meta(n))
            results = (r or {}).get("results") if isinstance(r, dict) else None
            if not results or not results[0].get("id"):
                raise RuntimeError(f"mem0.add failed: {str(r)[:200]}")
            nid = results[0]["id"]
            cands = candidates_from(mem, n, uid, nid)
            # 候选为空也判一次：G5 无来源传言的首条写入没有候选，但须判 unverified 标注
            dec = cgl.judge_write(llm, sys_prompt, n, cands)
            llm_calls += 1
            llm_ms += dec["ms"]
            apply_action(mem, dec["action"], dec["old_id"], nid)
            actions[dec["action"]] += 1
            if dec["invalid"]:
                invalid += 1
            writes += 1
            trace.append({
                "ev": "write", "qid": qid, "idx": wi, "node": wid,
                "related_n": len(cands),
                "candidates": [{"id": c["id"], "title": c["title"],
                                "snippet": c["snippet"][:60], "score": c["score"]}
                               for c in cands],
                "action": dec["action"], "old_id": dec["old_id"], "reason": dec["reason"],
                "llm_ms": round(dec["ms"], 1), "attempts": dec["attempts"],
                "invalid": dec["invalid"],
            })
        hist, hinfo = cgl.classify_history(llm, row["query"])
        llm_calls += 1
        llm_ms += float(hinfo.get("ms") or 0.0)
        hits = current_hits(mem, row["query"], ctx["topk"], uid,
                            include_superseded=bool(hist))
        elapsed = time.time() - t0
        trace.append({
            "ev": "query", "qid": qid, "query": row["query"], "historical": hist,
            "history_info": hinfo, "hits_n": len(hits),
            "flagged_hits": sum(1 for h in hits if h.get("unverified")),
            "elapsed_s": round(elapsed, 1),
        })
        pred: Dict[str, Any] = {"qid": qid, "hits": hits, "eviction_action": True}
        pred.update(ctx.get("row_meta") or {})
        stats = {"qid": qid, "writes": writes, "llm_calls": llm_calls,
                 "llm_ms": round(llm_ms, 1), "actions": actions, "invalid": invalid,
                 "historical": hist, "hits": len(hits), "elapsed_s": round(elapsed, 1)}
        return pred, trace, stats
    finally:
        try:
            mem.close()
        except Exception:  # noqa: BLE001
            pass
        shutil.rmtree(store, ignore_errors=True)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="G/GR 治理层 mem0+LLM 配对臂（进程内 mem0，不碰 15179/不占端口）")
    ap.add_argument("--dataset", default=GR_DATASET)
    ap.add_argument("--tree", default=GR_TREE)
    ap.add_argument("--out", default=os.path.join(HERE, "results", "gr-mem0-gov-predictions.jsonl"))
    ap.add_argument("--trace", default="")
    ap.add_argument("--stats", default="", help="run-stats json（默认 out 同名 -run-stats.json）")
    ap.add_argument("--topk", type=int, default=10)
    ap.add_argument("--qids", default="", help="逗号分隔，只跑这些题")
    ap.add_argument("--resume", action="store_true", help="跳过 out 里已有 qid")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--store-root", default=DEFAULT_STORE_ROOT)
    ap.add_argument("--llm-url", default=os.environ.get("AGIMEM_LLM_URL", cgl.DEFAULT_LLM_URL))
    ap.add_argument("--llm-model", default=os.environ.get("AGIMEM_LLM_MODEL", cgl.DEFAULT_LLM_MODEL))
    ap.add_argument("--llm-effort", default=os.environ.get("AGIMEM_LLM_EFFORT", "none"))
    ap.add_argument("--llm-timeout", type=float, default=120.0)
    ap.add_argument("--llm-max-retries", type=int, default=2)
    ap.add_argument("--agents-md", default=cgl.DEFAULT_AGENTS)
    ap.add_argument("--meta-arm", default="mem0-llm-mimo")
    ap.add_argument("--meta-round", default="")
    ap.add_argument("--meta-background", default="")
    ap.add_argument("--yes-isolated", action="store_true",
                    help="确认操作对象是隔离存储（每题空库；不碰 15179；必填）")
    args = ap.parse_args(argv)

    if not args.yes_isolated:
        print("本脚本只操作隔离存储；确认请加 --yes-isolated", file=sys.stderr)
        return 2

    Memory = bootstrap_mem0()
    tree = gg.load_tree(args.tree)
    rows = cg.load_jsonl(args.dataset)
    by_id = tree["_by_id"]
    qids = {x.strip() for x in args.qids.split(",") if x.strip()} or None
    if qids:
        unknown = qids - {r["qid"] for r in rows}
        if unknown:
            print(f"未知 qid: {sorted(unknown)}", file=sys.stderr)
            return 2
    selected = [r for r in rows if (not qids or r["qid"] in qids)]

    trace_path = args.trace or (os.path.splitext(args.out)[0] + "-trace.jsonl")
    stats_path = args.stats or (os.path.splitext(args.out)[0] + "-run-stats.json")
    sys_prompt, prompt_meta = cgl.build_system_prompt(args.agents_md)
    if prompt_meta["prompt_sha256"] != L1_PROMPT_SHA:
        print(f"prompt_sha 不符 L1：{prompt_meta['prompt_sha256']} ≠ {L1_PROMPT_SHA}；"
              f"AGENTS.md 治理段已变，先复核再跑", file=sys.stderr)
        return 3
    llm = cgl.Llm(args.llm_url, args.llm_model, effort=args.llm_effort,
                  timeout=args.llm_timeout, retries=args.llm_max_retries)

    done_qids = cgl.load_pred_qids(args.out) if args.resume else set()
    todo = [r for r in selected if r["qid"] not in done_qids]
    if not args.resume:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        open(args.out, "w", encoding="utf-8").close()
        open(trace_path, "w", encoding="utf-8").close()
    else:
        os.makedirs(os.path.dirname(os.path.abspath(trace_path)), exist_ok=True)

    args.workers = max(1, int(args.workers))
    os.makedirs(args.store_root, exist_ok=True)
    bg_tag: Any = args.meta_background.strip() if args.meta_background.strip() else 0
    if str(bg_tag).isdigit():
        bg_tag = int(bg_tag)
    row_meta: Dict[str, Any] = {"arm": args.meta_arm, "background": bg_tag}
    if args.meta_round.strip():
        row_meta["round"] = args.meta_round.strip()

    meta_ev = {"ev": "meta", "prompt": prompt_meta, "system_prompt": sys_prompt,
               "llm_model": args.llm_model, "llm_effort": args.llm_effort,
               "retriever": "mem0-dense", "write_mode": "mem0-add+llm-governance",
               "m3_dir": M3_DIR, "store_root": args.store_root, "workers": args.workers,
               "row_meta": row_meta, "selected": [r["qid"] for r in selected]}
    cgl.append_jsonl(trace_path, [meta_ev])

    ctx = {"llm": llm, "sys_prompt": sys_prompt, "topk": args.topk,
           "row_meta": row_meta, "store_root": args.store_root}
    lock = threading.Lock()
    q: "queue.Queue[Dict[str, Any]]" = queue.Queue()
    for r in todo:
        q.put(r)
    state: Dict[str, Any] = {"done": 0, "failed": 0, "writes": 0, "llm_calls": 0,
                             "llm_ms": 0.0, "actions": {a: 0 for a in cgl.ACTIONS},
                             "invalid": 0, "failures": []}
    t_start = time.time()

    def worker_loop(wid: int) -> None:
        while True:
            try:
                row = q.get_nowait()
            except queue.Empty:
                return
            qid = row["qid"]
            wctx = dict(ctx)
            wctx["worker"] = wid
            try:
                pred, trace, stats = process_row(Memory, row, by_id, wctx)
            except Exception as e:  # noqa: BLE001
                with lock:
                    state["failed"] += 1
                    state["failures"].append({"qid": qid, "error": f"{type(e).__name__}: {e}"})
                    cgl.append_jsonl(trace_path, [{"ev": "error", "qid": qid,
                                                   "error": f"{type(e).__name__}: {e}"}])
                    log(f"FAIL {qid}: {type(e).__name__}: {e}")
                q.task_done()
                continue
            with lock:
                cgl.append_jsonl(args.out, [pred])
                cgl.append_jsonl(trace_path, trace)
                state["done"] += 1
                state["writes"] += stats["writes"]
                state["llm_calls"] += stats["llm_calls"]
                state["llm_ms"] += stats["llm_ms"]
                for a in cgl.ACTIONS:
                    state["actions"][a] += stats["actions"][a]
                state["invalid"] += stats["invalid"]
                el = time.time() - t_start
                log(f"{qid} done hits={stats['hits']} writes={stats['writes']} "
                    f"actions={stats['actions']} hist={stats['historical']} "
                    f"q_elapsed={stats['elapsed_s']}s total={state['done']}/{len(todo)} "
                    f"elapsed={el:.1f}s")
            q.task_done()

    threads = [threading.Thread(target=worker_loop, args=(i,), name=f"m0-gov-w{i}", daemon=True)
               for i in range(args.workers)]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        shutil.rmtree(args.store_root, ignore_errors=True)

    elapsed = time.time() - t_start
    n_final = cgl.finalize_predictions(args.out, [r["qid"] for r in rows])
    summary = {
        "schema": "agimem-mem0-gov-run-stats/1",
        "arm": args.meta_arm, "round": args.meta_round or "",
        "dataset": args.dataset, "tree": args.tree, "predictions": args.out,
        "trace": trace_path, "topk": args.topk, "workers": args.workers,
        "m3_dir": M3_DIR, "write_mode": "mem0-add+llm-governance",
        "retriever": "mem0-dense", "llm_model": args.llm_model, "llm_effort": args.llm_effort,
        "prompt_sha256": prompt_meta["prompt_sha256"], "prompt_chars": prompt_meta["prompt_chars"],
        "elapsed_s": round(elapsed, 1), "done": state["done"], "failed": state["failed"],
        "failures": state["failures"], "writes": state["writes"],
        "llm_calls": state["llm_calls"], "llm_ms_total": round(state["llm_ms"], 1),
        "llm_ms_avg": round(state["llm_ms"] / state["llm_calls"], 1) if state["llm_calls"] else 0,
        "actions": state["actions"], "invalid": state["invalid"],
        "predictions_rows": n_final,
        "deviations": [
            "bge-m3 模型目录迁移至 ~/.rsrs/accounts/<USER>/models/bge-m3（预置 m3._CORE，不改源码）",
            "stale_after 变体用 metadata 标注、不设 mem0 expiration_date（避免 search 隐藏致 G5 假过）",
            "现行视图 superseded 过滤在 Python 侧（mem0 原生不滤）",
            "attach 用 metadata.attached_to 等价标记（mem0 无 parent 边）",
            "related 候选用 add 后按新条目原文检索 top5（id 为 mem0 uuid）",
        ],
    }
    with open(stats_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2, sort_keys=True)
    cgl.append_jsonl(trace_path, [summary])
    log("SUMMARY " + json.dumps({k: summary[k] for k in
                                 ("done", "failed", "writes", "llm_calls", "llm_ms_avg",
                                  "actions", "predictions_rows", "elapsed_s")},
                                ensure_ascii=False))
    return 0 if state["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
