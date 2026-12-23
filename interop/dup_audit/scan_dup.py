#!/usr/bin/env python3
"""T92 · 重复节点扫描（`title+content` 归一后分组）

背景：判官直读臂在 T91 仲裁样本里发现三例「候选段与 gold 文本逐字相同、仅 id 不同」，
id 臂因此判 gold_rank=None（假阴性）。本脚本查清规模。

归一：title 与 content 分别 strip、把连续空白折叠为单空格，再 f"{title}\n{content}" 作键。

层与来源：
  H2 data/tree_v2.json · H3 三臂 plan · H4 tricky_tree · H6 h6_tree ·
  H7 h7_tree · H8 h8_tree · H9 h9_tree（节点级）
  H5 i18n lexicon FACTS（FACT 级）· H1 LoCoMo session 级（单列说明是否适用）

红线：只读题库文件；不改题库、不改判分器、不碰真库；UUID 0；不 push。
"""
from __future__ import annotations

import argparse
import json
import os
import re
from typing import Any, Dict, List, Tuple

AGIMEM = os.path.join(os.path.expanduser("~"), "Documents", "agimem")
HERE = os.path.dirname(os.path.abspath(__file__))
WS = re.compile(r"\s+")


def norm(s: str) -> str:
    return WS.sub(" ", (s or "").strip())


def key_of(title: str, content: str) -> str:
    return f"{norm(title)}\n{norm(content)}"


def load_json(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def tree_nodes(p: str) -> List[Dict[str, Any]]:
    return load_json(p)["nodes"]


def layer_sets() -> Dict[str, List[Dict[str, Any]]]:
    out: Dict[str, List[Dict[str, Any]]] = {}
    for layer, p in (
        ("H2", "data/tree_v2.json"),
        ("H4", "tricky/data/tricky_tree.json"),
        ("H6", "humanlike2/data/h6_tree.json"),
        ("H7", "h7/data/h7_tree.json"),
        ("H8", "h8/data/h8_tree.json"),
        ("H9", "h9/data/h9_tree.json"),
    ):
        out[layer] = tree_nodes(os.path.join(AGIMEM, p))

    # H3：三臂 plan，条目标识是 title（gold_texts H3 也按 title 建键）
    plan = load_json(os.path.join(AGIMEM, "human_memory/data/h3_v2_plan.json"))
    h3 = []
    for arm in ("recency", "correction", "repeat"):
        for i, e in enumerate(plan["arms"][arm]["entries"]):
            h3.append({"id": f"{arm}:{e['title']}", "title": e.get("title", ""),
                       "content": e.get("content", ""), "arm": arm,
                       "parent": None, "seq": i})
    out["H3"] = h3

    # H5：lexicon FACTS（FACT 级，四语合并文本）
    import sys
    sys.path.insert(0, os.path.join(AGIMEM, "i18n"))
    import lexicon_i18n as lx  # noqa: E402

    h5 = []
    for f in lx.FACTS:
        t = f.get("title") or {}
        b = f.get("body") or {}
        tt = " ".join(str(t.get(k, "")) for k in ("zh", "en", "ja", "es") if t.get(k))
        bb = " ".join(str(b.get(k, "")) for k in ("zh", "en", "ja", "es") if b.get(k))
        h5.append({"id": f["fid"], "title": tt, "content": bb, "parent": None})
    out["H5"] = h5

    # H1：LoCoMo conv-0 session 级
    loc = load_json(os.path.join(os.path.expanduser("~"), "locomo-src", "data", "locomo10.json"))
    conv = loc[0]["conversation"]
    h1 = []
    for k, v in conv.items():
        m = re.fullmatch(r"session_(\d+)", k)
        if not m or not isinstance(v, list):
            continue
        when = conv.get(f"{k}_date_time", "")
        body = "\n".join(f"{t.get('speaker', '?')}: {t.get('text') or t.get('blip_caption') or ''}"
                         for t in v)
        h1.append({"id": k, "title": f"session {m.group(1)} · {when}",
                   "content": body, "parent": None})
    out["H1"] = h1
    return out


def scan(layer: str, nodes: List[Dict[str, Any]]) -> Dict[str, Any]:
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for n in nodes:
        groups.setdefault(key_of(n.get("title", ""), n.get("content", "")), []).append(n)
    dup = {k: v for k, v in groups.items() if len(v) > 1}
    n_dup_nodes = sum(len(v) for v in dup.values())
    examples = []
    for k, v in sorted(dup.items(), key=lambda kv: -len(kv[1]))[:3]:
        examples.append({
            "n": len(v),
            "ids": [x["id"] for x in v],
            "titles": sorted({x.get("title", "")[:60] for x in v}),
            "parents": sorted({str(x.get("parent")) for x in v}),
            "text_head": k.replace("\n", " / ")[:60],
        })
    return {
        "layer": layer,
        "n_nodes": len(nodes),
        "n_unique_texts": len(groups),
        "n_dup_groups": len(dup),
        "n_nodes_in_dup_groups": n_dup_nodes,
        "dup_rate_nodes": round(n_dup_nodes / len(nodes), 4) if nodes else None,
        "dup_rate_groups": round(len(dup) / len(groups), 4) if groups else None,
        "examples": examples,
        "id_to_group": {x["id"]: k for k, v in dup.items() for x in v},
        # 同文本 id 全表（供文本归一重算）
        "text_to_ids": {k: [x["id"] for x in v] for k, v in groups.items()},
        "id_to_text_key": {x["id"]: key_of(x.get("title", ""), x.get("content", ""))
                           for x in nodes},
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="T92 重复节点扫描")
    ap.add_argument("--out", default=os.path.join(HERE, "dup_report.json"))
    args = ap.parse_args()
    os.makedirs(HERE, exist_ok=True)

    sets = layer_sets()
    report: Dict[str, Any] = {"schema": "dup-audit/1",
                              "normalization": "title 与 content 各自 strip + 连续空白折叠为单空格，"
                                               "键 = f'{title}\\n{content}'",
                              "layers": {}, "notes": {}}
    for layer in ("H2", "H3", "H4", "H6", "H7", "H8", "H9", "H5", "H1"):
        r = scan(layer, sets[layer])
        report["layers"][layer] = r
        print(f"{layer}: 节点 {r['n_nodes']}, 唯一文本 {r['n_unique_texts']}, "
              f"重复组 {r['n_dup_groups']}, 涉及节点 {r['n_nodes_in_dup_groups']}, "
              f"重复率(节点) {r['dup_rate_nodes']}")

    report["notes"] = {
        "H3": "H3 条目标识为 title（gold_texts 同键），三臂共 160 条；同臂内与跨臂均按文本比对",
        "H5": "H5 为 FACT 级（24 条 fid），非节点级；判官臂按 fid→四语合并文本，重复检查同法有效",
        "H1": "H1 为 session 级（19 条），正文=session 日期+逐轮对话；标题含序号与时间，天然不重复",
    }
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    print(f"[out] {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
