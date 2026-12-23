#!/usr/bin/env python3
"""T97 · 判官臂 v2 分析（F10 分母口径 + 负控伪阳性率主指标）

口径（F10，已冻结）：
  甲·可命中分母 = 有 gold 节点的题：H4 132(暂 full，T4–T6 待核) / H6 117 / H8 64 / H9 92
  乙·负控分母（各自算率，不并入 hit@k）：
     h6_no_answer 12（不硬凑率） / h6_forget_post 12（遗忘成功率）
     h9_rx_probe 4（不硬凑率）    / h4_cross_segment 66（跨段时效）
  主指标：负控伪阳性率 = 判官给出位次（任一判非 null）的比例，目标 <20%
A/B/C：A 存在性一致 ≥0.90 / B 精确位置一致 ≥0.85 / C 分歧率 <0.10（Wilson CI 三档）

只读盘上 judge-arm-v2-*.json 与 T89 judge-arm-*.json；不写任何判分器产物。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import judge_direct as jd          # noqa: E402
import rescore as rs               # noqa: E402  verdict_ge / verdict_lt / wilson / load_incomparable（只读）

AGIMEM = os.environ.get("AGIMEM_HOME", os.path.join(os.path.expanduser("~"), "Documents", "agimem"))   # 可用 AGIMEM_HOME 覆盖
BENCH = os.environ.get("RESPIRE_BENCH", os.path.join(os.path.expanduser("~"), "Documents", "respire", "respire-benchmark"))
DUP = os.path.join(AGIMEM, "interop/dup_audit/dup_report.json")

DENOM_A = {"H4": 132, "H6": 117, "H8": 64, "H9": 92}      # 甲·可命中
DENOM_FULL = {"H4": 132, "H6": 141, "H8": 64, "H9": 96}   # 全量
NEG_CLASSES = ["h6_no_answer", "h6_forget_post", "h9_rx_probe", "h4_cross_segment"]
NEG_LABEL = {
    "h6_no_answer": "H6 no_answer 12（不硬凑率）",
    "h6_forget_post": "H6 forget-post 12（遗忘成功率）",
    "h9_rx_probe": "H9 rx_probe 4（不硬凑率）",
    "h4_cross_segment": "H4 T4–T6 66（跨段时效）",
}


def load_jsonl(p: str) -> List[Dict[str, Any]]:
    return jd.load_jsonl(p)


def class_maps() -> Dict[str, Dict[str, Any]]:
    """layer → qid → 元信息（neg_class / has_gold / type）。一律从 evalset 现算，不信任 row 字段。"""
    out: Dict[str, Dict[str, Any]] = {}
    for layer, cfg in jd.LAYERS.items():
        m: Dict[str, Any] = {}
        for q in load_jsonl(cfg["evalset"]):
            gx = q.get("gold_expr") or {}
            kind = gx.get("kind")
            gold = [str(x) for x in (q.get("expect") or [])]
            if not gold and gx.get("gold"):
                gold = [str(gx["gold"])]
            neg = None
            if layer == "H6":
                if kind == "no_answer":
                    neg = "h6_no_answer"
                elif kind == "forget" and gx.get("phase") == "post":
                    neg = "h6_forget_post"
            elif layer == "H9" and kind == "rx_probe" and not gold:
                neg = "h9_rx_probe"
            elif layer == "H4" and str(q.get("type")) in ("T4", "T5", "T6"):
                neg = "h4_cross_segment"
            m[q["qid"]] = {"neg": neg, "gold": gold, "type": q.get("type"),
                           "kind": kind, "query": q.get("query")}
        out[layer] = m
    return out


def gold_expander(layer: str):
    dup = json.load(open(DUP, encoding="utf-8"))["layers"].get(layer, {})
    t2i = dup.get("text_to_ids") or {}
    id2key = dup.get("id_to_text_key") or {}

    def expand(g: List[str]) -> set:
        s = set(g)
        for x in g:
            k = id2key.get(x)
            if k:
                s.update(t2i.get(k) or [])
        return s
    return expand


def rank_of(ids: List[str], gold: set, k: int) -> Optional[int]:
    for i, x in enumerate(ids[:k]):
        if x in gold:
            return i
    return None


def analyse_combo(layer: str, sysname: str, meta: Dict[str, Any],
                  v2: Dict[str, Any], v1: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    rows2 = {r["qid"]: r for r in v2.get("rows") or []}
    rows1 = {r["qid"]: r for r in (v1.get("rows") or [])} if v1 else {}
    expand = gold_expander(layer)

    def neg_stats(rows: Dict[str, Dict[str, Any]], cls: str) -> Dict[str, Any]:
        qids = [q for q, m in meta.items() if m["neg"] == cls]
        n = fp = 0
        for q in qids:
            r = rows.get(q)
            if not r:
                continue
            n += 1
            pos = r.get("positions") or []
            if any(p is not None for p in pos):
                fp += 1
        w = jd.wilson(fp, n)
        return {"n": n, "fp": fp, "rate": (round(fp / n, 6) if n else None),
                "ci": [w["lo"], w["hi"]],
                "verdict": ("通过" if n and fp / n < 0.20 else ("不通过" if n else "无数据"))}

    neg = {c: {"v2": neg_stats(rows2, c), "v1": neg_stats(rows1, c)} for c in NEG_CLASSES}

    def abc(rows: Dict[str, Dict[str, Any]], denom: str) -> Dict[str, Any]:
        sel = [r for q, r in rows.items()
               if q in meta and (denom == "full" or (meta[q]["neg"] is None and meta[q]["gold"]))]
        kA = nA = kB = nB = kC = nC = 0
        jh1 = jh5 = i1 = i5 = i1f = i5f = 0
        for r in sel:
            pos = list(r.get("positions") or [])
            while len(pos) < 2:
                pos.append(None)
            p1, p2 = pos[0], pos[1]
            golds = set(meta[r["qid"]]["gold"])
            gx = expand(list(golds))
            rk = rank_of(r.get("hit_ids") or [], gx, 5)
            has = any(p is not None for p in pos)
            nA += 1
            if has == (rk is not None):
                kA += 1
            if p1 is not None and p1 == p2 and rk is not None:
                nB += 1
                if p1 == rk + 1:
                    kB += 1
            nC += 1
            if p1 != p2:
                kC += 1
            cons = p1 if (p1 is not None and p1 == p2) else None
            jh1 += cons == 1
            jh5 += cons is not None
            hits = r.get("hit_ids") or []
            i1 += bool(hits) and hits[0] in golds
            i5 += any(h in golds for h in hits[:5])
            i1f += rank_of(hits, gx, 1) is not None
            i5f += rk is not None
        n = len(sel)

        def p(k):
            return round(k / n, 6) if n else None
        return {
            "denominator": denom, "n": n,
            "A": {**rs.verdict_ge(kA, nA, 0.90), "k": kA, "n": nA},
            "B": {**rs.verdict_ge(kB, nB, 0.85), "k": kB, "n": nB},
            "C": {**rs.verdict_lt(kC, nC, 0.10), "k": kC, "n": nC},
            "judge_hit@1": p(jh1), "judge_hit@5": p(jh5),
            "id_hit@1": p(i1), "id_hit@5": p(i5),
            "id_hit@1_f9": p(i1f), "id_hit@5_f9": p(i5f),
            "drop_pp": {
                "hit@1": round(((p(jh1) or 0) - (p(i1) or 0)) * 100, 3),
                "hit@5": round(((p(jh5) or 0) - (p(i5) or 0)) * 100, 3),
            },
        }

    out = {
        "layer": layer, "system": sysname,
        "n_rows_v2": len(rows2), "n_rows_v1": len(rows1),
        "negative_control": neg,
        "abc_v2": {"A": abc(rows2, "A"), "full": abc(rows2, "full")},
    }
    if rows1:
        out["abc_v1"] = {"A": abc(rows1, "A"), "full": abc(rows1, "full")}
    return out


def blind_agreement(v2map: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    p = os.path.join(HERE, "arbitration-result.json")
    if not os.path.exists(p):
        return {}
    rows = json.load(open(p, encoding="utf-8")).get("rows") or []
    pairs = []
    for r in rows:
        key = f"{r['layer']}/{r['system']}"
        vr = (v2map.get(key) or {}).get(r["qid"])
        if not vr:
            continue
        has2 = any(x is not None for x in (vr.get("positions") or []))
        hasb = r.get("blind_pos") is not None
        pairs.append({"sample_id": r["sample_id"], "key": key, "qid": r["qid"],
                      "v2": has2, "blind": hasb, "agree": has2 == hasb})
    def agg(items):
        n = len(items)
        k = sum(1 for x in items if x["agree"])
        w = jd.wilson(k, n)
        return {"n": n, "agree": k, "rate": (round(k / n, 6) if n else None),
                "ci": [w["lo"], w["hi"]]}
    first20 = [x for x in pairs if x["sample_id"] <= 20]
    return {"all": agg(pairs), "first20": agg(first20),
            "disagree_qids": [f"{x['key']}:{x['qid']}" for x in pairs if not x["agree"]][:20]}


def by_mechanism(v2map: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    p = os.path.join(HERE, "a-档机制三分类.json")
    if not os.path.exists(p):
        return {}
    items = json.load(open(p, encoding="utf-8")).get("items") or []
    agg: Dict[str, Dict[str, int]] = {}
    for it in items:
        key = f"{it['layer']}/{it['system']}"
        vr = (v2map.get(key) or {}).get(it["qid"])
        if not vr:
            continue
        mech = it.get("mechanism") or "其他"
        d = agg.setdefault(mech, {"n": 0, "still_mismatch": 0})
        d["n"] += 1
        # v2 是否已「判对」：判官给出位次 ⇔ 有 gold 命中（此处这些题 v1 曾不符）
        has = any(x is not None for x in (vr.get("positions") or []))
        if has != bool(it.get("gold_rank0") is not None):
            d["still_mismatch"] += 1
    out = {}
    for m, d in agg.items():
        out[m] = {"n": d["n"], "still_mismatch": d["still_mismatch"],
                  "agree_rate": (round(1 - d["still_mismatch"] / d["n"], 6) if d["n"] else None)}
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(HERE, "judge-arm-v2-summary.json"))
    args = ap.parse_args()
    meta_all = class_maps()
    res: Dict[str, Any] = {"schema": "judge-arm-v2-summary/1",
                           "denominator_A": DENOM_A, "denominator_full": DENOM_FULL,
                           "combos": {}}
    v2map: Dict[str, Dict[str, Any]] = {}
    for layer in ("H4", "H6", "H8", "H9"):
        for sysname in ("rsrs", "mem0"):
            p2 = os.path.join(HERE, f"judge-arm-v2-{layer}-{sysname}.json")
            if not os.path.exists(p2):
                print(f"[skip] 缺 {os.path.basename(p2)}")
                continue
            v2 = json.load(open(p2, encoding="utf-8"))
            p1 = os.path.join(HERE, f"judge-arm-{layer}-{sysname}.json")
            v1 = json.load(open(p1, encoding="utf-8")) if os.path.exists(p1) else None
            key = f"{layer}/{sysname}"
            v2map[key] = {r["qid"]: r for r in v2.get("rows") or []}
            r = analyse_combo(layer, sysname, meta_all[layer], v2, v1)
            res["combos"][key] = r
            nc = r["negative_control"]
            msg = ", ".join(f"{c}: {nc[c]['v2']['fp']}/{nc[c]['v2']['n']}={nc[c]['v2']['rate']}"
                            for c in NEG_CLASSES if nc[c]['v2']['n'])
            a = r["abc_v2"]["A"]["A"]
            print(f"{key}: neg[{msg}] | A(甲) {a['k']}/{a['n']}={a['point']} {a['verdict']}")
    res["blind_agreement"] = blind_agreement(v2map)
    res["by_mechanism"] = by_mechanism(v2map)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    print(f"[out] {args.out}")
    b = res["blind_agreement"]
    if b:
        print("盲判一致率 全40:", b["all"], " 前20:", b["first20"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
