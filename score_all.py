#!/usr/bin/env python3
"""score_all.py — agimem 统一判分入口（T103）

一条命令跑一层或全部层，并在输出里强制落实三条已冻结纪律：
  * **F10 分母**：每个指标带 `denominator`（has_gold / negative_control / full），
    负控题**绝不进 hit@k 分母**——由 `check_denominators()` 逐指标比对分母 n 与题库归类计数，
    不符即报 `denominator_error` 并以非 0 退出。
  * **F11 判官输出纪律**：判官类结构化输出 `max_tokens ≥ 1200`；`parse_err` 排除出有效判定
    （`JUDGE_MAX_TOKENS` 常量为唯一出口，`check_judge_params()` 校验判官臂产物）。
  * **F13 双向误差披露**：某层伪阳性率与漏判率均 >10% 时**拒绝输出单值**，
    必须并列命中 / 伪阳性 / 漏判（`f13_disclosure()`）。

判分逻辑**不重写**：一律 import 各层既有 scorer 并调用其 `score_dataset()` / `score()`，
本文件只做参数适配、分指标标注与校验。这是刻意约束——各层 score 已验证，
重写等于把已验证的判分推倒重来。

用法：
    python3 score_all.py --layer H9 --predictions h9/results/h9-isolated-predictions.jsonl
    python3 score_all.py --all --json
    python3 score_all.py --parity                 # 用既有 predictions 复算，与官方产物逐位比对
    python3 score_all.py --layer H6 --judge-arm <path> --ceiling <path>   # F13 双向误差
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Dict, List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

SCHEMA = os.path.join(HERE, "schema", "evalset.schema.json")
DENOM = os.path.join(HERE, "schema", "metric_denominators.json")

# F11：判官类结构化输出的硬下限。任何判官臂产物低于此值一律无效。
JUDGE_MAX_TOKENS = 1200


def load_jsonl(path: str) -> List[Dict[str, Any]]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def load_json(path: str) -> Any:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def canon(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


# ---------------------------------------------------------------- F10 分母
def classify_rows(layer: str, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """复用 validate_evalset 的归类逻辑，返回 {qid: class} 与逐桶计数。"""
    import validate_evalset as ve
    spec = load_json(SCHEMA)["layers"][layer]
    per_q: Dict[str, str] = {}
    for r in rows:
        cls, _ = ve.classify(r, spec)
        per_q[str(r.get("qid"))] = cls
    return per_q


def check_denominators(layer: str, summary: Dict[str, Any],
                       per_q_class: Dict[str, str], rows: List[Dict[str, Any]]
                       ) -> Tuple[Dict[str, str], Dict[str, str], List[Dict[str, Any]]]:
    """给每个指标挂 denominator 标签，并校验分母是否守住 F10。

    三条校验（都是「负控不得进 hit@k 分母」的可执行形式）：
      A. exact：n 必须等于 schema 声明的 expect_n（取自真实产物；子层指标分母本就小于桶计数）；
      B. 上界：标签 has_gold 的指标 n 必须 ≤ 桶内甲类计数——超过即说明负控混进来了；
      C. 负控：标签 negative_control 的指标 n 必须等于桶内负控计数。
    """
    dmap = load_json(DENOM)
    layer_map = dmap.get(layer) or {}
    exp_n = (dmap.get("expected_n") or {}).get(layer) or {}
    exp_cls = (dmap.get("expected_n_from_classes") or {}).get(layer) or {}
    exempt = dmap.get("population_exempt") or {}
    issues: List[Dict[str, Any]] = []
    tags: Dict[str, str] = {}
    pops: Dict[str, str] = {}
    tagged = 0
    for typ, info in (summary.get("types") or {}).items():
        tm = layer_map.get(typ) or {}
        e_cls = exp_cls.get(typ) or {}
        for metric, val in list(info.items()):
            if not isinstance(val, dict) or "point" not in val:
                continue
            cls = tm.get(metric)
            if cls is None:
                tags[f"{typ}.{metric}"] = "unclassified"
                issues.append({"type": typ, "metric": metric, "kind": "no_denominator_tag",
                               "detail": "该指标未在 schema/metric_denominators.json 里声明分母类别"})
                continue
            tagged += 1
            tags[f"{typ}.{metric}"] = cls
            n = val.get("n")
            want = (exp_n.get(typ) or {}).get(metric)
            if want is not None and n is not None and n != want:
                issues.append({"type": typ, "metric": metric, "kind": "denominator_mismatch",
                               "detail": f"n={n} ≠ 声明的分母 {want}（判分产物与 schema 不一致）"})
            ex = exempt.get(f"{layer}.{typ}.{metric}")
            if ex and n is not None and ex.get("n") is not None and n != ex["n"]:
                issues.append({"type": typ, "metric": metric, "kind": "exempt_population_drift",
                               "detail": f"n={n} ≠ 登记的分母 {ex['n']}（{ex.get('population','')}）"})
            if ex:
                pops[f"{typ}.{metric}"] = ex.get("population", "")
            if cls == "has_gold" and e_cls.get("has_gold") is not None and n is not None and not ex:
                if n > e_cls["has_gold"]:
                    issues.append({"type": typ, "metric": metric, "kind": "negative_control_leak",
                                   "detail": f"n={n} > 桶内甲类计数 {e_cls['has_gold']}：负控题混进了 hit@k 分母"})
            if cls == "negative_control" and e_cls.get("negative_control") is not None and n is not None:
                if n != e_cls["negative_control"] and metric != "know_auc":
                    issues.append({"type": typ, "metric": metric, "kind": "negative_denominator_mismatch",
                                   "detail": f"n={n} ≠ 桶内负控计数 {e_cls['negative_control']}"})
    return tags, pops, issues


# ---------------------------------------------------------------- 产物自证身份
WHITELIST = os.path.join(HERE, "schema", "artifact-identity-whitelist.json")


def sha256_file(path: str) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _identity_view(artifact: Dict[str, Any]) -> Dict[str, Any]:
    """身份字段可能写在外层，也可能写在 score 子对象里；两处都认。"""
    view = {}
    for src in (artifact, artifact.get("score") if isinstance(artifact.get("score"), dict) else {}):
        if not isinstance(src, dict):
            continue
        for f in ("system", "layer", "campaign", "predictions_sha"):
            if f in src and f not in view:
                view[f] = src[f]
    return view


def load_whitelist() -> Dict[str, Any]:
    if not os.path.exists(WHITELIST):
        return {"legacy_paths": [], "legacy_globs": []}
    return load_json(WHITELIST)


def whitelisted(path: str) -> bool:
    """白名单条目允许三种写法：`~/...`（发布版不写死家目录）、绝对路径、相对 HERE 路径。"""
    wl = load_whitelist()
    ap = os.path.abspath(path)
    for p in wl.get("legacy_paths") or []:
        cand = os.path.expanduser(p)
        if not os.path.isabs(cand):
            cand = os.path.join(HERE, cand)
        if os.path.abspath(cand) == ap:
            return True
    import fnmatch
    return any(fnmatch.fnmatch(ap, g) for g in (wl.get("legacy_globs") or []))


def stamp_identity(result: Dict[str, Any], layer: str, system: str,
                   preds_path: Optional[str], campaign: Optional[str] = None) -> Dict[str, Any]:
    """写侧：让产物自己承认「我是谁、用哪份 predictions 算的」。
    最小集 system + predictions_sha；layer 顺带写（读侧不强制）；campaign 可选。"""
    result["system"] = system
    result["layer"] = layer
    if preds_path and os.path.exists(preds_path):
        result["predictions_sha"] = sha256_file(preds_path)
    if campaign:
        result["campaign"] = campaign
    return result


def verify_identity(artifact: Dict[str, Any], path: str, system: Optional[str] = None,
                    layer: Optional[str] = None, preds_path: Optional[str] = None) -> Dict[str, Any]:
    """读侧身份校验：产物必须自己承认「我是哪个系统的、由哪份 predictions 算的」。

    三种结果：
      ok      —— 有身份且与命令行一致；
      legacy  —— 没有身份声明，但在白名单里登记过（只提示可回填，不阻断）；
      mismatch—— 自称 system/layer 与命令行不符，或 predictions_sha 与当前 predictions 不符 → 退出码 3。
    """
    view = _identity_view(artifact)
    issues: List[Dict[str, Any]] = []
    if not view.get("system"):
        status = "legacy" if whitelisted(path) else "unknown"
        return {"status": status, "path": path, "declared": view,
                "issues": [], "hint": ("该产物未自证身份（已在白名单登记）——建议下次重跑时回填 "
                                       "system / predictions_sha") if status == "legacy" else
                ("该产物未自证身份且**不在白名单**：无法判断它属于哪个系统，请用 --official 显式指定基准"
                 ) }
    if system and view["system"] != system:
        issues.append({"field": "system", "declared": view["system"], "cli": system,
                       "detail": f"产物自称 system={view['system']}，而命令行 --system {system}："
                                 f"拒绝按文件名静默出数"})
    if layer and view.get("layer") and view["layer"] != layer:
        issues.append({"field": "layer", "declared": view["layer"], "cli": layer,
                       "detail": f"产物自称 layer={view['layer']}，命令行 --layer {layer}"})
    if view.get("predictions_sha") and preds_path and os.path.exists(preds_path):
        actual = sha256_file(preds_path)
        if actual != view["predictions_sha"]:
            issues.append({"field": "predictions_sha", "declared": view["predictions_sha"][:12],
                           "actual": actual[:12],
                           "detail": "产物记录的 predictions_sha 与当前 predictions 不符："
                                     "这份产物不是由这份预测文件算出来的"})
    return {"status": "mismatch" if issues else "ok", "path": path, "declared": view,
            "issues": issues}


def _home_relative(p: str) -> str:
    """发布版不写死家目录：绝对路径落在 $HOME 下时改写成 `~/...`（读侧 expanduser 还原）。"""
    ap = os.path.abspath(p)
    home = os.path.abspath(os.path.expanduser("~"))
    return "~" + ap[len(home):] if ap.startswith(home + os.sep) else ap


def gen_identity_whitelist(roots: Optional[List[str]] = None) -> Dict[str, Any]:
    """扫描既有判分产物，把「未自证身份」的登记进白名单（只登记、不改产物）。"""
    import glob
    roots = roots or [HERE, os.path.join(os.path.expanduser("~"), "Documents", "respire", "respire-benchmark")]
    legacy, stamped = [], []
    for root in roots:
        for p in glob.glob(root + "/**/*.json", recursive=True):
            try:
                d = load_json(p)
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(d, dict):
                continue
            keys = set(d) | (set(d["score"]) if isinstance(d.get("score"), dict) else set())
            if not ({"types", "composite_equal_weight", "class_scores"} & keys):
                continue
            view = _identity_view(d)
            rel = os.path.relpath(p, root)
            if view.get("system"):
                stamped.append({"repo": os.path.basename(root), "path": rel})
            else:
                legacy.append({"repo": os.path.basename(root), "path": rel,
                               "layer": view.get("layer"),
                               "note": "未自证身份（存量产物，只登记不改）"
                                       + ("；INVALID 产物（no-forget 旧跑法），仅供追溯" if "INVALID" in rel else "")})
    return {"$comment": "产物身份白名单（T103 产物自证身份）。列在这里的产物是「加身份校验之前生成」的存量产物："
                        "判分器遇到它们只提示「可回填」而不阻断。**只登记，不改任何既有产物。**"
                        "重新生成：python3 score_all.py --gen-identity-whitelist",
            "version": "artifact-identity-whitelist/1", "date": "2026-11-11",
            "legacy_paths": [_home_relative(os.path.join(
                roots[0] if e["repo"] == os.path.basename(roots[0]) else roots[1], e["path"]))
                for e in legacy],
            "legacy_detail": legacy, "already_stamped": stamped,
            "counts": {"legacy": len(legacy), "already_stamped": len(stamped)}}


# ---------------------------------------------------------------- T105 机检判据
RULES = os.path.join(HERE, "schema", "consistency_rules.json")


def check_complementary(layer: str, summary: Dict[str, Any]) -> List[Dict[str, Any]]:
    """判据 1：补数字段之和必须为 1（容差 1e-9）。不等即表错——报错，不静默出表。"""
    cfg = load_json(RULES)["rule_1_complementary"]
    tol = float(cfg.get("tolerance", 1e-9))
    issues: List[Dict[str, Any]] = []
    for pair in cfg.get("pairs") or []:
        if pair.get("layer") != layer:
            continue
        block = (summary.get("types") or {}).get(pair.get("type")) or summary
        a, b = block.get(pair["a"]), block.get(pair["b"])
        va = a.get("point") if isinstance(a, dict) else a
        vb = b.get("point") if isinstance(b, dict) else b
        if va is None or vb is None:
            continue
        if abs((va + vb) - 1.0) > tol:
            issues.append({"rule": "R1_complementary", "layer": layer,
                           "type": pair.get("type"), "a": pair["a"], "b": pair["b"],
                           "a_value": va, "b_value": vb, "sum": va + vb,
                           "detail": f"{pair['a']} + {pair['b']} = {va + vb} ≠ 1（容差 {tol}）："
                                     f"两字段不是补数关系或有人取了补数却沿用原标签"})
    return issues


def check_confusion_disclosure(obj: Any, path: str = "", issues: Optional[List[Dict[str, Any]]] = None,
                               layer: str = "") -> List[Dict[str, Any]]:
    """判据 2：凡含 accuracy + confusion 的二分类块，必须同时给 recall / precision /
    false_alarm_rate / TP,FP,FN,TN；缺项告警，并把可由混淆算出的值一并给出（不代填）。"""
    issues = issues if issues is not None else []
    cfg = load_json(RULES)["rule_2_confusion_disclosure"]
    req = cfg["required"]
    if isinstance(obj, dict):
        if "accuracy" in obj and "confusion" in obj:
            conf = obj.get("confusion") or {}
            have = {k for k in ("recall", "precision", "false_alarm_rate") if k in obj}
            have |= {k for k in ("TP", "FP", "FN", "TN") if k in conf}
            missing = [k for k in req if k not in have]
            if missing:
                tp, fp, fn, tn = conf.get("TP"), conf.get("FP"), conf.get("FN"), conf.get("TN")
                derived = {}
                try:
                    if tp is not None and fn is not None and (tp + fn):
                        derived["recall"] = round(tp / (tp + fn), 6)
                    if tp is not None and fp is not None and (tp + fp):
                        derived["precision"] = round(tp / (tp + fp), 6)
                    if fp is not None and tn is not None and (fp + tn):
                        derived["false_alarm_rate"] = round(fp / (fp + tn), 6)
                except Exception:  # noqa: BLE001
                    pass
                issues.append({"rule": "R2_confusion_disclosure", "layer": layer,
                               "path": path or "(root)", "missing": missing,
                               "derived_from_confusion": derived,
                               "accuracy": obj.get("accuracy"), "confusion": conf,
                               "detail": f"二分类块缺 {missing}：accuracy 会掩盖局部灾难，"
                                         f"必须并列 recall/precision/false_alarm_rate 与混淆四格"})
        for k, v in obj.items():
            check_confusion_disclosure(v, f"{path}.{k}" if path else k, issues, layer)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            check_confusion_disclosure(v, f"{path}[{i}]", issues, layer)
    return issues


def hits_truncation_hygiene(preds: List[Dict[str, Any]], k: int = 5) -> Dict[str, Any]:
    """判据 3：负控算率前必须先按官方 k 截断 hits。这里只体检并告警，不代截（截断属判分逻辑）。"""
    counts: Dict[int, int] = {}
    for p in preds:
        hits = p.get("hits") or p.get("top5") or []
        n = len(hits) if isinstance(hits, list) else 0
        counts[n] = counts.get(n, 0) + 1
    over = {n: c for n, c in counts.items() if n > k}
    return {"k": k, "hits_per_prediction": dict(sorted(counts.items())),
            "n_rows_over_k": sum(over.values()), "over_k_detail": over,
            "warn": bool(over),
            "note": "有 >k 行时：负控率必须先按 k 截断再算，否则 rank>k 的诱饵会被当成硬凑" if over else ""}


# ---------------------------------------------------------------- F11 判官纪律
def check_judge_params(artifact: Dict[str, Any]) -> List[str]:
    """校验判官臂产物是否守 F11：max_tokens ≥ 1200、parse_err 不计入有效判定。"""
    errs: List[str] = []
    mt = artifact.get("max_tokens")
    if mt is None:
        errs.append("判官臂产物缺 max_tokens 字段，无法证明守 F11")
    elif int(mt) < JUDGE_MAX_TOKENS:
        errs.append(f"max_tokens={mt} < {JUDGE_MAX_TOKENS}：该批判官分数按 F11 作废")
    if "judge_errors" in artifact:
        n_err = int(artifact["judge_errors"] or 0)
        den = (artifact.get("arm_hit@5") or {}).get("n")
        n_q = artifact.get("n_questions")
        # F11 的实质要求：解析失败必须被排除出有效判定 —— 命中率分母里不许含失败题
        if den is not None and n_q is not None and den > n_q:
            errs.append(f"parse_err 未被排除：hit@5 分母={den} > 有效题数 {n_q}")
        attempted = artifact.get("n_attempted")
        if attempted is not None and n_q is not None and n_q + n_err != attempted:
            errs.append(f"对账不上：有效 {n_q} + 失败 {n_err} ≠ 尝试 {attempted}")
    return errs


# ---------------------------------------------------------------- F13 双向误差
def f13_disclosure(fp: int, miss: int, correct: int, incorrect: int) -> Dict[str, Any]:
    """双向误差披露。fp=事实不在却判命中；miss=事实在库却判不命中。

    伪阳性率 = fp / (事实不在题数)；漏判率 = miss / (事实在库题数)。
    两者均 >10% → 禁止只报净命中率，必须并列三项。
    """
    n_absent = fp + incorrect      # 事实不在：判官判命中(fp) + 判官说不命中(incorrect，这是正确拒绝)
    n_present = correct + miss     # 事实在库：判官命中(correct) + 漏判(miss)
    fp_rate = (fp / n_absent) if n_absent else None
    miss_rate = (miss / n_present) if n_present else None
    both = bool(fp_rate is not None and miss_rate is not None
                and fp_rate > 0.10 and miss_rate > 0.10)
    out = {"hit": correct, "false_positive": fp, "missed": miss,
           "n_fact_present": n_present, "n_fact_absent": n_absent,
           "fp_rate": fp_rate, "miss_rate": miss_rate,
           "net_hit_rate": (correct / (correct + miss)) if (correct + miss) else None,
           "dual_error_disclosure": both,
           "rule": "F13：伪阳性率与漏判率均 >10% 时禁止只报净命中率"}
    if both:
        out["report_as"] = (f"命中 {correct} / 伪阳性 {fp} / 漏判 {miss}"
                            f"（分母 {n_present + n_absent}）")
        out["single_value"] = None
    else:
        out["single_value"] = out["net_hit_rate"]
    return out


# ---------------------------------------------------------------- 层注册表
LAYERS: Dict[str, Dict[str, Any]] = {
    "H6": {"dataset": "humanlike2/dataset/h6_evalset.jsonl",
           "tree": "humanlike2/data/h6_tree.json",
           "predictions": "humanlike2/results/h6-isolated-predictions.jsonl",
           "official": "humanlike2/results/h6-isolated.json",
           "adapter": "h6"},
    "H9": {"dataset": "h9/dataset/h9_evalset.jsonl",
           "predictions": "h9/results/h9-isolated-predictions.jsonl",
           # 注意：工作区 h9/results/h9-score.json 实际是 **mem0** 的产物（跨系统同名同形态），
           # 故 rsrs 基准显式指向 campaign 里的 rsrs 判分产物，避免默认比对就跨系统。
           "official": os.path.join(os.path.expanduser("~"), "Documents", "respire", "respire-benchmark", "results", "campaign-20261110", "rsrs", "h9-score.json"),
           "adapter": "h9",
           "note": "official 指向 campaign-20261110/rsrs（0.4826388888888889）；工作区那份是 mem0 的 0.4931"},
    "H7": {"dataset": "h7/dataset/h7_evalset.jsonl",
           "tree": "h7/data/h7_tree.json",
           "predictions": "h7/results/h7-isolated-predictions.jsonl",
           "official": None,
           "adapter": "h7"},
    "H2": {"dataset": "dataset/causal_evalset.jsonl", "tree": "data/tree.json",
           "predictions": "results/causal-236-predictions.jsonl",
           "official": "results/causal-236-isolated.json", "adapter": None,
           "note": "登记但未接适配器：score() 的 predictions 入参是 Dict[qid→rec] 而非 list，需单独适配"},
    "H4": {"dataset": "tricky/dataset/tricky_evalset.jsonl",
           "tree": "tricky/data/tricky_tree.json",
           "predictions": "tricky/results/tricky-264-isolated-predictions.jsonl",
           "official": None, "adapter": None,
           "note": "登记但未接适配器：同 H2，score() 吃 Dict[qid→rec]"},
    "H3": {"dataset": "human_memory/data/h3_v2_dataset.jsonl", "predictions": None,
           "official": None, "adapter": None,
           "note": "成对臂题库，无 hit@k 判分入口（见 tests/64 §限制）"},
    "H5": {"dataset": "i18n/dataset/i18n_evalset.jsonl",
           "predictions": "i18n/results/i18n-predictions.jsonl",
           "official": "i18n/results/i18n-score.json", "adapter": None,
           "note": "按 class/domain 分桶，非 hit@k 单口径，未接适配器"},
    "H8": {"dataset": "h8/dataset/h8_evalset.jsonl",
           "tree": "h8/data/h8_tree.json",
           "predictions": "h8/results/h8-iso-predictions.jsonl",
           "official": None, "adapter": "h8"},
}

# 第二系统的产物位置（跨系统的官方产物不在本仓 agimem 内，路径相对 respire-benchmark 结果目录）。
# 只在 --system 指定时启用；缺省仍是 rsrs（本仓 agimem 自带的产物）。
CAMPAIGN = os.path.join(os.path.expanduser("~"), "Documents", "respire", "respire-benchmark", "results", "campaign-20261111")
SYSTEM_ARTIFACTS = {
    "mem0": {
        "H6": {"predictions": f"{CAMPAIGN}/mem0/h6/h6-predictions-top5.jsonl",
               "official": f"{CAMPAIGN}/mem0/h6-score.json", "official_nested": "score"},
        "H9": {"predictions": f"{CAMPAIGN}/mem0/h9/h9-predictions-top5.jsonl",
               "official": f"{CAMPAIGN}/mem0/h9-score.json", "official_nested": "score"},
    }
}

# 官方产物里属于「运行期探针」，无法由 dataset+predictions 推导，
# 逐位比对时按字段剔除并写进报告（不许静默忽略）。
RUNTIME_PROBE_FIELDS = [("types", "P3", "forget_probe")]


def _abs(p: Optional[str]) -> Optional[str]:
    return os.path.join(HERE, p) if p else None


def score_h6(ds: List[dict], preds: List[dict], cfg: Dict[str, Any], topk: int = 5) -> Dict[str, Any]:
    sys.path.insert(0, os.path.join(HERE, "humanlike2"))
    import score_h6 as s6
    tree = load_json(_abs(cfg["tree"]))["nodes"]
    return s6.score_dataset(ds, preds, tree, topk=topk)


def score_h9(ds: List[dict], preds: List[dict], cfg: Dict[str, Any], topk: int = 5) -> Dict[str, Any]:
    sys.path.insert(0, os.path.join(HERE, "h9"))
    import score_h9 as s9
    return s9.score_dataset(ds, preds)


def score_h7(ds: List[dict], preds: List[dict], cfg: Dict[str, Any], topk: int = 5) -> Dict[str, Any]:
    sys.path.insert(0, os.path.join(HERE, "h7"))
    import score_h7 as s7
    tree = load_json(_abs(cfg["tree"]))["nodes"]
    return s7.score_dataset(ds, preds, tree, topk=topk)


def score_h8(ds: List[dict], preds: List[dict], cfg: Dict[str, Any], topk: int = 5) -> Dict[str, Any]:
    sys.path.insert(0, os.path.join(HERE, "h8"))
    import score_h8 as s8
    tree = load_json(_abs(cfg["tree"]))["nodes"]
    return s8.score_dataset(ds, preds, tree, topk=topk)


ADAPTERS = {"h6": score_h6, "h9": score_h9, "h7": score_h7, "h8": score_h8}


def run_layer(layer: str, predictions: Optional[str] = None,
              dataset: Optional[str] = None, topk: int = 5,
              system: str = "hy", gold_caliber: str = "textnorm_v1") -> Dict[str, Any]:
    cfg = LAYERS[layer]
    if not cfg.get("adapter"):
        return {"layer": layer, "error": cfg.get("note") or "该层未接适配器",
                "adapter_missing": True, "f10_ok": None}
    ds_path = dataset or _abs(cfg["dataset"])
    pr_path = predictions or _abs(cfg["predictions"])
    ds = load_jsonl(ds_path)
    if not pr_path or not os.path.exists(pr_path):
        return {"layer": layer, "error": f"缺 predictions：{pr_path}"}
    preds = load_jsonl(pr_path)
    summary = ADAPTERS[cfg["adapter"]](ds, preds, cfg, topk=topk)
    per_q = classify_rows(layer, ds)
    tags, pops, issues = check_denominators(layer, summary, per_q, ds)
    rule_issues = check_complementary(layer, summary)
    conf_issues = check_confusion_disclosure(summary, layer=layer)
    trunc = hits_truncation_hygiene(preds, topk)
    cnt: Dict[str, int] = {}
    for v in per_q.values():
        cnt[v] = cnt.get(v, 0) + 1
    out = {"layer": layer, "system": system, "caliber": "snapshot",
            "gold_caliber": gold_caliber, "k": topk,
            "dataset": os.path.relpath(ds_path, HERE), "predictions": os.path.relpath(pr_path, HERE),
            "summary": summary,
            "denominator_tags": tags,
            "denominator_population_exempt": pops,
            "denominator_summary": {"classes": cnt, "tagged_metrics": len(tags),
                                    "n_questions": len(ds)},
            "denominator_issues": issues, "f10_ok": not issues,
            "rule_issues": rule_issues, "consistency_ok": not rule_issues,
            "confusion_disclosure_issues": conf_issues,
            "hits_truncation": trunc}
    return stamp_identity(out, layer, system, pr_path)


def parity(layer: str, official: Optional[str] = None,
           system: Optional[str] = None) -> Dict[str, Any]:
    """用既有 predictions 复算，与官方产物逐位比对；剔除运行期探针字段并显式列出。"""
    cfg = dict(LAYERS[layer])
    if not cfg.get("adapter"):
        return {"layer": layer, "parity": "adapter_missing",
                "detail": cfg.get("note") or "该层未接适配器，无法复算比对"}
    nested = None
    ov = (SYSTEM_ARTIFACTS.get(system) or {}).get(layer)
    if ov:
        cfg.update({"predictions": None, "official": None})
        cfg["predictions_resolved"] = ov["predictions"]
        cfg["official_resolved"] = ov["official"]
        nested = ov.get("official_nested")
    off_path = official or cfg.get("official_resolved") or _abs(cfg.get("official"))
    if not off_path or not os.path.exists(off_path):
        return {"layer": layer, "parity": "no_comparable_official_artifact",
                "detail": "该层产物是 collect 级汇总（含 provenance/运行期字段），不含独立 score summary，"
                          "故不参与逐位比对；判分字段已在 --all 里由本工具直接产出"}
    preds_path = cfg.get("predictions_resolved") or _abs(cfg["predictions"])
    got = run_layer(layer, preds_path, system=system or "hy")["summary"]
    off = load_json(off_path)
    if nested:
        off = off.get(nested) or off
    off_score = {k: v for k, v in off.items() if k not in ("provenance",)}
    dropped = []
    # 身份元数据不是分数：比对前摘掉（否则加了身份字段的产物会显示"分数变了"）
    for f in ("system", "layer", "campaign", "predictions_sha"):
        if f in off_score:
            dropped.append({"field": f, "reason": "身份元数据，不属于判分结果", "value": off_score.pop(f)})
    for path in RUNTIME_PROBE_FIELDS:
        node = off_score
        for p in path[:-1]:
            node = node.get(p) if isinstance(node, dict) else None
            if node is None:
                break
        if isinstance(node, dict) and path[-1] in node:
            dropped.append({"field": ".".join(path), "reason": "运行期探针（隔离库实测），非判分可推导",
                            "present_in_recompute": path[-1] in (node if isinstance(node, dict) else {})})
            node.pop(path[-1])
    ident = verify_identity(off, off_path, system, layer, preds_path)
    same = canon(got) == canon(off_score)
    diff_keys = [] if same else [
        k for k in sorted(set(got) | set(off_score))
        if canon(got.get(k)) != canon(off_score.get(k))]
    return {"layer": layer, "parity": "identical" if same else "DIFF",
            "official": cfg.get("official_resolved") or cfg.get("official"),
            "identity": ident, "dropped_runtime_probe": dropped,
            "diff_top_keys": diff_keys,
            "composite_recomputed": got.get("composite_equal_weight"),
            "composite_official": off_score.get("composite_equal_weight")}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="agimem 统一判分入口")
    ap.add_argument("--layer", choices=sorted(LAYERS))
    ap.add_argument("--system", default=None,
                    help="被评系统标签（rsrs / mem0 / hy）。不给则：产物自称 system 时只提示、不校验")
    ap.add_argument("--dataset", help="覆盖该层题库路径")
    ap.add_argument("--gold-caliber", default="textnorm_v1", choices=["textnorm_v1", "strict_id_v1"],
                    help="F9：默认 textnorm_v1；strict_id_v1 结果不可与官方分数并表")
    ap.add_argument("--k", type=int, default=5, help="top-k，默认 5（官方 k=5）")
    ap.add_argument("--allow-deep-k", action="store_true", help="允许 k>5；会打印 F10 警告")
    ap.add_argument("--no-write", action="store_true", help="不落盘（等价于不给 --out）")
    ap.add_argument("--no-identity", action="store_true",
                    help="不写产物身份字段（system/predictions_sha）——不推荐，会在 stderr 告警")
    ap.add_argument("--campaign", help="写入产物的 campaign 标签（可选）")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--predictions")
    ap.add_argument("--parity", action="store_true", help="与官方产物逐位比对")
    ap.add_argument("--official", help="比对基准产物路径（缺省取注册表里的 official）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out", help="把结果写入该 JSON")
    ap.add_argument("--check-artifact", help="对任意产物 JSON 跑 T105 两条机检判据（补数自洽 / 混淆披露）")
    ap.add_argument("--gen-identity-whitelist", action="store_true",
                    help="扫描既有判分产物，把未自证身份者登记进白名单（只登记不改产物）")
    ap.add_argument("--judge-arm", help="判官臂产物，做 F11 与 F13 校验")
    ap.add_argument("--ceiling", help="事实级 ceiling 产物，与判官臂算 F13 双向误差")
    args = ap.parse_args(argv)

    if args.k > 5 and not args.allow_deep_k:
        print(f"[F10 警告] k={args.k} > 5：深 k 会改变分母语义，"
              f"必须显式 --allow-deep-k；官方口径是 k=5", file=sys.stderr)
        return 2
    if args.k > 5:
        print(f"[F10 警告] k={args.k} > 5，分数不与官方 k=5 并列比较", file=sys.stderr)
    if args.gold_caliber == "strict_id_v1":
        print("[F9] gold_caliber=strict_id_v1：结果单独成表，不可与官方 textnorm_v1 分数并列比较",
              file=sys.stderr)
    warn = []
    if args.k != 5:
        warn.append(f"k={args.k}（官方 k=5）")
    if args.gold_caliber != "textnorm_v1":
        warn.append(f"gold_caliber={args.gold_caliber}（官方 textnorm_v1）")
    if args.gen_identity_whitelist:
        wl = gen_identity_whitelist()
        with open(WHITELIST, "w", encoding="utf-8") as f:
            json.dump(wl, f, ensure_ascii=False, indent=1)
        print(f"白名单已写入 {os.path.relpath(WHITELIST, HERE)}："
              f"存量 {wl['counts']['legacy']} 条 / 已自证 {wl['counts']['already_stamped']} 条")
        return 0
    if args.check_artifact:
        art = load_json(args.check_artifact)
        r1 = check_complementary(args.layer or "", art)
        r2 = check_confusion_disclosure(art, layer=args.layer or "")
        ident = verify_identity(art, args.check_artifact, args.system, args.layer, args.predictions)
        out = {"schema": "score-all/check-artifact/1", "artifact": args.check_artifact,
               "identity": ident,
               "rule_1_complementary": r1, "rule_2_confusion_disclosure": r2,
               "ok": not r1 and not r2 and ident["status"] != "mismatch"}
        print(json.dumps(out, ensure_ascii=False, indent=1))
        if ident["status"] == "mismatch":
            return 3          # 身份不符优先于其它违规
        return 0 if out["ok"] else 1
    result: Dict[str, Any] = {"schema": "score-all/3", "system": args.system or "hy",
                              "k": args.k, "gold_caliber": args.gold_caliber,
                              "comparability_warnings": warn, "layers": {}}
    if args.parity:
        targets_p = [args.layer] if args.layer else sorted(LAYERS)
        for L in targets_p:
            result["layers"][L] = parity(L, args.official if args.layer == L else None,
                                         args.system)
    else:
        targets = sorted(LAYERS) if args.all or not args.layer else [args.layer]
        for L in targets:
            result["layers"][L] = run_layer(L, args.predictions, args.dataset, args.k,
                                            args.system or "hy", args.gold_caliber)
            # 判官臂只喂给显式 --layer 指定的那一层：不同层的判官产物不可混用
            if args.judge_arm and args.layer == L and os.path.exists(args.judge_arm):
                arm = load_json(args.judge_arm)
                f11 = check_judge_params(arm)
                result["layers"][L]["f11_judge_errors"] = f11
                result["layers"][L]["f11_ok"] = not f11
                if args.ceiling and os.path.exists(args.ceiling):
                    ceil = load_json(args.ceiling)
                    retained = {r["qid"]: bool(r.get("fully_retained"))
                                for r in ceil.get("rows", []) if r.get("fully_retained") is not None}
                    hit = {r["qid"]: bool(r.get("hit@5")) for r in arm.get("rows", [])
                           if r.get("hit@5") is not None}
                    fp = sum(1 for q, h in hit.items() if h and retained.get(q) is False)
                    miss = sum(1 for q, h in hit.items() if not h and retained.get(q) is True)
                    correct = sum(1 for q, h in hit.items() if h and retained.get(q) is True)
                    incorrect = sum(1 for q, h in hit.items() if not h and retained.get(q) is not True)
                    result["layers"][L]["f13"] = f13_disclosure(fp, miss, correct, incorrect)

    if args.no_identity:
        print("[警告] --no-identity：产物将不带 system/predictions_sha，"
              "下次跨系统比对只能靠文件名——这正是已经出错三次的那类错误", file=sys.stderr)
        for r in result["layers"].values():
            for f in ("system", "layer", "campaign", "predictions_sha"):
                r.pop(f, None)
    if args.out and not args.no_write:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=1, sort_keys=True)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=1, sort_keys=True))
    else:
        for L, r in result["layers"].items():
            if "parity" in r:
                print(f"[{L}] 逐位比对：{r['parity']}" +
                      (f"（复算 {r['composite_recomputed']} vs 官方 {r['composite_official']}）"
                       if r.get("composite_recomputed") is not None else "") +
                      (f" 差异键={r['diff_top_keys']}" if r.get("diff_top_keys") else ""))
                idt = r.get("identity") or {}
                if idt.get("status") == "ok":
                    print(f"      身份自证 ok（system={idt['declared'].get('system')}）")
                elif idt.get("status") == "legacy":
                    print(f"      身份: 存量产物未自证身份（白名单已登记）——{idt.get('hint')}")
                elif idt.get("status") == "ok":
                    pass
                elif idt.get("status") == "unknown":
                    print(f"      身份: ⚠ {idt.get('hint')}")
                for i in idt.get("issues") or []:
                    print(f"      ✗ [身份不符] {i['detail']}")
                if r.get("parity") == "DIFF" and idt.get("status") != "mismatch":
                    print("      提示：若该官方产物属**另一个系统**（本仓 rsrs 与 mem0 产物同名同形态），"
                          "请用 --system mem0 或 --official <正确基准> 指定，不要据此判定溯源缺口")
                for d in r.get("dropped_runtime_probe") or []:
                    print(f"      剔除运行期探针 {d['field']}：{d['reason']}")
                continue
            if r.get("error"):
                print(f"[{L}] ✗ {r['error']}")
                continue
            s = r["summary"]
            print(f"[{L}] composite={s.get('composite_equal_weight')} "
                  f"分母={json.dumps(r.get('denominator_summary', {}).get('classes', {}), ensure_ascii=False)} "
                  f"F10={'ok' if r['f10_ok'] else '有错'}")
            for i in r["denominator_issues"]:
                print(f"      ! {i['type']}.{i['metric']} {i['kind']}：{i['detail']}")
            for i in r.get("rule_issues") or []:
                print(f"      ! [R1 表错] {i['detail']}")
            for i in r.get("confusion_disclosure_issues") or []:
                print(f"      ! [R2 披露不全] {i['path']}：{i['detail']}"
                      f"（可由混淆算出 {i['derived_from_confusion']}）")
            t = r.get("hits_truncation") or {}
            if t.get("warn"):
                print(f"      ! [R3 截断] {t['n_rows_over_k']} 行 hits > k={t['k']}：{t['note']}")
            if r.get("f13"):
                f = r["f13"]
                if f.get("dual_error_disclosure"):
                    print(f"      F13 双向误差（拒绝单值）：{f['report_as']} "
                          f"伪阳性率={f['fp_rate']:.3f} 漏判率={f['miss_rate']:.3f}")
                else:
                    print(f"      F13 允许单值：{f['single_value']} "
                          f"（伪阳性率={f['fp_rate']} 漏判率={f['miss_rate']}，未同时 >10%）")
    id_bad = [r for r in result["layers"].values()
              if (r.get("identity") or {}).get("status") == "mismatch"]
    if id_bad:
        return 3                      # 3 = 产物身份与命令行不符（不许静默按文件名出数）
    bad = [r for r in result["layers"].values()
           if r.get("parity") == "DIFF" or r.get("f10_ok") is False
           or r.get("consistency_ok") is False or (r.get("f11_ok") is False)]
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
