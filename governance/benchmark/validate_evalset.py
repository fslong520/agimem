#!/usr/bin/env python3
"""validate_evalset.py — 题库 schema 校验 + F10 甲/乙/丙 逐行归类（T103）

用法：
    python3 validate_evalset.py                # 默认 G / GR 两层（本包只带这两层）
    python3 validate_evalset.py GR             # 指定层
    python3 validate_evalset.py --json         # 机器可读

校验内容（字段以 schema/evalset.schema.json 为准，该文件由真实文件反读得出）：
  1. 每行必备字段齐全；
  2. qid 唯一、非空；
  3. 每行能归入 F10 三类之一：has_gold / negative_control / full；
     **归不进去的行必须报出来并令退出码非 0**——这直接决定 score_all 能不能自动分分母；
  4. 有冻结审计（G 112(100/12)、GR 1120(1000/120)）的层，逐类计数必须与冻结值一致，不符即报错。

红线：只读题库，不修数据、不改判分。
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
SCHEMA = os.path.join(HERE, "schema", "evalset.schema.json")


def load_jsonl(path: str) -> List[Dict[str, Any]]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def dig(row: Dict[str, Any], dotted: str) -> Any:
    """按 'gold_expr.kind' 取值。"""
    cur: Any = row
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _match(row: Dict[str, Any], rule: Dict[str, Any]) -> bool:
    """rule 形如 {"gold_expr.kind": "no_answer"} 或 {"gold_expr.kind": "forget", "gold_expr.phase": "post"}；
    额外支持 "expect_empty": true。"""
    for k, want in rule.items():
        if k == "expect_empty":
            got = not (row.get("expect") or [])
        else:
            got = dig(row, k)
        if got != want:
            return False
    return True


def has_gold_rule_match(row: Dict[str, Any], rules: List[Any]) -> bool:
    for r in rules:
        if isinstance(r, str):
            if r == "expect_nonempty" and bool(row.get("expect")):
                return True
            if r == "gold_nonempty" and str(row.get("gold") or "").strip():
                return True
            if r == "gold_title_nonempty" and str(row.get("gold_title") or "").strip():
                return True
            if r == "family_nonempty" and bool(row.get("family")):
                return True
        elif isinstance(r, dict) and _match(row, r):
            return True
    return False


def classify(row: Dict[str, Any], spec: Dict[str, Any]) -> Tuple[str, str]:
    """返回 (class, reason)。class ∈ has_gold / negative_control / full / unclassifiable。"""
    if has_gold_rule_match(row, spec.get("has_gold_when") or []):
        return "has_gold", ""
    for r in spec.get("negative_control_when") or []:
        if _match(row, r):
            return "negative_control", ""
    # 丙·全量：仅在「该行既无 gold 也无负控标记，但该层的覆盖率类指标要用它」时手写进 spec.include_full
    if spec.get("include_full"):
        return "full", ""
    return "unclassifiable", "既无 gold（expect/gold/gold_title 皆空）也不匹配任何负控规则"


def validate_layer(layer: str, spec: Dict[str, Any], base: str,
                   path_override: Optional[str] = None) -> Dict[str, Any]:
    rel = spec.get("file")
    if not rel and not path_override:
        return {"layer": layer, "skipped": True, "reason": spec.get("notes", "无 jsonl 题库")}
    # 相对路径自适应：仓库根 schema 记的是 "governance/dataset/…"，本包位于
    # governance/benchmark/ 内，剥掉 "governance/" 前缀后以本目录为 base 解析。
    if rel.startswith("governance/"):
        rel = rel[len("governance/"):]
    path = path_override or os.path.join(base, rel)
    rel = os.path.relpath(path, base)
    res: Dict[str, Any] = {"layer": layer, "file": rel, "exists": os.path.exists(path)}
    if not res["exists"]:
        res.update({"ok": False, "errors": [f"文件不存在：{rel}"]})
        return res
    rows = load_jsonl(path)
    req = list(spec.get("required") or [])
    errors: List[str] = []
    seen: Dict[str, int] = {}
    counts: Dict[str, int] = {"has_gold": 0, "negative_control": 0, "full": 0, "unclassifiable": 0}
    uncls: List[Dict[str, Any]] = []
    for i, row in enumerate(rows, 1):
        qid = row.get("qid")
        if not qid:
            errors.append(f"第 {i} 行缺 qid")
            continue
        if qid in seen:
            errors.append(f"qid 重复：{qid}（第 {seen[qid]} 行与第 {i} 行）")
        seen[qid] = i
        for f in req:
            if f not in row or row[f] in (None, ""):
                errors.append(f"第 {i} 行（{qid}）缺必填字段 {f}")
        cls, why = classify(row, spec)
        counts[cls] += 1
        if cls == "unclassifiable":
            uncls.append({"qid": qid, "type": row.get("type"),
                          "gold_expr_kind": dig(row, "gold_expr.kind"),
                          "has_expect": bool(row.get("expect")), "reason": why})
    res.update({"ok": not errors and not uncls, "n": len(rows), "classes": counts,
                "errors": errors[:20], "n_errors": len(errors),
                "unclassifiable": uncls[:20], "n_unclassifiable": len(uncls),
                "duplicate_qids": len(rows) - len(seen)})
    frozen = spec.get("frozen_audit")
    res["path"] = rel
    if frozen:
        bad = {k: {"frozen": frozen[k], "got": counts[k]}
               for k in ("has_gold", "negative_control") if frozen.get(k) != counts[k]}
        if frozen.get("n_total") and frozen["n_total"] != len(rows):
            bad["n_total"] = {"frozen": frozen["n_total"], "got": len(rows)}
        res["frozen_audit"] = {"ok": not bad, "mismatch": bad,
                               "source": frozen.get("source")}
        if bad:
            res["ok"] = False
    return res


def main(argv: List[str]) -> int:
    as_json = "--json" in argv
    path_ov = None
    if "--path" in argv:
        path_ov = argv[argv.index("--path") + 1]
    drop = {"--path", path_ov} if path_ov else {"--path"}
    want = [a for a in argv if not a.startswith("-") and a not in drop]
    if not want:
        # 本包只随包携带 G / G-R 两层题库；其余层（H 系列）不在包内，默认不校验。
        want = ["G", "GR"]
    schema = json.load(open(SCHEMA, encoding="utf-8"))
    base = HERE
    out = []
    for layer, spec in schema["layers"].items():
        if want and layer not in want:
            continue
        r = validate_layer(layer, spec, base, path_ov if want and layer == want[0] else None)
        out.append(r)
        if as_json:
            continue
        if r.get("skipped"):
            print(f"[{layer}] 跳过：{r.get('reason')}")
            continue
        if not r.get("exists"):
            print(f"[{layer}] ✗ {r['errors'][0]}")
            continue
        c = r["classes"]
        flag = "✓" if r["ok"] else "✗"
        print(f"[{layer}] {flag} n={r['n']} 甲={c['has_gold']} 乙={c['negative_control']} "
              f"丙={c['full']} 未归类={c['unclassifiable']}")
        if r.get("frozen_audit"):
            fa = r["frozen_audit"]
            print(f"        冻结审计 {'一致' if fa['ok'] else '不一致：' + json.dumps(fa['mismatch'], ensure_ascii=False)}"
                  f"（{fa['source'].split('/')[-1]}）")
        for u in r["unclassifiable"]:
            print(f"        ! 未归类 {u['qid']} type={u['type']} kind={u['gold_expr_kind']}：{u['reason']}")
        for e in r["errors"][:5]:
            print(f"        ! {e}")
    if as_json:
        print(json.dumps({"schema": schema["version"], "layers": out}, ensure_ascii=False, indent=1))
    bad = [r for r in out if not r.get("skipped") and not r.get("ok")]
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
