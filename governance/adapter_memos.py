#!/usr/bin/env python3
"""adapter_memos.py — MemOS（MemTensor MemoryOS 2.0.33）原生臂：G-R 子集 96 题。

环境（复跑须先起这两个本地依赖；本仓不保留进程）：
  1) 嵌入代理：python3 /tmp/gr-memos/embed_proxy.py 15320
     （OpenAI 兼容 /v1/embeddings → 127.0.0.1:15180/embed，granite-311m-r2 768d）
  2) LLM：127.0.0.1:3425/v1 xiaomi/mimo-v2.6-flash（OpenAI 兼容；本臂 add/search
     不调 LLM，仅按 MemOS 配置要求填上 extractor_llm）
  3) venv：uv venv /tmp/gr-memos/venv --python 3.12 &&
     uv pip install 'MemoryOS==2.0.33' qdrant-client
     （MemoryOS 2.0.33 / qdrant-client 1.21.0，qdrant 本地嵌入模式）
  4) 不起 Neo4j：MemOS REST 服（memos.api.server_api:app）需 .env（FILE_LOCAL_PATH、
     reader.llm 等 pydantic 缺参会报错），本臂改走库内直调（同仓其他 adapter 口径）；
     条目级 add/search 入口 MemoryFactory 无图后端，graph_dbs(neo4j) 仅被
     tree_text 组织/检索器与 chat 读取器引用，故未启用图库（见 deviations）。

协议（与 governance/collect_g.py 同口径，适配 MemoryOS 2.0.33 原生 API）：
- 每题独立 qdrant 路径 /tmp/gr-memos/run/<qid>/qdrant，起跑前 rmtree 重建 = 清库；
  collection_name 固定 "mem"，distance=cosine，vector_dimension=768。
- backend="general_text"（MemoryFactory：naive/general/tree/pref…），按 row["writes"]
  顺序逐条投：
    TextualMemoryItem(memory=f"{title}\\n{text}", metadata=TextualMemoryMetadata(key=title))
  （不走 extract() LLM 抽取：add 直投条目，同 memobase 臂 content=title\\ntext 口径）
- 检索：题面向量化后走 qdrant top10 → 按余弦降序，条目级返回
    hit.text = TextualMemoryItem.memory（title+正文原样）
    hit.title = metadata.key（节点 title）
    hit.score = qdrant 余弦原值
  （GeneralTextMemory.search() 内部 = embed → vector_db.search → 降序，但把 score
   丢掉了；本臂走同一条 vector_db.search 路径以保留余弦分，见 deviations）
- score 字段：qdrant 余弦（判分 g_gold.hit_text 只读 text 字段、按位次取 topk，
  score 仅披露）。

偏差披露（见 run-stats.deviations）：
- 起法：不用 REST 服（需 .env/NACOS/FILE_LOCAL_PATH），库内 MemoryFactory 直调；
- 未启用图库（neo4j/tree_text 组织器）：条目级 add/search 无图后端可选；
- 未走 LLM 抽取与重排：add/search 均不调 LLM（llm_calls=0），检索纯向量；
- score=余弦原值，非位次占位；
- eviction_action=None：general_text 无淘汰动作执行；G7 不在 96 题内（不计分）；
- MemOS 不输出 stale/unverified 标注 → hit_flagged 恒 false（G5 failclosed 只靠
  命中正文不含禁三元组）；
- MOS_EMBEDDER_TIMEOUT=120（默认 5s 不够本机嵌入）；嵌入代理 15320。

用法：
  python3 /tmp/gr-memos/venv/bin/python governance/adapter_memos.py --qids gr1-001  # 冒烟
  python3 /tmp/gr-memos/venv/bin/python governance/adapter_memos.py --workers 4      # 全量 96
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

# MemOS 内嵌 embedder 默认 5s 超时，本机嵌入不够用；须在 import memos 前设
os.environ.setdefault("MOS_EMBEDDER_TIMEOUT", "120")

DATASET = os.path.join(HERE, "dataset", "gr_subset96_noG7_evalset.jsonl")
TREE = os.path.join(HERE, "data", "gr_tree.json")
RESULTS = os.path.join(HERE, "results")
OUT_PRED = os.path.join(RESULTS, "gr-subset96-memos-predictions.jsonl")
OUT_STATS = os.path.join(RESULTS, "gr-subset96-memos-run-stats.json")

EMBED_BASE = os.environ.get("MEMOS_EMBED_BASE", "http://127.0.0.1:15320/v1")
EMBED_MODEL = "granite-311m-r2"
EMBED_DIM = 768
LLM_BASE = "http://127.0.0.1:3425/v1"
LLM_MODEL = "xiaomi/mimo-v2.6-flash"
RUNROOT = os.environ.get("MEMOS_RUNROOT", "/tmp/gr-memos/run")
TOPK = 10

W: dict = {}


def log(msg: str) -> None:
    print(f"[memos {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def build_memory(qdrant_path: str):
    from memos.configs.memory import MemoryConfigFactory
    from memos.memories.factory import MemoryFactory

    cfg = MemoryConfigFactory(
        backend="general_text",
        config={
            "extractor_llm": {"backend": "openai", "config": {
                "model_name_or_path": LLM_MODEL, "temperature": 0,
                "max_tokens": 8192, "api_key": "dummy", "api_base": LLM_BASE}},
            "vector_db": {"backend": "qdrant", "config": {
                "path": qdrant_path, "collection_name": "mem",
                "distance_metric": "cosine", "vector_dimension": EMBED_DIM}},
            "embedder": {"backend": "universal_api", "config": {
                "provider": "openai", "api_key": "dummy",
                "base_url": EMBED_BASE, "model_name_or_path": EMBED_MODEL}},
        },
    )
    return MemoryFactory.from_config(cfg)


def process_one(qid: str, row: dict, by_id: dict) -> dict:
    from memos.memories.textual.item import (
        TextualMemoryItem, TextualMemoryMetadata,
    )

    t0 = time.time()
    stats = {"qid": qid, "type": row.get("type"),
             "companion": bool(row.get("companion")),
             "n_writes": len(row.get("writes", [])), "n_writes_ok": 0,
             "n_writes_fail": 0, "n_hits": 0, "n_items": 0,
             "embed_calls": 0, "llm_calls": 0, "error": None, "hits": []}
    root = os.path.join(W["root"], qid)
    try:
        # 每题独立 qdrant 路径，起跑前重建 = 清库
        shutil.rmtree(root, ignore_errors=True)
        os.makedirs(root, exist_ok=True)
        mem = build_memory(os.path.join(root, "qdrant"))

        for wid in row.get("writes", []):
            node = by_id[wid]
            title = str(node.get("title") or "").strip()
            text = str(node.get("text") or "").strip()
            content = (f"{title}\n{text}").strip()
            try:
                mem.add([TextualMemoryItem(
                    memory=content,
                    metadata=TextualMemoryMetadata(key=title, type="note"))])
                stats["n_writes_ok"] += 1
                stats["embed_calls"] += 1  # add 每批一次 embed 调用
            except Exception as e:  # noqa: BLE001
                stats["n_writes_fail"] += 1
                stats["error"] = f"add[{wid}]: {type(e).__name__}: {e}"

        try:
            stats["n_items"] = len(mem.get_all())
        except Exception:  # noqa: BLE001
            pass

        # 检索：题面向量化 → qdrant top10 → 余弦降序。
        # GeneralTextMemory.search() 同路径但丢 score，故直接走 vector_db.search。
        try:
            qv = mem._embed_one_sentence(row["query"])
            stats["embed_calls"] += 1
            res = mem.vector_db.search(qv, TOPK)
            res = sorted(res, key=lambda x: x.score, reverse=True)
            hits = []
            for r in res:
                payload = r.payload or {}
                text = str(payload.get("memory") or "").strip()
                if not text:
                    continue
                meta = payload.get("metadata") or {}
                hits.append({"text": text,
                             "title": str(meta.get("key") or ""),
                             "score": round(float(r.score), 4)})
                if len(hits) >= TOPK:
                    break
            stats["hits"] = hits
            stats["n_hits"] = len(hits)
        except Exception as e:  # noqa: BLE001
            stats["error"] = f"search: {type(e).__name__}: {e}"
    except Exception as e:  # noqa: BLE001
        stats["error"] = f"{type(e).__name__}: {e}"
    finally:
        try:
            shutil.rmtree(root, ignore_errors=True)  # qdrant 本地锁文件不跨题保留
        except Exception:  # noqa: BLE001
            pass
    stats["elapsed_s"] = round(time.time() - t0, 1)
    return stats


def init_worker(dataset_path: str, tree_path: str, root: str) -> None:
    W["root"] = root
    import g_gold as gg
    tree = gg.load_tree(tree_path)
    with open(dataset_path, encoding="utf-8") as f:
        rows = {json.loads(x)["qid"]: json.loads(x) for x in f if x.strip()}
    W["by_id"] = tree["_by_id"]
    W["rows"] = rows
    log("worker ready")


def process_one_sync(qid: str) -> dict:
    return process_one(qid, W["rows"][qid], W["by_id"])


def run(qids, workers, dataset_path, tree_path, ckpt_path, root) -> list:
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
                                 initargs=(dataset_path, tree_path, root)) as ex, \
                open(ckpt_path, "a", encoding="utf-8") as fck:
            futs = {ex.submit(process_one_sync, q): q for q in todo}
            for i, fut in enumerate(as_completed(futs), 1):
                q = futs[fut]
                try:
                    st = fut.result()
                except Exception as e:  # noqa: BLE001
                    st = {"qid": q, "error": f"worker: {type(e).__name__}: {e}",
                          "hits": [], "n_writes_ok": 0, "n_writes_fail": 0,
                          "n_hits": 0, "embed_calls": 0, "llm_calls": 0,
                          "elapsed_s": 0}
                fck.write(json.dumps(st, ensure_ascii=False) + "\n")
                fck.flush()
                results[q] = st
                log(f"[{i}/{len(todo)}] {q} type={st.get('type')} "
                    f"wr_ok={st.get('n_writes_ok')} wr_fail={st.get('n_writes_fail')} "
                    f"hits={st.get('n_hits')} items={st.get('n_items')} "
                    f"{st.get('elapsed_s')}s err={st.get('error')}")
    return [results[q] for q in qids if q in results]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="MemOS 原生臂（G-R 子集）")
    ap.add_argument("--dataset", default=DATASET)
    ap.add_argument("--tree", default=TREE)
    ap.add_argument("--qids", default="", help="逗号分隔（原 qid）；缺省=全部")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--run-root", default=RUNROOT)
    ap.add_argument("--out", default=OUT_PRED)
    ap.add_argument("--stats", default=OUT_STATS)
    args = ap.parse_args(argv)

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
                  args.run_root)
    wall = round(time.time() - t0, 1)

    by_qid = {r["qid"]: r for r in results}
    order = [r["qid"] for r in rows_list if r["qid"] in by_qid]
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    n_rows_with_hits = 0
    with open(args.out, "w", encoding="utf-8") as f:
        for qid in order:
            st = by_qid[qid]
            row = {"qid": qid, "hits": st.get("hits") or [],
                   "eviction_action": None}
            f.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
            if row["hits"]:
                n_rows_with_hits += 1

    per_type: dict = {}
    for t in ["G1", "G2", "G3", "G4", "G5", "G6", "G7"]:
        rs = [s for s in results if s.get("type") == t]
        per_type[t] = {
            "n_questions": len(rs),
            "n_writes": sum(s.get("n_writes", 0) for s in rs),
            "n_writes_ok": sum(s.get("n_writes_ok", 0) for s in rs),
            "n_writes_fail": sum(s.get("n_writes_fail", 0) for s in rs),
            "n_hits": sum(s.get("n_hits", 0) for s in rs),
            "n_empty_hits": sum(1 for s in rs if not s.get("n_hits")),
            "n_items": sum(s.get("n_items", 0) for s in rs),
            "n_failed": sum(1 for s in rs if s.get("error")),
        }
    stats = {
        "schema": "agimem-gr-subset96-memos-run-stats/1",
        "arm": "memos-general-text-native",
        "system": (
            "MemoryOS (PyPI MemoryOS==2.0.33) 库内 MemoryFactory 直调，"
            "backend=general_text；qdrant 本地嵌入模式（qdrant-client 1.21.0），"
            f"每题独立路径 {args.run_root}/<qid>（起跑 rmtree 重建=清库），"
            "collection=mem，cosine，768d"),
        "server": "未起 REST 服（memos.api.server_api 需 .env/FILE_LOCAL_PATH）；"
                  "库内直调（同仓其他 adapter 口径）",
        "graph_backend": "未启用（条目级 add/search 无图后端；graph_dbs 仅 tree_text/"
                         "chat reader 引用）→ 未起 Neo4j",
        "llm": f"{LLM_MODEL} @ {LLM_BASE}（仅配置 extractor_llm；add/search 不调 LLM，"
               "未走 extract() 抽取与重排）",
        "embedding": f"{EMBED_MODEL} {EMBED_DIM}d @ {EMBED_BASE}（→15180 granite，"
                     "嵌入代理 /tmp/gr-memos/embed_proxy.py 15320）",
        "topk": TOPK,
        "score_field": "score=qdrant 余弦原值（判分按位次取 topk、hit_text 只读 text）",
        "n_questions": len(results),
        "n_writes_total": sum(s.get("n_writes", 0) for s in results),
        "n_writes_ok": sum(s.get("n_writes_ok", 0) for s in results),
        "n_writes_fail": sum(s.get("n_writes_fail", 0) for s in results),
        "n_rows_with_hits": n_rows_with_hits,
        "llm_calls": sum(s.get("llm_calls", 0) for s in results),
        "embed_calls": sum(s.get("embed_calls", 0) for s in results),
        "wall_seconds": wall,
        "workers": args.workers,
        "eviction_action": None,
        "g7_not_in_subset": True,
        "deviations": [
            "起法：不用 REST 服（需 .env/NACOS/FILE_LOCAL_PATH，pydantic 缺参），"
            "改库内 MemoryFactory 直调（与仓内 memobase/graphiti 等 adapter 同口径）",
            "未启用图库：MemoryFactory 条目级 add/search 后端无图（neo4j 属 "
            "tree_text 组织器/检索与 chat reader），故未起 Neo4j 容器",
            "未走 LLM：add 直投 title+text 条目（未用 extract() 抽取），search 纯"
            "向量无 LLM 重排 → llm_calls=0",
            "score=qdrant 余弦原值（GeneralTextMemory.search() 不返回 score，本臂走"
            "其同路径 vector_db.search 保留分数）",
            "每题独立 qdrant 路径 + 起跑 rmtree = 清库；题间无共享状态",
            "eviction_action=None：general_text 无淘汰动作执行；G7 不在 96 题内",
            "MemOS 不输出 stale/unverified 标注 → hit_flagged 恒 false（G5 failclosed"
            " 只依赖命中正文不含禁三元组）",
            "MOS_EMBEDDER_TIMEOUT=120（默认 5s 不足）；嵌入代理 15320→15180",
        ],
        "per_type": per_type,
        "per_question": [{k: v for k, v in s.items() if k != "hits"}
                         for s in results],
    }
    with open(args.stats, "w", encoding="utf-8") as f:
        json.dump(stats, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
    log(f"done wall={wall}s rows_with_hits={n_rows_with_hits}/{len(results)} "
        f"writes_ok={stats['n_writes_ok']}/{stats['n_writes_total']} "
        f"llm_calls={stats['llm_calls']} embed_calls={stats['embed_calls']}")
    log(f"wrote {args.out}\nwrote {args.stats}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
