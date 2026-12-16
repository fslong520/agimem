#!/usr/bin/env python3
"""http_adapter.py — optional respire3.0 HTTP backend for agimem collectors.

Enabled only when AGIMEM_BACKEND=http.  The default rsrs-CLI path in
isolated_lib.py / k10_collect.py is untouched; this module is additive so the
old-respire CLI comparison runs remain available.

Contract (verified against respire3.0 commit 0a0522d, base 127.0.0.1:15179):
- POST /import {items:[...]} -> {imported,total}.  IMPORTANT: 3.0's ImportItem.Tags
  is a comma-separated *string*, while agimem items carry a list -> serialized here.
  Explicit created_at is preserved verbatim by the server (H6 time-order probes).
- GET /list?limit=&offset= -> {details:[...],total}
- GET /recall?q=&top=10 -> {result:[{id,title,score,...}]}  (pure BM25; top MUST be 10)
- GET /recall-semantic?q=&top=10 -> semanticResponse{ok,fused,result:[{id,title,
  score(=fused),bm25,cosine,created_at,...}]}.  ok=false means degraded to pure
  BM25 -> NOT a valid embedding score; recall() flags it so it is never mistaken
  for a fair comparison against the CLI+embedding baseline.
- POST /attach {child:<full-uuid>,parent:<full-uuid>}, POST /forget {id:<full-uuid>}

Retriever switch: AGIMEM_HTTP_RETRIEVER=semantic|bm25 (default semantic).  semantic
uses /recall-semantic and requires ok=true; bm25 keeps the previous /recall path.

Store isolation: the runtime reads RESPIRE3_STORE_FILE only at startup, so a
fresh process env cannot repoint a running server.  Before each scoring run we
clear the JSONL store through the HTTP API itself (/list all -> /forget each),
which touches only the 3.0 file store, never the read-only demo db and never
~/.rsrs.  The demo db stays in the corpus as background hits; collectors map
only titles carrying the agimem id separator, so background rows are ignored.

No apiKey / plaintext is logged: only counts and ids are printed.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List

BASE = os.environ.get("AGIMEM_HTTP_BASE", "http://127.0.0.1:15179")
TOPK = 10  # k10 口径：/recall 默认 8，必须显式传 10


def enabled() -> bool:
    return os.environ.get("AGIMEM_BACKEND", "").strip().lower() == "http"


def retriever() -> str:
    """semantic (default, embedding) or bm25 (pure lexical control arm)."""
    r = os.environ.get("AGIMEM_HTTP_RETRIEVER", "semantic").strip().lower()
    return r if r in ("semantic", "bm25") else "semantic"


class Resp:
    """Minimal subprocess.CompletedProcess shim: callers read .stdout / .returncode."""

    def __init__(self, payload: Any, rc: int = 0) -> None:
        self.stdout = json.dumps(payload, ensure_ascii=False) if not isinstance(payload, str) else payload
        self.returncode = rc
        self.stderr = ""


def _get(path: str, params: Dict[str, Any] | None = None) -> Any:
    url = BASE + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=180) as r:
        return json.loads(r.read().decode("utf-8"))


def _post(path: str, payload: Any) -> Any:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=data,
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.loads(r.read().decode("utf-8"))


def clear_store() -> int:
    """True-delete every item in the 3.0 JSONL store via /forget. Returns count.

    Always re-read from offset 0: forgetting shifts the remaining rows down, so
    a growing offset would skip half the store (observed 500 -> 248 stale).
    """
    n = 0
    while True:
        rows = _get("/list", {"limit": 500}).get("details", [])
        if not rows:
            break
        for row in rows:
            _post("/forget", {"id": row["id"]})
            n += 1
    return n


class HttpMemory:
    """Drop-in for the IsolatedStore methods the collectors actually call."""

    def __init__(self) -> None:
        self.tag = "http"

    def open(self) -> "HttpMemory":
        # No keygen / no isolated data dir: the running 3.0 server owns the store.
        return self

    def clear(self) -> int:
        return clear_store()

    def import_items(self, items: List[Dict[str, Any]]) -> Resp:
        payload = []
        for it in items:
            row = dict(it)
            tags = row.get("tags")
            if isinstance(tags, (list, tuple)):
                row["tags"] = ",".join(str(x) for x in tags if x)
            elif tags is None:
                row["tags"] = ""
            payload.append(row)
        d = _post("/import", {"items": payload})
        # shape the receipt like rsrs import so il.parse_env(p.stdout).summary works
        return Resp({"summary": {"imported": d.get("imported"),
                                 "local_total": d.get("imported")}}, 0)

    def remember(self, content: str, title: str, importance: str = "important") -> Resp:
        d = _post("/remember", {"content": content, "title": title, "importance": importance})
        return Resp({"summary": d}, 0)

    def status(self) -> Dict[str, Any]:
        return {"local_total": _get("/list", {"limit": 1}).get("total", 0),
                "retrieval_index": {"state": "ready"}}

    def recall(self, query: str, limit: int) -> Dict[str, Any]:
        # limit is always 10 in the k10 collectors; clamp up to TOPK if a caller
        # passes less so we never silently under-recall, but allow larger.
        top = max(int(limit), TOPK)
        mode = retriever()
        path = "/recall-semantic" if mode == "semantic" else "/recall"
        try:
            # semantic cold-builds docvec cache once; allow generous timeout.
            d = _get(path, {"q": query, "top": top})
        except (urllib.error.URLError, TimeoutError) as e:
            return {"rc": 1, "mode": f"http-{mode}", "embedding_model": None,
                    "hits": [], "error": f"http recall failed: {type(e).__name__}"}

        # ok=false on the semantic path means it degraded to pure BM25 — that is
        # NOT a fair embedding result, so flag it loudly rather than scoring it
        # as if it were fused. Caller (probe) treats rc!=0 / ok=false as fatal.
        if mode == "semantic" and d.get("ok") is not True:
            return {"rc": 2, "mode": "http-semantic-degraded", "embedding_model": None,
                    "hits": [], "ok": False,
                    "error": "semantic degraded (ok!=true): " + str(d.get("message", ""))[:200]}

        hits = []
        for h in (d.get("result") or []):
            if not isinstance(h, dict):
                continue
            # Rank score = the endpoint's fused/main score. /recall-semantic's
            # semanticHit.Score is the fused score (bm25+cosine λ0.5); never
            # substitute the raw bm25 column.
            score = h.get("score")
            if score is None:
                score = h.get("fused", h.get("bm25"))
            hits.append({"id": h.get("id"), "title": h.get("title"),
                         "score": score, "created_at": h.get("created_at")})
        tag = "http-semantic" if mode == "semantic" else "http-bm25"
        return {"rc": 0, "mode": tag, "embedding_model": "granite-311m-r2" if mode == "semantic" else None,
                "ok": bool(d.get("ok", True)), "fused": d.get("fused"),
                "hits": hits, "error": None}

    def wait_index(self, expect_total=None, budget: int = 600) -> Dict[str, Any]:
        # 3.0 import is synchronous; the write is visible immediately via the
        # store merge, so no index-ready polling is needed.
        return {"state": "ready", "local_total": self.status().get("local_total"),
                "embedding_model": "http", "waited_s": 0.0}

    def list_details(self, limit: int = 500) -> Resp:
        d = _get("/list", {"limit": limit})
        return Resp({"details": d.get("details", []), "summary": {"total": d.get("total")}}, 0)

    def attach(self, child: str, parent: str) -> Resp:
        d = _post("/attach", {"child": child, "parent": parent})
        return Resp({"summary": d}, 0 if d.get("ok") else 1)

    def forget(self, id_: str) -> Resp:
        d = _post("/forget", {"id": id_})
        return Resp({"summary": d}, 0 if d.get("deleted") else 1)

    def close(self) -> None:
        pass  # never start/stop the shared runtime
