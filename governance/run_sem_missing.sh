#!/usr/bin/env bash
# run_sem_missing.sh — G-R 语义三臂跑批编排（工部尚书）。
# 用法：bash governance/run_sem_missing.sh smoke   # prep + 建 679 快照 + 每臂 2 题冒烟
#       bash governance/run_sem_missing.sh full     # 12 片并行 → merge → verify → prune → cleanup
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
PY=python3
R=governance/run_sem_missing.py
ARMS=(gateoff default-bg683 compliant-bg683)
SMOKE_QIDS="gr1-001,gr7-001"   # 1 轻题 + 1 重题（G7 201 条 writes），均在 shard0 切片内

smoke() {
  $PY $R prep || { echo SMOKE_PREP_FAIL; return 1; }
  $PY $R build-snapshot || { echo SMOKE_BUILDSNAP_FAIL; return 1; }
  for arm in "${ARMS[@]}"; do
    $PY $R run --arm "$arm" --shard 0 --qids "$SMOKE_QIDS" \
      || { echo "SMOKE_${arm}_FAIL"; return 1; }
  done
  echo "SMOKE_ALL_OK $(date -Is)"
}

full() {
  local pids=() fail=0 p
  for arm in "${ARMS[@]}"; do
    for i in 0 1 2 3; do
      $PY $R run --arm "$arm" --shard "$i" & pids+=($!)
    done
  done
  echo "LAUNCHED ${#pids[@]} shards $(date -Is)"
  for p in "${pids[@]}"; do wait "$p" || fail=1; done
  echo "SHARDS_DONE fail=$fail $(date -Is)"
  [ "$fail" -eq 0 ] || { echo SHARD_FAIL_保留现场; return 1; }
  for arm in "${ARMS[@]}"; do
    $PY $R merge --arm "$arm" || { echo "MERGE_${arm}_FAIL"; return 1; }
  done
  local vfail=0
  for arm in "${ARMS[@]}"; do
    $PY $R verify --arm "$arm" || vfail=1
  done
  echo "VERIFY_FAIL=$vfail"
  [ "$vfail" -eq 0 ] || { echo VERIFY_FAIL_保留现场; return 1; }
  $PY $R prune || return 1
  $PY $R cleanup || return 1
  echo "ALL_DONE $(date -Is)"
}

case "${1:-}" in
  smoke) smoke ;;
  full)  full ;;
  *) echo "usage: $0 smoke|full"; exit 2 ;;
esac
