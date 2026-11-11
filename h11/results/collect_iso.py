#!/usr/bin/env python3
"""H11 隔离库真跑：主臂（v1+v2 真写 supersede 边）+ 对照臂（v2 不写）。

三件套：过滤 RSRS_/ONEMEMORY_/RESPIRE_ 后设独立目录、独立端口 16348、keygen super。
客户端用 1.0.19（rsrs.pre-dev22）：dev.1 的 keygen 被 legacy 迁移封死（见 h10 collect 注释）。
主臂：import v1 → ready → remember v2（--supersedes 真写边，--force 免 judge 合并）
      → 等 local_total=60 + 8s 宽限 → show 旧条读侧字段探测（H11.b）→ 30 题 recall。
对照臂：独立目录独立 keygen，只 import v1 → ready → 同 30 题 recall。
落盘只含合成 id；预测行含 hits（判分吃 hits）。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
H11 = os.path.dirname(HERE)
sys.path.insert(0, H11)

import score_h11 as sc  # noqa: E402

TREE = os.path.join(H11, "data", "h11_tree.json")
EVALSET = os.path.join(H11, "dataset", "h11_evalset.jsonl")
ROOT = "/var/tmp/agimem-h11-iso"
PORT = 16348
M3 = os.path.expanduser("~/.rsrs/models/bge-m3")
RSRS_BIN = os.path.expanduser("~/.rsrs/bin/rsrs.pre-dev22")  # 1.0.19
SEP = "｜"
UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
MAIN_PRED = os.path.join(HERE, "h11-isolated-main-predictions.jsonl")
CTRL_PRED = os.path.join(HERE, "h11-isolated-control-predictions.jsonl")
PANEL_OUT = os.path.join(HERE, "h11-isolated.json")
FIELD_OUT = os.path.join(HERE, "h11-field-probe.json")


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


def base_env(iso_dir: str) -> Dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("RSRS_", "ONEMEMORY_", "RESPIRE_"))}
    env.update(RSRS_DATA_DIR=iso_dir, RSRS_RPC_PORT=str(PORT),
               RSRS_NO_AUTOSYNC="1", RSRS_UPDATE_CHECK="0", RSRS_ENGINE="cpu",
               RSRS_M3_DIR=M3, RSRS_FEEDBACK="0", RSRS_ABLATE="hot")
    return env


def bootstrap(iso_dir: str) -> Optional[Dict[str, str]]:
    if os.path.isdir(iso_dir):
        shutil.rmtree(iso_dir)
    os.makedirs(iso_dir, exist_ok=True)
    env = base_env(iso_dir)
    t0 = time.time()
    p = run([RSRS_BIN, "keygen", "--json"], env, timeout=600)
    super_ = ((parse_env(p.stdout) or {}).get("summary") or {}).get("super") or ""
    if not super_:
        print(f"[iso] {iso_dir} keygen 未返回 super", file=sys.stderr)
        return None
    env["RSRS_SUPER"] = super_
    sp = os.path.join(iso_dir, "super.env")
    with open(sp, "w", encoding="utf-8") as f:
        f.write(super_ + "\n")
    os.chmod(sp, 0o600)
    run([RSRS_BIN, "--runtime-internal", "--stop"], env, timeout=180, check=False)
    time.sleep(0.5)
    print(f"[iso] {iso_dir} keygen ok {time.time()-t0:.0f}s super→{sp}", flush=True)
    return env


def wait_ready(env: Dict[str, str], target: int, warm_probe: bool,
               cap_s: int = 1200) -> Optional[Dict[str, Any]]:
    deadline = time.time() + cap_s
    while time.time() < deadline:
        st = parse_env(run([RSRS_BIN, "status", "--json"], env, timeout=180,
                           check=False).stdout) or {}
        summ = st.get("summary") or {}
        ri = summ.get("retrieval_index") or {}
        lt = summ.get("local_total")
        emb = None
        if warm_probe:
            pr = parse_env(run(
                [RSRS_BIN, "recall", "预热探针", "--limit", "1", "--json", "--titles"],
                env, timeout=180, check=False).stdout) or {}
            emb = (pr.get("summary") or {}).get("embedding_model")
        if lt == target and ri.get("state") == "ready" and emb in (None, "m3"):
            return {"state": ri.get("state"), "local_total": lt,
                    "embedding_model": emb, "retrieval_index": ri}
        time.sleep(4)
    return None


def recall_hits(env: Dict[str, str], query: str, limit: int = 5) -> Dict[str, Any]:
    rec = parse_env(run([RSRS_BIN, "recall", query, "--limit", str(limit),
                         "--json", "--titles"], env, timeout=180,
                        check=False).stdout) or {}
    summ = rec.get("summary") or {}
    hits = []
    for h in rec.get("details") or []:
        if isinstance(h, dict):
            sid = syn_from_title(h.get("title") or "")
            if sid:
                hits.append({"id": sid, "score": h.get("score")})
    return {"status": rec.get("status"),
            "summary": {"count": summ.get("count"), "mode": summ.get("mode"),
                        "embedding_model": summ.get("embedding_model")},
            "hits": hits}


def import_v1(env: Dict[str, str], v1_nodes: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    items = []
    for n in v1_nodes:
        items.append({"title": f"{n['title']}{SEP}{n['id']}",
                      "content": f"{n['content']}\n（条目 {n['id']}）",
                      "kind": "context", "importance": "important",
                      "created_at": n["created_at"], "tags": ["h11", "v1"]})
    path = os.path.join(env["RSRS_DATA_DIR"], "import-v1.json")
    json.dump(items, open(path, "w", encoding="utf-8"), ensure_ascii=False)
    p = run([RSRS_BIN, "import", path, "--json"], env, timeout=3600)
    summary = (parse_env(p.stdout) or {}).get("summary") or {}
    return summary if summary.get("imported") == len(v1_nodes) else None


def map_uuids(env: Dict[str, str], expect: int) -> Dict[str, str]:
    listed = parse_env(run([RSRS_BIN, "list", "--limit", "200", "--metadata", "--json"],
                           env, timeout=300, check=False).stdout) or {}
    out = {}
    for row in listed.get("details") or []:
        if isinstance(row, dict):
            sid = syn_from_title(row.get("title") or "")
            full = row.get("id") or ""
            if sid and full:
                out[sid] = full
    return out if len(out) == expect else {}


def write_v2(env: Dict[str, str], v2_nodes: List[Dict[str, Any]],
             uuid_of: Dict[str, str]) -> int:
    ok = 0
    for n in v2_nodes:
        p = run([RSRS_BIN, "remember",
                 f"{n['content']}\n（条目 {n['id']}）",
                 "--title", f"{n['title']}{SEP}{n['id']}",
                 "--importance", "important",
                 "--supersedes", uuid_of[n["supersedes"]], "--force", "--json"],
                env, timeout=300, check=False)
        if p.returncode == 0:
            ok += 1
        else:
            sys.stderr.write(f"[v2 write fail] {n['id']} rc={p.returncode} "
                             f"out={p.stdout[-200:]} err={p.stderr[:160]}\n")
    return ok


def field_probe(env: Dict[str, str], v1_uuids: List[str]) -> Dict[str, Any]:
    """读侧旧条 payload 是否暴露 supersession/版本字段（H11.b）。只留键名与布尔。"""
    per_entry, keys_union = [], set()
    for uid in v1_uuids:
        rec = parse_env(run([RSRS_BIN, "show", uid, "--json"], env, timeout=120,
                            check=False).stdout) or {}
        blob = json.dumps(rec, ensure_ascii=False)

        def collect_keys(obj, depth=0):
            if depth > 4 or not isinstance(obj, dict):
                return
            keys_union.update(obj.keys())
            for v in obj.values():
                collect_keys(v, depth + 1)
        collect_keys(rec)
        exposed = bool(re.search(r"supersed|valid_to|validTo|version_of", blob, re.I))
        per_entry.append({"exposed": exposed})
    return {"field_present": any(x["exposed"] for x in per_entry),
            "n_checked": len(per_entry), "per_entry": per_entry,
            "entry_keys": sorted(keys_union)[:40],
            "note": "仅键名与布尔，无值无 uuid"}


def run_arm(name: str, write_v2s: bool, dataset, v1_nodes, v2_nodes):
    iso = os.path.join(ROOT, name)
    env = bootstrap(iso)
    if env is None:
        return None
    t0 = time.time()
    imp = import_v1(env, v1_nodes)
    if not imp:
        print(f"[iso:{name}] import v1 失败/去重不全 {imp}", file=sys.stderr)
        return None
    ready = wait_ready(env, len(v1_nodes), warm_probe=True)
    print(f"[iso:{name}] ready {ready}", flush=True)
    if not ready:
        return None
    uuid_of = map_uuids(env, len(v1_nodes))
    if not uuid_of:
        print(f"[iso:{name}] UUID 映射不全", file=sys.stderr)
        return None
    extra: Dict[str, Any] = {"dir": iso, "imported": imp, "ready": ready,
                             "mapped": len(uuid_of), "keygen_to_ready_s":
                                 round(time.time() - t0, 1)}
    if write_v2s:
        v2_ok = write_v2(env, v2_nodes, uuid_of)
        extra["v2_written"] = len(v2_nodes)
        extra["v2_ok"] = v2_ok
        if v2_ok == 0:
            print(f"[iso:{name}] v2 写入全失败", file=sys.stderr)
            return None
        deadline = time.time() + 300
        lt = None
        while time.time() < deadline:
            st = parse_env(run([RSRS_BIN, "status", "--json"], env, timeout=180,
                               check=False).stdout) or {}
            summ = st.get("summary") or {}
            ri = summ.get("retrieval_index") or {}
            lt = summ.get("local_total")
            if lt == len(v1_nodes) + len(v2_nodes) and ri.get("state") == "ready":
                break
            time.sleep(4)
        time.sleep(8)  # v2 索引宽限（以 h10 G2 实测 ingest 时长佐证；未探针确认——unverified）
        extra["local_total_after_v2"] = lt
        extra["post_v2_waited_s"] = round(time.time() - t0, 1)
        probe = field_probe(env, [uuid_of[n["id"]] for n in v1_nodes])
        json.dump(probe, open(FIELD_OUT, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1, sort_keys=True)
        extra["field_probe"] = {"field_present": probe["field_present"],
                                "n_checked": probe["n_checked"]}
    preds = []
    for q in dataset:
        r = recall_hits(env, q["query"], 5)
        preds.append({"qid": q["qid"], "query": q["query"], "hits": r["hits"],
                      "status": r["status"], "summary": r["summary"]})
    run([RSRS_BIN, "--runtime-internal", "--stop"], env, timeout=180, check=False)
    return {"preds": preds, "extra": extra}


def write_jsonl(path: str, rows: List[Dict[str, Any]]):
    blob = json.dumps(rows, ensure_ascii=False)
    if UUID_RE.search(blob):
        print(f"[out] {path} 含 UUID，拒绝落盘", file=sys.stderr)
        sys.exit(2)
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            slim = {k: r[k] for k in ("qid", "query", "hits") if k in r}
            f.write(json.dumps(slim, ensure_ascii=False) + "\n")


def main() -> int:
    tree = json.load(open(TREE, encoding="utf-8"))
    nodes = tree["nodes"]
    v1_nodes = [n for n in nodes if n["role"] == "v1"]
    v2_nodes = [n for n in nodes if n["role"] == "v2"]
    dataset = sc.load_jsonl(EVALSET)
    print(f"[data] v1={len(v1_nodes)} v2={len(v2_nodes)} questions={len(dataset)}",
          flush=True)

    main_arm = run_arm("main", True, dataset, v1_nodes, v2_nodes)
    if main_arm is None:
        return 2
    ctrl_arm = run_arm("control", False, dataset, v1_nodes, v2_nodes)
    if ctrl_arm is None:
        return 2

    write_jsonl(MAIN_PRED, main_arm["preds"])
    write_jsonl(CTRL_PRED, ctrl_arm["preds"])
    probe = json.load(open(FIELD_OUT, encoding="utf-8")) if os.path.exists(FIELD_OUT) else None
    scored = sc.score_arms(dataset, main_arm["preds"], ctrl_arm["preds"], probe)

    unverified = [
        "v2 索引就绪以 local_total==60 + state=ready + 8s 宽限推定，未用探针确认"
        "（护 F4 固定序列；ingest 时长以 h10 G2 实测佐证）",
        "H11.b 若 field_present=false → 记 null 附 NO_VERSION_FIELD（F8，非 0）",
    ]
    panel = {
        "task": "T-H11 隔离库首跑（记忆新鲜度，双臂）",
        "round": "本轮实测",
        "layer": "h11", "tier": "Core 候选（启用与权重归 task-15）",
        "denominator": scored["summary"]["denominator"],
        "gold_caliber": scored["summary"]["gold_caliber"],
        "seed": tree["seed"],
        "arms": {"main": main_arm["extra"], "control": ctrl_arm["extra"]},
        "field_probe_file": "h11-field-probe.json",
        "summary": scored["summary"],
        "rows": scored["rows"],
        "unverified": unverified,
        "notes": ["真库 ~/.rsrs 零写入", "落盘只含合成 id",
                  "客户端 1.0.19（dev.1 keygen 被 legacy 迁移封，见 h10 collect 注释）"],
    }
    text = json.dumps(panel, ensure_ascii=False, indent=1, sort_keys=True)
    if UUID_RE.search(text):
        print("[out] panel 含 UUID，拒绝落盘", file=sys.stderr)
        return 2
    open(PANEL_OUT, "w", encoding="utf-8").write(text + "\n")
    sc.print_panel(scored["summary"])
    print(f"[out] {MAIN_PRED}\n[out] {CTRL_PRED}\n[out] {PANEL_OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
