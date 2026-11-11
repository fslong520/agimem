#!/usr/bin/env python3
"""G3 构造性首探（补时序缺陷：上轮 limit0 探在空库上，无判别力）。

dense 池 16 节点导入就绪后，对 G3 题面分别跑 --limit 0/1/5，判定：
「全被 limit 吃掉的空结果」是否可构造 = limit0 时 status=skip/count=0 且
summary 显示候选存在（lexical_candidates 或 indexed_candidates > 0）。
只落 summary 字段，不落 details（防 uuid）。端口复用 h10 的 16347（运行期互斥，非并行）。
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
ISO = "/var/tmp/agimem-h10-iso/g3probe"
PORT = 16347
RSRS_BIN = os.path.expanduser("~/.rsrs/bin/rsrs.pre-dev22")
M3 = os.path.expanduser("~/.rsrs/models/bge-m3")
OUT = os.path.join(HERE, "h10-g3-limit0-probe.json")
UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def run(args, env, timeout=600, check=True):
    p = subprocess.run(args, env=env, capture_output=True, text=True, timeout=timeout)
    if check and p.returncode != 0:
        sys.stderr.write(f"[fail] {' '.join(args[:3])} rc={p.returncode}\n"
                         f"{p.stdout[-300:]}\n{p.stderr[-200:]}\n")
    return p


def parse_env(stdout: str):
    b = stdout.find("{")
    if b < 0:
        return None
    try:
        return json.loads(stdout[b:])
    except json.JSONDecodeError:
        return None


def main() -> int:
    tree = json.load(open(TREE, encoding="utf-8"))
    dense = [n for n in tree["nodes"] if n["role"] == "dense"]
    g3 = [r for r in sc.load_jsonl(EVALSET) if r["type"] == "G3"]
    if os.path.isdir(ISO):
        shutil.rmtree(ISO)
    os.makedirs(ISO, exist_ok=True)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("RSRS_", "ONEMEMORY_", "RESPIRE_"))}
    env.update(RSRS_DATA_DIR=ISO, RSRS_RPC_PORT=str(PORT), RSRS_NO_AUTOSYNC="1",
               RSRS_UPDATE_CHECK="0", RSRS_ENGINE="cpu", RSRS_M3_DIR=M3,
               RSRS_FEEDBACK="0", RSRS_ABLATE="hot")
    p = run([RSRS_BIN, "keygen", "--json"], env, timeout=600)
    super_ = ((parse_env(p.stdout) or {}).get("summary") or {}).get("super") or ""
    if not super_:
        print("[probe] keygen 无 super", file=sys.stderr)
        return 2
    env["RSRS_SUPER"] = super_
    run([RSRS_BIN, "--runtime-internal", "--stop"], env, check=False)
    time.sleep(0.5)

    items = [{"title": f"{n['title']}｜{n['id']}",
              "content": f"{n['content']}\n（条目 {n['id']}）", "kind": "context",
              "importance": "important", "created_at": n["created_at"],
              "tags": ["h10", "dense"]} for n in dense]
    ipath = os.path.join(ISO, "import.json")
    json.dump(items, open(ipath, "w", encoding="utf-8"), ensure_ascii=False)
    p = run([RSRS_BIN, "import", ipath, "--json"], env, timeout=3600)
    imp = ((parse_env(p.stdout) or {}).get("summary") or {}).get("imported")
    if imp != len(dense):
        print(f"[probe] imported={imp}", file=sys.stderr)
        return 2

    deadline = time.time() + 900
    ready = False
    while time.time() < deadline:
        st = parse_env(run([RSRS_BIN, "status", "--json"], env, check=False).stdout) or {}
        summ = st.get("summary") or {}
        ri = summ.get("retrieval_index") or {}
        pr = parse_env(run([RSRS_BIN, "recall", "预热探针", "--limit", "1", "--json",
                            "--titles"], env, check=False).stdout) or {}
        emb = (pr.get("summary") or {}).get("embedding_model")
        if summ.get("local_total") == len(dense) and ri.get("state") == "ready" \
                and emb == "m3":
            ready = True
            break
        time.sleep(4)
    if not ready:
        print("[probe] 未就绪", file=sys.stderr)
        return 2

    results = {}
    for q in g3[:3]:
        for lim in (0, 1, 5):
            rec = parse_env(run([RSRS_BIN, "recall", q["query"], "--limit", str(lim),
                                 "--json", "--titles"], env, check=False).stdout) or {}
            summ = rec.get("summary") or {}
            slim = {k: summ.get(k) for k in
                    ("count", "status", "mode", "embedding_model", "lexical_candidates",
                     "indexed_candidates", "index_pending", "dropped_by_floor",
                     "examined", "best_pre_floor", "best_cos", "cos_gate",
                     "filtered_by_score", "intent", "procedure_pass") if k in summ}
            slim["top_status"] = rec.get("status")
            slim["errors"] = [str(e)[:80] for e in (rec.get("errors") or [])][:2]
            results[f"{q['qid']}/limit{lim}"] = slim
    # 判定
    verdicts = []
    for key, s in results.items():
        if key.endswith("/limit0"):
            cnt = s.get("count")
            cands = (s.get("lexical_candidates") or 0) + (s.get("indexed_candidates") or 0)
            verdicts.append({"qid": key.split("/")[0], "count": cnt,
                             "candidates": cands,
                             "trunc_empty_constructible": bool(cnt == 0 and cands > 0)})
    blob = {"port": PORT, "iso": ISO, "imported": imp,
            "results": results, "limit0_verdicts": verdicts,
            "conclusion": ("可构造：limit=0 在有候选时返回空（count=0 且候选>0）"
                           if any(v["trunc_empty_constructible"] for v in verdicts)
                           else "未验证：limit=0 未同时观测到 count=0 且候选>0"),
            "note": "只落 summary 字段不落 details；端口与 h10 主跑串行复用 16347"}
    text = json.dumps(blob, ensure_ascii=False, indent=1, sort_keys=True)
    if UUID_RE.search(text):
        print("[out] 含 uuid，拒绝落盘", file=sys.stderr)
        return 2
    open(OUT, "w", encoding="utf-8").write(text + "\n")
    print("[conclusion]", blob["conclusion"])
    print("[out]", OUT)
    run([RSRS_BIN, "--runtime-internal", "--stop"], env, check=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
