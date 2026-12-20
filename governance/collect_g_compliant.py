#!/usr/bin/env python3
"""collect_g_compliant.py — G 治理层双臂采集器：合规调用方 / 默认 import（同一背景）。

模式（--write-mode）：
  compliant（默认） writes 逐条 POST /remember；只读响应里的 governance/related：
      governance.required == true 且 related 非空 → POST /supersede {old_id: related[0].id, new_id: 本次新建 id}
      不读 gold_expr / expect。G5 节点照抄 collect_g 的 /remember 字段（verified_at/stale_after/allow_root）。
  import     口径同 collect_g.http_write_stream：普通节点 /import 批量直写（保 created_at/顺序），
      stale_after 节点走 /remember（无治理动作）。不读/不执行 governance。

逐题独立（--restore-per-q）：合并型 3.0 的 store 就是 SQLite 库本身，/supersede 会改背景行的
superseded_by（跨题漂移）；故每题前停隔离实例 → 用快照覆盖工作库（删 -wal/-shm）→ 重启 → 写 → recall。
跑完末次还原并核验：背景行数、背景 superseded_by 改动数、新增行数。只碰 15182 隔离实例；快照/工作库/日志均在 /tmp。

用法（双臂同背景 683）：
  AGIMEM_BACKEND=http AGIMEM_HTTP_BASE=http://127.0.0.1:15182 \
    python3 governance/collect_g_compliant.py --restore-per-q \
      --work-db /tmp/agimem-iso-bg683/work/rsrs.db \
      --snapshot-db /tmp/agimem-iso-bg683/snapshot/rsrs.db \
      --docvec-cache /tmp/agimem-iso-bg683/docvec.json \
      --runtime-log /tmp/agimem-iso-bg683/runtime.log \
      --out governance/results/g-http-compliant-predictions.jsonl
  （默认臂：--write-mode import --out governance/results/g-http-default-bg683-predictions.jsonl）
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
AGI = os.path.dirname(HERE)
for p in (HERE, AGI):
    if p not in sys.path:
        sys.path.insert(0, p)

import collect_g as cg  # noqa: E402

log = cg.log
_DEFAULT_USER = os.environ.get("RESPIRE3_USER") or os.environ.get("USER", "")
RUNTIME_BIN = os.environ.get("RESPIRE3_RUNTIME_BIN", os.path.expanduser("~/.local/bin/rsrs3-runtime"))
BACKGROUND = 683


def _get(url: str, timeout: float = 10.0) -> Any:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


class IsoRuntime:
    """Owns the isolated 15182 process; restores the clean background DB per question."""

    def __init__(self, args: argparse.Namespace) -> None:
        self.base = args.base.rstrip("/")
        self.port = args.port
        self.work_db = args.work_db
        self.snapshot_db = args.snapshot_db
        self.docvec_cache = args.docvec_cache
        self.log_path = args.runtime_log
        self.bin = args.runtime_bin
        self.proc: Optional[subprocess.Popen] = None
        self.fh = None

    def start(self) -> None:
        if self.proc is not None:
            return
        env = dict(os.environ)
        env.update({
            "RESPIRE3_PORT": str(self.port), "RESPIRE3_USER": _DEFAULT_USER,
            "RESPIRE3_DB": self.work_db,
            "RESPIRE3_DOCVEC_CACHE": self.docvec_cache,
            "EMBED_URLS": http_embed_urls(),
            "RESPIRE3_ABSTAIN_GATE": "on", "RESPIRE3_DOCVEC_WARMUP": "1",
        })
        self.fh = open(self.log_path, "a", encoding="utf-8")
        self.proc = subprocess.Popen([self.bin], env=env, stdout=self.fh,
                                     stderr=subprocess.STDOUT, start_new_session=True)
        self._wait_ready()

    def _wait_ready(self, timeout: float = 180.0) -> None:
        t0 = time.time()
        last = "no response"
        while time.time() - t0 < timeout:
            try:
                d = _get(self.base + "/list?" + urllib.parse.urlencode({"limit": 1}), timeout=5)
                if isinstance(d, dict) and "total" in d:
                    r = _get(self.base + "/recall-semantic?" + urllib.parse.urlencode({"q": "ready", "top": 1}),
                             timeout=60)
                    if r.get("ok") is True:
                        return
                    last = f"semantic ok={r.get('ok')}"
                else:
                    last = f"list: {str(d)[:80]}"
            except Exception as e:  # noqa: BLE001
                last = f"{type(e).__name__}: {e}"
            time.sleep(0.5)
        raise RuntimeError(f"isolated runtime not ready in {timeout:.0f}s ({last})")

    def stop(self) -> None:
        p = self.proc
        if p is None:
            return
        self.proc = None
        try:
            p.terminate()
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(timeout=10)
        finally:
            if self.fh is not None:
                self.fh.close()
                self.fh = None

    def restore(self) -> None:
        """Stop, put the clean snapshot back (drop WAL/SHM), start."""
        self.stop()
        for suf in ("-wal", "-shm"):
            p = self.work_db + suf
            if os.path.exists(p):
                os.remove(p)
        shutil.copyfile(self.snapshot_db, self.work_db)
        self.start()


def http_embed_urls() -> str:
    return os.environ.get("AGIMEM_ISO_EMBED_URLS", "http://127.0.0.1:15180")


def verify_background(snapshot_db: str, work_db: str) -> Dict[str, Any]:
    """Read-only compare: background ids keep their superseded_by; no extra rows."""
    sc = sqlite3.connect(f"file:{snapshot_db}?mode=ro", uri=True)
    snap = {r[0]: r[1] for r in sc.execute(
        "SELECT id, COALESCE(superseded_by,'') FROM memories WHERE COALESCE(deleted,0)=0")}
    sc.close()
    wc = sqlite3.connect(f"file:{work_db}?mode=ro", uri=True)
    work = {r[0]: r[1] for r in wc.execute(
        "SELECT id, COALESCE(superseded_by,'') FROM memories WHERE COALESCE(deleted,0)=0")}
    wc.close()
    changed = [i for i, v in snap.items() if work.get(i) != v]
    added = [i for i in work if i not in snap]
    return {"snapshot_live": len(snap), "work_live": len(work),
            "superseded_snapshot": sum(1 for v in snap.values() if v),
            "superseded_work": sum(1 for v in work.values() if v),
            "superseded_changed": len(changed), "added_rows": len(added)}


def remember_node(ha: Any, node: Dict[str, Any]) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "content": node["text"], "title": node["title"], "kind": "context",
        "importance": "important", "allow_root": True,
    }
    if node.get("stale_after"):
        payload["verified_at"] = node.get("verified_at") or ""
        payload["stale_after"] = node.get("stale_after") or ""
    d = ha._post("/remember", payload)
    if not isinstance(d, dict) or not d.get("id"):
        raise RuntimeError(f"remember failed: {str(d)[:200]}")
    return d


def forget_ids(ha: Any, ids: List[str]) -> int:
    n = 0
    for cid in ids:
        d = ha._post("/forget", {"id": cid})
        if not (isinstance(d, dict) and d.get("deleted")):
            raise RuntimeError(f"forget failed id={cid}: {str(d)[:160]}")
        n += 1
    return n


def collect(rows: List[Dict[str, Any]], by_id: Dict[str, Dict[str, Any]], args: argparse.Namespace,
            qids: Optional[set]) -> Dict[str, Any]:
    base = cg.check_http_env()
    import http_adapter as ha  # noqa: E402  env checked first; adapter reads BASE at import
    rt: Optional[IsoRuntime] = None
    if args.restore_per_q:
        netloc = urllib.parse.urlparse(base).netloc.lower()
        if netloc != f"127.0.0.1:{args.port}":
            raise SystemExit(f"--restore-per-q 要求 AGIMEM_HTTP_BASE=http://127.0.0.1:{args.port}（当前 {base}）")
        if not args.work_db or not args.snapshot_db or not os.path.isfile(args.snapshot_db):
            raise SystemExit(f"缺 --work-db / --snapshot-db 文件: {args.work_db!r} / {args.snapshot_db!r}")
        if not os.path.isdir(os.path.dirname(os.path.abspath(args.work_db))):
            raise SystemExit(f"--work-db 目录不存在: {args.work_db!r}")
        if ".rsrs/accounts" in os.path.abspath(args.work_db):
            raise SystemExit("拒绝：--work-db 指向真实账号库")
        rt = IsoRuntime(args)
    arm = "compliant" if args.write_mode == "compliant" else "default"
    write_mode = "remember" if args.write_mode == "compliant" else "import"
    log(f"http base={base} retriever={ha.retriever()} mode={args.write_mode} "
        f"restore={'per_question' if rt else 'none'}")
    stats = {"created": 0, "gate_required": 0, "supersede_calls": 0, "supersede_ok": 0,
             "forgotten": 0, "imported": 0}
    preds: List[Dict[str, Any]] = []
    pending: List[str] = []
    mem = ha.HttpMemory().open()
    t0 = time.time()
    for i, row in enumerate(rows, 1):
        if qids and row["qid"] not in qids:
            continue
        if rt is not None:
            rt.restore()
        elif pending:
            stats["forgotten"] += forget_ids(ha, pending)
            pending = []
        nodes = [by_id[w] for w in row["writes"]]
        created: Dict[str, Dict[str, Any]] = {}
        if args.write_mode == "import":
            cg.http_write_stream(ha, mem, nodes)
            stats["imported"] += len(nodes)
        else:
            for n in nodes:
                d = remember_node(ha, n)
                nid = d["id"]
                created[nid] = n
                pending.append(nid)
                stats["created"] += 1
                gov = d.get("governance") or {}
                rel = d.get("related") or []
                if gov.get("required") is True and rel:
                    stats["gate_required"] += 1
                    old = rel[0].get("id")
                    if not old:
                        raise RuntimeError(f"governance.required but related[0].id empty: {str(rel[0])[:160]}")
                    s = ha._post("/supersede", {"old_id": old, "new_id": nid})
                    stats["supersede_calls"] += 1
                    if not (isinstance(s, dict) and s.get("ok")):
                        raise RuntimeError(f"supersede failed old={old[:8]} new={nid[:8]}: {str(s)[:200]}")
                    stats["supersede_ok"] += 1
        raw = cg.http_recall_raw(ha, row["query"], args.topk)
        hits: List[Dict[str, Any]] = []
        for h in raw[:args.topk]:
            cid = h.get("id")
            n = created.get(cid)
            if n is not None:
                hit: Dict[str, Any] = {"text": n["text"], "title": n["title"], "score": h.get("score")}
            else:
                d = ha._get("/show", {"id": cid})
                hit = {"text": d.get("body") or d.get("content") or "",
                       "title": d.get("title") or "", "score": h.get("score")}
            if h.get("stale"):
                hit["stale"] = h["stale"]
            hits.append(hit)
        preds.append({"qid": row["qid"], "hits": hits, "eviction_action": True,
                      "arm": arm, "background": BACKGROUND,
                      "restore": "per_question" if rt else "none", "write_mode": write_mode})
        if i % 10 == 0:
            log(f"{row['qid']} ({i}/{len(rows)}) hits={len(hits)} gate={stats['gate_required']} "
                f"sup={stats['supersede_ok']} elapsed={time.time() - t0:.0f}s")
    bg = None
    if rt is not None:
        rt.restore()          # leave the isolated store exactly at the clean snapshot
        rt.stop()
        bg = verify_background(args.snapshot_db, args.work_db)
        stats["background_after"] = bg
        if bg["superseded_changed"] or bg["added_rows"] or bg["superseded_work"] != bg["superseded_snapshot"]:
            raise RuntimeError(f"background not restored: {bg}")
    elif pending:
        stats["forgotten"] += forget_ids(ha, pending)
    cg.write_preds(args.out, preds)
    stats["elapsed_s"] = round(time.time() - t0, 1)
    log(f"wrote {args.out} n={len(preds)} stats={json.dumps(stats, ensure_ascii=False)}")
    return stats


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="G 治理层双臂采集器（隔离库；默认不跑）")
    ap.add_argument("--dataset", default=cg.DATASET)
    ap.add_argument("--tree", default=cg.TREE)
    ap.add_argument("--out", default=os.path.join(HERE, "results", "g-http-compliant-predictions.jsonl"))
    ap.add_argument("--topk", type=int, default=10)
    ap.add_argument("--qids", default="", help="逗号分隔，只跑这些题")
    ap.add_argument("--write-mode", choices=["compliant", "import"], default="compliant")
    ap.add_argument("--restore-per-q", action="store_true",
                    help="每题前停 15182 → 快照覆盖工作库 → 重启（合并型 store 的逐题独立）")
    ap.add_argument("--work-db", default="")
    ap.add_argument("--snapshot-db", default="")
    ap.add_argument("--docvec-cache", default="")
    ap.add_argument("--runtime-log", default="")
    ap.add_argument("--runtime-bin", default=RUNTIME_BIN)
    ap.add_argument("--port", type=int, default=15182)
    ap.add_argument("--base", default=os.environ.get("AGIMEM_HTTP_BASE", "http://127.0.0.1:15182"))
    ap.add_argument("--yes-clear", action="store_true",
                    help="确认操作对象是隔离实例（不清背景）")
    args = ap.parse_args(argv)
    if not args.yes_clear:
        print("本臂只操作隔离实例；确认请加 --yes-clear", file=sys.stderr)
        return 2
    if args.restore_per_q and not args.docvec_cache:
        args.docvec_cache = "/tmp/agimem-iso-bg683/docvec.json"
    if args.restore_per_q and not args.runtime_log:
        args.runtime_log = "/tmp/agimem-iso-bg683/runtime.log"
    tree = cg.gg.load_tree(args.tree)
    rows = cg.load_jsonl(args.dataset)
    by_id = tree["_by_id"]
    qids = {x.strip() for x in args.qids.split(",") if x.strip()} or None
    if qids:
        unknown = qids - {r["qid"] for r in rows}
        if unknown:
            print(f"未知 qid: {sorted(unknown)}", file=sys.stderr)
            return 2
    collect(rows, by_id, args, qids)
    return 0


if __name__ == "__main__":
    sys.exit(main())
