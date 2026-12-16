#!/usr/bin/env python3
"""http_score_probe.py — small-sample agimem scorer via the 3.0 HTTP adapter.

No keygen, no rsrs CLI: talks only to the running respire3.0 runtime through
http_adapter.HttpMemory.  Used to validate the HTTP path before any full run.

Example (H4, one T-type subset of 22 questions):
  AGIMEM_BACKEND=http python3 http_score_probe.py --layer h4 --types T1 --out results/h4-http-T1.jsonl
"""
from __future__ import annotations

import argparse
import json
import os
import sys

AGI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AGI)
import http_adapter as hp  # noqa: E402
from k10_collect import item_h4, item_parent  # noqa: E402  reuse the exact item shaping

SEP = "｜"


def load_jsonl(p):
    with open(p, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def build_layer(layer: str):
    if layer == "h4":
        tree = json.load(open(f"{AGI}/tricky/data/tricky_tree.json", encoding="utf-8"))
        qs = load_jsonl(f"{AGI}/tricky/dataset/tricky_evalset.jsonl")
        return [item_h4(n) for n in tree["nodes"]], qs
    if layer in ("h7", "h9"):
        tree = json.load(open(f"{AGI}/{layer}/data/{layer}_tree.json", encoding="utf-8"))
        qs = load_jsonl(f"{AGI}/{layer}/dataset/{layer}_evalset.jsonl")
        items = [item_parent(n) for n in tree["nodes"]]
        return items, qs
    raise SystemExit(f"unsupported layer for probe: {layer}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--layer", default="h4")
    ap.add_argument("--types", default="", help="comma-separated q types to keep, e.g. T1 or C4")
    ap.add_argument("--max-q", type=int, default=0)
    ap.add_argument("--out", required=True)
    ap.add_argument("--top", type=int, default=10)
    args = ap.parse_args()

    if not hp.enabled():
        raise SystemExit("set AGIMEM_BACKEND=http")
    mem = hp.HttpMemory().open()
    n_cleared = mem.clear()
    items, qs = build_layer(args.layer)
    if args.types:
        keep = {t.strip() for t in args.types.split(",")}
        qs = [q for q in qs if q.get("type") in keep]
    if args.max_q:
        qs = qs[: args.max_q]

    imp = mem.import_items(items)
    summ = json.loads(imp.stdout).get("summary", {})
    print(json.dumps({"phase": "import", "cleared": n_cleared,
                      "imported": summ.get("imported"), "n_q": len(qs)}, ensure_ascii=False),
          flush=True)
    if summ.get("imported") != len(items):
        raise SystemExit(f"import mismatch {summ.get('imported')} != {len(items)}")

    rows, n_hits, unmapped = [], 0, 0
    degraded, errors = 0, 0
    for qi, q in enumerate(qs, 1):
        r = mem.recall(q["query"], args.top)
        # Semantic must not silently fall back to BM25: abort the whole run if
        # the endpoint degraded or errored, so no unfair分数 gets produced.
        if r.get("rc") != 0 or (r.get("ok") is False):
            if r.get("mode") == "http-semantic-degraded":
                degraded += 1
            else:
                errors += 1
            raise SystemExit(f"recall unusable at q{qi}/{len(qs)}: mode={r.get('mode')} "
                             f"err={r.get('error')}")
        hits = []
        for h in r["hits"]:
            t = h.get("title") or ""
            sid = t.rsplit(SEP, 1)[-1].strip() if SEP in t else ""
            if not sid.startswith(("trk", "h7", "h9")):
                unmapped += 1
                continue
            hits.append({"id": sid, "score": h.get("score"),
                         "created_at": h.get("created_at")})
        n_hits += len(hits)
        rows.append({"qid": q["qid"], "query": q["query"], "hits": hits})
        if qi % 16 == 0:
            print(json.dumps({"phase": "recall", "progress": f"{qi}/{len(qs)}",
                              "mode": r.get("mode")}, ensure_ascii=False), flush=True)

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(json.dumps({"phase": "recall", "n": len(rows),
                      "avg_hits": round(n_hits / len(rows), 2) if rows else 0,
                      "unmapped": unmapped, "out": args.out}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
