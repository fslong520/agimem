#!/usr/bin/env python3
"""adapter_hipporag.py — HippoRAG 2（pip hipporag 2.0.0a4）原生臂：G-R 子集 96 题（每题独立库）。

版本与环境（2026-12-23 实测）：
- hipporag==2.0.0a4（PyPI 唯一系列，HippoRAG 2 alpha），Python 3.12.2；
  venv=/tmp/gr-hippo/venv（--system-site-packages，复用系统 torch 2.13.0+cpu /
  transformers 4.45.2 装于 venv / pandas / numpy），依赖 python_igraph==0.11.8、
  boto3、litellm==1.73.1、filelock、tenacity、tiktoken、openai<2、einops、pyarrow、
  gritlm==1.0.2（--no-deps）。
- vllm==0.6.6.post1 未装（会拉 CUDA 版 torch 数 GB；本臂 online OpenIE 不走离线
  vLLM 路径）→ 注入 import stub（vllm/__init__.py 等，实际调用即 raise）使包可导入；
  hipporag/embedding_model/OpenAI.py 错误路径 `except: ipdb.set_trace()` 改为 `raise`
  （仅错误路径，正常路径未改）。两处均为环境适配，见 run-stats.deviations。
- LLM：http://127.0.0.1:3425/v1，model=mimo-v2.6-flash（OpenAI 兼容）；
  OPENAI_API_KEY=sk-local（占位，本地服务不校验）。
- 嵌入：请求名 text-embedding-3-small（仅用于路由到 OpenAIEmbeddingModel 与标签），
  经 /tmp/gr-hippo/embed_proxy.py 监听 127.0.0.1:15280/v1/embeddings →
  127.0.0.1:15180 /embed（granite-311m-r2 768d，实测返回 768 维）。
  启动：python3 /tmp/gr-hippo/embed_proxy.py --port 15280 --upstream http://127.0.0.1:15180

协议（同 governance/adapter_langmem.py 口径）：
- 每题独立 workspace（save_dir）全新库；按 row["writes"] 顺序逐条
  h.index([title+"\\n"+text])（HippoRAG 写入=add_documents/index，含 OpenIE 抽取）；
  写完 h.retrieve([query], num_to_retrieve=10) 取系统 top10 条目原文与分数。
- 字段映射（偏差①②③）：
  ① HippoRAG 条目只有 passage 文本（chunk 内容）：node.title 并入文本首行；
     created_at / verified_at / stale_after / role 无对应字段 → 不传。
  ② 检索条目 = retrieve 返回的 passage 原文（docs）与分数（doc_scores，
     PPR 归一权重），与写入条目一一对应（content 即写入文本，可回映射节点）。
  ③ 本臂未执行淘汰动作 → 行内缺省 eviction_action（G7 不在 96 子集，无影响）。
- 识别记忆（Recognition Memory）rerank 若 LLM 输出解析失败 → 回退 dense passage
  retrieval，按题计数 dpr_fallback 记入 run-stats。
- 每题独立进程级计数：llm_calls（含 openie NER/三元组 + query rerank）、缓存命中。

用法：
  python3 governance/adapter_hipporag.py --qids gr1-001,gr5-c01   # 冒烟
  python3 governance/adapter_hipporag.py --workers 4              # 全量 96
"""
from __future__ import annotations

import argparse
import json
import logging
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
OUT_PRED = os.path.join(RESULTS, "gr-subset96-hipporag-predictions.jsonl")
OUT_STATS = os.path.join(RESULTS, "gr-subset96-hipporag-run-stats.json")

LLM_BASE_URL = "http://127.0.0.1:3425/v1"
LLM_MODEL = "mimo-v2.6-flash"
EMBED_URL = "http://127.0.0.1:15280/v1/embeddings"
# 仅用于路由到 OpenAIEmbeddingModel（_get_embedding_model_class 判 "text-embedding"）
# 与 working_dir 标签；请求发往本地代理，代理回传 granite-311m-r2 768d 向量。
EMBED_MODEL_REQUESTED = "text-embedding-3-small"
TOPK = 10

# worker 进程内全局（spawn 下每进程独立）
G: dict = {}


def log(msg: str) -> None:
    print(f"[hipporag {time.strftime('%H:%M:%S')}]", msg, flush=True)


def load_nodes(tree_path: str) -> dict:
    """全树遍历建 id→node 索引（含伴生/叶子节点）。"""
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


class _FallbackHandler(logging.Handler):
    """统计识别记忆回退 dense passage retrieval 的次数（按题重置）。"""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            if "No facts found after reranking" in record.getMessage():
                G["dpr_fallback"] = G.get("dpr_fallback", 0) + 1
        except Exception:  # noqa: BLE001
            pass


def init_worker(data_root: str, dataset_path: str, tree_path: str) -> None:
    """worker 初始化：环境变量、LLM 调用计数打点、数据装载。"""
    os.environ.setdefault("OPENAI_API_KEY", "sk-local")

    from hipporag.llm.openai_gpt import CacheOpenAI  # noqa: E402

    if not G.get("_patched"):
        orig_infer = CacheOpenAI.infer

        def counting_infer(self, *a, **k):
            out = orig_infer(self, *a, **k)
            G["llm_calls"] = G.get("llm_calls", 0) + 1
            try:
                if len(out) >= 3 and out[2]:
                    G["llm_cache_hits"] = G.get("llm_cache_hits", 0) + 1
            except Exception:  # noqa: BLE001
                pass
            return out

        CacheOpenAI.infer = counting_infer
        lg = logging.getLogger("hipporag.HippoRAG")
        lg.setLevel(logging.INFO)
        lg.addHandler(_FallbackHandler())
        G["_patched"] = True

    G["nodes"] = load_nodes(tree_path)
    G["data_root"] = data_root
    with open(dataset_path, encoding="utf-8") as f:
        G["rows"] = {json.loads(x)["qid"]: json.loads(x) for x in f if x.strip()}
    log(f"worker ready data_root={data_root} nodes={len(G['nodes'])}")


def process_one(qid: str) -> dict:
    """单题：独立 workspace 写入 → 检索 top10 → 工作区随题清理。失败不抛，回 failed 行。"""
    from hipporag import HippoRAG  # noqa: E402
    from hipporag.utils.config_utils import BaseConfig  # noqa: E402

    t0 = time.time()
    row = G["rows"][qid]
    nodes = G["nodes"]
    stats = {"qid": qid, "type": row["type"], "companion": bool(row.get("companion")),
             "n_writes": len(row["writes"]), "n_writes_ok": 0, "n_writes_fail": 0,
             "n_hits": 0, "error": None, "llm_calls": 0, "llm_cache_hits": 0,
             "dpr_fallback": 0}
    G["llm_calls"] = 0
    G["llm_cache_hits"] = 0
    G["dpr_fallback"] = 0
    ws = os.path.join(G["data_root"], qid)
    shutil.rmtree(ws, ignore_errors=True)
    try:
        cfg = BaseConfig(save_dir=ws)
        h = HippoRAG(global_config=cfg,
                     llm_model_name=LLM_MODEL,
                     llm_base_url=LLM_BASE_URL,
                     embedding_model_name=EMBED_MODEL_REQUESTED,
                     embedding_base_url=EMBED_URL)
        for wid in row["writes"]:
            n = nodes.get(wid)
            if n is None:
                stats["n_writes_fail"] += 1
                stats["error"] = f"write {wid}: node not in tree"
                break
            doc = f"{n.get('title') or ''}\n{n.get('text') or ''}"
            try:
                h.index([doc])
                stats["n_writes_ok"] += 1
            except Exception as e:  # noqa: BLE001
                stats["n_writes_fail"] += 1
                stats["error"] = f"write {wid}: {type(e).__name__}: {e}"
                break  # 写侧已坏：不再续写，仍按现有库检索
        res = h.retrieve([row["query"]], num_to_retrieve=TOPK)
        qs = res[0]
        hits = [{"text": d, "title": "", "score": float(s)}
                for d, s in zip(qs.docs, qs.doc_scores)]
        stats["n_hits"] = len(hits)
        stats["hits"] = hits
    except Exception as e:  # noqa: BLE001
        stats["error"] = f"{type(e).__name__}: {e}"
        stats["hits"] = stats.get("hits") or []
    stats["llm_calls"] = G.get("llm_calls", 0)
    stats["llm_cache_hits"] = G.get("llm_cache_hits", 0)
    stats["dpr_fallback"] = G.get("dpr_fallback", 0)
    stats["elapsed_s"] = round(time.time() - t0, 1)
    shutil.rmtree(ws, ignore_errors=True)  # 逐题清理 workspace（异常信息已在 stats）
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
                      "n_hits": 0, "elapsed_s": 0, "llm_calls": 0,
                      "llm_cache_hits": 0, "dpr_fallback": 0}
            results.append(st)
            fck.write(json.dumps(st, ensure_ascii=False) + "\n")
            fck.flush()
            log(f"[{i}/{len(todo)}] {st['qid']} type={st.get('type')} "
                f"writes_ok={st.get('n_writes_ok')} hits={st.get('n_hits')} "
                f"llm={st.get('llm_calls')} dpr_fb={st.get('dpr_fallback')} "
                f"{st.get('elapsed_s')}s err={st.get('error')}")
    return results


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="HippoRAG 2 臂（G-R 96 子集）")
    ap.add_argument("--dataset", default=DATASET)
    ap.add_argument("--tree", default=TREE)
    ap.add_argument("--qids", default="", help="逗号分隔；缺省=数据集全部")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--data-root", default="/tmp/gr-hippo/run")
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

    # 断点续跑分段墙钟：继承既有 run-stats 的分段，本段 wall>0 才追加
    prev_stats = {}
    if os.path.isfile(args.stats):
        try:
            with open(args.stats, encoding="utf-8") as f:
                prev_stats = json.load(f)
        except Exception:  # noqa: BLE001
            prev_stats = {}
    wall_segments = list(prev_stats.get("wall_segments") or [])
    if wall > 0:
        wall_segments.append({"wall_seconds": wall,
                              "at": time.strftime("%Y-%m-%dT%H:%M:%S")})
    wall_total = round(sum(s["wall_seconds"] for s in wall_segments
                           if isinstance(s.get("wall_seconds"), (int, float))), 1)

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
            "dpr_fallback": sum(s.get("dpr_fallback", 0) for s in rs),
        }
    stats = {
        "schema": "agimem-gr-subset96-hipporag-run-stats/1",
        "arm": "hipporag2-pip-native",
        "system": "hipporag==2.0.0a4（HippoRAG 2，pip），每题独立 save_dir 独立库",
        "llm": f"{LLM_MODEL} @ {LLM_BASE_URL}（openie NER+三元组 / query 识别记忆 rerank）",
        "llm_calls": sum(s.get("llm_calls", 0) for s in results),
        "llm_cache_hits": sum(s.get("llm_cache_hits", 0) for s in results),
        "dpr_fallback_total": sum(s.get("dpr_fallback", 0) for s in results),
        "embedding": f"{EMBED_MODEL_REQUESTED}（仅路由名）→ 本地 {EMBED_URL} "
                     f"→ 15180 granite-311m-r2 768d（实测返回 768 维）",
        "topk": TOPK,
        "n_questions": len(results),
        "n_writes_total": sum(s.get("n_writes", 0) for s in results),
        "n_writes_ok": sum(s.get("n_writes_ok", 0) for s in results),
        "n_writes_fail": sum(s.get("n_writes_fail", 0) for s in results),
        "n_rows_with_hits": n_hits_rows,
        "wall_seconds": wall_total,
        "wall_segments": wall_segments,
        "workers": args.workers,
        "eviction_action": None,
        "data_dir_scheme": "每题独立 save_dir 工作区（HippoRAG 图/嵌入/LLM 缓存全隔离），"
                           "按 writes 顺序逐条 index()，检索后即删；checkpoint 仅记进度",
        "deviations": [
            "HippoRAG 条目无 title 字段：node.title 并入 passage 文本首行（hit.title 置空）",
            "created_at/verified_at/stale_after/role 无对应字段，未传",
            "检索条目 = retrieve() 返回的 passage 原文与 PPR 归一分数（条目级、与写入一一对应）",
            "嵌入模型名请求 text-embedding-3-small 仅为路由/标签，实际向量 granite-311m-r2 768d（本地代理固定转发）",
            "vllm==0.6.6.post1 未装（会拉 CUDA torch 数 GB），注入 import stub 使 hipporag 可导入；online OpenIE 不走该路径",
            "hipporag/embedding_model/OpenAI.py 错误路径 except→ipdb.set_trace() 改为 raise（仅错误路径）",
            "识别记忆 rerank 解析失败时系统回退 dense retrieval：按题计 dpr_fallback 披露",
            "检索期 HippoRAG 图路径断言失败（如 phrase 权重全 0 类 AssertionError）按题记入 errors、"
            "hits 置空，不重试不挑结果；errors 字段逐题列出",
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
