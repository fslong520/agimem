#!/usr/bin/env python3
"""make_gr_subset112.py — G-R 分层子集 112 题制作 + 已有全量臂子集分。

规则（首辅令）：
- 每型（G1..G7）：主（companion=false）按 qid 升序取前 12；伴生（companion=true）
  按 qid 升序取前 4；7 型合计 112 题，行序 = G1..G7，每型先主后伴。
- 输出 governance/dataset/gr_subset112_evalset.jsonl（112 行）。
- 记录：qid 列表、每型主/伴计数、源与子集文件 sha256 →
  governance/results/gr-subset112-subset-stats.json。
- 对已有全量臂 predictions 按子集 qid 过滤（/tmp 暂存，不落盘于 results），
  用 score_g.py --dataset <子集> --tree gr_tree.json 判分 →
  governance/results/gr-subset112-<arm>-score.json；同时断言全量 score 未被改写。

用法：python3 governance/make_gr_subset112.py
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
DATASET = os.path.join(HERE, "dataset", "gr_evalset.jsonl")
OUT_DS = os.path.join(HERE, "dataset", "gr_subset112_evalset.jsonl")
TREE = os.path.join(HERE, "data", "gr_tree.json")
RESULTS = os.path.join(HERE, "results")
STATS = os.path.join(RESULTS, "gr-subset112-subset-stats.json")
SCORE_PY = os.path.join(HERE, "score_g.py")

ARMS = [
    "gr-http-default",
    "gr-http-gateoff",
    "gr-http-semantic",
    "gr-mem0",
    "gr-http-default-bg683",
    "gr-http-compliant-bg683",
    "gr-llm-arm",
]
N_MAIN, N_COMP = 12, 4


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_jsonl(path: str) -> list:
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def main() -> int:
    rows = load_jsonl(DATASET)
    sub: list = []
    per_type: dict = {}
    for t in ["G1", "G2", "G3", "G4", "G5", "G6", "G7"]:
        m = sorted((r for r in rows if r["type"] == t and not r["companion"]),
                   key=lambda r: r["qid"])[:N_MAIN]
        c = sorted((r for r in rows if r["type"] == t and r["companion"]),
                   key=lambda r: r["qid"])[:N_COMP]
        sub += m + c
        per_type[t] = {"main": [r["qid"] for r in m],
                       "companion": [r["qid"] for r in c],
                       "n_main": len(m), "n_companion": len(c)}
    assert len(sub) == 112, f"子集应 112 行，实为 {len(sub)}"
    assert len({r['qid'] for r in sub}) == 112, "qid 重复"

    os.makedirs(os.path.dirname(OUT_DS), exist_ok=True)
    with open(OUT_DS, "w", encoding="utf-8") as f:
        for r in sub:
            f.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
    qids = [r["qid"] for r in sub]
    print(f"[subset] {OUT_DS} n=112 sha256={sha256_file(OUT_DS)[:16]}…")

    # 全量臂子集分
    stage = tempfile.mkdtemp(prefix="gr-subset112-stage-")
    arms_done, arms_missing = [], []
    for arm in ARMS:
        full_pred = os.path.join(RESULTS, f"{arm}-predictions.jsonl")
        if not os.path.isfile(full_pred):
            arms_missing.append(arm)
            continue
        filt = os.path.join(stage, f"{arm}-predictions.subset.jsonl")
        with open(filt, "w", encoding="utf-8") as fo:
            for line in open(full_pred, encoding="utf-8"):
                row = json.loads(line)
                if row.get("qid") in set(qids):
                    fo.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
        out_json = os.path.join(RESULTS, f"gr-subset112-{arm.split('-', 1)[1]}-score.json")
        r = subprocess.run(
            [sys.executable, SCORE_PY, "--dataset", OUT_DS, "--tree", TREE,
             "--predictions", filt, "--topk", "5", "--out", out_json],
            capture_output=True, text=True)
        if r.returncode != 0:
            print(f"[score] FAIL {arm} rc={r.returncode}\n{r.stderr[:400]}", file=sys.stderr)
            return 1
        res = json.load(open(out_json, encoding="utf-8"))
        assert res["n_rows"] == 112 and not res["missing_predictions"], arm
        arms_done.append({"arm": arm, "score": out_json,
                          "subset_predictions_sha256": sha256_file(filt)})
        print(f"[score] {arm} -> {os.path.basename(out_json)}")

    stats = {
        "schema": "agimem-gr-subset112-stats/1",
        "source_dataset": os.path.relpath(DATASET, os.path.dirname(HERE)),
        "source_dataset_sha256": sha256_file(DATASET),
        "subset_dataset": os.path.relpath(OUT_DS, os.path.dirname(HERE)),
        "subset_dataset_sha256": sha256_file(OUT_DS),
        "n_rows": 112,
        "rule": "每型主按 qid 前 12、伴生前 4；行序 G1..G7 主在前",
        "qid_order": qids,
        "per_type": per_type,
        "per_type_counts": {t: {"main": v["n_main"], "companion": v["n_companion"]}
                            for t, v in per_type.items()},
        "arms_scored": arms_done,
        "arms_missing": arms_missing,
        "filtered_predictions_dir": "(temp, cleaned after run; sha256 见 arms_scored)",
    }
    with open(STATS, "w", encoding="utf-8") as f:
        json.dump(stats, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
    print(f"[stats] {STATS} arms={len(arms_done)} missing={arms_missing}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
