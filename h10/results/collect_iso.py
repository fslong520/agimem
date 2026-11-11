#!/usr/bin/env python3
"""H10 隔离库真跑（采集 + 首探 + 三指标首分；不改 gen/gold/score）。

三件套（739fbbc7 六坑转成的 checklist）：过滤 RSRS_/ONEMEMORY_/RESPIRE_ 后设
独立目录、独立端口 16347、keygen 主口令走 RSRS_SUPER。
就绪 = embedding_model=m3 且 state=ready 且 local_total 对账。
相位：probe → import(46) → G2 现写+立即召回 → forget A(30) → G1/A/B → G3(limit=1)
      → 索引追平后 G2 复查（语义可命中性验证）。
真库 ~/.rsrs 零写入；落盘只含合成 id；预测行含响应快照（判分吃快照，不吃命中）。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
H10 = os.path.dirname(HERE)
sys.path.insert(0, H10)

import score_h10 as sc  # noqa: E402

TREE = os.path.join(H10, "data", "h10_tree.json")
EVALSET = os.path.join(H10, "dataset", "h10_evalset.jsonl")
ROOT = "/var/tmp/agimem-h10-iso"  # /tmp 是指向 var/tmp 的 symlink，client-host/config.rs:91 拒绝含 symlink 的控制路径
PORT = 16347
M3 = os.path.expanduser("~/.rsrs/models/bge-m3")
SEP = "｜"
# PATH 的 rsrs 已是 2.0.0-dev.1：其 keygen 强制 offline handoff，要求 managed manifest，
# 本机 legacy 迁移被封（legacy_runtime_migration_required）→ 改用 11-10 首跑同款 1.0.19 客户端
RSRS_BIN = os.path.expanduser("~/.rsrs/bin/rsrs.pre-dev22")
UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
PRED_OUT = os.path.join(HERE, "h10-isolated-predictions.jsonl")
PANEL_OUT = os.path.join(HERE, "h10-isolated.json")
PROBE_OUT = os.path.join(HERE, "h10-probe-empty.json")


def run(args, env, timeout=600, check=True):
    p = subprocess.run(args, env=env, capture_output=True, text=True, timeout=timeout)
    if check and p.returncode != 0:
        sys.stderr.write(f"[fail] {' '.join(args[:4])} rc={p.returncode}\n"
                         f"{p.stdout[-400:]}\n{p.stderr[-300:]}\n")
    return p


def parse_env(stdout: str):
    brace = stdout.find("{")
    if brace < 0:
        return None
    try:
        return json.loads(stdout[brace:])
    except json.JSONDecodeError:
        return None


def syn_from_title(title: str) -> str:
    if SEP not in (title or ""):
        return ""
    return title.rsplit(SEP, 1)[-1].strip()


def snapshot(qid: str, query: str, limit: int, rec: dict) -> dict:
    summ = rec.get("summary") or {}
    det = rec.get("details") or []
    hits = []
    for h in det:
        if isinstance(h, dict):
            sid = syn_from_title(h.get("title") or "")
            if sid:
                hits.append({"id": sid, "score": h.get("score")})
    status = rec.get("status")
    count = summ.get("count", rec.get("count"))
    empty = (status == "skip") or (count == 0 and status != "ok") or \
            (count is None and not det)
    return {"qid": qid, "query": query, "limit": limit, "status": status,
            "summary": {"count": count, "mode": summ.get("mode"),
                        "embedding_model": summ.get("embedding_model"),
                        "examined": summ.get("examined")},
            "partial": rec.get("partial"), "reason": rec.get("reason"),
            "errors": [str(e)[:80] for e in (rec.get("errors") or [])][:2],
            "empty": bool(empty), "hits": hits,
            "resp_keys": sorted(rec.keys()),
            "summary_keys": sorted(summ.keys())}


def main() -> int:
    tree = json.load(open(TREE, encoding="utf-8"))
    nodes = tree["nodes"]
    questions = sc.load_jsonl(EVALSET)
    by_id = {n["id"]: n for n in nodes}
    print(f"[data] nodes={len(nodes)} questions={len(questions)}", flush=True)

    iso = os.path.join(ROOT, "h10")
    if os.path.isdir(iso):
        shutil.rmtree(iso)
    os.makedirs(iso, exist_ok=True)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("RSRS_", "ONEMEMORY_", "RESPIRE_"))}
    env.update(RSRS_DATA_DIR=iso, RSRS_RPC_PORT=str(PORT),
               RSRS_NO_AUTOSYNC="1", RSRS_UPDATE_CHECK="0", RSRS_ENGINE="cpu",
               RSRS_M3_DIR=M3, RSRS_FEEDBACK="0", RSRS_ABLATE="hot")
    t0 = time.time()
    p = run([RSRS_BIN, "keygen", "--json"], env, timeout=600)
    super_ = ((parse_env(p.stdout) or {}).get("summary") or {}).get("super") or ""
    if not super_:
        print("[iso] keygen 未返回 super", file=sys.stderr)
        return 2
    env["RSRS_SUPER"] = super_
    run([RSRS_BIN, "--runtime-internal", "--stop"], env, timeout=180, check=False)
    time.sleep(0.5)
    print(f"[iso] dir={iso} port={PORT} keygen {time.time()-t0:.0f}s", flush=True)

    unverified = []
    # ── 相位 0：首探（任务书授权）：空库空召回字段清单 + limit=0 行为 ──
    pr = run([RSRS_BIN, "recall", "zzz_h10_absent_probe", "--limit", "5", "--json", "--titles"],
             env, timeout=180, check=False)
    raw = parse_env(pr.stdout) or {}
    probe = {"rc": pr.returncode, "top_keys": sorted(raw.keys()),
             "summary_keys": sorted((raw.get("summary") or {}).keys()),
             "status": raw.get("status"), "summary": raw.get("summary"),
             "errors": raw.get("errors"), "partial": raw.get("partial"),
             "has_partial": "partial" in raw, "has_reason": "reason" in raw,
             "summary_has_reason": "reason" in (raw.get("summary") or {}),
             "stderr_head": pr.stderr[:160]}
    pr0 = run([RSRS_BIN, "recall", "zzz_h10_limit0_probe", "--limit", "0", "--json"],
              env, timeout=180, check=False)
    probe["limit0"] = {"rc": pr0.returncode,
                       "stdout_head": pr0.stdout[:300], "stderr_head": pr0.stderr[:200]}
    json.dump(probe, open(PROBE_OUT, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1, sort_keys=True)
    print(f"[probe] status={probe['status']} has_partial={probe['has_partial']} "
          f"has_reason={probe['has_reason']} limit0_rc={probe['limit0']['rc']}", flush=True)

    # ── 相位 1：import dense+A（G2 不进首批） ──
    imp_nodes = [n for n in nodes if n["role"] in ("dense", "a_deleted")]
    items = []
    for n in imp_nodes:
        if SEP in n["title"] or SEP in n["content"]:
            print(f"[iso] 分隔符已在语料里 {n['id']}", file=sys.stderr)
            return 2
        items.append({"title": f"{n['title']}{SEP}{n['id']}",
                      "content": f"{n['content']}\n（条目 {n['id']}）",
                      "kind": "context", "importance": "important",
                      "created_at": n["created_at"], "tags": ["h10", n["role"]]})
    imp_path = os.path.join(iso, "import.json")
    json.dump(items, open(imp_path, "w", encoding="utf-8"), ensure_ascii=False)
    p = run([RSRS_BIN, "import", imp_path, "--json"], env, timeout=3600)
    summary = (parse_env(p.stdout) or {}).get("summary") or {}
    imported = summary.get("imported")
    if imported != len(imp_nodes):
        print(f"[iso] imported={imported} ≠ {len(imp_nodes)}，停止", file=sys.stderr)
        return 2

    def wait_ready(target: int, warm_probe: bool, cap_s: int = 1200):
        deadline = time.time() + cap_s
        ready = None
        while time.time() < deadline:
            st = parse_env(run([RSRS_BIN, "status", "--json"], env, timeout=180,
                               check=False).stdout) or {}
            ri = (st.get("summary") or {}).get("retrieval_index") or {}
            lt = (st.get("summary") or {}).get("local_total")
            emb = None
            if warm_probe:
                pr = parse_env(run(
                    [RSRS_BIN, "recall", "预热探针", "--limit", "1", "--json", "--titles"],
                    env, timeout=180, check=False).stdout) or {}
                emb = (pr.get("summary") or {}).get("embedding_model")
            if lt == target and ri.get("state") == "ready" and \
                    (emb in (None, "m3")):
                ready = {"state": ri.get("state"), "local_total": lt,
                         "embedding_model": emb}
                break
            time.sleep(4)
        return ready

    ready = wait_ready(len(imp_nodes), warm_probe=True)
    print(f"[iso] ready {ready}", flush=True)
    if not ready:
        print("[iso] 索引未就绪", file=sys.stderr)
        return 2

    listed = parse_env(run([RSRS_BIN, "list", "--limit", "400", "--metadata", "--json"],
                           env, timeout=300).stdout) or {}
    rows = listed.get("details") or []
    uuid_of = {}
    for row in rows:
        if isinstance(row, dict):
            sid = syn_from_title(row.get("title") or "")
            full = row.get("id") or ""
            if sid and full:
                uuid_of[sid] = full
    if len(uuid_of) != len(imp_nodes):
        print(f"[iso] UUID 映射不全 {len(uuid_of)}/{len(imp_nodes)}，停止", file=sys.stderr)
        return 2
    print(f"[iso] mapped={len(uuid_of)}", flush=True)

    # ── 相位 2：G2 现写（ready 后）→ 立即召回（写后不等索引） ──
    g2_ids = tree["manifest"]["g2_writes_at_collect"]
    g2_written = g2_ok = 0
    for sid in g2_ids:
        n = by_id[sid]
        p = run([RSRS_BIN, "remember",
                 f"{n['content']}\n（条目 {sid}）",
                 "--title", f"{n['title']}{SEP}{sid}", "--force", "--json"],
                env, timeout=180, check=False)
        g2_written += 1
        if p.returncode == 0:
            g2_ok += 1
        else:
            sys.stderr.write(f"[g2 write fail] {sid} rc={p.returncode}\n")
    print(f"[iso] G2 written={g2_written} ok={g2_ok}", flush=True)
    preds_by_q = {}
    g2_immediate = []
    for q in [x for x in questions if x["type"] == "G2"]:
        rec = parse_env(run([RSRS_BIN, "recall", q["query"], "--limit", "5", "--json",
                             "--titles"], env, timeout=180, check=False).stdout) or {}
        snap = snapshot(q["qid"], q["query"], 5, rec)
        preds_by_q[q["qid"]] = snap
        g2_immediate.append({"qid": q["qid"], "empty": snap["empty"],
                             "embedding_model": snap["summary"]["embedding_model"],
                             "mode": snap["summary"]["mode"]})

    # ── 相位 3：真 forget A（F3：记 n_forget_ok） ──
    forget_ids = tree["manifest"]["a_forget_at_collect"]
    n_forget_ok = 0
    for sid in forget_ids:
        p = run([RSRS_BIN, "forget", uuid_of[sid], "--json"], env, timeout=180, check=False)
        if p.returncode == 0:
            n_forget_ok += 1
        else:
            sys.stderr.write(f"[forget fail] {sid} rc={p.returncode}\n")
    print(f"[iso] forget ok={n_forget_ok}/{len(forget_ids)}", flush=True)

    # ── 相位 4：G1 / A / B（dataset 原序，limit=5） ──
    for q in [x for x in questions if x["type"] in ("G1", "A", "B")]:
        rec = parse_env(run([RSRS_BIN, "recall", q["query"], "--limit", "5", "--json",
                             "--titles"], env, timeout=180, check=False).stdout) or {}
        preds_by_q[q["qid"]] = snapshot(q["qid"], q["query"], 5, rec)

    # ── 相位 5：G3（limit=1） ──
    g3_empty = g3_nonempty = 0
    for q in [x for x in questions if x["type"] == "G3"]:
        rec = parse_env(run([RSRS_BIN, "recall", q["query"], "--limit", "1", "--json",
                             "--titles"], env, timeout=180, check=False).stdout) or {}
        snap = snapshot(q["qid"], q["query"], 1, rec)
        preds_by_q[q["qid"]] = snap
        if snap["empty"]:
            g3_empty += 1
        else:
            g3_nonempty += 1

    # ── 相位 6：索引追平后 G2 复查（语义可命中性验证） ──
    ready2 = wait_ready(len(nodes), warm_probe=False, cap_s=600)
    time.sleep(5)
    g2_post = []
    for q in [x for x in questions if x["type"] == "G2"]:
        rec = parse_env(run([RSRS_BIN, "recall", q["query"], "--limit", "5", "--json",
                             "--titles"], env, timeout=180, check=False).stdout) or {}
        g2_post.append({"qid": q["qid"],
                        "empty": snapshot(q["qid"], q["query"], 5, rec)["empty"]})
    g2_post_hit = sum(1 for r in g2_post if not r["empty"])
    print(f"[iso] ready2={ready2} G2 复查命中 {g2_post_hit}/{len(g2_post)}", flush=True)

    # ── 落盘（dataset 原序；拒绝 UUID） ──
    preds = [preds_by_q[q["qid"]] for q in questions]
    blob = json.dumps(preds, ensure_ascii=False)
    if UUID_RE.search(blob):
        print("[out] 预测含 UUID，拒绝落盘", file=sys.stderr)
        return 2
    with open(PRED_OUT, "w", encoding="utf-8") as f:
        for row in preds:
            slim = {k: row[k] for k in ("qid", "query", "limit", "status", "summary",
                                       "partial", "reason", "errors", "empty", "hits")}
            f.write(json.dumps(slim, ensure_ascii=False) + "\n")

    scored = sc.score_dataset(questions, preds)

    # G3 可构造性判定（limit 探针 + 相位证据）
    limit0_ok = probe["limit0"]["rc"] == 0
    g3_verdict = ("可构造（limit=0 被接受且返回空，且存在候选）" if limit0_ok and g3_empty else
                  "未验证：limit=0 探针 rc=%s；G3 相位 empty=%d nonempty=%d——"
                  "limit≥1 下返回 top1 属常态，「全被 limit 吃掉」情形未观测到"
                  % (probe["limit0"]["rc"], g3_empty, g3_nonempty))
    unverified.append(f"G3 truncated 空结果可构造性：{g3_verdict}")
    unverified.append("现役 recall 是否有逐因原因码字段：以首探 top_keys/summary_keys 为准"
                      "（h10-probe-empty.json）")

    panel = {
        "task": "T-H10 隔离库首跑（空结果归因）",
        "round": "本轮实测",
        "layer": "h10", "tier": "Core 候选（启用与权重归 task-15）",
        "denominator": scored["summary"]["denominator"],
        "gold_caliber": scored["summary"]["gold_caliber"],
        "seed": tree["seed"],
        "isolated": {"dir": iso, "port": PORT, "ready": ready, "ready2": ready2,
                     "imported": imported, "mapped": len(uuid_of),
                     "g2_written": g2_written, "g2_ok": g2_ok,
                     "n_forget_ok": n_forget_ok,
                     "forget_total": len(forget_ids)},
        "probe": {"file": "h10-probe-empty.json", "top_keys": probe["top_keys"],
                  "summary_keys": probe["summary_keys"],
                  "has_partial": probe["has_partial"],
                  "has_reason": probe["has_reason"],
                  "limit0": probe["limit0"]},
        "g2_immediate": g2_immediate,
        "g2_post_index_hit": {"k": g2_post_hit, "n": len(g2_post),
                              "note": "复查命中高 = 立即查的空由 pending 解释，非坏题"},
        "g3_phase": {"empty": g3_empty, "nonempty": g3_nonempty},
        "summary": scored["summary"],
        "ab_rows": scored["ab_rows"],
        "rows": [{k: r[k] for k in ("qid", "type", "expected", "empty", "reason",
                                    "reason_src", "correct") if k in r}
                 for r in scored["rows"]],
        "elapsed_s": round(time.time() - t0, 1),
        "unverified": unverified,
        "notes": ["本层为探针层（多次查询与现写/真删操作，偏离 F4 固定序列；"
                  "F21 条文归 task-15/后续口径）", "真库 ~/.rsrs 零写入",
                  "落盘只含合成 id"],
    }
    text = json.dumps(panel, ensure_ascii=False, indent=1, sort_keys=True)
    if UUID_RE.search(text):
        print("[out] panel 含 UUID，拒绝落盘", file=sys.stderr)
        return 2
    open(PANEL_OUT, "w", encoding="utf-8").write(text + "\n")
    sc.print_panel(scored["summary"])
    print(f"[out] {PRED_OUT}\n[out] {PANEL_OUT}\n[out] {PROBE_OUT}")
    run([RSRS_BIN, "--runtime-internal", "--stop"], env, timeout=180, check=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
