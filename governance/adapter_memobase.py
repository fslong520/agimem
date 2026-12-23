#!/usr/bin/env python3
"""adapter_memobase.py — Memobase 原生记忆接入 G-R 采集协议（G-R 分层子集 112/960 题）。

协议（与 governance/collect_g.py / score_g.py 同口径）：
  读 dataset 的 row["writes"]（节点 id）→ 从 tree 取节点 title/text/created_at →
  依序写入 → 查询 row["query"] → 取 top10 命中 → 产出 predictions jsonl，
  交 governance/score_g.py --predictions --dataset --tree 判分。
  不读 gold_expr / expect / type / note。

Memobase 侧口径：
  * 每题独立 user（uuid5(qid) 合成 id），天然清场，不跨题共用。
  * 写：按 writes 顺序，每节点一个 chat blob（message role=user，
    content="{title}\\n{text}"，blob.created_at 取节点 created_at），
    全部写完后 flush(chat, sync=True) 一次触发抽取。
  * 查：search_event(query, topk=10, similarity_threshold=0.0,
    time_range_in_days=36500)。
  * 命中：event_tip + 全部 profile_delta.content 拼接为 hit["text"]，
    hit["score"] = 服务端返回的 similarity。

必须披露的偏差（不改判分口径，如实产出）：
  1) Memobase 返回的是 LLM 抽取后的事件，不是原始节点文本；G-R 判分要求命中正文
     含 gold 三元组原文，抽取改写可能使判据失配。
  2) 多节点常被合并成一个事件（buffer 批处理），G1 去重 / G4 过并等判据受此影响。
  3) similarity_threshold=0.0（客户端默认 0.2）；time_range_in_days=36500
     （默认 180 天会漏掉 created_at 在 2025 年的节点）。
  4) 用户 id 必须是 UUID（字符串 id 返回 422），故用 uuid5(qid) 合成，不落任何真 id。
  5) LLM=本地 3425 xiaomi/mimo-v2.6-flash，嵌入=15190 代理 → 15180 granite-311m-r2
     （768 维），非 Memobase 默认模型。
  6) 本地依赖：复跑须先启动 15190 嵌入代理与 3425 LLM；本仓不保留这些进程，
     15190 代理本轮已停。

用法（Memobase 的 Python 环境需自备）：
  python3 governance/adapter_memobase.py \\
    --dataset governance/dataset/gr_subset112_evalset.jsonl \\
    --tree governance/data/gr_tree.json \\
    --out governance/results/gr-subset112-memobase-predictions.jsonl \\
    --stats governance/results/gr-subset112-memobase-run-stats.json \\
    --workers 6
  只跑几题：--qids gr1-001,gr4-001,gr7-001
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import hashlib
import json
import os
import statistics
import sys
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
AGI = os.path.dirname(HERE)
for p in (HERE, AGI):
    if p not in sys.path:
        sys.path.insert(0, p)

import g_gold as gg  # noqa: E402

DEFAULT_DATASET = os.path.join(HERE, "dataset", "gr_subset112_evalset.jsonl")
DEFAULT_TREE = os.path.join(HERE, "data", "gr_tree.json")
DEFAULT_OUT = os.path.join(HERE, "results", "gr-subset112-memobase-predictions.jsonl")
DEFAULT_STATS = os.path.join(HERE, "results", "gr-subset112-memobase-run-stats.json")

TOPK = 10
SIM_THRESHOLD = 0.0          # 客户端默认 0.2；取 0 以免过滤掉低分命中
TIME_RANGE_DAYS = 36500      # 客户端默认 180 天，会漏掉 2025 年 created_at 的节点
UID_NS = uuid.NAMESPACE_DNS

_LOCK = threading.Lock()


def log(msg: str) -> None:
    print(f"[memobase {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def load_jsonl(path: str) -> List[Dict[str, Any]]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def uid_of(qid: str) -> str:
    """合成用户 id（UUID）。Memobase 拒绝字符串 id（422）。"""
    return str(uuid.uuid5(UID_NS, "memobase-gr-" + qid))


def event_to_text(ev: Any) -> str:
    """事件正文 = event_tip + 全部 profile_delta.content（保三元组覆盖面）。"""
    parts: List[str] = []
    ed = getattr(ev, "event_data", None)
    if ed is not None:
        tip = getattr(ed, "event_tip", None)
        if tip:
            parts.append(str(tip))
        for pd in getattr(ed, "profile_delta", None) or []:
            c = getattr(pd, "content", None)
            if c:
                parts.append(str(c))
    return "\n".join(parts)


def run_one(row: Dict[str, Any], tree_by_id: Dict[str, Dict[str, Any]],
            base: str, api_key: str, topk: int) -> Dict[str, Any]:
    """单题：建 user → 依序 insert → flush → search_event → 命中。"""
    from memobase import MemoBaseClient, ChatBlob
    from memobase.core.blob import BlobType

    qid = row["qid"]
    uid = uid_of(qid)
    t0 = time.time()
    client = MemoBaseClient(api_key=api_key, project_url=base)
    # 客户端内置 timeout=60s；G7（201+ 条 writes）flush 超过 60s 会 ReadTimeout
    try:
        import httpx
        client._client.timeout = httpx.Timeout(900.0, connect=30.0)
    except Exception:  # noqa: BLE001
        pass
    n_insert = 0
    flush_s = 0.0
    try:
        # 幂等：重跑时先删旧 user（不存在则忽略）
        try:
            client.delete_user(uid)
        except Exception:  # noqa: BLE001
            pass
        client.add_user(id=uid)
        user = client.get_user(uid)

        for wid in row.get("writes") or []:
            node = tree_by_id[wid]
            content = f"{node.get('title') or ''}\n{node.get('text') or ''}".strip()
            blob = ChatBlob(messages=[{
                "role": "user",
                "content": content,
                "created_at": node.get("created_at") or None,
            }])
            user.insert(blob, sync=False)
            n_insert += 1

        tf = time.time()
        user.flush(BlobType.chat, sync=True)
        flush_s = time.time() - tf

        events = user.search_event(row["query"], topk=topk,
                                   similarity_threshold=SIM_THRESHOLD,
                                   time_range_in_days=TIME_RANGE_DAYS)
        hits: List[Dict[str, Any]] = []
        for ev in events:
            txt = event_to_text(ev)
            if not txt:
                continue
            hits.append({
                "text": txt,
                "title": txt[:80],
                "score": float(getattr(ev, "similarity", None) or 0.0),
            })
        hits = hits[:topk]
        return {
            "qid": qid, "type": row["type"], "companion": bool(row.get("companion")),
            "hits": hits, "eviction_action": True,
            "n_events": len(events), "n_insert": n_insert,
            "flush_s": round(flush_s, 2), "wall_s": round(time.time() - t0, 2),
            "error": None,
        }
    except Exception as e:  # noqa: BLE001
        return {
            "qid": qid, "type": row["type"], "companion": bool(row.get("companion")),
            "hits": [], "eviction_action": True, "n_events": 0, "n_insert": n_insert,
            "flush_s": round(flush_s, 2), "wall_s": round(time.time() - t0, 2),
            "error": f"{type(e).__name__}: {e}",
        }


def write_stats(rows_all: List[Dict[str, Any]], args: argparse.Namespace,
                usage: tuple, wall: float, n_ran: int,
                daily: Optional[List[Dict[str, Any]]] = None) -> None:
    """按 out 里全部行（含历史轮次）汇总 run-stats。"""
    ds_rows = load_jsonl(args.dataset)
    ds_qids = [r["qid"] for r in ds_rows]
    got_qids = {r["qid"] for r in rows_all}
    missing = [q for q in ds_qids if q not in got_qids]
    extra = sorted(got_qids - set(ds_qids))
    errors = [r for r in rows_all if r.get("error")]

    per_type: Dict[str, Any] = {}
    for t in gg.TYPES:
        rs = [r for r in rows_all if r["type"] == t]
        if not rs:
            continue
        main_rs = [r for r in rs if not r["companion"]]
        comp_rs = [r for r in rs if r["companion"]]
        per_type[t] = {
            "main": len(main_rs), "companion": len(comp_rs),
            "main_n_insert": sum(r["n_insert"] for r in main_rs),
            "companion_n_insert": sum(r["n_insert"] for r in comp_rs),
            "n_flush": len(rs),
            "n_events_total": sum(r["n_events"] for r in rs),
            "n_empty_hits": sum(1 for r in rs if not r["hits"]),
            "n_errors": sum(1 for r in rs if r.get("error")),
            "wall_s_sum": round(sum(r["wall_s"] for r in rs), 1),
            "flush_s_median": round(statistics.median([r["flush_s"] for r in rs]), 2),
        }

    usage_before, usage_after = usage
    n_requery = sum(1 for r in rows_all if r.get("requery"))
    has_g7 = any(r["type"] == "G7" for r in rows_all)
    n_ds = len(ds_rows)
    if has_g7 and n_ds == 112:
        subset_rule = "每型主 120 取前 12、伴生 40 取前 4（qid 升序）"
    elif not has_g7 and n_ds == 960:
        subset_rule = ("gr_evalset 去 G7 的 960 行（qid 升序）；与既有 96 题"
                       "（gr_subset112 前段）qid 全匹配")
    else:
        subset_rule = f"{n_ds} 行（qid 升序）"
    if n_requery:
        dev_requery = (
            f"后台抽取排空后的只读复取：{n_requery} 题复取，复取为只读查询、未重插"
            f"（run-stats n_requery_rows={n_requery}）")
    else:
        dev_requery = (
            "本轮未做复取：按逐题写入 → flush(sync) → search_event 全新跑"
            "（run-stats n_requery_rows=0）；后台是否有独立复取无法独立复验，未验证")
    deviations = [
        dev_requery,
        "Memobase 返回 LLM 抽取后的事件而非原始节点文本；G-R 判分要求命中正文含 "
        "gold 三元组原文，抽取改写可能失配",
        "buffer 批处理常把多节点合并成一个事件（G1 去重 / G4 过并判据受影响）",
        "similarity_threshold=0.0（客户端默认 0.2）；time_range_in_days=36500 "
        "（默认 180 天会漏掉 2025 年 created_at 节点）",
        "用户 id 用 uuid5(qid) 合成（Memobase 拒绝字符串 id，422）",
        "LLM=3425 xiaomi/mimo-v2.6-flash；嵌入=15190 代理 → 15180 "
        "granite-311m-r2（768 维），非 Memobase 默认模型",
        ("flush 批处理一次触发全部 writes 的抽取（G7 单题 201+ 条 writes）"
         if has_g7 else "flush 批处理一次触发全部 writes 的抽取"),
        "每题独立 user、依序写 writes、flush(sync) 一次触发抽取、search_event topk=10"
        "（写入口径）",
    ]
    stats = {
        "schema": "agimem-adapter-stats/1",
        "arm": "memobase",
        "dataset": os.path.relpath(args.dataset, AGI),
        "dataset_sha256": hashlib.sha256(open(args.dataset, "rb").read()).hexdigest(),
        "qid_list_sha256": hashlib.sha256("\n".join(ds_qids).encode()).hexdigest(),
        "subset_rule": subset_rule,
        "tree": os.path.relpath(args.tree, AGI),
        "base": args.base,
        "topk": args.topk,
        "similarity_threshold": SIM_THRESHOLD,
        "time_range_in_days": TIME_RANGE_DAYS,
        "workers": args.workers,
        "n_rows_expected": len(ds_rows),
        "n_rows": len(rows_all),
        "n_ok": len(rows_all) - len(errors),
        "n_failed": len(errors),
        "missing_qids": missing,
        "extra_qids": extra,
        "failed_qids": sorted(r["qid"] for r in errors),
        "errors": [{"qid": r["qid"], "error": r["error"]} for r in errors][:20],
        "n_ran_this_invocation": n_ran,
        "wall_s_this_invocation": round(wall, 1),
        "wall_s_sum_rows": round(sum(r["wall_s"] for r in rows_all), 1),
        "per_type": per_type,
        "usage_before": usage_before,
        "usage_after": usage_after,
        "usage_daily": daily,
        "n_requery_rows": n_requery,
        "deviations": deviations,
    }
    if not args.no_stats:
        with open(args.stats, "w", encoding="utf-8") as f:
            json.dump(stats, f, ensure_ascii=False, indent=2)
    log(f"stats → {args.stats}：n={len(rows_all)}/{len(ds_rows)}，"
        f"missing={len(missing)}，failed={len(errors)}")


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Memobase → G-R 采集器")
    ap.add_argument("--dataset", default=DEFAULT_DATASET)
    ap.add_argument("--tree", default=DEFAULT_TREE)
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--stats", default=DEFAULT_STATS)
    ap.add_argument("--base", default="http://127.0.0.1:18019")
    ap.add_argument("--api-key", default="secret")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--topk", type=int, default=TOPK)
    ap.add_argument("--qids", default="", help="逗号分隔，只跑这些题")
    ap.add_argument("--resume", action="store_true", help="跳过 out 里已完成的 qid")
    ap.add_argument("--no-stats", action="store_true")
    ap.add_argument("--stats-only", action="store_true",
                    help="不跑题，只按 out 里全部行重算 stats")
    args = ap.parse_args(argv)

    if args.stats_only:
        rows_all = load_jsonl(args.out)
        live, daily = None, None
        try:
            from memobase import MemoBaseClient
            c = MemoBaseClient(api_key=args.api_key, project_url=args.base)
            live = c.get_usage()
            daily = c.get_daily_usage(1)
        except Exception as e:  # noqa: BLE001
            log(f"usage 快照不可用: {type(e).__name__}: {e}")
        log(f"stats-only：从 {args.out} 读 {len(rows_all)} 行")
        write_stats(rows_all, args, usage=(None, live), wall=0.0, n_ran=0, daily=daily)
        return 0

    tree = gg.load_tree(args.tree)
    by_id = tree["_by_id"]
    rows = load_jsonl(args.dataset)
    if args.qids:
        want = {q.strip() for q in args.qids.split(",") if q.strip()}
        rows = [r for r in rows if r["qid"] in want]
    done: set = set()
    if args.resume and os.path.exists(args.out):
        done = {json.loads(l)["qid"] for l in open(args.out, encoding="utf-8") if l.strip()}
        rows = [r for r in rows if r["qid"] not in done]
    log(f"待跑 {len(rows)} 题（workers={args.workers}, topk={args.topk}, "
        f"dataset={os.path.basename(args.dataset)}）")
    if not rows:
        log("无待跑题目")
        return 0

    # LLM 用量基线（服务端 /project/billing；失败则记 unavailable）
    usage_before = None
    try:
        from memobase import MemoBaseClient
        usage_before = MemoBaseClient(api_key=args.api_key,
                                      project_url=args.base).get_usage()
    except Exception as e:  # noqa: BLE001
        log(f"usage 基线不可用: {type(e).__name__}: {e}")

    results: List[Dict[str, Any]] = []
    t_start = time.time()
    with open(args.out, "a", encoding="utf-8") as fh:
        with cf.ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = {pool.submit(run_one, r, by_id, args.base, args.api_key, args.topk): r
                    for r in rows}
            for i, fut in enumerate(cf.as_completed(futs), 1):
                res = fut.result()
                results.append(res)
                with _LOCK:
                    fh.write(json.dumps(res, ensure_ascii=False) + "\n")
                    fh.flush()
                if i % 5 == 0 or i == len(rows):
                    log(f"完成 {i}/{len(rows)}（本题 {res['wall_s']}s, "
                        f"事件 {res['n_events']}, err={res['error']}）")
    wall = time.time() - t_start

    usage_after = None
    try:
        from memobase import MemoBaseClient
        usage_after = MemoBaseClient(api_key=args.api_key,
                                     project_url=args.base).get_usage()
    except Exception as e:  # noqa: BLE001
        log(f"usage 终值不可用: {type(e).__name__}: {e}")

    all_rows = load_jsonl(args.out)
    write_stats(all_rows, args, usage=(usage_before, usage_after),
                wall=wall, n_ran=len(rows))
    errors = [r for r in all_rows if r.get("error")]
    log(f"本轮跑 {len(rows)} 题；out 共 {len(all_rows)} 行，失败 {len(errors)}，"
        f"本轮 wall {wall:.1f}s → {args.out}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
