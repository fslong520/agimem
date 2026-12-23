#!/usr/bin/env python3
"""adapter_lightrag.py — LightRAG 原生臂：G-R 子集 96 题（每题独立库）。

协议（与 governance/collect_g.py 同口径，适配 LightRAG 1.5.8 原生 API）：
- 每题独立 working_dir（<run-root>/<qid>，全隔离 /tmp），按 row["writes"] 顺序
  逐条 rag.ainsert(f"{node.title}\\n{node.text}")（每写=一文档；node 来自
  gr_tree.json 的 _by_id）。
- 检索：rag.aquery_data(query, QueryParam(mode="naive", only_need_context=True,
  chunk_top_k=10, top_k=10)) → data.chunks 有序条目（向量相似度序），取前 10。
- 条目映射：text=chunk.content（含 title\\ntext 整文档）；title=""（LightRAG chunk
  无独立 title 字段）；score=序号占位（0=最优；LightRAG naive 不返回相似度分）。
- 嵌入：本地代理 127.0.0.1:15193 → 15180 granite-311m-r2 768d（numpy 2D）。
- LLM：127.0.0.1:3425 xiaomi/mimo-v2.6-flash，仅抽取管线用（naive 查询不调 LLM）。

偏差披露（见 run-stats.deviations）：
- naive+only_need_context：无关键词抽取、无 LLM 生成、无 stale/历史视图、无治理动作。
- LightRAG 无淘汰能力 → eviction_action 行内缺省（README §十二/§七）。
- 本臂无 title 独立字段：title 并入 content 首行（同 A-MEM 口径）。
- created_at/时序未传（LightRAG ainsert 无逐文档时序字段；检索不依赖时序）。

用法：
  python3 governance/adapter_lightrag.py --qids gr1-001,gr5-c01   # 冒烟
  python3 governance/adapter_lightrag.py --workers 4              # 全量 96
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
import time
import urllib.request
from datetime import datetime

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

DATASET = os.path.join(HERE, "dataset", "gr_subset96_noG7_evalset.jsonl")
TREE = os.path.join(HERE, "data", "gr_tree.json")
RESULTS = os.path.join(HERE, "results")
OUT_PRED = os.path.join(RESULTS, "gr-subset96-lightrag-predictions.jsonl")
OUT_STATS = os.path.join(RESULTS, "gr-subset96-lightrag-run-stats.json")

EMBED_PROXY = "http://127.0.0.1:15193/v1/embeddings"
EMBED_MODEL = "granite-311m-r2"
EMBED_DIM = 768
LLM_BASE = "http://127.0.0.1:3425/v1"
LLM_MODEL = "xiaomi/mimo-v2.6-flash"
TOPK = 10

G = {"llm_calls": 0, "embed_calls": 0}


def log(msg: str) -> None:
    print(f"[lightrag {time.strftime('%H:%M:%S')}] {msg}", flush=True)


# ---------------------------------------------------------------- embedding
def _embed_sync(texts: list[str]) -> list[list[float]]:
    payload = {"model": EMBED_MODEL, "input": texts}
    req = urllib.request.Request(
        EMBED_PROXY, data=json.dumps(payload, ensure_ascii=False).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as r:
        d = json.loads(r.read())
    return [x["embedding"] for x in d["data"]]


async def embed_func(texts):
    if isinstance(texts, str):
        texts = [texts]
    G["embed_calls"] += 1
    vecs = await asyncio.to_thread(_embed_sync, [str(t) for t in texts])
    return np.array(vecs, dtype=np.float32)


# ---------------------------------------------------------------- llm
async def llm_func(*args, **kwargs):
    prompt = args[0] if args else kwargs.get("prompt", "")
    system_prompt = args[1] if len(args) > 1 else kwargs.get("system_prompt")
    history = args[2] if len(args) > 2 else kwargs.get("history_messages", [])
    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": str(system_prompt)})
    for m in (history or []):
        messages.append(m)
    messages.append({"role": "user", "content": str(prompt)})
    payload = {"model": LLM_MODEL, "messages": messages, "temperature": 0}
    rf = kwargs.get("response_format")
    if rf:
        payload["response_format"] = rf
    req = urllib.request.Request(
        f"{LLM_BASE}/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode(),
        headers={"Content-Type": "application/json"})

    def _call():
        last = None
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=300) as r:
                    d = json.loads(r.read())
                return d["choices"][0]["message"]["content"]
            except Exception as e:  # noqa: BLE001
                last = e
                time.sleep(3 * (attempt + 1))
        raise last

    G["llm_calls"] += 1
    return await asyncio.to_thread(_call)


# ---------------------------------------------------------------- per-question
async def process_one(qid: str, row: dict, by_id: dict, run_root: str) -> dict:
    from lightrag import LightRAG, QueryParam
    from lightrag.utils import EmbeddingFunc

    t0 = time.time()
    G["llm_calls"] = 0  # 每题独立计数（worker 进程内串行）
    qdir = os.path.join(run_root, qid)
    shutil.rmtree(qdir, ignore_errors=True)
    os.makedirs(qdir, exist_ok=True)
    stats = {"qid": qid, "type": row.get("type"),
             "companion": bool(row.get("companion")),
             "n_writes": len(row.get("writes", [])), "n_writes_ok": 0,
             "n_writes_fail": 0, "n_hits": 0, "n_chunks_found": 0,
             "llm_calls": 0, "error": None, "hits": []}
    try:
        rag = LightRAG(
            working_dir=qdir,
            llm_model_func=llm_func,
            embedding_func=EmbeddingFunc(
                embedding_dim=EMBED_DIM, max_token_size=8192,
                model_name=EMBED_MODEL, func=embed_func),
            enable_llm_cache=False,
            cosine_better_than_threshold=0.0,
        )
        await rag.initialize_storages()
        try:
            docs = []
            ids = []
            for wid in row.get("writes", []):
                n = by_id[wid]
                docs.append(f"{n.get('title') or ''}\n{n.get('text') or ''}")
                ids.append(f"{qid}-{wid}")
            try:
                await rag.ainsert(docs, ids=ids)
                stats["n_writes_ok"] = len(docs)
            except Exception as e:  # noqa: BLE001
                stats["n_writes_fail"] = len(docs)
                stats["error"] = f"insert: {type(e).__name__}: {e}"

            qp = QueryParam(mode="naive", only_need_context=True,
                            chunk_top_k=TOPK, top_k=TOPK)
            res = await rag.aquery_data(row["query"], qp)
            chunks = ((res or {}).get("data") or {}).get("chunks") or []
            stats["n_chunks_found"] = len(chunks)
            hits = []
            for i, c in enumerate(chunks[:TOPK]):
                content = c.get("content") or ""
                if not content.strip():
                    continue
                hits.append({"text": content, "title": "", "score": i})
            stats["n_hits"] = len(hits)
            stats["hits"] = hits
            if not stats["error"]:
                shutil.rmtree(qdir, ignore_errors=True)  # 成功即清
        finally:
            await rag.finalize_storages()
    except Exception as e:  # noqa: BLE001
        stats["error"] = f"{type(e).__name__}: {e}"
        stats["hits"] = stats.get("hits") or []
    stats["elapsed_s"] = round(time.time() - t0, 1)
    stats["llm_calls"] = G["llm_calls"]
    return stats


W = {}


def init_worker(run_root: str, dataset_path: str, tree_path: str) -> None:
    """worker 进程初始化：加载数据集/树到进程内全局（spawn 下每进程独立）。"""
    import g_gold as gg
    tree = gg.load_tree(tree_path)
    with open(dataset_path, encoding="utf-8") as f:
        rows = {json.loads(x)["qid"]: json.loads(x) for x in f if x.strip()}
    W["run_root"] = run_root
    W["by_id"] = tree["_by_id"]
    W["rows"] = rows
    log(f"worker ready run_root={run_root}")


def process_one_sync(qid: str) -> dict:
    """worker 进程内：asyncio.run 单题（一进程同时仅一个 LightRAG 实例）。"""
    return asyncio.run(process_one(qid, W["rows"][qid], W["by_id"], W["run_root"]))


def run(qids, run_root, workers, dataset_path, tree_path, ckpt_path) -> list:
    os.makedirs(run_root, exist_ok=True)
    done = {}
    if os.path.isfile(ckpt_path):
        for line in open(ckpt_path, encoding="utf-8"):
            if line.strip():
                st = json.loads(line)
                done[st["qid"]] = st
    todo = [q for q in qids if q not in done]
    if done:
        log(f"resume: checkpoint {len(done)} done, todo {len(todo)}")
    results = dict(done)
    if todo:
        from concurrent.futures import ProcessPoolExecutor, as_completed
        from multiprocessing import get_context
        ctx = get_context("spawn")
        with ProcessPoolExecutor(max_workers=workers, mp_context=ctx,
                                 initializer=init_worker,
                                 initargs=(run_root, dataset_path, tree_path)) as ex, \
                open(ckpt_path, "a", encoding="utf-8") as fck:
            futs = {ex.submit(process_one_sync, q): q for q in todo}
            for i, fut in enumerate(as_completed(futs), 1):
                q = futs[fut]
                try:
                    st = fut.result()
                except Exception as e:  # noqa: BLE001
                    st = {"qid": q, "error": f"worker: {type(e).__name__}: {e}",
                          "hits": [], "n_writes_ok": 0, "n_writes_fail": 0,
                          "n_hits": 0, "n_chunks_found": 0, "llm_calls": 0,
                          "elapsed_s": 0}
                fck.write(json.dumps(st, ensure_ascii=False) + "\n")
                fck.flush()
                results[q] = st
                log(f"[{i}/{len(todo)}] {st['qid']} type={st.get('type')} "
                    f"writes_ok={st.get('n_writes_ok')} hits={st.get('n_hits')} "
                    f"chunks={st.get('n_chunks_found')} {st.get('elapsed_s')}s "
                    f"err={st.get('error')}")
    return [results[q] for q in qids if q in results]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="LightRAG 原生臂（G-R 子集）")
    ap.add_argument("--dataset", default=DATASET)
    ap.add_argument("--tree", default=TREE)
    ap.add_argument("--qids", default="", help="逗号分隔；缺省=数据集全部")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--run-root", default="/tmp/gr-subset96-lightrag-run")
    ap.add_argument("--out", default=OUT_PRED)
    ap.add_argument("--stats", default=OUT_STATS)
    ap.add_argument("--keep-run-root", action="store_true")
    args = ap.parse_args(argv)

    rows_list = [json.loads(x) for x in open(args.dataset, encoding="utf-8")
                 if x.strip()]
    import g_gold as gg
    tree = gg.load_tree(args.tree)
    by_id = tree["_by_id"]
    rows = {r["qid"]: r for r in rows_list}
    qids = [x.strip() for x in args.qids.split(",") if x.strip()] or \
        [r["qid"] for r in rows_list]
    unknown = set(qids) - set(rows)
    if unknown:
        print(f"未知 qid: {sorted(unknown)}", file=sys.stderr)
        return 2

    t0 = time.time()
    log(f"start n={len(qids)} workers={args.workers} out={args.out}")
    results = run(qids, args.run_root, args.workers, args.dataset, args.tree,
                  os.path.join(args.run_root, "checkpoint.jsonl"))
    wall = round(time.time() - t0, 1)

    by_qid = {r["qid"]: r for r in results}
    order = [r["qid"] for r in rows_list if r["qid"] in by_qid]
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    n_hits_rows = 0
    with open(args.out, "w", encoding="utf-8") as f:
        for qid in order:
            st = by_qid[qid]
            row = {"qid": qid, "hits": st.get("hits") or []}
            f.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
            if row["hits"]:
                n_hits_rows += 1

    per_type: dict = {}
    for t in ["G1", "G2", "G3", "G4", "G5", "G6", "G7"]:
        rs = [s for s in results if s.get("type") == t]
        per_type[t] = {
            "n_questions": len(rs),
            "n_writes": sum(s.get("n_writes", 0) for s in rs),
            "n_writes_ok": sum(s.get("n_writes_ok", 0) for s in rs),
            "n_writes_fail": sum(s.get("n_writes_fail", 0) for s in rs),
            "n_hits_total": sum(s.get("n_hits", 0) for s in rs),
            "n_empty_hits": sum(1 for s in rs if not s.get("n_hits")),
            "n_failed": sum(1 for s in rs if s.get("error")),
        }
    stats = {
        "schema": "agimem-gr-subset96-lightrag-run-stats/1",
        "arm": "lightrag-native-naive-context",
        "system": "LightRAG 1.5.8, 每题独立 working_dir (/tmp 隔离)",
        "llm": f"{LLM_MODEL} @ {LLM_BASE}（仅抽取管线；naive 查询不调 LLM）",
        "embedding": f"{EMBED_MODEL} 768d @ {EMBED_PROXY} (→15180)",
        "topk": TOPK,
        "n_questions": len(results),
        "n_writes_total": sum(s.get("n_writes", 0) for s in results),
        "n_writes_ok": sum(s.get("n_writes_ok", 0) for s in results),
        "n_writes_fail": sum(s.get("n_writes_fail", 0) for s in results),
        "n_rows_with_hits": n_hits_rows,
        "llm_calls": sum(s.get("llm_calls", 0) for s in results),
        "wall_seconds": wall,
        "workers": args.workers,
        "eviction_action": None,
        "g7_not_in_subset": True,
        "deviations": [
            "naive+only_need_context：无关键词抽取、无 LLM 生成、无 stale/历史视图、无治理动作",
            "LightRAG 无淘汰能力：eviction_action 行内缺省（README §十二/§七）",
            "LightRAG chunk 无独立 title 字段：title 并入 content 首行",
            "created_at/时序未传（ainsert 无逐文档时序字段；检索不依赖时序）",
            "score=序号占位（naive 不返回相似度分）",
            "cosine_better_than_threshold=0.0（避免阈值过滤，确保取满 top10）",
        ],
        "per_type": per_type,
        "per_question": [{k: v for k, v in s.items() if k != "hits"}
                         for s in results],
    }
    with open(args.stats, "w", encoding="utf-8") as f:
        json.dump(stats, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
    log(f"done wall={wall}s hits_rows={n_hits_rows}/{len(results)} "
        f"writes_ok={stats['n_writes_ok']}/{stats['n_writes_total']} "
        f"llm_calls={stats['llm_calls']}")
    log(f"wrote {args.out}\nwrote {args.stats}")
    if not args.keep_run_root:
        shutil.rmtree(args.run_root, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
