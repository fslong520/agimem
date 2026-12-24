#!/usr/bin/env python3
"""adapter_memoryscope.py — MemoryScope（pip memoryscope 0.1.1.0，modelscope）原生臂：G-R 子集 96 题。

版本与环境（2026-12-23 实测）：
- memoryscope==0.1.1.0（PyPI），Python 3.12.2，venv=/tmp/gr-scope/venv
  （独立于系统环境；依赖 llama-index==0.10.45 全家桶、elasticsearch>=8.14、
  llama-index-llms-openai / llama-index-embeddings-openai）。
- 存储：Elasticsearch 8.14.3 容器（docker，名 gr-scope-es，宿主 127.0.0.1:15281
  → 容器 9200，xpack.security=false，单节点，heap 512m）；每题一个独立索引
  gr-<qid>，题毕删除索引。
- LLM：http://127.0.0.1:3425/v1，model=mimo-v2.6-flash（config 的
  generation_model.api_base/api_key 直配 llama-index OpenAI）。
- 嵌入：model=text-embedding-3-small（仅请求名）→ embedding_model.api_base=
  http://127.0.0.1:15280/v1（/tmp/gr-hippo/embed_proxy.py）→ 15180
  granite-311m-r2 768d（实测 768 维）。OPENAI_API_KEY=sk-local（占位）。
  端口段 15280–15299 为 lead 指派（1519x 属他臂）。

协议（同 governance/adapter_langmem.py 口径）：
- 每题独立进程（Pool maxtasksperchild=1，规避 MemoryscopeContext 单例）+ 独立
  ES 索引；按 row["writes"] 顺序逐条调原生操作 add_memory（workflow=add_memory，
  update_memory_worker.from_query → MemoryNode(content=原文) 直插入存储，无 LLM）。
- 检索：原生操作 retrieve_memory（workflow=
  set_query,[extract_time|retrieve_obs_ins,semantic_rank],fuse_rerank），
  query=题面；条目取该 operation.workflow_context 的 RANKED_MEMORY_NODES
  （无则 RETRIEVE_MEMORY_NODES）前 10 条，text=MemoryNode.content、
  score=score_rerank（=score_rank×type_ratio×time_ratio；ranker 关闭时
  score_rank=score_recall 即 ES 余弦）。
- 字段映射（偏差①②③）：
  ① MemoryNode 无 title 字段：node.title 并入 content 首行；created_at 不可传
     （from_query 用写入时刻 timestamp）→ 不传；verified_at/stale_after/role 无。
  ② 检索条目 = 原生 workflow 排序后的 MemoryNode（content + score_rerank），
     与写入条目一一对应。
  ③ 本臂未执行淘汰动作 → 行内缺省 eviction_action（G7 不在 96 子集）。
- 未走 consolidate_memory 后台汇总（异步、跨条目合并，不满足逐条条目级取回）
  → 写入口径=add_memory，见 run-stats.deviations。

用法：
  python3 governance/adapter_memoryscope.py --qids gr1-001,gr5-001   # 冒烟
  python3 governance/adapter_memoryscope.py --workers 4              # 全量 96
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from multiprocessing import get_context

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

DATASET = os.path.join(HERE, "dataset", "gr_subset96_noG7_evalset.jsonl")
TREE = os.path.join(HERE, "data", "gr_tree.json")
RESULTS = os.path.join(HERE, "results")
OUT_PRED = os.path.join(RESULTS, "gr-subset96-memoryscope-predictions.jsonl")
OUT_STATS = os.path.join(RESULTS, "gr-subset96-memoryscope-run-stats.json")

LLM_BASE_URL = "http://127.0.0.1:3425/v1"
LLM_MODEL = "mimo-v2.6-flash"
EMBED_BASE_URL = "http://127.0.0.1:15280/v1"
EMBED_MODEL_REQUESTED = "text-embedding-3-small"  # 仅请求名，实际 granite 768d
ES_URL = "http://127.0.0.1:15281"
TOPK = 10

G: dict = {}

CONFIG_TEMPLATE = """\
global:
  language: cn
  thread_pool_max_workers: 4
  enable_ranker: false
  enable_today_contra_repeat: false
  enable_long_contra_repeat: false
  output_memory_max_count: 20

memory_chat:
  cli_memory_chat:
    class: core.chat.cli_memory_chat
    memory_service: memoryscope_service
    generation_model: generation_model
    stream: false

memory_service:
  memoryscope_service:
    class: core.service.memory_scope_service
    human_name: 用户
    assistant_name: AI
    memory_operations:
      add_memory:
        class: core.operation.frontend_operation
        workflow: add_memory
        description: "add a single observation"
      retrieve_memory:
        class: core.operation.frontend_operation
        workflow: set_query,[extract_time|retrieve_obs_ins,semantic_rank],fuse_rerank
        description: "retrieve long-term memory"

worker:
  set_query:
    class: core.worker.frontend.set_query_worker
  retrieve_obs_ins:
    class: core.worker.frontend.retrieve_memory_worker
    retrieve_obs_top_k: 100
    retrieve_ins_top_k: 100
  extract_time:
    class: core.worker.frontend.extract_time_worker
    generation_model: generation_model
  semantic_rank:
    class: core.worker.frontend.semantic_rank_worker
    rank_model: rank_model
  fuse_rerank:
    class: core.worker.frontend.fuse_rerank_worker
    fuse_score_threshold: 0.01
    fuse_ratio_dict:
      conversation: 0.5
      observation: 1
      obs_customized: 1.2
      insight: 2.0
    fuse_time_ratio: 2.0
  add_memory:
    class: core.worker.backend.update_memory_worker
    method: from_query

model:
  generation_model:
    class: core.models.llama_index_generation_model
    module_name: openai_generation
    model_name: {llm_model}
    model: {llm_model}
    api_base: {llm_base_url}
    api_key: sk-local
    max_tokens: 2000
    temperature: 0.01
  embedding_model:
    class: core.models.llama_index_embedding_model
    module_name: openai_embedding
    model_name: {embed_model}
    model: {embed_model}
    api_base: {embed_base_url}
    api_key: sk-local
  rank_model:
    class: core.models.llama_index_rank_model
    module_name: dashscope_rank
    model_name: gte-rerank
    top_n: 500

memory_store:
  class: core.storage.llama_index_es_memory_store
  embedding_model: embedding_model
  index_name: {index_name}
  es_url: {es_url}
  retrieve_mode: dense

monitor:
  class: core.storage.dummy_monitor
"""


def log(msg: str) -> None:
    print(f"[memoryscope {time.strftime('%H:%M:%S')}]", msg, flush=True)


def load_nodes(tree_path: str) -> dict:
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
    os.environ.setdefault("OPENAI_API_KEY", "sk-local")
    G["data_root"] = data_root
    G["nodes"] = load_nodes(tree_path)
    with open(dataset_path, encoding="utf-8") as f:
        G["rows"] = {json.loads(x)["qid"]: json.loads(x) for x in f if x.strip()}
    log(f"worker ready nodes={len(G['nodes'])}")


def _patch_llama_openai() -> None:
    """llama-index OpenAI 只认其内置模型名表：未知模型名回退默认上下文并按 chat 走。

    仅改 llama_index.llms.openai.base 命名空间内的两个纯函数引用
    （context 尺寸表、is_chat_model），不改发往 LLM 的请求内容。
    """
    if G.get("_patched_llama"):
        return
    import llama_index.llms.openai.base as _ob

    _ob.openai_modelname_to_contextsize = lambda modelname: 131072
    _ob.is_chat_model = lambda model=None, **k: True
    G["_patched_llama"] = True


def _patch_counters() -> None:
    """LLM/嵌入调用计数打点（仅计数，不改行为）。"""
    if G.get("_patched"):
        return
    from memoryscope.core.models.llama_index_generation_model import \
        LlamaIndexGenerationModel
    from memoryscope.core.models.llama_index_embedding_model import \
        LlamaIndexEmbeddingModel

    g_orig = LlamaIndexGenerationModel._call
    e_orig = LlamaIndexEmbeddingModel._call

    def g_call(self, *a, **k):
        G["llm_calls"] = G.get("llm_calls", 0) + 1
        return g_orig(self, *a, **k)

    def e_call(self, *a, **k):
        G["embed_calls"] = G.get("embed_calls", 0) + 1
        return e_orig(self, *a, **k)

    LlamaIndexGenerationModel._call = g_call
    LlamaIndexEmbeddingModel._call = e_call
    G["_patched"] = True


def process_one(qid: str) -> dict:
    """单题：独立进程 + 独立 ES 索引；写入按 writes 顺序，检索取原生 top10。"""
    t0 = time.time()
    row = G["rows"][qid]
    nodes = G["nodes"]
    stats = {"qid": qid, "type": row["type"], "companion": bool(row.get("companion")),
             "n_writes": len(row["writes"]), "n_writes_ok": 0, "n_writes_fail": 0,
             "n_hits": 0, "error": None, "llm_calls": 0, "embed_calls": 0}
    G["llm_calls"] = 0
    G["embed_calls"] = 0
    index_name = f"gr-{qid}"
    ws = os.path.join(G["data_root"], qid)
    shutil.rmtree(ws, ignore_errors=True)
    os.makedirs(ws, exist_ok=True)
    cwd0 = os.getcwd()
    scope = None
    es = None
    try:
        os.chdir(ws)  # memoryscope 日志落 cwd/log，随工作区一并清理
        cfg_path = os.path.join(ws, "config.yaml")
        with open(cfg_path, "w", encoding="utf-8") as f:
            f.write(CONFIG_TEMPLATE.format(llm_model=LLM_MODEL,
                                           llm_base_url=LLM_BASE_URL,
                                           embed_model=EMBED_MODEL_REQUESTED,
                                           embed_base_url=EMBED_BASE_URL,
                                           index_name=index_name,
                                           es_url=ES_URL))
        _patch_llama_openai()
        _patch_counters()

        from memoryscope.constants.common_constants import \
            RETRIEVE_MEMORY_NODES, RANKED_MEMORY_NODES
        from memoryscope.core.memoryscope import MemoryScope

        scope = MemoryScope(config_path=cfg_path)
        svc = scope.context.memory_service_dict["memoryscope_service"]
        svc.init_service()

        for wid in row["writes"]:
            n = nodes.get(wid)
            if n is None:
                stats["n_writes_fail"] += 1
                stats["error"] = f"write {wid}: node not in tree"
                break
            doc = f"{n.get('title') or ''}\n{n.get('text') or ''}"
            try:
                svc.run_operation(name="add_memory", query=doc)
                stats["n_writes_ok"] += 1
            except Exception as e:  # noqa: BLE001
                stats["n_writes_fail"] += 1
                stats["error"] = f"write {wid}: {type(e).__name__}: {e}"
                break

        svc.run_operation(name="retrieve_memory", query=row["query"])
        op = svc._operation_dict["retrieve_memory"]
        wctx = op.workflow_context
        stats["wctx_keys"] = {k: (len(v) if isinstance(v, list) else type(v).__name__)
                              for k, v in wctx.items()}
        # 节点清单不在 workflow_context 顶层：worker 经 memory_manager 按 key 存取
        mm = wctx.get("memory_manager")
        mem_nodes = mm.get_memories(RANKED_MEMORY_NODES) if mm is not None else []
        stats["n_ranked"] = len(mem_nodes)
        if not mem_nodes and mm is not None:
            mem_nodes = mm.get_memories(RETRIEVE_MEMORY_NODES)
        mem_nodes = mem_nodes or []
        hits = []
        for n in mem_nodes[:TOPK]:
            score = getattr(n, "score_rerank", None) or getattr(n, "score_rank", None) \
                or getattr(n, "score_recall", 0.0)
            hits.append({"text": getattr(n, "content", "") or "",
                         "title": "", "score": float(score or 0.0)})
        stats["n_hits"] = len(hits)
        stats["hits"] = hits
        stats["n_mem_nodes"] = len(mem_nodes)
    except Exception as e:  # noqa: BLE001
        import traceback as _tb
        stats["error"] = f"{type(e).__name__}: {e}"
        if os.environ.get("GR_TRACE"):
            stats["error"] += " || " + _tb.format_exc()
        stats["hits"] = stats.get("hits") or []
    finally:
        stats["llm_calls"] = G.get("llm_calls", 0)
        stats["embed_calls"] = G.get("embed_calls", 0)
        try:
            if scope is not None:
                scope.close()
        except Exception as e:  # noqa: BLE001
            stats["error"] = stats.get("error") or f"close: {type(e).__name__}: {e}"
        if os.environ.get("GR_KEEP"):
            stats["keep_ws"] = ws
        else:
            try:
                from elasticsearch import Elasticsearch
                es = es or Elasticsearch(ES_URL)
                es.indices.delete(index=index_name, ignore_unavailable=True)
            except Exception:  # noqa: BLE001
                pass
            os.chdir(cwd0)
            shutil.rmtree(ws, ignore_errors=True)
    stats["elapsed_s"] = round(time.time() - t0, 1)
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
    results = list(done.values())
    ctx = get_context("spawn")
    with ctx.Pool(processes=workers, maxtasksperchild=1,
                  initializer=init_worker,
                  initargs=(data_root, dataset_path, tree_path)) as pool, \
            open(ckpt, "a", encoding="utf-8") as fck:
        for i, st in enumerate(pool.imap_unordered(process_one, todo), 1):
            results.append(st)
            fck.write(json.dumps(st, ensure_ascii=False) + "\n")
            fck.flush()
            log(f"[{i}/{len(todo)}] {st['qid']} type={st.get('type')} "
                f"writes_ok={st.get('n_writes_ok')} hits={st.get('n_hits')} "
                f"llm={st.get('llm_calls')} emb={st.get('embed_calls')} "
                f"{st.get('elapsed_s')}s err={st.get('error')}")
    return results


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="MemoryScope 臂（G-R 96 子集）")
    ap.add_argument("--dataset", default=DATASET)
    ap.add_argument("--tree", default=TREE)
    ap.add_argument("--qids", default="", help="逗号分隔；缺省=数据集全部")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--data-root", default="/tmp/gr-scope/run")
    ap.add_argument("--out", default=OUT_PRED)
    ap.add_argument("--stats", default=OUT_STATS)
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
            "llm_calls": sum(s.get("llm_calls", 0) for s in rs),
            "embed_calls": sum(s.get("embed_calls", 0) for s in rs),
        }
    stats = {
        "schema": "agimem-gr-subset96-memoryscope-run-stats/1",
        "arm": "memoryscope-es-native",
        "system": "memoryscope==0.1.1.0（modelscope MemoryScope），每题独立进程+独立 ES 索引",
        "llm": f"{LLM_MODEL} @ {LLM_BASE_URL}（retrieve_memory 的 extract_time；"
               f"写入 add_memory 不调 LLM）",
        "llm_calls": sum(s.get("llm_calls", 0) for s in results),
        "embed_calls": sum(s.get("embed_calls", 0) for s in results),
        "embedding": f"{EMBED_MODEL_REQUESTED}（请求名）→ 本地 {EMBED_BASE_URL} "
                     f"→ 15180 granite-311m-r2 768d（实测 768 维）",
        "storage": f"Elasticsearch 8.14.3 容器 gr-scope-es @ {ES_URL}，"
                   "每题独立索引 gr-<qid>，题毕删除",
        "topk": TOPK,
        "n_questions": len(results),
        "n_writes_total": sum(s.get("n_writes", 0) for s in results),
        "n_writes_ok": sum(s.get("n_writes_ok", 0) for s in results),
        "n_writes_fail": sum(s.get("n_writes_fail", 0) for s in results),
        "n_rows_with_hits": n_hits_rows,
        "wall_seconds": wall,
        "workers": args.workers,
        "eviction_action": None,
        "data_dir_scheme": "每题独立进程（Pool maxtasksperchild=1，规避 MemoryscopeContext 单例）"
                           "+ 独立 ES 索引；题毕删索引删工作区；checkpoint 仅记进度",
        "deviations": [
            "MemoryNode 无 title 字段：node.title 并入 content 首行（hit.title 置空）",
            "created_at 不可传：add_memory 的 from_query 用写入时刻 timestamp；verified_at/stale_after/role 无",
            "写入口径=add_memory 原生操作（逐条 raw observation 插入，0 LLM）；"
            "未走 consolidate_memory 后台汇总（异步且跨条目合并，不满足逐条条目级取回）",
            "条目取原生 retrieve_memory workflow 的 RANKED_MEMORY_NODES 前10，"
            "score=score_rerank（=score_rank×type_ratio×time_ratio）",
            "enable_ranker=false（系统自带 dashscope rerank 不可用，按系统设计回退 score_recall 即 ES 余弦）",
            "嵌入模型名请求 text-embedding-3-small 仅为请求名，实际向量 granite-311m-r2 768d（本地代理固定转发）",
            "run-stats.embed_calls 只计 memoryscope 模型包装层调用：写入/检索的向量由 llama-index "
            "VectorStoreIndex 直连调用、不经过该包装层，故 embed_calls=0 为计数口径问题而非未嵌入",
            "本臂未执行淘汰动作：行内缺省 eviction_action（G7 不在 96 子集）",
        ],
        "per_type": per_type,
        "per_question": sorted(
            [{k: v for k, v in s.items() if k != "hits"} for s in results],
            key=lambda x: x["qid"]),
        "errors": [{"qid": s["qid"], "error": s["error"]}
                   for s in results if s.get("error")],
    }
    with open(args.stats, "w", encoding="utf-8") as f:
        json.dump(stats, f, ensure_ascii=False, indent=2, sort_keys=True)
    log(f"done n={len(results)} hits_rows={n_hits_rows} "
        f"llm_calls={stats['llm_calls']} wall={wall}s → {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
