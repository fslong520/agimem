#!/usr/bin/env python3
"""F19 四键入表门禁校验（EVALUATION.md §10.2 F19，2026-11-12 task-15 新增）。

用法:
    python3 tools/check_f19.py <result.json> [<result.json> ...]

判据:
  1. 每个 JSON 须含条目列表（对象的 entries/scores/rows/results 键，或文件本身是列表）。
  2. 每条条目必带非空四键: artifact_version / gold_caliber / denominator / applicable_scope。
     缺任一键 → 该条 unscored，不得入表 → 违规。
  3. 带同一 table 标识的条目四键必须逐键一致（四键任一不同禁同表横比）→ 不一致即违规。

退出码: 有违规 → 1；全部合规 → 0；用法错误/无输入 → 2。
照 EVALUATION.md §十一 红线 2 生成期断言家法: 违规退出码 1。
"""
import json
import sys

KEYS = ("artifact_version", "gold_caliber", "denominator", "applicable_scope")
ENTRY_LIST_KEYS = ("entries", "scores", "rows", "results")


def entries_of(doc):
    """返回 (entries, err)。err 为 None 表示结构可识别。"""
    if isinstance(doc, list):
        return doc, None
    if isinstance(doc, dict):
        for k in ENTRY_LIST_KEYS:
            if isinstance(doc.get(k), list):
                return doc[k], None
        return None, "找不到条目列表（键: %s）" % "/".join(ENTRY_LIST_KEYS)
    return None, "顶层既非对象也非列表"


def main(argv):
    if len(argv) < 2:
        sys.stderr.write("usage: check_f19.py <result.json> [...]\n")
        return 2
    violations = []
    for path in argv[1:]:
        try:
            with open(path, encoding="utf-8") as f:
                doc = json.load(f)
        except Exception as exc:  # 读不了的文件按违规处理，不静默放过
            violations.append("%s: 无法解析 JSON: %s" % (path, exc))
            continue
        entries, err = entries_of(doc)
        if err is not None:
            violations.append("%s: %s" % (path, err))
            continue
        table_sigs = {}
        for idx, entry in enumerate(entries):
            where = "%s#%d" % (path, idx)
            if not isinstance(entry, dict):
                violations.append("%s: 条目不是 JSON 对象" % where)
                continue
            label = entry.get("id") or entry.get("metric") or "?"
            missing = [k for k in KEYS if not str(entry.get(k, "")).strip()]
            if missing:
                violations.append(
                    "%s (id=%s): 缺键 %s → unscored，不得入表"
                    % (where, label, ", ".join(missing))
                )
            table = entry.get("table")
            if table:
                sig = tuple(str(entry.get(k, "")) for k in KEYS)
                if table in table_sigs and table_sigs[table] != sig:
                    violations.append(
                        "%s: table=%s 四键不一致（%s vs %s）→ 禁同表横比"
                        % (path, table, table_sigs[table], sig)
                    )
                table_sigs.setdefault(table, sig)
    if violations:
        for v in violations:
            print("[F19 VIOLATION] %s" % v)
        print("F19: FAIL（%d 处违规）" % len(violations))
        return 1
    print("F19: PASS（%d 个文件，四键齐且同表一致）" % (len(argv) - 1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
