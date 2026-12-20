#!/usr/bin/env python3
"""collect_g.py — G 治理层采集器：对每个 q 清场 → 依序写 writes → query 取 top10。

后端（都不碰 ~/.rsrs 与 15179 活库）：
  --backend http  respire3.0 HTTP：用 agimem 根 http_adapter（写/清/列）与同一
                  /recall(-semantic) 接口取命中（多保留 stale 字段）。需 env：
                    AGIMEM_BACKEND=http
                    AGIMEM_HTTP_BASE=http://127.0.0.1:<隔离端口>
                  base 必须不是 15179（活库直接拒绝）；每 q 会 clear 该实例的 store，
                  故另需 --yes-clear 明确确认。
  --backend mem0  interop/mem0 现有接口（bge-m3 ONNX 嵌入 + chroma 本地目录）。
                  每个 q 一个临时 chroma 目录，写完即搜；无 stale 语义。

协议：每个 q 独立存储状态：clear → writes 按 row["writes"] 顺序逐条写入 → query → top10。
输出 predictions jsonl（每行 {qid, hits:[{text,title,score,stale?}], eviction_action:true}），
供 governance/score_g.py --predictions 判分。默认不跑；本脚本不访问任何真实用户库。

用法：
  AGIMEM_BACKEND=http AGIMEM_HTTP_BASE=http://127.0.0.1:16555 \
    python3 governance/collect_g.py --backend http --yes-clear \
      --out governance/results/g-http-predictions.jsonl
  python3 governance/collect_g.py --backend mem0 --out governance/results/g-mem0-predictions.jsonl
  只跑几题：--qids g1-001,g2-c01
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
import urllib.parse
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
AGI = os.path.dirname(HERE)
for p in (HERE, AGI):
    if p not in sys.path:
        sys.path.insert(0, p)

import g_gold as gg  # noqa: E402

DATASET = os.path.join(HERE, "dataset", "g_evalset.jsonl")
TREE = os.path.join(HERE, "data", "g_tree.json")
LIVE_NETLOCS = {"127.0.0.1:15179", "localhost:15179", "[::1]:15179"}


def load_jsonl(path: str) -> List[Dict[str, Any]]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def log(msg: str) -> None:
    print(f"[collect_g {time.strftime('%H:%M:%S')}] {msg}", flush=True)


# ---------------------------------------------------------------- 写入项
def import_item(n: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "title": n["title"],
        "content": n["text"],
        "kind": "context",
        "importance": "important",
        "created_at": n.get("created_at") or "",
        "tags": n.get("scenario") or "",
    }


# ---------------------------------------------------------------- http
def check_http_env() -> str:
    if os.environ.get("AGIMEM_BACKEND", "").strip().lower() != "http":
        raise SystemExit("--backend http 需要 env AGIMEM_BACKEND=http")
    base = os.environ.get("AGIMEM_HTTP_BASE", "").strip()
    if not base:
        raise SystemExit("需要 env AGIMEM_HTTP_BASE 指向隔离的 respire3.0 实例（例：http://127.0.0.1:16555）")
    netloc = urllib.parse.urlparse(base).netloc.lower()
    if not netloc:
        raise SystemExit(f"AGIMEM_HTTP_BASE 非法: {base!r}")
    if netloc in LIVE_NETLOCS or netloc.endswith(":15179"):
        raise SystemExit(f"拒绝：AGIMEM_HTTP_BASE={base} 指向 15179 活库；请起隔离实例并改端口")
    return base


def http_write_stream(ha: Any, mem: Any, nodes: List[Dict[str, Any]]) -> None:
    """按序写入。仅含 stale_after 的节点（G5 过期断言）走 /remember 以便带 freshness 字段，
    其余按连续段批量 /import（保留 created_at 与顺序）。"""
    pending: List[Dict[str, Any]] = []

    def flush() -> None:
        if pending:
            p = mem.import_items(pending)
            if p.returncode != 0:
                raise RuntimeError(f"import failed rc={p.returncode}: {p.stdout[:160]}")
            pending.clear()

    for n in nodes:
        if n.get("stale_after"):
            flush()
            payload = {
                "content": n["text"], "title": n["title"], "kind": "context",
                "importance": "important", "allow_root": True,
                "verified_at": n.get("verified_at") or "",
                "stale_after": n.get("stale_after") or "",
            }
            d = ha._post("/remember", payload)
            if not isinstance(d, dict) or not d.get("id"):
                raise RuntimeError(f"remember failed: {str(d)[:200]}")
        else:
            pending.append(import_item(n))
    flush()


def http_recall_raw(ha: Any, query: str, topk: int) -> List[Dict[str, Any]]:
    """与 http_adapter.recall 同接口同口径，但保留 stale 字段（G5 判分要用）。"""
    mode = ha.retriever()
    path = "/recall-semantic" if mode == "semantic" else "/recall"
    d = ha._get(path, {"q": query, "top": topk})
    if mode == "semantic" and d.get("ok") is not True:
        raise RuntimeError("semantic degraded (ok != true)，请检查隔离实例的嵌入模型")
    return list(d.get("result") or [])


def collect_http(rows: List[Dict[str, Any]], by_id: Dict[str, Dict[str, Any]],
                 out_path: str, topk: int, qids: Optional[set]) -> None:
    base = check_http_env()
    import http_adapter as ha  # noqa: E402  env 已校验；adapter import 时读 BASE
    log(f"http base={base} retriever={ha.retriever()} clear=yes")
    mem = ha.HttpMemory().open()
    preds: List[Dict[str, Any]] = []
    for i, row in enumerate(rows, 1):
        if qids and row["qid"] not in qids:
            continue
        mem.clear()
        nodes = [by_id[w] for w in row["writes"]]
        http_write_stream(ha, mem, nodes)
        raw = http_recall_raw(ha, row["query"], topk)
        details = {d["id"]: d for d in ha._get("/list", {"limit": 10000}).get("details", [])}
        hits: List[Dict[str, Any]] = []
        for h in raw[:topk]:
            d = details.get(h.get("id"), {})
            hit: Dict[str, Any] = {
                "text": d.get("content") or h.get("head") or "",
                "title": d.get("title") or h.get("title") or "",
                "score": h.get("score"),
            }
            if h.get("stale"):
                hit["stale"] = h["stale"]
            hits.append(hit)
        preds.append({"qid": row["qid"], "hits": hits, "eviction_action": True})
        if i % 10 == 0:
            log(f"{row['qid']} ({i}/{len(rows)}) hits={len(hits)}")
    write_preds(out_path, preds)
    log(f"wrote {out_path} n={len(preds)}")


# ---------------------------------------------------------------- mem0
def collect_mem0(rows: List[Dict[str, Any]], by_id: Dict[str, Dict[str, Any]],
                 out_path: str, topk: int, qids: Optional[set],
                 store_root: Optional[str], keep_store: bool) -> None:
    mem0_dir = os.path.join(AGI, "interop", "mem0")
    if mem0_dir not in sys.path:
        sys.path.insert(0, mem0_dir)
    os.environ.setdefault("MEM0_TELEMETRY", "False")
    try:
        import m3_embedder as m3  # noqa: E402
        from mem0 import Memory  # noqa: E402
    except Exception as e:  # noqa: BLE001
        raise SystemExit(f"mem0 路径不可用（需 mem0ai/chromadb/onnxruntime 与 ~/.rsrs/models/bge-m3）: {e}")
    m3.register()
    root = store_root or tempfile.mkdtemp(prefix="agimem-g-mem0-")
    os.makedirs(root, exist_ok=True)
    made_root = store_root is None
    log(f"mem0 store_root={root} top_k={topk}")
    preds: List[Dict[str, Any]] = []
    for i, row in enumerate(rows, 1):
        if qids and row["qid"] not in qids:
            continue
        qid = row["qid"]
        store = os.path.join(root, qid)
        if os.path.isdir(store):
            shutil.rmtree(store)
        cfg = {
            "embedder": {"provider": "m3onnx"},
            "vector_store": {"provider": "chroma",
                             "config": {"collection_name": f"g_{qid}", "path": store}},
            "llm": {"provider": "openai", "config": {"api_key": "unused-infer-false"}},
        }
        mem = Memory.from_config(cfg)
        uid = "g-" + qid
        for w in row["writes"]:
            n = by_id[w]
            mem.add(n["text"], user_id=uid, infer=False,
                    metadata={"role": n.get("role", ""), "scenario": n.get("scenario", ""),
                              "case": n.get("case", "")})
        s = mem.search(row["query"], top_k=topk, filters={"user_id": uid})
        items = s["results"] if isinstance(s, dict) else s
        hits = [{"text": (it.get("memory") or it.get("text") or ""),
                 "title": "", "score": it.get("score")} for it in (items or [])[:topk]]
        preds.append({"qid": qid, "hits": hits, "eviction_action": True})
        if not keep_store:
            shutil.rmtree(store, ignore_errors=True)
        if i % 10 == 0:
            log(f"{qid} ({i}/{len(rows)}) hits={len(hits)}")
    write_preds(out_path, preds)
    if made_root and not keep_store:
        shutil.rmtree(root, ignore_errors=True)
    log(f"wrote {out_path} n={len(preds)}")


def write_preds(out_path: str, preds: List[Dict[str, Any]]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        for p in preds:
            f.write(json.dumps(p, ensure_ascii=False, sort_keys=True) + "\n")


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="G 治理层采集器（隔离库；默认不跑）")
    ap.add_argument("--backend", required=True, choices=["http", "mem0"])
    ap.add_argument("--dataset", default=DATASET)
    ap.add_argument("--tree", default=TREE)
    ap.add_argument("--out", default=None)
    ap.add_argument("--topk", type=int, default=10)
    ap.add_argument("--qids", default="", help="逗号分隔，只跑这些题")
    ap.add_argument("--yes-clear", action="store_true",
                    help="http：确认每个 q 前 clear 该隔离实例的 store（必填）")
    ap.add_argument("--store-root", default=None, help="mem0 chroma 根目录（缺省临时目录）")
    ap.add_argument("--keep-store", action="store_true", help="mem0：保留 chroma 目录")
    args = ap.parse_args(argv)

    tree = gg.load_tree(args.tree)
    rows = load_jsonl(args.dataset)
    by_id = tree["_by_id"]
    qids = {x.strip() for x in args.qids.split(",") if x.strip()} or None
    if qids:
        unknown = qids - {r["qid"] for r in rows}
        if unknown:
            print(f"未知 qid: {sorted(unknown)}", file=sys.stderr)
            return 2
    out = args.out or os.path.join(HERE, "results", f"g-{args.backend}-predictions.jsonl")

    if args.backend == "http":
        if not args.yes_clear:
            print("http 后端每个 q 前会 clear 该隔离实例的 store；确认请加 --yes-clear", file=sys.stderr)
            return 2
        collect_http(rows, by_id, out, args.topk, qids)
    else:
        collect_mem0(rows, by_id, out, args.topk, qids, args.store_root, args.keep_store)
    return 0


if __name__ == "__main__":
    sys.exit(main())
