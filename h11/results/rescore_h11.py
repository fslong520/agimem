#!/usr/bin/env python3
"""rescore_h11.py — 用已落盘 predictions + field-probe 纯函数重算面板（不重采集）。

背景：首轮判分把「字段暴露率」误标成「陈旧自称率」（标签坑，非口径变更）；
预注册口径=陈旧自称率=1-暴露率。运行事实（arms/provenance）原样保留，
仅替换 summary/rows，并把首打数值记入 first_scoring_erratum。
"""
from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
H11 = os.path.dirname(HERE)
sys.path.insert(0, H11)
import score_h11 as sc  # noqa: E402

EVALSET = os.path.join(H11, "dataset", "h11_evalset.jsonl")
MAIN = os.path.join(HERE, "h11-isolated-main-predictions.jsonl")
CTRL = os.path.join(HERE, "h11-isolated-control-predictions.jsonl")
FIELD = os.path.join(HERE, "h11-field-probe.json")
PANEL = os.path.join(HERE, "h11-isolated.json")
UUID_RE = __import__("re").compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def main() -> int:
    ds = sc.load_jsonl(EVALSET)
    main_p = sc.load_jsonl(MAIN)
    ctrl_p = sc.load_jsonl(CTRL)
    field = json.load(open(FIELD, encoding="utf-8"))
    panel = json.load(open(PANEL, encoding="utf-8"))
    first = panel["summary"]["H11.b stale_selfclaim"]  # 首打（误标为自称率的暴露率）
    scored = sc.score_arms(ds, main_p, ctrl_p, field)
    panel["summary"] = scored["summary"]
    panel["rows"] = scored["rows"]
    panel.setdefault("errata", []).append(
        "首轮判分把字段暴露率误标为 H11.b 陈旧自称率；已按预注册口径重算"
        "（自称率=1-暴露率，纯函数重跑，predictions 未动）。"
        f"首打数值（实为暴露率）={first}")
    text = json.dumps(panel, ensure_ascii=False, indent=1, sort_keys=True)
    if UUID_RE.search(text):
        print("[out] 含 uuid，拒绝落盘", file=sys.stderr)
        return 2
    open(PANEL, "w", encoding="utf-8").write(text + "\n")
    sc.print_panel(scored["summary"])
    print("[out]", PANEL)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
