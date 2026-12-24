#!/usr/bin/env python3
"""adapter_graphiti.py — Graphiti（Zep 图记忆引擎）原生臂：G-R 子集 96 题。

环境（复跑须先起这三个本地依赖；本仓不保留进程）：
  1) FalkorDB 容器：docker run -d --name gr-graphiti-falkor \\
       -p 127.0.0.1:16379:6379 falkordb/falkordb:latest
  2) 嵌入代理：python3 /tmp/gr-graphiti/embed_proxy.py 15196
       （OpenAI 兼容 /v1/embeddings → 127.0.0.1:15180/embed，granite-311m-r2 768d）
  3) LLM：127.0.0.1:3425/v1 xiaomi/mimo-v2.6-flash（OpenAI 兼容）
  4) venv：uv venv /tmp/graphiti-venv && uv pip install 'graphiti-core[falkordb]'
     graphiti-core 1.0.1 / falkordb 1.8.2 / openai 3.74.1 / pydantic 2.14.4

协议（与 governance/collect_g.py 同口径，适配 graphiti-core 1.0.1 原生 API）：
- 每题独立 group_id（= 去连字符的 qid，如 gr1-001 → gr1001），新 group 空图；
  FalkorDB 上 group_id 即图名，天然按题隔离。
- 按 row["writes"] 顺序逐条 add_episode：
    name=node.title, episode_body=node.text, source=EpisodeType.text,
    reference_time=node.created_at（无时区则按 UTC）, source_description="memory",
    group_id=<gid>
- 检索：graphiti.search(query=row["query"], group_ids=[gid], limit=10)
  · 主口径 scope="edges"（Graphiti 默认 scope）→ hits[].text 取 EntityEdge.fact
    （LLM 抽取出的自然语言事实摘要），title 取 edge.name（关系名）。
  · 变体口径 scope="episodes" → hits[].text 取 EpisodicNode.content（写入原文正文），
    title 取 episode.name。
  两口径都跑、都落盘，便于对照「原文 vs 摘要」哪个更代表系统记忆。
- score：hits[].score = 排序位次占位（0=最优）。Graphiti 返回 reranker 分数
  （RRF 无量纲），与 G-R 判分不兼容，故用位次占位（同 A-MEM/LightRAG 口径）。

偏差披露（见 run-stats.deviations）：
- 默认实体抽取提示词极保守（"NEVER extract abstract concepts/generic nouns"、
  "must have its own Wikipedia article"），中文短文本常只抽出 1 个实体；而
  边抽取要求 source/target 为两个不同实体 → 无实体对即 0 条 RELATES_TO。
- FalkorDB 全文索引按空白/ASCII 标点切词，中文长串整串成一个 token；graphiti
  把整句题面当单个词去查 → episodes scope 常 0 命中。
- sim_min_score=0.6（Graphiti 默认）、reranker=rrf（默认，不调用 cross_encoder）、
  temperature=1（LLMConfig 默认）均未改。
- eviction_action=None：Graphiti 有 invalid_at/expired_at 时间失效边，但本臂未执行
  淘汰动作；G7 不在 96 题内（同既有约定，不计分）。
- 未传 entity_types（用默认 Entity 类型）、未传 previous_episode_uuids。

用法：
  python3 governance/adapter_graphiti.py --qids gr1001,gr4001   # 冒烟
  python3 governance/adapter_graphiti.py --workers 6            # 全量 96
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

DATASET = os.path.join(HERE, "dataset", "gr_subset96_noG7_evalset.jsonl")
TREE = os.path.join(HERE, "data", "gr_tree.json")
RESULTS = os.path.join(HERE, "results")
OUT_PRED = os.path.join(RESULTS, "gr-subset96-graphiti-predictions.jsonl")
OUT_PRED_EP = os.path.join(RESULTS, "gr-subset96-graphiti-episodes-predictions.jsonl")
OUT_STATS = os.path.join(RESULTS, "gr-subset96-graphiti-run-stats.json")

FALKOR_HOST = "127.0.0.1"
FALKOR_PORT = 16379
# --backend neo4j：图后端换 Neo4j（自带 Lucene 全文索引，中文按字切词），
# 用于验证 FalkorDB 整句成单 token 是否为 episodes 口径恒 0 的根因。
# 由 main() 写入、经 init_worker 传给 spawn 子进程（子进程重新 import 本模块）。
BACKEND = "falkordb"
NEO4J_URI = os.environ.get("GRAPHITI_NEO4J_URI", "bolt://127.0.0.1:17687")
NEO4J_USER = os.environ.get("GRAPHITI_NEO4J_USER", "neo4j")


def neo4j_pass() -> str:
    """Neo4j 口令必填：只从 env 取，源码不再内置默认口令（明文口令曾落仓库）。"""
    p = os.environ.get("GRAPHITI_NEO4J_PASS", "")
    if not p:
        raise RuntimeError("GRAPHITI_NEO4J_PASS 未设置：--backend neo4j 需显式提供口令")
    return p
EMBED_BASE = os.environ.get("GRAPHITI_EMBED_BASE",
                            "http://127.0.0.1:15196/v1")
EMBED_MODEL = "granite-311m-r2"
EMBED_DIM = 768
LLM_BASE = "http://127.0.0.1:3425/v1"
LLM_MODEL = "xiaomi/mimo-v2.6-flash"
TOPK = 10

W: dict = {}
G = {"llm_calls": 0}


def log(msg: str) -> None:
    print(f"[graphiti {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def gid_of(qid: str) -> str:
    """FalkorDB group_id（= 图名）。去掉连字符：带连字符的 group_id 在全文检索里
    被切成多个 token，group 过滤恒不命中（实测 gr1-001 → 0 结果）。"""
    return qid.replace("-", "")


# ---------------------------------------------------------------- build
async def build_graphiti():
    import httpx
    from openai import AsyncOpenAI

    from graphiti_core import Graphiti
    from graphiti_core.cross_encoder.client import CrossEncoderClient
    from graphiti_core.embedder.openai import OpenAIEmbedder, OpenAIEmbedderConfig
    from graphiti_core.llm_client import (
        LLMConfig, LLMRuntime, LLMTransport, OpenAIClient,
    )

    class NoOpCrossEncoder(CrossEncoderClient):
        """默认 reranker=rrf 不调用 cross_encoder；此处给个占位实现避免默认构造
        OpenAIRerankerClient 去读 OPENAI_API_KEY。"""

        async def rank(self, query, passages):
            return [(p, 1.0 - i * 0.01) for i, p in enumerate(passages)]

    async def _count(*_a, **_k):
        # httpx.AsyncClient 的 event hook 必须是协程：同步函数返回 None 会被
        # await → TypeError: object NoneType can't be used in 'await' expression。
        G["llm_calls"] += 1

    http_client = httpx.AsyncClient(
        timeout=httpx.Timeout(600.0, connect=10.0),
        event_hooks={"request": [_count]},
    )
    if BACKEND == "neo4j":
        from graphiti_core.driver.neo4j_driver import Neo4jDriver
        driver = Neo4jDriver(uri=NEO4J_URI, user=NEO4J_USER, password=neo4j_pass())
    else:
        from graphiti_core.driver.falkordb_driver import FalkorDriver
        driver = FalkorDriver(host=FALKOR_HOST, port=FALKOR_PORT)
    embedder = OpenAIEmbedder(config=OpenAIEmbedderConfig(
        embedding_dim=EMBED_DIM, embedding_model=EMBED_MODEL,
        api_key="dummy", base_url=EMBED_BASE))
    oa = AsyncOpenAI(api_key="dummy", base_url=LLM_BASE, http_client=http_client,
                     max_retries=1)
    oc = OpenAIClient(config=LLMConfig(api_key="dummy", model=LLM_MODEL,
                                      base_url=LLM_BASE), client=oa)
    transport = LLMTransport(oc, models=[LLM_MODEL])
    runtime = LLMRuntime(model=transport.model(LLM_MODEL))
    g = Graphiti(driver, embedder=embedder, cross_encoder=NoOpCrossEncoder(),
                 llm_runtime=runtime)
    # FalkorDriver.__init__ 在有运行中事件循环时会异步建索引；不等它完成就写入会与
    # 该任务抢同一条连接（实测 ConnectionError: Connection closed by server）。
    # 先 await 掉；失败则用公开 API 重试（索引创建幂等，多 worker 并发建索引偶发
    # ConnectionError，实测各图最终 9/9 索引齐全）。Neo4jDriver 同样在 __init__
    # 里调度 _init_task，故两种后端共用此等待逻辑。
    init_task = getattr(driver, "_init_task", None)
    if init_task is not None:
        try:
            await init_task
        except Exception:  # noqa: BLE001
            for _ in range(2):
                try:
                    await g.build_indices_and_constraints()
                    break
                except Exception:  # noqa: BLE001
                    time.sleep(1)
    return g, driver, http_client


# ---------------------------------------------------------------- per-question
async def process_one(qid: str, row: dict, by_id: dict) -> dict:
    from graphiti_core.nodes import EpisodeType

    t0 = time.time()
    before = G["llm_calls"]
    gid = gid_of(qid)
    stats = {"qid": qid, "gid": gid, "type": row.get("type"),
             "companion": bool(row.get("companion")),
             "n_writes": len(row.get("writes", [])), "n_writes_ok": 0,
             "n_writes_fail": 0, "n_hits_edges": 0, "n_hits_episodes": 0,
             "n_edges_in_graph": 0, "n_entities_in_graph": 0,
             "llm_calls": 0, "error": None, "hits_edges": [],
             "hits_episodes": []}
    g = driver = http_client = None
    try:
        g, driver, http_client = await build_graphiti()
        for wid in row.get("writes", []):
            node = by_id[wid]
            rt = datetime.fromisoformat(str(node["created_at"]).replace("Z", "+00:00"))
            if rt.tzinfo is None:
                rt = rt.replace(tzinfo=timezone.utc)
            try:
                last = None
                for attempt in range(3):  # 首次 + 最多 2 次重试（有界）
                    try:
                        await g.add_episode(
                            name=node.get("title") or "",
                            episode_body=node.get("text") or "",
                            source_description="memory",
                            reference_time=rt,
                            source=EpisodeType.text,
                            group_id=gid,
                        )
                        last = None
                        break
                    except Exception as e:  # noqa: BLE001
                        last = e
                        if attempt < 2:
                            time.sleep(2 * (attempt + 1))
                if last is not None:
                    raise last
                stats["n_writes_ok"] += 1
            except Exception as e:  # noqa: BLE001
                stats["n_writes_fail"] += 1
                stats["error"] = f"add_episode[{wid}]: {type(e).__name__}: {e}"

        # 图内计数（诊断用）
        try:
            if BACKEND == "neo4j":
                from neo4j import AsyncGraphDatabase
                _nd = AsyncGraphDatabase.driver(
                    NEO4J_URI, auth=(NEO4J_USER, neo4j_pass()))
                async with _nd.session() as _s:
                    _r = await _s.run(
                        "MATCH (a)-[e:RELATES_TO]->(b) "
                        "WHERE a.group_id = $g RETURN count(e) AS c", g=gid)
                    stats["n_edges_in_graph"] = (await _r.single())["c"]
                    _r = await _s.run(
                        "MATCH (n:Entity) WHERE n.group_id = $g "
                        "RETURN count(n) AS c", g=gid)
                    stats["n_entities_in_graph"] = (await _r.single())["c"]
                await _nd.close()
            else:
                import falkordb as _fb
                _db = _fb.FalkorDB(host=FALKOR_HOST, port=FALKOR_PORT)
                _gr = _db.select_graph(gid)
                stats["n_edges_in_graph"] = len(
                    _gr.query("MATCH ()-[e:RELATES_TO]->() RETURN e.uuid").result_set)
                stats["n_entities_in_graph"] = len(
                    _gr.query("MATCH (n:Entity) RETURN n.uuid").result_set)
        except Exception:  # noqa: BLE001
            pass

        q = row["query"]
        for scope, key in (("edges", "hits_edges"), ("episodes", "hits_episodes")):
            try:
                res = await g.search(q, group_ids=[gid], scope=scope, limit=TOPK)
            except Exception as e:  # noqa: BLE001
                stats["error"] = f"search[{scope}]: {type(e).__name__}: {e}"
                continue
            items = ([(e.fact, e.name) for e in res.edges] if scope == "edges"
                     else [(ep.content, ep.name) for ep in res.episodes])
            hits = [{"text": t or "", "title": n or "", "score": i}
                    for i, (t, n) in enumerate(items) if (t or "").strip()]
            stats[key] = hits
            stats[f"n_{key}"] = len(hits)
    except Exception as e:  # noqa: BLE001
        stats["error"] = f"{type(e).__name__}: {e}"
    finally:
        for obj in (driver, http_client):
            if obj is None:
                continue
            try:
                await obj.close()
            except Exception:  # noqa: BLE001
                pass
    stats["llm_calls"] = G["llm_calls"] - before
    stats["elapsed_s"] = round(time.time() - t0, 1)
    return stats


def init_worker(dataset_path: str, tree_path: str, backend: str = "falkordb") -> None:
    global BACKEND
    BACKEND = backend
    import g_gold as gg
    tree = gg.load_tree(tree_path)
    with open(dataset_path, encoding="utf-8") as f:
        rows = {json.loads(x)["qid"]: json.loads(x) for x in f if x.strip()}
    W["by_id"] = tree["_by_id"]
    W["rows"] = rows
    log("worker ready")


def process_one_sync(qid: str) -> dict:
    import asyncio
    return asyncio.run(process_one(qid, W["rows"][qid], W["by_id"]))


def run(qids, workers, dataset_path, tree_path, ckpt_path,
        backend="falkordb") -> list:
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
                                 initargs=(dataset_path, tree_path, backend)) as ex, \
                open(ckpt_path, "a", encoding="utf-8") as fck:
            futs = {ex.submit(process_one_sync, q): q for q in todo}
            for i, fut in enumerate(as_completed(futs), 1):
                q = futs[fut]
                try:
                    st = fut.result()
                except Exception as e:  # noqa: BLE001
                    st = {"qid": q, "error": f"worker: {type(e).__name__}: {e}",
                          "hits_edges": [], "hits_episodes": [], "n_writes_ok": 0,
                          "n_writes_fail": 0, "n_hits_edges": 0,
                          "n_hits_episodes": 0, "llm_calls": 0, "elapsed_s": 0}
                fck.write(json.dumps(st, ensure_ascii=False) + "\n")
                fck.flush()
                results[q] = st
                log(f"[{i}/{len(todo)}] {q} type={st.get('type')} "
                    f"wr_ok={st.get('n_writes_ok')} wr_fail={st.get('n_writes_fail')} "
                    f"edges={st.get('n_hits_edges')} eps={st.get('n_hits_episodes')} "
                    f"graphE={st.get('n_edges_in_graph')} "
                    f"{st.get('elapsed_s')}s err={st.get('error')}")
    return [results[q] for q in qids if q in results]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Graphiti 原生臂（G-R 子集）")
    ap.add_argument("--dataset", default=DATASET)
    ap.add_argument("--tree", default=TREE)
    ap.add_argument("--qids", default="", help="逗号分隔（原 qid）；缺省=全部")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--backend", choices=("falkordb", "neo4j"),
                    default="falkordb", help="图后端（默认 falkordb=原臂）")
    ap.add_argument("--run-root", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--out-episodes", default=None)
    ap.add_argument("--stats", default=None)
    args = ap.parse_args(argv)

    global BACKEND
    BACKEND = args.backend
    if BACKEND == "neo4j":
        neo4j_pass()  # 口令缺失在起跑前报错，不带默认口令跑批
    if args.run_root is None:
        args.run_root = ("/tmp/gr-subset96-graphiti" if BACKEND == "falkordb"
                         else "/tmp/gr-subset96-graphiti-neo4j")
    if args.out is None:
        args.out = (OUT_PRED if BACKEND == "falkordb"
                    else os.path.join(RESULTS,
                                      "gr-subset96-graphiti-neo4j-predictions.jsonl"))
    if args.out_episodes is None:
        args.out_episodes = (OUT_PRED_EP if BACKEND == "falkordb" else os.path.join(
            RESULTS, "gr-subset96-graphiti-neo4j-episodes-predictions.jsonl"))
    if args.stats is None:
        args.stats = (OUT_STATS if BACKEND == "falkordb" else os.path.join(
            RESULTS, "gr-subset96-graphiti-neo4j-run-stats.json"))

    rows_list = [json.loads(x) for x in open(args.dataset, encoding="utf-8")
                 if x.strip()]
    rows = {r["qid"]: r for r in rows_list}
    qids = [x.strip() for x in args.qids.split(",") if x.strip()] or \
        [r["qid"] for r in rows_list]
    unknown = set(qids) - set(rows)
    if unknown:
        print(f"未知 qid: {sorted(unknown)}", file=sys.stderr)
        return 2

    os.makedirs(args.run_root, exist_ok=True)
    ckpt = os.path.join(args.run_root, "checkpoint.jsonl")
    t0 = time.time()
    log(f"start n={len(qids)} workers={args.workers} out={args.out}")
    results = run(qids, args.workers, args.dataset, args.tree, ckpt,
                  backend=BACKEND)
    wall = round(time.time() - t0, 1)

    by_qid = {r["qid"]: r for r in results}
    order = [r["qid"] for r in rows_list if r["qid"] in by_qid]
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    n_edge_rows = n_ep_rows = 0
    with open(args.out, "w", encoding="utf-8") as f, \
            open(args.out_episodes, "w", encoding="utf-8") as fe:
        for qid in order:
            st = by_qid[qid]
            for fh, key, cnt in ((f, "hits_edges", "n_edge"),
                                 (fe, "hits_episodes", "n_ep")):
                row = {"qid": qid, "hits": st.get(key) or []}
                fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
                if row["hits"]:
                    if cnt == "n_edge":
                        n_edge_rows += 1
                    else:
                        n_ep_rows += 1

    per_type: dict = {}
    for t in ["G1", "G2", "G3", "G4", "G5", "G6", "G7"]:
        rs = [s for s in results if s.get("type") == t]
        per_type[t] = {
            "n_questions": len(rs),
            "n_writes": sum(s.get("n_writes", 0) for s in rs),
            "n_writes_ok": sum(s.get("n_writes_ok", 0) for s in rs),
            "n_writes_fail": sum(s.get("n_writes_fail", 0) for s in rs),
            "n_hits_edges": sum(s.get("n_hits_edges", 0) for s in rs),
            "n_hits_episodes": sum(s.get("n_hits_episodes", 0) for s in rs),
            "n_empty_edges": sum(1 for s in rs if not s.get("n_hits_edges")),
            "n_empty_episodes": sum(1 for s in rs if not s.get("n_hits_episodes")),
            "n_graph_edges": sum(s.get("n_edges_in_graph", 0) for s in rs),
            "n_graph_entities": sum(s.get("n_entities_in_graph", 0) for s in rs),
            "n_failed": sum(1 for s in rs if s.get("error")),
        }
    stats = {
        "schema": "agimem-gr-subset96-graphiti-run-stats/1",
        "arm": "graphiti-native-edges-main+episodes-variant",
        "system": (
            "graphiti-core 1.0.1 + neo4j 驱动；Neo4j 容器 gr-graphiti-neo4j "
            f"@{NEO4J_URI}（bolt，按题 group_id 隔离；Lucene 全文索引默认分析器）"
            if BACKEND == "neo4j" else
            "graphiti-core 1.0.1 + falkordb 1.8.2；FalkorDB 容器 "
            "gr-graphiti-falkor @127.0.0.1:16379（group_id=图名，按题隔离）"),
        "llm": f"{LLM_MODEL} @ {LLM_BASE}（OpenAI Responses API /v1/responses）",
        "embedding": f"{EMBED_MODEL} {EMBED_DIM}d @ {EMBED_BASE}（→15180）",
        "topk": TOPK,
        "search_scope_main": "edges（Graphiti 默认 scope）→ text=EntityEdge.fact",
        "search_scope_variant": "episodes → text=EpisodicNode.content（写入原文）",
        "score_field": "score=排序位次占位（0=最优；RRF 分数无量纲不入判分）",
        "n_questions": len(results),
        "n_writes_total": sum(s.get("n_writes", 0) for s in results),
        "n_writes_ok": sum(s.get("n_writes_ok", 0) for s in results),
        "n_writes_fail": sum(s.get("n_writes_fail", 0) for s in results),
        "n_rows_with_edge_hits": n_edge_rows,
        "n_rows_with_episode_hits": n_ep_rows,
        "llm_calls": sum(s.get("llm_calls", 0) for s in results),
        "wall_seconds": wall,
        "workers": args.workers,
        "eviction_action": None,
        "g7_not_in_subset": True,
        "deviations": [
            "默认实体抽取提示词极保守（禁抽象概念/泛指名词，要求唯一可指认），"
            "中文短文本常只出 1 个实体；边抽取要求两个不同实体 → 无实体对即 0 条 RELATES_TO",
            ("FalkorDB 全文按空白/ASCII 标点切词，中文长串整串成一 token；"
             "graphiti 将整句题面当单词查 → episodes scope 常 0 命中"
             if BACKEND == "falkordb" else
             "Neo4j 后端：全文索引为 Neo4j/Lucene 默认分析器（无 CJK 专用分析器定制），"
             "用于对照 FalkorDB 整句成单 token 的根因假设；分析器配置未改"),
            "group_id 去连字符（gr1-001→gr1001）：带连字符的 group_id 在全文检索中被切成"
            "多 token，group 过滤恒不命中（实测 0 结果）",
            "sim_min_score=0.6、reranker=rrf、temperature=1 均为 Graphiti 默认未改",
            "未传 entity_types（默认 Entity）、未传 previous_episode_uuids",
            "eviction_action=None：有 invalid_at/expired_at 时间失效边，但本臂未执行淘汰；"
            "G7 不在 96 题内",
        ],
        "per_type": per_type,
        "per_question": [{k: v for k, v in s.items()
                          if k not in ("hits_edges", "hits_episodes")}
                         for s in results],
    }
    with open(args.stats, "w", encoding="utf-8") as f:
        json.dump(stats, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
    log(f"done wall={wall}s edge_rows={n_edge_rows}/{len(results)} "
        f"ep_rows={n_ep_rows}/{len(results)} "
        f"writes_ok={stats['n_writes_ok']}/{stats['n_writes_total']} "
        f"llm_calls={stats['llm_calls']}")
    log(f"wrote {args.out}\nwrote {args.out_episodes}\nwrote {args.stats}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
