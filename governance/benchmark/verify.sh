#!/usr/bin/env bash
# 一键自检：三条命令全过才 exit 0。
# 约束：不硬编码 /tmp（全程无临时文件）、不触碰 15179 记忆服务、不写本目录以外任何文件。
set -uo pipefail
cd "$(dirname "$0")" || exit 1
export PYTHONDONTWRITEBYTECODE=1   # 不留 __pycache__，跑完目录干净

fail=0

echo "== [1/3] score_g.py --verify-only（1120 题 gold 机械复算）"
python3 score_g.py --dataset dataset/gr_evalset.jsonl --tree data/gr_tree.json --verify-only
rc=$?
echo "exit=$rc"
[ "$rc" -eq 0 ] || fail=1

echo
echo "== [2/3] selftest_gr.py（生成/gold/判分全链路自检）"
out=$(python3 selftest_gr.py 2>&1)
rc=$?
printf '%s\n' "$out" | tail -n 6
nfail=$(printf '%s\n' "$out" | grep -c '\[FAIL\]' || true)
echo "FAIL 行数=$nfail"
echo "exit=$rc"
if [ "$rc" -ne 0 ] || [ "$nfail" -ne 0 ]; then fail=1; fi

echo
echo "== [3/3] validate_evalset.py（题库 schema + 甲/乙/丙归类 + 冻结审计）"
python3 validate_evalset.py
rc=$?
echo "exit=$rc"
[ "$rc" -eq 0 ] || fail=1

echo
if [ "$fail" -eq 0 ]; then
  echo "VERIFY: ALL PASS"
else
  echo "VERIFY: FAILED"
fi
exit "$fail"
