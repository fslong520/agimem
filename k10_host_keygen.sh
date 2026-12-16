#!/usr/bin/env bash
# agimem 召回口径 k10 重跑：为 5 个隔离库在 HOST 侧生成合法 session。
# 背景：沙箱内 keygen 被 `offline_keygen_handoff_unsupported: installed Runtime required` 拦死，
#       只有物理 host 终端的常驻 Runtime 能完成 host-managed keygen 交接。
# 用法：在 HOST 终端（不是沙箱会话）执行： bash /home/fslong/Documents/agimem/k10_host_keygen.sh
# 安全：每个 root 用独立 RSRS_DATA_DIR，绝不加 --force；不触碰主库 ~/.rsrs。

set -u
AGI=/home/fslong/Documents/agimem
ROOTS=(
  "h4:/tmp/agimem-h4-k10"
  "h6:/tmp/agimem-h6-k10"
  "h7:/tmp/agimem-h7-k10"
  "h8:/tmp/agimem-h8-k10/h8"
  "h9:/tmp/agimem-h9-k10"
)

echo "=== keygen 前：主库只读自检 ==="
rsrs --client-only recall "agimem keygen 自检" --titles --json | \
  python3 -c "import sys,json; d=json.load(sys.stdin); print('  main store:', d.get('status'), 'errors:', d.get('errors'))" 2>/dev/null || echo "  (主库自检命令失败，请人工确认)"

FAILED=0
for spec in "${ROOTS[@]}"; do
  name="${spec%%:*}"; dir="${spec#*:}"
  mkdir -p "$dir"
  echo "=== [$name] keygen -> $dir ==="
  OUT=$(RSRS_DATA_DIR="$dir" rsrs keygen --json 2>&1)
  echo "$OUT" | python3 -c "
import sys,json
raw=sys.stdin.read()
try:
    d=json.loads(raw)
    st=d.get('status'); errs=d.get('errors')
    print('  status:',st,'errors:',errs)
    if st!='ok': sys.exit(1)
except Exception as e:
    print('  RAW:',raw[:400]); sys.exit(1)
" || FAILED=$((FAILED+1))
done

echo "=== keygen 后：主库只读自检（应与前一致 status=ok）==="
rsrs --client-only recall "agimem keygen 自检" --titles --json | \
  python3 -c "import sys,json; d=json.load(sys.stdin); print('  main store:', d.get('status'), 'errors:', d.get('errors'))" 2>/dev/null || echo "  (主库自检命令失败，请人工确认)"

echo "=== 完成：失败 $FAILED / ${#ROOTS[@]} ==="
if [ "$FAILED" -eq 0 ]; then
  echo "5 个隔离库 session 就绪。回会话里告诉 lead，即可续跑 k10_collect.py 采集+判分。"
else
  echo "有失败项：把上面 status!=ok 的报错原文贴给 lead，切勿用 --force 重试。"
fi
