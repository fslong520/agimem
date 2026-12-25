#!/usr/bin/env python3
"""adapter_memu.py — MemU（PyPI `memu-py` 1.5.1）原生 CRUD 臂：G-R 分层子集 96 题（每题独立库）。

协议（与 governance/collect_g.py / score_g.py 同口径）：
  读 dataset 的 row["writes"]（节点 id）→ 从 tree 取节点 title/text → 依序写入 →
  查 row["query"] → 取条目级 top10 → 产出 predictions jsonl，交
  governance/score_g.py --dataset --tree --predictions --json --out 判分。
  不读 gold_expr / expect / type / note。

MemU 侧口径：
  * 每题独立 MemoryService：metadata_store=inmemory、vector_index=bruteforce、
    blob 目录独立（<data_root>/blob/<qid>）→ 进程内全新库，不跨题共用。
  * 写：官方 CRUD 写口 `create_memory_item(memory_type="knowledge",
    memory_content=f"{title}\\n{text}", memory_categories=["knowledge"], propagate=False)`，
    按 writes 顺序逐节点写；propagate=False 跳过类目摘要 LLM 改写（否则每次写入
    触发一次类目摘要 chat，且会改写类目 summary，非条目正文，但徒增 LLM 调用）。
  * 查：官方 `retrieve(queries=[{"role":"user","content":query}])`，
    retrieve_config = {method:"rag", route_intention:False, sufficiency_check:False,
    category.top_k:10, item.top_k:10, item.ranking:"similarity", resource.enabled:False}
    → 纯向量、条目级、保序 top10；命中 text=item.summary（正文含首行 title）、
    title=""（MemU 条目无独立 title 字段）、score=服务端余弦分。
  * LLM：本臂 0 次 chat 调用（route_intention / sufficiency_check / propagate 全关）；
    嵌入 = 每题 10 次类目初始化（10 个默认类目，embed_batch_size=1 逐条发）
    + 每节点 1 次 + 查询 1 次 → 每题 11 + n_writes 次请求。

必须披露的偏差（不改判分口径，如实产出）：
  1) 未走 MemU 原生 LLM 抽取管线 `memorize(resource_url, modality)`：该管线按
     resource_url 摄取并由 LLM 重组条目，会改写正文；G-R 判分要求命中正文含 gold
     三元组原文，故用官方 CRUD 直写原文（与 langmem/amem 臂同为 brutewrite 口径）。
  2) MemU 条目只有 summary 单字段：node.title 并入 summary 首行，命中 title 恒空。
  3) retrieve 关闭 route_intention / sufficiency_check（LLM 意图路由与充分性判断）：
     保留会引入 LLM 改写与「NO_RETRIEVE → 空命中」的随机性，与其余臂的条目级
     向量检索口径不一致；关闭后为确定性纯向量检索。
  4) 类目 tier 无 summary（propagate=False 不写类目摘要）→ 类目命中恒空，
     条目 tier 仍按 proceed_to_items 执行（sufficiency 关闭时恒放行）。
  5) 本臂未执行淘汰动作：行内缺省 eviction_action（G7 不在 96 子集，无影响）。
  6) LLM=本地 3425 `xiaomi/mimo-v2.6-flash`（本臂 0 调用，仅配置在 default profile）；
     嵌入=15300 OpenAI 兼容小代理（/tmp/memu-embed-proxy.py，自起，收尾已停）
     → 15180 rsrs3-embed `/embed` granite-311m-r2 768d；非 MemU 默认模型
     （默认 openai text-embedding-3-small / gpt-4o-mini）。
  7) 复跑依赖：uv python 3.13 venv `/tmp/memu-venv`（memu-py==1.5.1，requires-python
     >=3.13）与 15300 嵌入代理；本仓不保留这两个进程，收尾已停代理并删除 venv，
     复跑须重建：`uv venv --python 3.13 /tmp/memu-venv && uv pip install --python
     /tmp/memu-venv/bin/python memu-py`，并 `python3 /tmp/memu-embed-proxy.py --port 15300`
     （脚本随本仓保留于 /tmp，非仓内文件）。
  8) 上游缺陷（memu-py 1.5.1 实测）：`crud.create_memory_item → _patch_create_memory_item`
     调 `memory_item_repo.create_item()` 不传 `resource_id`，而 inmemory/sqlite 后端该
     参数必填（仅 postgres 默认 None）→ 首次写入必抛
     `TypeError: create_item() missing ... 'resource_id'`。本适配器在服务的仓库实例
     边界注入 `resource_id=None`（`MemoryItem.resource_id: str | None`），仅补参数，
     不改条目正文、向量与检索语义；原生 memorize 管线本就传 resource_id。

用法：
  python3 governance/adapter_memu.py --qids gr1-001,gr5-c01   # 冒烟
  python3 governance/adapter_memu.py --workers 4              # 全量 96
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
from concurrent.futures import ProcessPoolExecutor, as_completed
from multiprocessing import get_context

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

DATASET = os.path.join(HERE, "dataset", "gr_subset96_noG7_evalset.jsonl")
TREE = os.path.join(HERE, "data", "gr_tree.json")
RESULTS = os.path.join(HERE, "results")
OUT_PRED = os.path.join(RESULTS, "gr-subset96-memu-predictions.jsonl")
OUT_STATS = os.path.join(RESULTS, "gr-subset96-memu-run-stats.json")

LLM_BASE = "http://127.0.0.1:3425/v1"
LLM_MODEL = "xiaomi/mimo-v2.6-flash"      # 本臂 0 次 chat 调用，仅配置
EMBED_BASE = "http://127.0.0.1:15300/v1"  # 自起 OpenAI 兼容小代理 → 15180 /embed
EMBED_MODEL = "granite-311m-r2"           # 768d
EMBED_STATS = "http://127.0.0.1:15300/__stats"
MEMU_VERSION = "1.5.1"
TOPK = 10
MEMORY_TYPE = "knowledge"
CATEGORY = "knowledge"

G: dict = {}


def log(msg: str) -> None:
    print(f"[memu {time.strftime('%H:%M:%S')}]", msg, flush=True)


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


def init_worker(data_root: str, dataset_path: str, tree_path: str) -> None:
    G["nodes"] = load_nodes(tree_path)
    G["data_root"] = data_root
    with open(dataset_path, encoding="utf-8") as f:
        G["rows"] = {json.loads(x)["qid"]: json.loads(x) for x in f if x.strip()}
    log(f"worker ready data_root={data_root} nodes={len(G['nodes'])}")


def _new_service(blob_dir: str):
    """每题一个全新 MemoryService（inmemory + bruteforce，独立 blob 目录）。"""
    from memu import MemoryService

    svc = MemoryService(
        llm_profiles={
            "default": {"base_url": LLM_BASE, "api_key": "local",
                        "chat_model": LLM_MODEL, "embed_model": EMBED_MODEL,
                        "client_backend": "sdk"},
            "embedding": {"base_url": EMBED_BASE, "api_key": "local",
                          "chat_model": LLM_MODEL, "embed_model": EMBED_MODEL,
                          "client_backend": "sdk"},
        },
        blob_config={"provider": "local", "resources_dir": blob_dir},
        database_config={"metadata_store": {"provider": "inmemory"},
                         "vector_index": {"provider": "bruteforce"}},
        retrieve_config={
            "method": "rag",
            "route_intention": False,
            "sufficiency_check": False,
            "category": {"enabled": True, "top_k": TOPK},
            "item": {"enabled": True, "top_k": TOPK, "ranking": "similarity"},
            "resource": {"enabled": False},
        },
    )
    # 上游缺陷（memu-py 1.5.1）：crud._patch_create_memory_item 调 create_item()
    # 不传 resource_id，而 inmemory/sqlite 后端该参数必填（仅 postgres 默认 None）→
    # create_memory_item 必抛 TypeError。原生 memorize 管线会传 resource_id。
    # 这里在仓库实例边界注入 resource_id=None（MemoryItem.resource_id: str|None），
    # 不改条目正文/向量/检索语义。
    repo = svc.database.memory_item_repo
    _orig_create = repo.create_item

    def _create_item(*a, **kw):
        kw.setdefault("resource_id", None)
        return _orig_create(*a, **kw)

    repo.create_item = _create_item
    return svc


async def _run_one(qid: str, row: dict, nodes: dict, blob_dir: str) -> dict:
    svc = _new_service(blob_dir)
    n_ok = 0
    n_fail = 0
    err = None
    embed_calls = 0
    attempted = False
    for wid in row["writes"]:
        n = nodes.get(wid)
        if n is None:
            n_fail += 1
            err = f"write {wid}: node not in tree"
            break
        content = f"{n.get('title') or ''}\n{n.get('text') or ''}"
        attempted = True
        try:
            await svc.create_memory_item(
                memory_type=MEMORY_TYPE,
                memory_content=content,
                memory_categories=[CATEGORY],
                propagate=False,
            )
            n_ok += 1
            embed_calls += 1  # 条目正文向量化
        except Exception as e:  # noqa: BLE001
            n_fail += 1
            err = f"write {wid}: {type(e).__name__}: {e}"
            break  # 写侧已坏：不再续写，仍按现有库检索
    if attempted:
        # 首次写入触发 10 个默认类目初始化；OpenAISDKClient.embed_batch_size=1
        # → 10 个类目逐条发请求，故为 10 次（不是 1 次批量）。
        embed_calls += 10
    hits: list = []
    try:
        resp = await svc.retrieve(queries=[{"role": "user", "content": row["query"]}])
        embed_calls += 1  # route_category 查询向量化（类目无 summary → 不再重嵌）
        for it in (resp.get("items") or [])[:TOPK]:
            hits.append({"text": it.get("summary") or "",
                         "title": "",
                         "score": float(it.get("score") or 0.0)})
    except Exception as e:  # noqa: BLE001
        msg = f"retrieve: {type(e).__name__}: {e}"
        err = f"{err}; {msg}" if err else msg
    return {"n_writes_ok": n_ok, "n_writes_fail": n_fail, "error": err,
            "hits": hits, "embed_calls_est": embed_calls, "llm_calls": 0}


def process_one(qid: str) -> dict:
    """单题：全新库写入 → 条目级 top10 → 库随服务销毁。失败不抛，回 failed 行。"""
    t0 = time.time()
    row = G["rows"][qid]
    stats = {"qid": qid, "type": row["type"], "companion": bool(row.get("companion")),
             "n_writes": len(row["writes"]), "n_writes_ok": 0, "n_writes_fail": 0,
             "n_hits": 0, "error": None, "llm_calls": 0, "embed_calls_est": 0}
    try:
        blob_dir = os.path.join(G["data_root"], "blob", qid)
        os.makedirs(blob_dir, exist_ok=True)
        res = asyncio.run(_run_one(qid, row, G["nodes"], blob_dir))
        stats.update(res)
        stats["n_hits"] = len(res["hits"])
    except Exception as e:  # noqa: BLE001
        stats["error"] = f"{type(e).__name__}: {e}"
        stats["hits"] = stats.get("hits") or []
    stats["elapsed_s"] = round(time.time() - t0, 1)
    return stats


def fetch_embed_stats() -> dict | None:
    try:
        with urllib.request.urlopen(EMBED_STATS, timeout=5) as r:
            return json.loads(r.read())
    except Exception:  # noqa: BLE001
        return None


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
                      "embed_calls_est": 0}
            results.append(st)
            fck.write(json.dumps(st, ensure_ascii=False) + "\n")
            fck.flush()
            log(f"[{i}/{len(todo)}] {st['qid']} type={st.get('type')} "
                f"writes_ok={st.get('n_writes_ok')} hits={st.get('n_hits')} "
                f"{st.get('elapsed_s')}s err={st.get('error')}")
    return results


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="MemU（memu-py）CRUD 臂（G-R 96 子集）")
    ap.add_argument("--dataset", default=DATASET)
    ap.add_argument("--tree", default=TREE)
    ap.add_argument("--qids", default="", help="逗号分隔；缺省=数据集全部")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--data-root", default="/tmp/gr-subset96-memu-run")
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

    embed_before = fetch_embed_stats()
    t0 = time.time()
    log(f"start n={len(qids)} workers={args.workers} out={args.out}")
    results = run(qids, args.workers, args.data_root, args.dataset, args.tree)
    wall = round(time.time() - t0, 1)
    embed_after = fetch_embed_stats()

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
    embed_est = sum(s.get("embed_calls_est", 0) for s in results)
    embed_delta = None
    embed_total_end = None
    if embed_after:
        embed_total_end = embed_after.get("embed_requests")
        if embed_before:
            embed_delta = embed_total_end - embed_before.get("embed_requests", 0)
    stats = {
        "schema": "agimem-gr-subset96-memu-run-stats/1",
        "arm": "memu-crud-createitem-rag",
        "system": f"memu-py {MEMU_VERSION}（MemoryService inmemory+bruteforce），"
                  "每题独立服务独立库",
        "llm": "0 次 chat（route_intention/sufficiency_check/propagate 全关）；"
               f"default profile={LLM_BASE} model={LLM_MODEL}",
        "embedding": f"{EMBED_BASE}（自起 /tmp/memu-embed-proxy.py OpenAI 兼容代理）"
                     f" → 15180 rsrs3-embed /embed granite-311m-r2 768d；"
                     f"embed_model 请求名={EMBED_MODEL}",
        "topk": TOPK,
        "n_questions": len(results),
        "n_writes_total": sum(s.get("n_writes", 0) for s in results),
        "n_writes_ok": sum(s.get("n_writes_ok", 0) for s in results),
        "n_writes_fail": sum(s.get("n_writes_fail", 0) for s in results),
        "n_rows_with_hits": n_hits_rows,
        "n_failed_rows": sum(1 for s in results if s.get("error")),
        "llm_calls": 0,
        "embed_calls_est": embed_est,
        "embed_proxy_requests_total": embed_delta,
        "wall_seconds": wall,
        "workers": args.workers,
        "eviction_action": None,
        "data_dir_scheme": "每题独立 MemoryService（inmemory 元数据 + bruteforce 向量 + "
                           "<data_root>/blob/<qid> blob 目录），服务销毁即库消失；"
                           "checkpoint 仅记进度",
        "deviations": [
            "未走 memorize LLM 抽取管线（会按 resource_url 摄取并改写正文），"
            "改用官方 CRUD create_memory_item 直写 title+text 原文（brutewrite 口径）",
            "MemU 条目仅 summary 单字段：title 并入 summary 首行，命中 title 恒空",
            "retrieve 关闭 route_intention 与 sufficiency_check（LLM 意图路由/充分性）："
            "确定性纯向量条目级 top10",
            "propagate=False 不写类目摘要 → 类目 tier 命中恒空，条目 tier 恒放行",
            "memory_type 统一 knowledge、memory_categories 统一 knowledge"
            "（MemU 要求必填 type/categories）",
            "本臂未执行淘汰动作：行内缺省 eviction_action（G7 不在 96 子集）",
            f"嵌入非 MemU 默认模型（默认 text-embedding-3-small）：实际 granite-311m-r2 768d",
            "上游缺陷 memu-py 1.5.1：create_memory_item 不传 resource_id 而 inmemory/"
            "sqlite 后端必填 → 仓库实例边界注入 resource_id=None（仅补参数，不改正文/向量/检索）",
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
        f"embed_est={embed_est} proxy_total={embed_delta}")
    log(f"wrote {args.out}\nwrote {args.stats}")
    if not args.keep_data_root:
        shutil.rmtree(args.data_root, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
