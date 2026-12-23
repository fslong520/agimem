#!/usr/bin/env python3
"""k10_collect.py — 召回口径 k10（--limit 10）重采 + 判分，全层一个进程串行跑。

陛下 2026-11-22 裁定：两家都召回 10、判分用 hit@10（--topk 10），不再砍前 5。
本脚本不改任何现有 runner/判分脚本；每层：新 /tmp store + 新端口 + RSRS_ABLATE=hot，
采到各层 results/*_k10-predictions.jsonl（不覆盖现役 5 条产物），再用现役判分脚本
--topk 10（score_h9 判分无 topk 参数，按其原生 gold 规则判，单列说明）。

用法：python3 k10_collect.py --layers h4,h7,h9   （h6/h8 大层单独跑）
主库 ~/.rsrs 不参与：IsolatedStore 环境滤除 RSRS_/ONEMEMORY_/RESPIRE_ 前缀，独立 data-dir。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

AGI = os.path.join(os.path.expanduser("~"), "Documents", "agimem")
sys.path.insert(0, AGI)
import isolated_lib as il  # noqa: E402  agimem 根 isolated_lib（H2/H4/H7/H9 同源）
try:
    import http_adapter as _http  # noqa: E402
except ImportError:  # pragma: no cover
    _http = None

SEP = "｜"
# HTTP 跑分产物独立命名，绝不覆盖 CLI 基线（旧 respire 对照还要用）。
# semantic（带 embedding，默认）用 -http30sem；bm25 对照用 -http30（上轮产物）。
SUFFIX = "-http30sem" if (_http and _http.enabled() and _http.retriever() == "semantic") \
    else ("-http30" if (_http and _http.enabled()) else "")


def store_list(st, limit: int):
    """rsrs list（CLI）或 3.0 /list（HTTP）——返回带 .stdout 的 shim。"""
    if st.http is not None:
        return st.http.list_details(limit)
    return il.run(["rsrs", "list", "--limit", str(limit), "--json"], st.env, timeout=300, check=False)


def store_attach(st, child: str, parent: str):
    """rsrs attach --parent（CLI）或 3.0 /attach（HTTP）。"""
    if st.http is not None:
        return st.http.attach(child, parent)
    return il.run(["rsrs", "attach", child, "--parent", parent, "--json"], st.env, timeout=180, check=False)


def log(msg: str) -> None:
    print(f"[k10 {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def load_jsonl(path: str):
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


# ---------------------------------------------------------------- H4
def item_h4(n):
    return {
        "title": f"{n['title']}{SEP}{n['id']}",
        "content": f"{n['content']}\n（条目 {n['id']}；场景 {n.get('scenario','')}；来源 {n.get('source','')}）",
        "kind": "context", "importance": "important",
        "created_at": f"{n.get('ts', '2026-06-01')}T09:00:00Z",
        "tags": [n.get("scenario", ""), n.get("source", "")],
    }


def run_h4() -> dict:
    tree = json.load(open(f"{AGI}/tricky/data/tricky_tree.json", encoding="utf-8"))
    qs = load_jsonl(f"{AGI}/tricky/dataset/tricky_evalset.jsonl")
    st = il.IsolatedStore("/tmp", "agimem-h4-k10", 16540, il.M3_DEFAULT).open()
    log(f"H4 store={st.dir} port={st.port} nodes={len(tree['nodes'])} qs={len(qs)}")
    items = [item_h4(n) for n in tree["nodes"]]
    p = st.import_items(items)
    d = il.parse_env(p.stdout) or {}
    summ = d.get("summary") or {}
    log(f"H4 import rc={p.returncode} imported={summ.get('imported')}")
    if p.returncode != 0:
        return {"ok": False, "error": f"import rc={p.returncode}"}
    ready = st.wait_index(expect_total=summ.get("local_total"), budget=900)
    log(f"H4 index {ready.get('state')} model={ready.get('embedding_model')} waited={ready.get('waited_s')}s")
    if ready.get("timeout") or ready.get("state") != "ready":
        return {"ok": False, "error": f"index not ready: {ready}"}
    out = f"{AGI}/tricky/results/tricky-k10-predictions{SUFFIX}.jsonl"
    rows, n_hits, unmapped = [], 0, 0
    t0 = time.time()
    for i, q in enumerate(qs, 1):
        r = st.recall(q["query"], 10)
        hits = []
        for h in r["hits"]:
            t = h.get("title") or ""
            nid = t.rsplit(SEP, 1)[-1].strip() if SEP in t else ""
            if not nid.startswith("trk"):
                unmapped += 1
                continue
            hits.append({"id": nid, "score": h.get("score")})
        n_hits += len(hits)
        rows.append({"qid": q["qid"], "query": q["query"], "hits": hits})
        if i % 33 == 0:
            log(f"H4 recall {i}/{len(qs)}")
    with open(out, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    log(f"H4 wrote {out} n={len(rows)} avg_hits={n_hits/len(rows):.1f} unmapped={unmapped} ({time.time()-t0:.0f}s)")
    return {"ok": True, "pred": out, "n": len(rows), "avg_hits": round(n_hits / len(rows), 2),
            "unmapped": unmapped, "elapsed_s": round(time.time() - t0, 1)}


# ---------------------------------------------------------------- H7 / H9（同构：title 尾合成 id + attach parent）
def item_parent(n):
    return {
        "title": f"{n['title']}{SEP}{n['id']}",
        "content": f"{n['content']}\n（条目 {n['id']}）",
        "kind": "context", "importance": "important",
        "created_at": n.get("created_at") or "2026-08-01T10:00:00Z",
        "tags": [n.get("scenario") or "", n.get("role") or ""],
    }


def collect_parent_layer(layer: str, root: str, port: int, tree_path: str, ds_path: str,
                         pred_out: str, sid_prefix: str, with_attach: bool) -> dict:
    tree = json.load(open(tree_path, encoding="utf-8"))
    nodes = tree["nodes"]
    qs = load_jsonl(ds_path)
    st = il.IsolatedStore(root, f"agimem-{layer}-k10", port, il.M3_DEFAULT).open()
    log(f"{layer} store={st.dir} port={st.port} nodes={len(nodes)} qs={len(qs)}")
    items = [item_parent(n) for n in nodes]
    p = st.import_items(items)
    d = il.parse_env(p.stdout) or {}
    summ = d.get("summary") or {}
    log(f"{layer} import rc={p.returncode} imported={summ.get('imported')}")
    if p.returncode != 0:
        return {"ok": False, "error": f"import rc={p.returncode}"}
    ready = st.wait_index(expect_total=summ.get("local_total"), budget=900)
    log(f"{layer} index {ready.get('state')} model={ready.get('embedding_model')} waited={ready.get('waited_s')}s")
    if ready.get("timeout") or ready.get("state") != "ready":
        return {"ok": False, "error": f"index not ready: {ready}"}

    attach_ok = attach_fail = None
    if with_attach:
        # list 映射真 UUID → attach parent（import 不写 parent）
        lp = store_list(st, 500)
        ld = il.parse_env(lp.stdout) or {}
        idmap = {}
        for e in (ld.get("details") or []):
            t = e.get("title") or ""
            if SEP in t:
                sid = t.rsplit(SEP, 1)[-1].strip()
                if sid.startswith(sid_prefix) and e.get("id"):
                    idmap[sid] = e["id"]
        edges = [(n["id"], n["parent"]) for n in nodes if n.get("parent")]
        attach_ok = attach_fail = 0
        for i, (child, parent) in enumerate(edges, 1):
            cu, pu = idmap.get(child), idmap.get(parent)
            if not (cu and pu):
                attach_fail += 1
                continue
            r = store_attach(st, cu, pu)
            if r.returncode == 0:
                attach_ok += 1
            else:
                attach_fail += 1
            if i % 30 == 0:
                log(f"{layer} attach {i}/{len(edges)} ok={attach_ok} fail={attach_fail}")
        log(f"{layer} attach ok={attach_ok} fail={attach_fail} planned={len(edges)} mapped={len(idmap)}")

    rows, n_hits, unmapped = [], 0, 0
    t0 = time.time()
    for i, q in enumerate(qs, 1):
        r = st.recall(q["query"], 10)
        hits = []
        for h in r["hits"]:
            t = h.get("title") or ""
            sid = t.rsplit(SEP, 1)[-1].strip() if SEP in t else ""
            if not sid.startswith(sid_prefix):
                unmapped += 1
                continue
            hits.append({"id": sid, "score": h.get("score")})
        n_hits += len(hits)
        rows.append({"qid": q["qid"], "query": q["query"], "hits": hits})
        if i % 24 == 0:
            log(f"{layer} recall {i}/{len(qs)}")
    with open(pred_out, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    log(f"{layer} wrote {pred_out} n={len(rows)} avg_hits={n_hits/len(rows):.1f} unmapped={unmapped} ({time.time()-t0:.0f}s)")
    return {"ok": True, "pred": pred_out, "n": len(rows),
            "avg_hits": round(n_hits / len(rows), 2), "unmapped": unmapped,
            "attach_ok": attach_ok, "attach_fail": attach_fail,
            "elapsed_s": round(time.time() - t0, 1)}


def run_h7() -> dict:
    return collect_parent_layer(
        "h7", "/tmp", 16544, f"{AGI}/h7/data/h7_tree.json",
        f"{AGI}/h7/dataset/h7_evalset.jsonl",
        f"{AGI}/h7/results/h7-k10-predictions.jsonl", "h7", with_attach=True)


def run_h9() -> dict:
    return collect_parent_layer(
        "h9", "/tmp", 16546, f"{AGI}/h9/data/h9_tree.json",
        f"{AGI}/h9/dataset/h9_evalset.jsonl",
        f"{AGI}/h9/results/h9-k10-predictions.jsonl", "hl9", with_attach=True)


# ---------------------------------------------------------------- H8（自建 env：不走 IsolatedStore）
def run_h8() -> dict:
    import re
    import shutil
    tree = json.load(open(f"{AGI}/h8/data/h8_tree.json", encoding="utf-8"))
    nodes = tree["nodes"]
    qs = load_jsonl(f"{AGI}/h8/dataset/h8_evalset.jsonl")
    iso_root, tag, port = "/tmp/agimem-h8-k10", "h8", 16545
    iso = os.path.join(iso_root, tag)
    if os.path.isdir(iso):
        shutil.rmtree(iso)
    os.makedirs(iso, exist_ok=True)
    # 预置主库完整 bin 树，否则 read_manifest() 找不到 manifest，keygen 报
    # offline_keygen_handoff_unsupported（同 tricky/isolated_lib.open() 的解法）
    shutil.copytree(os.path.expanduser("~/.rsrs/bin"),
                    os.path.join(iso, "bin"), dirs_exist_ok=True)
    # 模型资产走 copytree 真实拷贝（源=<USER> 账号完整 bge-m3，含真 ort；
    # runtime 硬禁 symlink：model_asset_files.rs:297）
    shutil.copytree(os.path.join(os.path.expanduser("~/.rsrs/accounts"), os.environ.get("RSRS_ACCOUNT", "<USER>"), "models", "bge-m3"),
                    os.path.join(iso, "models", "bge-m3"), dirs_exist_ok=True)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("RSRS_", "ONEMEMORY_", "RESPIRE_"))}
    env.update(
        RSRS_DATA_DIR=iso, RSRS_RPC_PORT=str(port),
        RSRS_SUPER="A3-000000-000000-000000-000000-000000-000000",
        RSRS_NO_AUTOSYNC="1", RSRS_UPDATE_CHECK="0", RSRS_ENGINE="cpu",
        RSRS_M3_DIR=os.path.expanduser("~/.rsrs/models/bge-m3"),
        RSRS_FEEDBACK="0", RSRS_ABLATE="hot",
    )
    log(f"H8 store={iso} port={port} nodes={len(nodes)} qs={len(qs)}")

    def run(args, timeout=600, check=True):
        p = subprocess.run(args, env=env, capture_output=True, text=True, timeout=timeout)
        if check and p.returncode != 0:
            log(f"H8 FAIL {' '.join(args[:4])} rc={p.returncode} {p.stdout[-300:]} {p.stderr[-300:]}")
        return p

    t0 = time.time()
    p = run(["rsrs", "keygen", "--json"], timeout=600)
    d = (il.parse_env(p.stdout) or {})
    super_ = (d.get("summary") or {}).get("super") or ""
    if not super_:
        return {"ok": False, "error": f"keygen no super: {p.stdout[-300:]} {p.stderr[-200:]}"}
    env["RSRS_SUPER"] = super_
    # keygen 后 journal 停在 Paused（offline_keygen.rs:337 Deliberately retain
    # Paused），必须 runtime start 推进 serving，否则 import 报 runtime
    # maintenance is incomplete（isolated_lib.open() 同解）；不带 RSRS_RPC_PORT
    # 会探到主库 loopback 误判 owner already exists。
    run(["rsrs", "runtime", "start", "--json"], timeout=300, check=False)
    time.sleep(1)
    log(f"H8 keygen ok ({time.time()-t0:.0f}s)")

    items = []
    for n in nodes:
        items.append({
            "title": f"{n['title']}{SEP}{n['id']}",
            "content": f"{n['content']}\n（条目 {n['id']}）",
            "kind": "context", "importance": "important",
            "created_at": n["created_at"], "tags": ["h8", n["role"]],
        })
    imp_path = os.path.join(iso, "import.json")
    with open(imp_path, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False)
    p = run(["rsrs", "import", imp_path, "--json"], timeout=3600)
    summ = (il.parse_env(p.stdout) or {}).get("summary") or {}
    log(f"H8 import {summ}")
    if summ.get("imported") != len(nodes):
        return {"ok": False, "error": f"imported={summ.get('imported')} != {len(nodes)}"}

    deadline = time.time() + 1200
    ready = None
    while time.time() < deadline:
        st = il.parse_env(run(["rsrs", "status", "--json"], timeout=180, check=False).stdout) or {}
        ri = (st.get("summary") or {}).get("retrieval_index") or {}
        pr = il.parse_env(run(["rsrs", "recall", "预热探针", "--limit", "1", "--json", "--titles"],
                              timeout=180, check=False).stdout) or {}
        model = (pr.get("summary") or {}).get("embedding_model")
        if ri.get("state") == "ready" and model:
            ready = {"state": "ready", "embedding_model": model}
            break
        time.sleep(10)
    if not ready:
        return {"ok": False, "error": "index not ready within 1200s"}
    log(f"H8 index ready model={ready['embedding_model']} ({time.time()-t0:.0f}s)")

    lp = run(["rsrs", "list", "--limit", "400", "--metadata", "--json"], timeout=300, check=False)
    listed = il.parse_env(lp.stdout) or {}
    idmap, uuid_of = {}, {}
    for row in (listed.get("details") or []):
        if not isinstance(row, dict):
            continue
        t = row.get("title") or ""
        if SEP in t:
            sid = t.rsplit(SEP, 1)[-1].strip()
            uid = row.get("id") or ""
            if sid.startswith("h8") and uid:
                idmap[sid] = uid
                uuid_of[uid] = sid
    edges = [(n["id"], n["parent"]) for n in nodes if n.get("parent")]
    attach_ok = attach_fail = 0
    for i, (child, parent) in enumerate(edges, 1):
        cu, pu = idmap.get(child), idmap.get(parent)
        if not (cu and pu):
            attach_fail += 1
            continue
        r = run(["rsrs", "attach", cu, "--parent", pu, "--json"], timeout=180, check=False)
        if r.returncode == 0:
            attach_ok += 1
        else:
            attach_fail += 1
        if i % 30 == 0:
            log(f"H8 attach {i}/{len(edges)} ok={attach_ok} fail={attach_fail}")
    log(f"H8 attach ok={attach_ok} fail={attach_fail} planned={len(edges)} mapped={len(idmap)}")

    UUID_RE = re.compile(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
    preds, n_hits, unmapped = [], 0, 0
    t1 = time.time()
    for i, q in enumerate(qs, 1):
        r = run(["rsrs", "recall", q["query"], "--limit", "10", "--json", "--titles"],
                timeout=300, check=False)
        rd = il.parse_env(r.stdout) or {}
        # --titles 模式下 hit 在 details（{id,score,title}）；items 是标题
        # 摘要行无 id，此前读 items 致 unmapped=640、hits 全空。
        hits = []
        for h in (rd.get("details") or []):
            if not isinstance(h, dict):
                continue
            uid = h.get("id") or ""
            sid = uuid_of.get(uid) or ""
            if not sid:
                unmapped += 1
                continue
            hits.append({"id": sid, "score": h.get("score")})
        n_hits += len(hits)
        preds.append({"qid": q["qid"], "query": q["query"], "hits": hits})
        if i % 16 == 0:
            log(f"H8 recall {i}/{len(qs)} ({time.time()-t1:.0f}s)")
    out = f"{AGI}/h8/results/h8-k10-predictions{SUFFIX}.jsonl"
    blob = "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in preds)
    if UUID_RE.search(blob):
        return {"ok": False, "error": "预测含 UUID，拒绝落盘"}
    with open(out, "w", encoding="utf-8") as f:
        f.write(blob)
    log(f"H8 wrote {out} n={len(preds)} avg_hits={n_hits/len(preds):.1f} unmapped={unmapped}")
    return {"ok": True, "pred": out, "n": len(preds),
            "avg_hits": round(n_hits / len(preds), 2), "unmapped": unmapped,
            "attach_ok": attach_ok, "attach_fail": attach_fail,
            "elapsed_s": round(time.time() - t1, 1)}


# ---------------------------------------------------------------- H6（复用原 run_collect：forget 事件流是 P3 口径）
def run_h6() -> dict:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("RSRS_", "ONEMEMORY_", "RESPIRE_"))}
    cmd = [sys.executable, f"{AGI}/humanlike2/collect_h6.py", "--run",
           "--root", "/tmp/agimem-h6-k10", "--port", "16541", "--limit", "10"]
    log(f"H6 exec {' '.join(cmd)}")
    t0 = time.time()
    p = subprocess.run(cmd, cwd=f"{AGI}/humanlike2", env=env, capture_output=True,
                       text=True, timeout=7200)
    log(f"H6 collect rc={p.returncode} ({time.time()-t0:.0f}s)")
    tail = (p.stdout or "")[-800:] + (p.stderr or "")[-400:]
    log(tail)
    src = f"{AGI}/humanlike2/results/h6-isolated-predictions.jsonl"
    if p.returncode != 0 or not os.path.exists(src):
        return {"ok": False, "error": f"collect rc={p.returncode}: {tail[-400:]}"}
    out = f"{AGI}/humanlike2/results/h6-k10-predictions{SUFFIX}.jsonl"
    with open(src, encoding="utf-8") as f:
        text = f.read()
    with open(out, "w", encoding="utf-8") as f:
        f.write(text)
    rows = [json.loads(x) for x in text.splitlines() if x.strip()]
    avg = sum(len(r.get("hits") or []) for r in rows) / max(len(rows), 1)
    log(f"H6 copied {src} -> {out} n={len(rows)} avg_hits={avg:.1f}")
    return {"ok": True, "pred": out, "n": len(rows), "avg_hits": round(avg, 2),
            "elapsed_s": round(time.time() - t0, 1),
            "note": "复用现役 collect_h6.run_collect（forget 事件流+created_at 探针），--limit 10"}


# ---------------------------------------------------------------- 判分（topk=10）
def score_layer(layer: str, pred: str) -> dict:
    """调用现役判分脚本 --topk 10（score_h9 无 topk，按原生规则）。"""
    out_json = f"{AGI}/results/k10-score-{layer}.json"
    if layer == "h4":
        cmd = [sys.executable, f"{AGI}/tricky/score_tricky.py", "--predictions", pred,
               "--topk", "10", "--json"]
        rc = run_rc(cmd, out_json)
    elif layer == "h6":
        cmd = [sys.executable, f"{AGI}/humanlike2/score_h6.py", "--predictions", pred,
               "--topk", "10", "--json"]
        rc = run_rc(cmd, out_json)
    elif layer == "h7":
        cmd = [sys.executable, f"{AGI}/h7/score_h7.py", "--predictions", pred,
               "--topk", "10", "--json"]
        rc = run_rc(cmd, out_json)
    elif layer == "h8":
        cmd = [sys.executable, f"{AGI}/h8/score_h8.py", "--predictions", pred,
               "--topk", "10", "--json"]
        rc = run_rc(cmd, out_json)
    elif layer == "h9":
        # score_h9 无 --topk：其 evaluate_expr 按 gold 规则判头榜（非整池 topk 截断）
        cmd = [sys.executable, f"{AGI}/h9/score_h9.py", pred]
        p = subprocess.run(cmd, cwd=AGI, capture_output=True, text=True, timeout=900)
        rc = p.returncode
        src = f"{AGI}/h9/results/h9-score.json"
        if rc == 0 and os.path.exists(src):
            with open(src, encoding="utf-8") as f:
                json.dump(json.load(f), open(out_json, "w", encoding="utf-8"),
                          ensure_ascii=False, indent=1)
        log(f"h9 score rc={rc} -> {out_json}")
        return {"rc": rc, "out": out_json, "topk": None,
                "note": "score_h9 无 topk 参数；按其原生 gold 规则判（头榜口径），非整池 topk 截断"}
    return {"rc": rc, "out": out_json, "topk": 10}


def run_rc(cmd, out_json, timeout=900) -> int:
    log(f"score: {' '.join(cmd[1:4])} ...")
    p = subprocess.run(cmd, cwd=AGI, capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        log(f"score FAIL rc={p.returncode} {p.stderr[-400:]} {p.stdout[-300:]}")
    else:
        try:
            data = json.loads(p.stdout)
            with open(out_json, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
            log(f"score ok -> {out_json}")
        except Exception as e:  # noqa: BLE001
            log(f"score json parse fail: {e}; stdout tail={p.stdout[-300:]}")
            p.returncode = 90
    return p.returncode


LAYERS = {"h4": run_h4, "h7": run_h7, "h9": run_h9, "h8": run_h8, "h6": run_h6}
SCORED = {"h4", "h6", "h7", "h8", "h9"}


def main() -> int:
    ap = argparse.ArgumentParser(description="agimem k10 口径重采+判分")
    ap.add_argument("--layers", default="h4,h7,h9")
    ap.add_argument("--no-score", action="store_true")
    args = ap.parse_args()
    results = {}
    for layer in [x.strip() for x in args.layers.split(",") if x.strip()]:
        if layer not in LAYERS:
            log(f"unknown layer {layer}")
            continue
        t0 = time.time()
        try:
            r = LAYERS[layer]()
        except Exception as e:  # noqa: BLE001
            r = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        r["elapsed_total_s"] = round(time.time() - t0, 1)
        if r.get("ok") and not args.no_score and layer in SCORED:
            r["score"] = score_layer(layer, r["pred"])
        results[layer] = r
        log(f"{layer} DONE ok={r.get('ok')} {r.get('elapsed_total_s')}s "
            f"score={r.get('score')}")
    out = f"{AGI}/results/k10-collect-{args.layers.replace(',', '-')}{SUFFIX}.json"
    with open(out, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=1)
    log(f"写出 {out}")
    return 0 if all(r.get("ok") for r in results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
