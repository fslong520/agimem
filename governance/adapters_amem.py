#!/usr/bin/env python3
"""adapters_amem.py — A-MEM 原生臂：G-R 分层子集 112 题（每题独立库）。

协议（与 governance/collect_g.py 同口径，适配 A-MEM 0.2.6 原生 API）：
- 每题独立 storage（<run-root>/<qid>/chroma），按 row["writes"] 顺序逐条
  m.add_note(...)，写完即 m.search(query, k=10)，成功后删该题目录。
- 写入字段映射（A-MEM MemoryNote 可接受字段）：
    content = f"{node.title}\\n{node.text}"   ← A-MEM 无 title 字段，title 并入 content 首行（偏差①）
    time    = node.created_at → YYYYMMDDHHMM  ← A-MEM timestamp 字段格式（偏差②：格式转换）
    tags    = [node.scenario]
  keywords/context 不预置 → 走 A-MEM 原生 LLM 分析（每写约 2 次 LLM 调用：
  analyze_content + process_memory/evolution）。
- 检索：m.search(query, k=10) 返回系统候选条目（保序，chroma 距离分）；
  search() 不返回正文 → 按 id 用 m.read(id).content 补正文（同库同对象，不改排序）（偏差③）。
- eviction_action：本臂未执行淘汰动作 → 行内缺省（按采集器约定 → G7 16 行记 null，
  两口径均不计入、不记满分；README §七）。A-MEM 另有 m.delete() 手动删除 API，
  与 http /forget 同类，如需按 /forget 口径记 true 由首辅裁定。
- stale_after 不是 A-MEM 可接受字段，未传（G5 过期标注以正文标记为准）。
- 嵌入：本地依赖 15190 嵌入代理（→ 15180 granite-311m-r2 768d）。
- LLM：本地依赖 3425（xiaomi/mimo-v2.6-flash），每调用失败重试 ≤2 次。
- 复跑须先启动上述本地服务；本仓不保留进程，15190 代理本轮已停。

用法：
  python3 governance/adapters_amem.py --qids gr1-001,gr5-c01,gr3-001   # 冒烟
  python3 governance/adapters_amem.py --workers 6                       # 全量 112
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
import urllib.request
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime
from multiprocessing import get_context

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

DATASET = os.path.join(HERE, "dataset", "gr_subset112_evalset.jsonl")
TREE = os.path.join(HERE, "data", "gr_tree.json")
RESULTS = os.path.join(HERE, "results")
OUT_PRED = os.path.join(RESULTS, "gr-subset112-amem-predictions.jsonl")
OUT_STATS = os.path.join(RESULTS, "gr-subset112-amem-run-stats.json")

EMBED_URL = "http://127.0.0.1:15190/v1/embeddings"
LLM_BASE = "http://127.0.0.1:3425/v1"
LLM_MODEL = "xiaomi/mimo-v2.6-flash"
EMBED_MODEL = "granite-311m-r2"
TOPK = 10

# worker 进程内全局（spawn 下每进程独立）
G = {"llm_calls": 0, "m": None, "by_id": None}


def log(msg: str) -> None:
    print(f"[amem {time.strftime('%H:%M:%S')}] {msg}", flush=True)


class LocalEmbed:
    """chromadb EmbeddingFunction 协议：走本地 OpenAI 兼容嵌入代理。"""

    def __init__(self, model_name=None, **kwargs):
        self.model_name = model_name or EMBED_MODEL

    def name(self) -> str:
        return "local-rsrs-embed"

    def get_config(self):
        return {"model_name": self.model_name}

    @staticmethod
    def build_from_config(cfg):
        return LocalEmbed(**(cfg or {}))

    def _e(self, inp):
        if isinstance(inp, str):
            inp = [inp]
        req = urllib.request.Request(
            EMBED_URL,
            data=json.dumps({"model": self.model_name,
                            "input": [str(x) for x in inp]}).encode(),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=120) as r:
            d = json.load(r)
        return [x["embedding"] for x in d["data"]]

    def embed_documents(self, input):  # noqa: A002 - chroma 协议名
        return self._e(input)

    def embed_query(self, input):  # noqa: A002
        out = self._e(input)
        return out[0] if isinstance(input, str) else out

    def __call__(self, input):  # noqa: A002
        return self._e(input)


def init_worker(run_root: str, dataset_path: str, tree_path: str) -> None:
    """worker 进程初始化：环境、嵌入补丁、LLM 计数与重试补丁。"""
    os.environ["OPENAI_BASE_URL"] = LLM_BASE
    os.environ["OPENAI_API_KEY"] = "dummy"
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

    import agentic_memory.retrievers as R  # noqa: E402
    R.SentenceTransformerEmbeddingFunction = LocalEmbed

    import agentic_memory.llm_controller as LMC  # noqa: E402
    _orig = LMC.OpenAIController.get_completion

    def _counting(self, *a, **k):
        last = None
        # 基建调参（非语义改动）：A-MEM 不传 max_tokens，mimo 实测单调用 7–19s
        # （思考 tokens 不封顶）；封顶后同 prompt ~5–6s。4096 留足长 JSON
        # （实测演化决策 JSON 可 >1024 tokens，1024 会截断致解析失败）。
        k.setdefault("max_tokens", 4096)
        for attempt in range(3):
            try:
                G["llm_calls"] += 1
                return _orig(self, *a, **k)
            except Exception as e:  # noqa: BLE001
                last = e
                time.sleep(4 * (attempt + 1))
        raise last

    LMC.OpenAIController.get_completion = _counting

    from agentic_memory.memory_system import AgenticMemorySystem  # noqa: E402
    import g_gold as gg  # noqa: E402
    tree = gg.load_tree(tree_path)
    G["m"] = AgenticMemorySystem
    G["by_id"] = tree["_by_id"]
    G["run_root"] = run_root
    G["dataset_path"] = dataset_path
    with open(dataset_path, encoding="utf-8") as f:
        G["rows"] = {json.loads(x)["qid"]: json.loads(x) for x in f if x.strip()}
    log(f"worker ready run_root={run_root}")


def _ts(created_at):
    """node.created_at（ISO）→ A-MEM timestamp 格式 YYYYMMDDHHMM；无则 None。"""
    if not created_at:
        return None
    try:
        s = str(created_at).replace("Z", "+00:00")
        return datetime.fromisoformat(s).strftime("%Y%m%d%H%M")
    except ValueError:
        return None


def process_one(qid: str) -> dict:
    """单题：独立库写入 → 检索 top10 → 清目录。失败不抛，回 failed 行。"""
    t0 = time.time()
    row = G["rows"][qid]
    by_id = G["by_id"]
    qdir = os.path.join(G["run_root"], qid)
    shutil.rmtree(qdir, ignore_errors=True)
    os.makedirs(qdir, exist_ok=True)
    stats = {"qid": qid, "type": row["type"], "companion": bool(row.get("companion")),
             "n_writes": len(row["writes"]), "n_writes_ok": 0, "n_writes_fail": 0,
             "n_hits": 0, "error": None}
    try:
        m = G["m"](model_name=EMBED_MODEL, llm_backend="openai", llm_model=LLM_MODEL,
                   storage_path=os.path.join(qdir, "chroma"), api_key="dummy")
        for wid in row["writes"]:
            n = by_id[wid]
            content = f"{n.get('title') or ''}\n{n.get('text') or ''}"
            last = None
            for attempt in range(3):
                try:
                    m.add_note(content, time=_ts(n.get("created_at")),
                               tags=[n.get("scenario")] if n.get("scenario") else [])
                    stats["n_writes_ok"] += 1
                    last = None
                    break
                except Exception as e:  # noqa: BLE001
                    last = e
                    time.sleep(5 * (attempt + 1))
            if last is not None:
                stats["n_writes_fail"] += 1
                stats["error"] = f"write {wid}: {type(last).__name__}: {last}"
                break  # 写侧已坏：不再续写，仍按现有库检索
        res = m.search(row["query"], k=TOPK)
        hits = []
        for item in res:
            note = m.read(item.get("id") or "")
            if note is None:
                continue
            hits.append({"text": note.content or "", "title": "",
                         "score": item.get("score")})
        stats["n_hits"] = len(hits)
        stats["hits"] = hits
        if not stats["error"]:
            shutil.rmtree(qdir, ignore_errors=True)  # 成功即清
    except Exception as e:  # noqa: BLE001
        stats["error"] = f"{type(e).__name__}: {e}"
        stats["hits"] = stats.get("hits") or []
    stats["elapsed_s"] = round(time.time() - t0, 1)
    stats["llm_calls"] = G["llm_calls"]
    return stats


def run(qids: list, workers: int, run_root: str,
        dataset_path: str, tree_path: str) -> list:
    os.makedirs(run_root, exist_ok=True)
    ckpt = os.path.join(run_root, "checkpoint.jsonl")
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
                             initargs=(run_root, dataset_path, tree_path)) as ex, \
            open(ckpt, "a", encoding="utf-8") as fck:
        futs = {ex.submit(process_one, q): q for q in todo}
        for i, fut in enumerate(as_completed(futs), 1):
            q = futs[fut]
            try:
                st = fut.result()
            except Exception as e:  # noqa: BLE001
                st = {"qid": q, "error": f"worker: {type(e).__name__}: {e}",
                      "hits": [], "n_writes_ok": 0, "n_writes_fail": 0,
                      "n_hits": 0, "elapsed_s": 0}
            results.append(st)
            fck.write(json.dumps(st, ensure_ascii=False) + "\n")
            fck.flush()
            log(f"[{i}/{len(todo)}] {st['qid']} type={st.get('type')} "
                f"writes_ok={st.get('n_writes_ok')} hits={st.get('n_hits')} "
                f"{st.get('elapsed_s')}s err={st.get('error')}")
    return results


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="A-MEM 原生臂（G-R 子集）")
    ap.add_argument("--dataset", default=DATASET)
    ap.add_argument("--tree", default=TREE)
    ap.add_argument("--qids", default="", help="逗号分隔；缺省=数据集全部")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--run-root", default="/tmp/gr-subset112-amem-run")
    ap.add_argument("--out", default=OUT_PRED)
    ap.add_argument("--stats", default=OUT_STATS)
    ap.add_argument("--keep-run-root", action="store_true")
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
    results = run(qids, args.workers, args.run_root, args.dataset, args.tree)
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
    has_g7 = any(s.get("type") == "G7" for s in results)
    stats = {
        "schema": "agimem-gr-subset112-amem-run-stats/1",
        "arm": "amem-native-brutewrite",
        "system": "a-mem 0.2.6 (agentic_memory), 每题独立 chroma 库",
        "llm": f"{LLM_MODEL} @ {LLM_BASE}",
        "embedding": f"{EMBED_MODEL} 768d @ {EMBED_URL} (15180)",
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
        "g7_null_rows_expected": 16,
        "deviations": [
            "A-MEM 无 title 字段：node.title 并入 content 首行",
            "A-MEM timestamp 格式 YYYYMMDDHHMM：node.created_at 由 ISO 转换后传入",
            "m.search() 不返回正文：按 id 用 m.read(id).content 补正文（排序不变）",
            "stale_after 非 A-MEM 可接受字段，未传",
            ("本臂未执行淘汰动作：行内缺省 eviction_action → G7 16 行记 null（README §七）"
             if has_g7 else "本臂未执行淘汰动作（行内缺省 eviction_action，A 口径不计分）"),
            "基建调参：LLM 调用注入 max_tokens=4096（A-MEM 默认不传，实测思考 tokens "
            "不封顶、单调用 7–19s；封顶后 ~5–6s，4096 留足长 JSON 不截断）",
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
