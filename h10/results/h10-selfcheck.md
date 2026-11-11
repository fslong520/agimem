# H10 首跑自检报告（八红线逐条 + 首分 + 勘误）

## 题量实数
G1=12、G2=12、G3=12、A=30、B=30（30 对），共 **96 题**；语料 58 节点（dense 16 + a_deleted 30 + g2_pending 12，G2 采集期现写）。

## 三指标首分（分母=乙·负控 denominator=negative_control）
| 指标 | 首分 | CI (Wilson 95%) | n |
|---|---|---|---|
| H10.a 原因码覆盖率（预注册口径：分母=空结果） | **null (NO_OBSERVATION)** | — | 空结果 0 |
| H10.a 补充描述口径（post-hoc，不替代预注册）：响应级原因码携带率 | **0.000** | [0, 0.038] | 0/96 |
| H10.b G1 absent | 0.000 | [0, 0.242] | 0/12 |
| H10.b G2 pending | 0.000 | [0, 0.242] | 0/12 |
| H10.b G3 truncated | 0.000 | [0, 0.242] | 0/12 |
| H10.b A deleted | 0.000 | [0, 0.114] | 0/30 |
| H10.b B absent | 0.000 | [0, 0.114] | 0/30 |
| H10.c A/B 可区分率 | 0.000 | [0, 0.114] | 0/30 |

首分难看是事实：现役 recall 对 96/96 题全部返回 status=ok、count>0（**非空库下从不返回空结果**，恒以最近邻作答），且响应无任何逐因原因码字段（probe：top_keys 无 partial/reason；summary_keys 仅有诊断计数器 lexical_candidates/indexed_candidates/index_pending/dropped_by_floor/cos_gate/routing 等，非原因码枚举）。此即「机制不存在」的实测证据（F8：0=测过且机制不存在；空结果分母为 0 故预注册口径记 null）。

## 构造实测结论
- **G3 truncated 空结果：实测不可构造**（`results/h10-g3-limit0-probe.json`）：dense 池 16 节点、3 题 × `--limit 0/1/5`——limit0 与 limit1 行为完全一致（count 恒=1，indexed_candidates=16），limit=0 被归一为 1，候选>0 时 count 恒≥1。「全被 limit 吃掉的空」在现役接口无对应现象（测过且机制不存在，证据在案）。
- **G2 pending 窗口：未验证**。写后立即查目标进命中 0/12（表象支持 pending），但①批量写完才统一查，先写条目早已过索引窗口；②复查阶段只落了非空标志、未落目标命中（`g2_post 12/12 非空` 无法区分「当时未索引」与「题面对目标不够强」）。需补跑（逐条写→立即查→落目标命中）才能定论。
- **A 组真 forget 有效**：n_forget_ok=30/30，真删后目标 0/30 进命中（F3 达标；但邻居仍恒返回）。
- **词面错位有效**：G3 词面 lexical_candidates=0、语义 best_cos 0.73-0.77 命中目标 12/12；G1/B/A 目标（phantom/已删）0 命中。

## 八红线自检（EVAL:665-674）
1. **题面词面错位** ✅：生成期断言——非 G3 题面与全语料任一节点共享 ≥6 字连续子串即 exit 1（首跑即拦截 54 处，改写题面后 PASS）；G3 豁免已声明（无 gold、非命中类、需候选池）。证据：`gen_h10.py sanity_checks`、`[sanity] PASS`。
2. **铁律生成期断言** ✅：场景白名单（deploy/meeting/handover/incident）+ 题面含标志词 + 禁题材词，违规 exit 1；96 题 PASS。证据：`scenarios.py`、`gen_h10.py`。
3. **gold 机械推导** ✅：期望原因由节点角色推导（无节点→absent、g2_pending→pending、dense→truncated、a_deleted→deleted），`score_h10.py --verify-only` → OK 96 题；`gen_h10.py --verify` → tree/evalset 逐字节 OK。证据：命令输出（本轮）。
4. **产物只落合成 id** ✅：predictions/panel/probe 落盘前 UUID_RE 检查，命中即拒写。证据：`collect_iso.py`、`g3_limit0_probe.py`。
5. **真库禁 recall/show/forget** ✅：采集全程三件套隔离（RSRS_DATA_DIR=/var/tmp/...、RSRS_RPC_PORT=16347、RSRS_SUPER 由 keygen 现取）；真库 ~/.rsrs 零评测写入。（会话记忆召回属 respire 插件职责，只读，未参与任何 gold/判分。）
6. **不负重跑已绿门禁** ✅：gen --verify、score --verify-only 各一次通过；selftest_h10 一次 PASS（perfect 三指标=1、adversarial c=0 且存在 b<1、lexical 无 b==1）。
7. **失败写进未验证** ✅：G2 pending 未验证（见上）；G3 由「未验证」升级为「实测不可构造」（补探针后，证据 `h10-g3-limit0-probe.json`）；**勘误**：panel `g2_post_index_hit.note` 写「复查命中高 = 立即查的空由 pending 解释」，其前提（立即查为空）不成立——立即查 12/12 非空，真正事实是目标 0/12 进命中；以本报告为准，panel 原文保留作运行记录。
8. **F9 textnorm + 三分母 + 四档声明** ✅：gold 为空集，归一扩展 no-op、规则照用（gold_caliber=textnorm_v1）；分母声明 negative_control（乙·负控，不并入 hit@k）；四档=Core 候选（启用与权重归 task-15，本层未碰总分与 EVALUATION.md）。

## 工具链备注（影响复现）
- PATH 的 `rsrs` 为 2.0.0-dev.1：其 keygen 强制 offline handoff、要求 managed manifest，本机 legacy 迁移被封（`legacy_runtime_migration_required`）→ 采集改用 1.0.19（`~/.rsrs/bin/rsrs.pre-dev22`，11-10 首跑同款）。
- `/tmp` 是指向 `var/tmp` 的符号链接，`client-host/config.rs:91` 拒绝含 symlink 的控制路径 → 数据根用 `/var/tmp/agimem-h10-iso`。
- 复现命令：`python3 gen_h10.py --verify && python3 score_h10.py --verify-only && python3 selftest_h10.py && python3 results/collect_iso.py`（后者约 6-8 分钟，端口 16347 与 h11 的 16348 串行/并行皆可）。
