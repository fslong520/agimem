#!/usr/bin/env python3
"""adapter_langmem.py — LangMem（InMemoryStore）原生臂：G-R 子集 96 题（每题独立库）。

协议（同 governance/collect_g.py / adapters_amem.py 口径）：
- 每题独立进程：LANGMEM_DATA_ROOT=<root>/<qid> 下全新 InMemoryStore，按 row["writes"]
  顺序逐条 store.put(namespace, node_id, {"text": title+"\n"+text})，写完即
  store.search(namespace, query, limit=10) 取系统候选条目，进程退出即库消失。
- 字段映射（偏差①②③）：
  ① LangMem/LangGraph store 条目只有 key/value：node.title 并入 value["text"] 首行；
     value 另带 scenario；created_at/verified_at/stale_after/role 等结构化字段
     不支持（store.put 仅接受 dict value，可写但无检索/过滤语义）→ 不传。
  ② 检索条目 = 系统按嵌入相似度返回的 store 条目（key、value.text、score），
     保序、条目级、与写入条目一一对应。
  ③ 本臂未执行淘汰动作 → 行内缺省 eviction_action（G7 不在 96 子集，无影响）。
- 嵌入：本地依赖 15195 OpenAI 兼容代理（→ 15180 granite-311m-r2 768d），
  EMBED_MODEL_REQUESTED=openai/text-embedding-3-small（仅满足 litellm 模型名前缀
  解析，请求仍发往本地代理，代理回传 granite 768d 向量；见嵌入模型披露）。
- LLM：本臂 **0 次 LLM 调用**（InMemoryStore.put/search 不调 LLM；langmem 的
  manage/search 工具走 LLM，本臂直接用 BaseStore 原语，不用工具层）。
- 复跑依赖：/tmp/gr-more/embed_proxy.py 15195（本仓不保留）；
  15180 嵌入服务；venv（langmem + langgraph + langchain-openai）。

用法：
  python3 governance/adapter_langmem.py --qids gr1-001,gr5-c01   # 冒烟
  python3 governance/adapter_langmem.py --workers 4              # 全量 96
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from multiprocessing import get_context

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

DATASET = os.path.join(HERE, "dataset", "gr_subset96_noG7_evalset.jsonl")
TREE = os.path.join(HERE, "data", "gr_tree.json")
RESULTS = os.path.join(HERE, "results")
OUT_PRED = os.path.join(RESULTS, "gr-subset96-langmem-predictions.jsonl")
OUT_STATS = os.path.join(RESULTS, "gr-subset96-langmem-run-stats.json")

EMBED_URL = "http://127.0.0.1:15195/v1/embeddings"
# 仅用于满足 litellm 模型名前缀解析（openai/ 必需），实际请求发往 EMBED_URL，
# 代理固定转发到 15180 /embed（granite-311m-r2 768d）——见 run-stats 嵌入披露。
EMBED_MODEL_REQUESTED = "openai/text-embedding-3-small"
NS = ("gr",)
TOPK = 10

# worker 进程内全局（spawn 下每进程独立）
G: dict = {}


def log(msg: str) -> None:
    print(f"[langmem {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def load_nodes(tree_path: str) -> dict:
    """全树遍历建 id→node 索引（含伴生/叶子节点，load_tree 的 _by_id 不含全部）。"""
    with open(tree_path, encoding="utf-8") as f:
        tree = json.load(f)
    out: dict = {}

    def walk(n):
        if isinstance(n, dict):
            if isinstance(n.get("id"), str) and "text" in n:
                out[n["id"]] = n
            for v in n.values():
                walk(v)
        elif isinstance(n, list):
            for v in n:
                walk(v)

    walk(tree)
    return out


def init_worker(data_root: str, dataset_path: str, tree_path: str) -> None:
    """worker 初始化：依赖检查、store 工厂、数据装载。"""
    from langchain_openai import OpenAIEmbeddings  # noqa: E402
    from langgraph.store.memory import InMemoryStore  # noqa: E402

    emb = OpenAIEmbeddings(model=EMBED_MODEL_REQUESTED, base_url=EMBED_URL,
                           api_key="dummy", dimensions=768)

    def new_store():
        return InMemoryStore(index={"dims": 768, "embed": emb})

    G["new_store"] = new_store
    G["nodes"] = load_nodes(tree_path)
    G["data_root"] = data_root
    G["dataset_path"] = dataset_path
    with open(dataset_path, encoding="utf-8") as f:
        G["rows"] = {json.loads(x)["qid"]: json.loads(x) for x in f if x.strip()}
    log(f"worker ready data_root={data_root} nodes={len(G['nodes'])}")


def process_one(qid: str) -> dict:
    """单题：独立 store 写入 → 检索 top10 → 库随进程销毁。失败不抛，回 failed 行。"""
    t0 = time.time()
    row = G["rows"][qid]
    nodes = G["nodes"]
    stats = {"qid": qid, "type": row["type"], "companion": bool(row.get("companion")),
             "n_writes": len(row["writes"]), "n_writes_ok": 0, "n_writes_fail": 0,
             "n_hits": 0, "error": None}
    store = None
    try:
        store = G["new_store"]()
        for wid in row["writes"]:
            n = nodes.get(wid)
            if n is None:
                stats["n_writes_fail"] += 1
                stats["error"] = f"write {wid}: node not in tree"
                break
            text = f"{n.get('title') or ''}\n{n.get('text') or ''}"
            last = None
            for attempt in range(3):
                try:
                    store.put(NS, wid, {"text": text,
                                        "scenario": n.get("scenario") or ""})
                    stats["n_writes_ok"] += 1
                    last = None
                    break
                except Exception as e:  # noqa: BLE001
                    last = e
                    time.sleep(3 * (attempt + 1))
            if last is not None:
                stats["n_writes_fail"] += 1
                stats["error"] = f"write {wid}: {type(last).__name__}: {last}"
                break  # 写侧已坏：不再续写，仍按现有库检索
        res = store.search(NS, query=row["query"], limit=TOPK)
        hits = [{"text": (r.value or {}).get("text") or "",
                 "title": "", "score": r.score} for r in res]
        stats["n_hits"] = len(hits)
        stats["hits"] = hits
    except Exception as e:  # noqa: BLE001
        stats["error"] = f"{type(e).__name__}: {e}"
        stats["hits"] = stats.get("hits") or []
    stats["elapsed_s"] = round(time.time() - t0, 1)
    stats["llm_calls"] = 0  # BaseStore 原语不调 LLM
    return stats


def run(qids: list, workers: int, data_root: str,
        dataset_path: str, tree_path: str) -> list:
    os.makedirs(data_root, exist_ok=True)
    ckpt = os.path.join(data_root, "checkpoint.jsonl")
    done: dict = {}
    if os.path.isfile(ckpt):
        for line in open(ckpt, encoding="utf-8"):
            if line.strip():
                st = json.loads(line)
                done[st["qid"]] = st
    todo = [q for q in qids if q not in done]
    if done:
        log(f"resume: checkpoint {len(done)} done, todo {len(todo)}")
    ctx = get_context("spawn")
    results = list(done.values())
    with ProcessPoolExecutor(max_workers=workers, mp_context=ctx,
                             initializer=init_worker,
                             initargs=(data_root, dataset_path, tree_path)) as ex, \
            open(ckpt, "a", encoding="utf-8") as fck:
        futs = {ex.submit(process_one, q): q for q in todo}
        for i, fut in enumerate(as_completed(futs), 1):
            q = futs[fut]
            try:
                st = fut.result()
            except Exception as e:  # noqa: BLE001
                st = {"qid": q, "error": f"worker: {type(e).__name__}: {e}",
                      "hits": [], "n_writes_ok": 0, "n_writes_fail": 0,
                      "n_hits": 0, "elapsed_s": 0, "llm_calls": 0}
            results.append(st)
            fck.write(json.dumps(st, ensure_ascii=False) + "\n")
            fck.flush()
            log(f"[{i}/{len(todo)}] {st['qid']} type={st.get('type')} "
                f"writes_ok={st.get('n_writes_ok')} hits={st.get('n_hits')} "
                f"{st.get('elapsed_s')}s err={st.get('error')}")
    return results


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="LangMem InMemoryStore 臂（G-R 96 子集）")
    ap.add_argument("--dataset", default=DATASET)
    ap.add_argument("--tree", default=TREE)
    ap.add_argument("--qids", default="", help="逗号分隔；缺省=数据集全部")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--data-root", default="/tmp/gr-subset96-langmem-run")
    ap.add_argument("--out", default=OUT_PRED)
    ap.add_argument("--stats", default=OUT_STATS)
    ap.add_argument("--keep-data-root", action="store_true")
    args = ap.parse_args(argv)

    rows = [json.loads(x) for x in open(args.dataset, encoding="utf-8") if x.strip()]
    qids = [x.strip() for x in args.qids.split(",") if x.strip()] or \
        [r["qid"] for r in rows]
    unknown = set(qids) - {r["qid"] for r in rows}
    if unknown:
        print(f"未知 qid: {sorted(unknown)}", file=sys.stderr)
        return 2

    t0 = time.time()
    log(f"start n={len(qids)} workers={args.workers} out={args.out}")
    results = run(qids, args.workers, args.data_root, args.dataset, args.tree)
    wall = round(time.time() - t0, 1)

    by_qid = {r["qid"]: r for r in results}
    order = [r["qid"] for r in rows if r["qid"] in by_qid]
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
        "schema": "agimem-gr-subset96-langmem-run-stats/1",
        "arm": "langmem-inmemstore-brutewrite",
        "system": "langmem (langgraph InMemoryStore), 每题独立进程独立库",
        "llm": "0 次（BaseStore put/search 原语不调 LLM）",
        "embedding": f"{EMBED_MODEL_REQUESTED}（litellm 名前缀）→ 本地 {EMBED_URL} "
                     f"→ 15180 granite-311m-r2 768d（实际向量维度 768）",
        "topk": TOPK,
        "n_questions": len(results),
        "n_writes_total": sum(s.get("n_writes", 0) for s in results),
        "n_writes_ok": sum(s.get("n_writes_ok", 0) for s in results),
        "n_writes_fail": sum(s.get("n_writes_fail", 0) for s in results),
        "n_rows_with_hits": n_hits_rows,
        "llm_calls": 0,
        "wall_seconds": wall,
        "workers": args.workers,
        "eviction_action": None,
        "data_dir_scheme": "每题独立进程 + 独立 InMemoryStore（进程内），"
                           "不落盘；进程退出即销毁；checkpoint 仅记进度",
        "deviations": [
            "LangGraph store 条目无 title 字段：node.title 并入 value.text 首行",
            "created_at/verified_at/stale_after/role 等结构化字段无检索语义，未传"
            "（store.put 仅 key/value dict）",
            "检索条目 = store.search 返回的条目（key、value.text、score，保序）",
            "嵌入模型名请求 openai/text-embedding-3-small 仅为 litellm 前缀解析，"
            "实际向量为 granite-311m-r2 768d（本地代理固定转发）",
            "本臂未执行淘汰动作：行内缺省 eviction_action（G7 不在 96 子集）",
        ],
        "per_type": per_type,
        "per_question": [{k: v for k, v in s.items() if k != "hits"}
                         for s in results],
    }
    with open(args.stats, "w", encoding="utf-8") as f:
        json.dump(stats, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
    log(f"done wall={wall}s hits_rows={n_hits_rows}/{len(results)} "
        f"writes_ok={stats['n_writes_ok']}/{stats['n_writes_total']}")
    log(f"wrote {args.out}\nwrote {args.stats}")
    if not args.keep_data_root:
        shutil.rmtree(args.data_root, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
