#!/usr/bin/env python3
"""T89 · 判官直读臂离线重算（首辅裁断后的口径）

首辅裁断（见 task-85 备注）：hit@k 不得用「两判都中/任一判中」这种不对称规则，
改为**位置对齐 + 共识聚合**，校准直接比位置、不比 hit@k：

  1. pos1 / pos2：两判各出一个位置 N(1–5) 或 NONE。
  2. 三档判据：
     A 存在性一致率 ≥90%（主）：[HAS(pos1) 且 HAS(pos2)] ⇔ [gold_rank < 5]
     B 精确位置一致率 ≥85%（次）：共识位置 == gold_rank + 1
     C 分歧率 <10%：pos1 != pos2 的比例（分歧题不进 hit@1/hit@5 主分母）
  3. 聚合：pos1 == pos2 → 采信该位置、进主分母；否则标 judge_disagree、单列。
  4. hit@1 = 采信位置==1；hit@5 = 采信位置≤5（与 id 臂同义的二值）。

本脚本不调判官：位置已落在 judge-arm-*.json 的 rows 里，只离线重算。
红线：id 臂产物与判分器零改动；题库不改；真库禁碰；UUID 0；不 push。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
from typing import Any, Dict, List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
AGIMEM = os.path.join(os.path.expanduser("~"), "Documents", "agimem")
Z95 = 1.959963984540054

# 口径不可比类：id 臂与判官臂在这里问的不是同一件事，不进 A 档一致率分母
#   no_answer        —— gold_expr.kind=no_answer，expect=[]，正解是「拒答/说没有」，无 gold 节点
#   跨段推理/时效题   —— H4 T4/T5/T6，单段文本不构成答案
EVALSETS = {
    "H4": os.path.join(AGIMEM, "tricky/dataset/tricky_evalset.jsonl"),
    "H6": os.path.join(AGIMEM, "humanlike2/dataset/h6_evalset.jsonl"),
    "H8": os.path.join(AGIMEM, "h8/dataset/h8_evalset.jsonl"),
    "H9": os.path.join(AGIMEM, "h9/dataset/h9_evalset.jsonl"),
}
CROSS_PASSAGE_TYPES = {"H4": {"T4", "T5", "T6"}}


def load_incomparable(layer: str) -> Dict[str, str]:
    """qid → 不可比原因。"""
    p = EVALSETS.get(layer)
    if not p or not os.path.exists(p):
        return {}
    out: Dict[str, str] = {}
    for line in open(p, encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        q = json.loads(line)
        gx = q.get("gold_expr") or {}
        if gx.get("kind") == "no_answer":
            out[q["qid"]] = "no_answer：无 gold 节点，正解是拒答/说没有"
        elif str(q.get("type")) in CROSS_PASSAGE_TYPES.get(layer, set()):
            out[q["qid"]] = f"跨段推理/时效题（{q.get('type')}）：单段文本不构成答案"
    return out

THR_EXIST = 0.90
THR_EXACT = 0.85
THR_DISAGREE = 0.10


def verdict_ge(k: int, n: int, thr: float) -> Dict[str, Any]:
    """越大越好型判据的三档判定（首辅 T89 裁断）：CI 下界≥thr 通过；
    CI 上界<thr 不通过；跨阈 → 不确定（样本不足）。"""
    w = wilson(k, n)
    if not n:
        return {"k": k, "n": n, "point": None, "ci95": None, "width_pp": None,
                "threshold": thr, "verdict": "不确定", "reason": "n=0"}
    lo, hi = w["lo"], w["hi"]
    if lo >= thr:
        v, why = "通过", f"CI 下界 {lo} ≥ {thr}"
    elif hi < thr:
        v, why = "不通过", f"CI 上界 {hi} < {thr}"
    else:
        v, why = "不确定", f"CI [{lo}, {hi}] 跨 {thr}，样本不足"
    return {"k": k, "n": n, "point": w["point"], "ci95": [lo, hi],
            "width_pp": round((hi - lo) * 100, 2), "threshold": thr,
            "verdict": v, "reason": why}


def verdict_lt(k: int, n: int, thr: float) -> Dict[str, Any]:
    """越小越好型判据（分歧率）：CI 上界<thr 通过；CI 下界≥thr 不通过；跨阈不确定。"""
    w = wilson(k, n)
    if not n:
        return {"k": k, "n": n, "point": None, "ci95": None, "width_pp": None,
                "threshold": thr, "verdict": "不确定", "reason": "n=0"}
    lo, hi = w["lo"], w["hi"]
    if hi < thr:
        v, why = "通过", f"CI 上界 {hi} < {thr}"
    elif lo >= thr:
        v, why = "不通过", f"CI 下界 {lo} ≥ {thr}"
    else:
        v, why = "不确定", f"CI [{lo}, {hi}] 跨 {thr}，样本不足"
    return {"k": k, "n": n, "point": w["point"], "ci95": [lo, hi],
            "width_pp": round((hi - lo) * 100, 2), "threshold": thr,
            "verdict": v, "reason": why}


def wilson(k: int, n: int) -> Dict[str, Any]:
    if not n:
        return {"n": 0, "k": 0, "point": None, "lo": None, "hi": None, "method": "wilson"}
    p = k / n
    d = 1 + Z95 * Z95 / n
    c = p + Z95 * Z95 / (2 * n)
    r = Z95 * ((p * (1 - p) / n + Z95 * Z95 / (4 * n * n)) ** 0.5)
    lo = max(0.0, min(1.0, (c - r) / d))
    hi = max(0.0, min(1.0, (c + r) / d))
    return {"n": n, "k": k, "point": round(p, 6),
            "lo": round(lo, 6), "hi": round(hi, 6),
            "method": "wilson", "z": Z95}


def rate(k: int, n: int) -> Optional[float]:
    return round(k / n, 6) if n else None


def gold_rank_of(hit_ids: List[str], golds: List[str]) -> Optional[int]:
    """gold 在召回列表中的 0 基名次；不在前 5 内返回 None。"""
    ranks = [i for i, hid in enumerate(hit_ids[:5]) if hid in golds]
    return min(ranks) if ranks else None


def has(pos: Optional[int]) -> bool:
    return pos is not None


def rescore_layer(path: str) -> Dict[str, Any]:
    doc = json.load(open(path, encoding="utf-8"))
    rows = doc["rows"]

    # 判官不可用题（任一判仍 __error__）：从 A 档与 hit@k 主分母剔除，绝不当 NONE 用
    unavail = {i for i, r in enumerate(rows)
               if any(str(x).startswith("__error__") for x in (r.get("judge_raw") or []))}
    n = len(rows)
    pos1s: List[Optional[int]] = []
    pos2s: List[Optional[int]] = []
    g_ranks: List[Optional[int]] = []
    for r in rows:
        ps = list(r.get("positions") or [])
        while len(ps) < 2:
            ps.append(None)
        pos1s.append(ps[0])
        pos2s.append(ps[1])
        g_ranks.append(gold_rank_of([str(x) for x in (r.get("hit_ids") or [])],
                                    [str(x) for x in (r.get("gold") or [])]))

    # ---- 口径不可比类：单列，不进 A 档一致率分母 ----
    inc_map = load_incomparable(doc["layer"])
    incomparable = {i for i, r in enumerate(rows) if r["qid"] in inc_map}

    # ---- A 存在性一致率：判官两判都认为有位次可答 ⇔ gold 在 top5
    # 分母 = 全部题 - judge_unavailable - 口径不可比类 ----
    a_idx = [i for i in range(n) if i not in unavail and i not in incomparable]
    k_exist = sum(1 for i in a_idx
                  if (has(pos1s[i]) and has(pos2s[i])) == (g_ranks[i] is not None))
    # ---- 共识 / 分歧 ----
    consensus: List[Tuple[int, Optional[int], Optional[int]]] = []  # (idx, pos, gold_rank)
    disagree: List[Dict[str, Any]] = []
    for i, (p1, p2, g) in enumerate(zip(pos1s, pos2s, g_ranks)):
        if i in unavail:
            continue
        if i in incomparable:
            # 口径不可比类：不进 A 分母与 hit@k 主分母，但分歧率照算
            if p1 != p2:
                disagree.append({"qid": rows[i]["qid"], "pos1": p1, "pos2": p2,
                                 "gold_rank0": g, "incomparable": True})
            continue
        if p1 == p2:
            consensus.append((i, p1, g))
        else:
            disagree.append({"qid": rows[i]["qid"], "pos1": p1, "pos2": p2,
                             "gold_rank0": g, "gold_rank1based": None if g is None else g + 1})
    n_dis = len(disagree)

    # ---- B 精确位置一致率：共识位置 == gold_rank + 1 ----
    cons_with_gold = [(i, p, g) for (i, p, g) in consensus if g is not None]
    k_exact = sum(1 for (_, p, g) in cons_with_gold if p == g + 1)
    k_exact_all = sum(1 for (_, p, g) in consensus if g is not None and p == g + 1)

    # ---- hit@1 / hit@5（采信位置派生，分歧题不入主分母）----
    main = consensus  # 全部共识题（含 NONE 共识）
    k1 = sum(1 for (_, p, _) in main if p == 1)
    k5 = sum(1 for (_, p, _) in main if p is not None and p <= 5)
    n_main = len(main)

    # 宽松/严格双侧（仅供参考，不进判据）
    len5 = sum(1 for p1, p2 in zip(pos1s, pos2s) if has(p1) or has(p2))
    str5 = sum(1 for p1, p2 in zip(pos1s, pos2s) if has(p1) and has(p2))
    len1 = sum(1 for p1, p2 in zip(pos1s, pos2s) if p1 == 1 or p2 == 1)
    str1 = sum(1 for p1, p2 in zip(pos1s, pos2s) if p1 == 1 and p2 == 1)

    # id 臂（同 predictions + expect gold 现算）
    k_id1 = sum(1 for g in g_ranks if g == 0)
    k_id5 = sum(1 for g in g_ranks if g is not None)

    n_avail = len(a_idx)              # A 档分母：再剔口径不可比类
    n_all_avail = n - len(unavail)    # C 档分母：只剔 judge_unavailable
    exist_rate = rate(k_exist, n_avail)
    exact_rate = rate(k_exact, len(cons_with_gold))
    dis_rate = rate(n_dis, n_all_avail)

    vA = verdict_ge(k_exist, n_avail, THR_EXIST)
    vB = verdict_ge(k_exact, len(cons_with_gold), THR_EXACT)
    vC = verdict_lt(n_dis, n_all_avail, THR_DISAGREE)
    verdicts = {"A": vA["verdict"], "B": vB["verdict"], "C": vC["verdict"]}
    if "不通过" in verdicts.values():
        overall = "不通过"
    elif "不确定" in verdicts.values():
        overall = "不确定（样本不足）"
    else:
        overall = "通过"

    checks = {
        "A_existence_agree": {"value": exist_rate, "threshold": THR_EXIST,
                              "pass": bool(exist_rate is not None and exist_rate >= THR_EXIST),
                              "n": n_avail, "k": k_exist,
                              "n_excluded_judge_unavailable": len(unavail),
                              "n_excluded_incomparable": len(incomparable),
                              "definition": "[HAS(pos1) 且 HAS(pos2)] ⇔ [gold_rank < 5]；"
                                            "分母剔除 judge_unavailable 题"},
        "B_exact_position": {"value": exact_rate, "threshold": THR_EXACT,
                             "pass": bool(exact_rate is not None and exact_rate >= THR_EXACT),
                             "n": len(cons_with_gold), "k": k_exact,
                             "denominator_note": "共识题 ∩ gold 在 top5；另报 all-consensus 分母值 %s" % rate(k_exact_all, len(consensus)),
                             "definition": "共识位置 == gold_rank + 1"},
        "C_judge_disagree": {"value": dis_rate, "threshold": THR_DISAGREE,
                            "pass": bool(dis_rate is not None and dis_rate < THR_DISAGREE),
                            "n": n_all_avail, "k": n_dis,
                            "definition": "pos1 != pos2 比例（分母只剔 judge_unavailable，口径不可比类照算——"
                                          "分歧率与 gold 可比性无关）；"
                                          "分歧题不进 hit@1/hit@5 主分母"},
    }
    all_pass = overall == "通过"

    doc["aggregation"] = {
        "rule": "位置对齐 + 共识聚合（首辅 T89 裁断，取代原「两判都中/任一判中」）",
        "positions_per_question": 2,
        "consensus": "pos1 == pos2 采信该位置并进主分母；不等标 judge_disagree 单列",
        "hit@1": "采信位置 == 1",
        "hit@5": "采信位置 ≤ 5",
        "calibration_compares": "位置，不比 hit@k",
    }
    doc["calibration"] = {
        "A_existence_agree": {**checks["A_existence_agree"], **vA},
        "B_exact_position": {**checks["B_exact_position"], **vB},
        "C_judge_disagree": {**checks["C_judge_disagree"], **vC},
        "verdicts": verdicts,
        "overall_verdict": overall,
        "criterion": "CI 三档：CI 下界≥阈值→通过；CI 上界<阈值→不通过；跨阈→不确定（样本不足）",
        "all_pass": all_pass,
        "disagree_qids": [d["qid"] for d in disagree],
        "disagree_detail": disagree,
        "basis": "校准判据只比位置：A 存在性、B 精确位置、C 分歧率",
    }
    doc["arm_hit@1"] = {
        "point": rate(k1, n_main), "k": k1, "n": n_main,
        "wilson": wilson(k1, n_main),
        "rule": "共识位置 == 1（分歧题不入分母）",
        "reference_lenient_any_judge": rate(len1, n),
        "reference_strict_both_judges": rate(str1, n),
    }
    doc["arm_hit@5"] = {
        "point": rate(k5, n_main), "k": k5, "n": n_main,
        "wilson": wilson(k5, n_main),
        "rule": "共识位置 ≤ 5（分歧题不入分母）",
        "reference_lenient_any_judge": rate(len5, n),
        "reference_strict_both_judges": rate(str5, n),
    }
    doc["id_arm"] = {
        "hit@1": rate(k_id1, n), "hit@5": rate(k_id5, n), "n": n,
        "note": "同一份 predictions 的 hit_ids 与 evalset expect gold 现算；未读 score 文件",
    }
    doc["incomparable_excluded"] = {
        "n": len(incomparable),
        "qids": [rows[i]["qid"] for i in sorted(incomparable)],
        "reasons": {rows[i]["qid"]: inc_map.get(rows[i]["qid"], "") for i in sorted(incomparable)},
        "rule": "id 臂对无 gold 节点的题（no_answer）与需跨段推理的题（H4 T4/T5/T6）没有可比定义，"
                "单列但不剔除出评测，只是不进两臂一致率分母",
    }
    doc["judge_unavailable"] = {
        "n": len(unavail),
        "qids": [rows[i]["qid"] for i in sorted(unavail)],
        "rule": "任一判仍 empty content → 标 judge_unavailable，从 A 档与 hit@k 主分母剔除，不当 NONE 用",
    }
    doc["legacy_aggregation"] = {
        "note": "首判口径（两判都选第1位 / 任一判选中前5位），已被 aggregation 取代，仅留痕",
        "old_arm_hit@1_point": doc.get("_old_arm1"),
        "old_arm_hit@5_point": doc.get("_old_arm5"),
    }
    return doc


def main() -> int:
    ap = argparse.ArgumentParser(description="T89 判官臂离线重算（共识聚合）")
    ap.add_argument("--dir", default=HERE)
    args = ap.parse_args()

    paths = sorted(glob.glob(os.path.join(args.dir, "judge-arm-*.json")))
    files = [p for p in paths if os.path.basename(p) != "judge-arm-summary.json"]
    if not files:
        raise SystemExit("没有 judge-arm-*.json 可重算")

    summary = {
        "judge_model": "commandcode/z-ai/glm-5.3-flash",
        "judges_per_question": 2,
        "gateway": "http://127.0.0.1:3425/v1 (magpie)",
        "aggregation": "位置对齐 + 共识聚合（首辅 T89 裁断）",
        "thresholds": {"A_existence": THR_EXIST, "B_exact_position": THR_EXACT,
                       "C_disagree_lt": THR_DISAGREE},
        "noise_note": "判官臂含 LLM 采样噪声，与 id 臂不可混读",
        "layers": {},
    }
    for p in files:
        doc = rescore_layer(p)
        # 先读旧值留痕，再覆盖写
        old = json.load(open(p, encoding="utf-8"))
        doc["legacy_aggregation"]["old_arm_hit@1_point"] = (old.get("arm_hit@1") or {}).get("point")
        doc["legacy_aggregation"]["old_arm_hit@5_point"] = (old.get("arm_hit@5") or {}).get("point")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=1)

        layer, sysname = doc["layer"], doc["system"]
        summary["layers"].setdefault(layer, {})[sysname] = {
            "n": doc["n_questions"],
            "arm_hit@1": doc["arm_hit@1"]["point"], "arm_hit@1_n": doc["arm_hit@1"]["n"],
            "arm_hit@5": doc["arm_hit@5"]["point"], "arm_hit@5_n": doc["arm_hit@5"]["n"],
            "id_hit@1": doc["id_arm"]["hit@1"], "id_hit@5": doc["id_arm"]["hit@5"],
            "delta_hit@1": (None if doc["arm_hit@1"]["point"] is None or doc["id_arm"]["hit@1"] is None
                            else round(doc["arm_hit@1"]["point"] - doc["id_arm"]["hit@1"], 6)),
            "delta_hit@5": (None if doc["arm_hit@5"]["point"] is None or doc["id_arm"]["hit@5"] is None
                            else round(doc["arm_hit@5"]["point"] - doc["id_arm"]["hit@5"], 6)),
            "A_existence_agree": doc["calibration"]["A_existence_agree"]["value"],
            "B_exact_position": doc["calibration"]["B_exact_position"]["value"],
            "C_disagree_rate": doc["calibration"]["C_judge_disagree"]["value"],
            "A_ci95": doc["calibration"]["A_existence_agree"]["ci95"],
            "A_ci_width_pp": doc["calibration"]["A_existence_agree"]["width_pp"],
            "B_ci95": doc["calibration"]["B_exact_position"]["ci95"],
            "B_ci_width_pp": doc["calibration"]["B_exact_position"]["width_pp"],
            "C_ci95": doc["calibration"]["C_judge_disagree"]["ci95"],
            "C_ci_width_pp": doc["calibration"]["C_judge_disagree"]["width_pp"],
            "verdicts": doc["calibration"]["verdicts"],
            "overall_verdict": doc["calibration"]["overall_verdict"],
            "judge_unavailable": doc["judge_unavailable"]["n"],
            "incomparable": doc["incomparable_excluded"]["n"],
            "incomparable_qids": doc["incomparable_excluded"]["qids"],
            "all_pass": doc["calibration"]["all_pass"],
            "n_disagree": len(doc["calibration"]["disagree_qids"]),
            "file": os.path.basename(p),
        }
        s = summary["layers"][layer][sysname]
        print(f"[{layer}/{sysname}] n={s['n']} unavail={s['judge_unavailable']} | "
              f"A={s['A_existence_agree']} CI={s['A_ci95']} w={s['A_ci_width_pp']}pp → {s['verdicts']['A']} | "
              f"B={s['B_exact_position']} → {s['verdicts']['B']} | "
              f"C={s['C_disagree_rate']} → {s['verdicts']['C']} | **{s['overall_verdict']}**", flush=True)

    with open(os.path.join(args.dir, "judge-arm-summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    print("[out]", os.path.join(args.dir, "judge-arm-summary.json"), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
