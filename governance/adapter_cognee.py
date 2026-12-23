#!/usr/bin/env python3
"""adapter_cognee.py — Cognee 原生臂：G-R 子集 96 题（每题独立库）。

协议（同 governance/collect_g.py / adapters_amem.py 口径）：
- 每题独立进程：COGNEE_DATA_ROOT/COGNEE_SYSTEM_ROOT/COGNEE_CACHE_ROOT 指向
  <root>/<qid> 下全新目录（SQLite + LanceDB + 文件存储全隔离），按 row["writes"]
  顺序逐条 cognee.add(f"{title}\\n{text}", dataset_id=qid)，全部写完后
  cognee.cognify(datasets=[qid]) 一次构图，再
  cognee.search(query, query_type=SearchType.CHUNKS, top_k=10) 取条目级候选。
- 字段映射（偏差①②③）：
  ① cognee.add 只收文本：node.title 并入文本首行；created_at/verified_at/
     stale_after/role/scenario 等结构化字段不支持 → 不传。
  ② 检索条目 = CHUNKS 检索返回的 chunk（text、score、document_id），条目级、
     保系统相似度序；不走 GRAPH_COMPLETION 等生成式答案型检索（不可条目化）。
  ③ 本臂未执行淘汰动作 → 行内缺省 eviction_action（G7 不在 96 子集）。
- LLM：cognee 内部抽取/构图走本地 3425（xiaomi/mimo-v2.6-flash，litellm 模型名
  加 openai/ 前缀 + drop_params）；逐条统计 LLM 调用（litellm.acompletion 钩子）。
- 嵌入：本地依赖 15195 OpenAI 兼容代理（→ 15180 granite-311m-r2 768d），
  模型名请求 openai/text-embedding-3-small 仅为 litellm 前缀解析（偏差④）。
- 数据隔离偏差：cognee 会写 ~/.cognee/logs（日志，非数据）；遥测已关
  （TELEMETRY_ENABLED=false）；每题数据目录在 <data_root>/<qid> 下，跑完即删。
- 复跑依赖：/tmp/gr-more/embed_proxy.py 15195、15180 嵌入、3425 LLM、
  venv（cognee）；本仓不保留进程与 venv。

用法：
  python3 governance/adapter_cognee.py --qids gr1-001,gr5-c01   # 冒烟
  python3 governance/adapter_cognee.py --workers 4              # 全量 96
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from multiprocessing import get_context

# cognee 配置在 import 时读 .env（工作目录向上找）；进程 cwd 各异且换题要换数据
# 目录 → 进程级显式写环境变量兜底（与同名 .env 同键、等价生效）。
os.environ["LLM_PROVIDER"] = "openai"
os.environ["LLM_MODEL"] = "openai/xiaomi/mimo-v2.6-flash"
os.environ["LLM_API_KEY"] = "dummy"
os.environ["LLM_ENDPOINT"] = "http://127.0.0.1:3425/v1"
os.environ["EMBEDDING_PROVIDER"] = "openai"
os.environ["EMBEDDING_MODEL"] = "openai/text-embedding-3-small"
os.environ["EMBEDDING_API_KEY"] = "dummy"
os.environ["EMBEDDING_ENDPOINT"] = "http://127.0.0.1:15195/v1"
os.environ["EMBEDDING_DIMENSIONS"] = "768"
os.environ["TELEMETRY_ENABLED"] = "false"
# 单请求嵌入并发上限：15180 嵌入服务每次同步阻塞 ~1s，构图期并发请求多，
# 不设上限易把等待队列拖过连接探测/构图超时（冒烟实测失败根因）。
os.environ["EMBEDDING_MAX_CONCURRENT_REQUESTS"] = "4"
# LLM 请求在途上限（cognee 进程级信号量）：mimo 单次思考可达数秒，并发构图期
# 连接探测排队超 30s（冒烟实测根因）。
os.environ["LLM_MAX_CONCURRENT_REQUESTS"] = "2"
# 换题须清 cognee 缓存的配置单例：cognee.base_config 等以 lru_cache 缓存
# BaseConfig 实例，importlib.import_module 不触发其 __init__，但 cognee 内部
# 模块导入链会在清缓存的瞬间重建配置 → importlib 与 cognee 内部 import 在
# 同一线程内互等形成 _DeadlockError（冒烟后全量实测复现，56 题中 6 题失败）。
# 改为每题独立子进程：cwd 隔离 + 进程即弃，彻底绕开缓存与模块锁。
os.environ["COGNEE_CHILD"] = "1"

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

DATASET = os.path.join(HERE, "dataset", "gr_subset96_noG7_evalset.jsonl")
TREE = os.path.join(HERE, "data", "gr_tree.json")
RESULTS = os.path.join(HERE, "results")
OUT_PRED = os.path.join(RESULTS, "gr-subset96-cognee-predictions.jsonl")
OUT_STATS = os.path.join(RESULTS, "gr-subset96-cognee-run-stats.json")

LLM_BASE = "http://127.0.0.1:3425/v1"
# 加 openai/ 前缀仅为 litellm provider 解析（litellm 不识别裸模型名），
# 请求仍发往本地 LLM_BASE，实际模型 xiaomi/mimo-v2.6-flash。
LLM_MODEL_REQUESTED = "openai/xiaomi/mimo-v2.6-flash"
LLM_MODEL_ACTUAL = "xiaomi/mimo-v2.6-flash"
EMBED_URL = "http://127.0.0.1:15195/v1/embeddings"
EMBED_MODEL_REQUESTED = "openai/text-embedding-3-small"
TOPK = 10

# worker 进程内全局
G: dict = {}


def log(msg: str) -> None:
    print(f"[cognee {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def load_nodes(tree_path: str) -> dict:
    """全树遍历建 id→node 索引。"""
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
    """池 worker 初始化：仅记录任务书元数据（每题由 _run_child spawn 子进程执行）。"""
    G["data_root"] = data_root
    G["dataset_path"] = dataset_path
    G["tree_path"] = tree_path
    log(f"pool worker ready data_root={data_root}")


def _child_main(qid: str, data_root: str, dataset_path: str, tree_path: str) -> dict:
    """子进程（spawn，每题一进程）：cwd 隔离 + env 首读即本题根 + 一次 import。

    绕开两处坑：① BaseConfig 等 lru_cache 单例在进程内跨题复用会指向旧根；
    ② 进程内 importlib 清缓存与 cognee 内部 import 互等 → _DeadlockError
    （全量实测 56 题中 6 题失败）。进程即弃，两者皆免。
    """
    import subprocess  # noqa: F401  (占位说明：本函数体在子进程内执行)

    # 路径转绝对：子进程 chdir 后相对路径失效。
    data_root = os.path.abspath(data_root)
    dataset_path = os.path.abspath(dataset_path)
    tree_path = os.path.abspath(tree_path)
    qroot = os.path.join(data_root, qid)
    shutil.rmtree(qroot, ignore_errors=True)
    os.makedirs(os.path.join(qroot, "cwd"), exist_ok=True)
    os.environ["COGNEE_DATA_ROOT"] = os.path.join(qroot, "data")
    os.environ["COGNEE_SYSTEM_ROOT"] = os.path.join(qroot, "system")
    os.environ["COGNEE_CACHE_ROOT"] = os.path.join(qroot, "cache")
    os.chdir(os.path.join(qroot, "cwd"))

    import litellm  # noqa: E402

    litellm.drop_params = True
    llm_calls = {"n": 0}
    orig_ac = litellm.acompletion

    async def counting_ac(*a, **k):
        llm_calls["n"] += 1
        return await orig_ac(*a, **k)

    litellm.acompletion = counting_ac
    orig_chat = litellm.completion

    def counting_chat(*a, **k):
        llm_calls["n"] += 1
        return orig_chat(*a, **k)

    litellm.completion = counting_chat

    import cognee  # noqa: E402
    from cognee import SearchType  # noqa: E402

    # BaseConfig 不读 COGNEE_*_ROOT（pydantic BaseSettings 字段名是 data_root_directory
    # 等），只有 env 键改不了根 → 改 lru_cache 单例；cognee 在 import 链早期已构造
    # RelationalConfig（db_path 派生自 base_config.system_root_directory），须一并改，
    # 否则关系库仍落包内共享路径触发 alembic 双 head 冲突（实测 MigrationError）。
    from cognee.base_config import get_base_config as _gbc

    _bc = _gbc()
    _bc.data_root_directory = os.path.join(qroot, "data")
    _bc.system_root_directory = os.path.join(qroot, "system")
    _bc.cache_root_directory = os.path.join(qroot, "cache")
    from cognee.infrastructure.databases.relational import get_relational_config as _grc

    _rc = _grc()
    _rc.db_path = os.path.join(qroot, "system", "databases")

    nodes = load_nodes(tree_path)
    with open(dataset_path, encoding="utf-8") as f:
        rows = {json.loads(x)["qid"]: json.loads(x) for x in f if x.strip()}
    row = rows[qid]

    stats = {"qid": qid, "type": row["type"], "companion": bool(row.get("companion")),
             "n_writes": len(row["writes"]), "n_writes_ok": 0, "n_writes_fail": 0,
             "n_hits": 0, "error": None, "llm_calls": 0}
    t0 = time.time()
    try:

        async def _run():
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
                        await cognee.add(text, dataset_id=qid)
                        stats["n_writes_ok"] += 1
                        last = None
                        break
                    except Exception as e:  # noqa: BLE001
                        last = e
                        await asyncio.sleep(3 * (attempt + 1))
                if last is not None:
                    stats["n_writes_fail"] += 1
                    stats["error"] = f"write {wid}: {type(last).__name__}: {last}"
                    break
            if stats["n_writes_ok"]:
                await cognee.cognify(datasets=[qid])
            res = await cognee.search(query_text=row["query"],
                                      query_type=SearchType.CHUNKS, top_k=TOPK)
            hits = []
            for block in res or []:
                for item in block.get("search_result") or []:
                    hits.append({"text": item.get("text") or "",
                                 "title": "", "score": item.get("score")})
            return hits[:TOPK]

        hits = asyncio.run(_run())
        stats["hits"] = hits
        stats["n_hits"] = len(hits)
    except Exception as e:  # noqa: BLE001
        stats["error"] = f"{type(e).__name__}: {e}"
        stats["hits"] = stats.get("hits") or []
    stats["llm_calls"] = llm_calls["n"]
    stats["elapsed_s"] = round(time.time() - t0, 1)
    shutil.rmtree(qroot, ignore_errors=True)  # 成功失败都清
    return stats


def _run_child(qid: str, data_root: str, dataset_path: str, tree_path: str) -> dict:
    """父进程：spawn 子进程跑 _child_main，取回 JSON 结果。"""
    import subprocess

    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        p for p in [os.path.dirname(os.path.abspath(__file__)), env.get("PYTHONPATH", "")]
        if p)
    cmd = [sys.executable, os.path.abspath(__file__), "--child", qid,
           "--data-root", data_root, "--dataset", dataset_path, "--tree", tree_path]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=1800,
                             env=env)
    except subprocess.TimeoutExpired:
        return {"qid": qid, "error": "child timeout 1800s", "hits": [],
                "n_writes_ok": 0, "n_writes_fail": 0, "n_hits": 0,
                "elapsed_s": 1800, "llm_calls": 0,
                "type": "", "companion": False, "n_writes": 0}
    tail = (out.stdout or "").strip().splitlines()
    for line in reversed(tail):
        line = line.strip()
        if line.startswith("CHILD_RESULT "):
            try:
                st = json.loads(line[len("CHILD_RESULT "):])
                if st.get("qid") == qid:
                    return st
            except json.JSONDecodeError:
                continue
    err = (out.stderr or out.stdout or "").strip()[-500:]
    return {"qid": qid, "error": f"child no result: {err}", "hits": [],
            "n_writes_ok": 0, "n_writes_fail": 0, "n_hits": 0,
            "elapsed_s": 0, "llm_calls": 0, "type": "", "companion": False,
            "n_writes": 0}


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
        futs = {ex.submit(_run_child, q, data_root, dataset_path, tree_path): q
                for q in todo}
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
                f"llm={st.get('llm_calls')} {st.get('elapsed_s')}s "
                f"err={st.get('error')}")
    return results


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Cognee 臂（G-R 96 子集）")
    ap.add_argument("--dataset", default=DATASET)
    ap.add_argument("--tree", default=TREE)
    ap.add_argument("--qids", default="", help="逗号分隔；缺省=数据集全部")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--data-root", default="/tmp/gr-subset96-cognee-run")
    ap.add_argument("--out", default=OUT_PRED)
    ap.add_argument("--stats", default=OUT_STATS)
    ap.add_argument("--keep-data-root", action="store_true")
    ap.add_argument("--child", default="", help="内部：子进程模式，跑单题")
    args = ap.parse_args(argv)

    if args.child:
        st = _child_main(args.child, args.data_root, args.dataset, args.tree)
        print("CHILD_RESULT " + json.dumps(st, ensure_ascii=False), flush=True)
        return 0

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
        "schema": "agimem-gr-subset96-cognee-run-stats/1",
        "arm": "cognee-chunks-brutewrite",
        "system": "cognee 1.6.17, 每题独立进程独立数据目录（SQLite+LanceDB）",
        "llm": f"{LLM_MODEL_ACTUAL} @ {LLM_BASE}（litellm 模型名 "
               f"{LLM_MODEL_REQUESTED}，请求仍发本地）",
        "embedding": f"{EMBED_MODEL_REQUESTED}（litellm 名前缀）→ 本地 {EMBED_URL} "
                     f"→ 15180 granite-311m-r2 768d（EMBEDDING_DIMENSIONS=768）",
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
        "data_dir_scheme": "每题独立进程 + COGNEE_{DATA,SYSTEM,CACHE}_ROOT "
                           "=<data_root>/<qid>，跑完即删；日志在 ~/.cognee/logs",
        "deviations": [
            "cognee.add 只收文本：node.title 并入文本首行；created_at/verified_at/"
            "stale_after/role/scenario 等结构化字段不支持，未传",
            "检索用 SearchType.CHUNKS（条目级 chunk+score）；生成式答案型检索"
            "（GRAPH_COMPLETION 等）不可条目化，未用",
            "嵌入模型名请求 openai/text-embedding-3-small 仅为 litellm 前缀解析，"
            "实际向量为 granite-311m-r2 768d（本地代理固定转发）",
            "LLM 模型名加 openai/ 前缀仅为 litellm provider 解析，实际调用本地 "
            "xiaomi/mimo-v2.6-flash",
            "litellm.drop_params=True（丢弃 dimensions 等参数，避免 "
            "UnsupportedParamsError）",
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
        f"writes_ok={stats['n_writes_ok']}/{stats['n_writes_total']} "
        f"llm_calls={stats['llm_calls']}")
    log(f"wrote {args.out}\nwrote {args.stats}")
    if not args.keep_data_root:
        shutil.rmtree(args.data_root, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
