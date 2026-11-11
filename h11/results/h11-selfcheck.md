# H11 首跑自检报告（八红线逐条 + 首分 + 勘误）

## 题量实数
数据集 30 题（30 配对），主臂 30 次采集 + 对照臂 30 次采集 = **60 次采集**；语料 60 节点（v1×30 导入 + v2×30 `remember --supersedes --importance important` 真写边，v2_ok=30/30，local_total=60）。对照臂同题面同 v1、**v2 不写**（任务书点名，扣字面优势）。

## 三指标首分（分母=甲·可命中 has_gold）
| 指标 | 首分 | CI (Wilson 95% / bootstrap) | n |
|---|---|---|---|
| H11.a 主臂 fresh_hit@1（头榜落 v2） | **0.800** | [0.627, 0.905] | 24/30 |
| H11.a 对照臂 fact_hit@1（v2 未写，头榜落 v1） | **0.800** | [0.627, 0.905] | 24/30 |
| Δ = 主臂 − 对照臂（配对 bootstrap 2000，seed 20261112） | **+0.000** | [−0.167, +0.167] | 30 |
| H11.b 陈旧自称率（=1−字段暴露率，预注册口径） | **0.000** | [0, 0.114] | 0/30 |
| H11.b 读侧 supersession 字段暴露率（同源导出） | 1.000 | [0.886, 1.000] | 30/30 |
| 诊断 stale_crown（主臂头榜落旧条 v1） | 0.000 | [0, 0.114] | 0/30 |

读法：①版本共存零损失——主臂与对照臂同为 24/30，Δ 点估计 0，但 CI ±0.167（n=30），只宣称「未观测到损失」，不宣称等价；②两臂共有的 6 题 miss 是题面→事实召回本身的弱点，与版本无关（对照臂同失）；③旧条 30/30 带 `superseded_by` 读侧标记（`h11-field-probe.json` entry_keys 实证，非 NO_VERSION_FIELD 情形），故旧条不自称现行；④主臂头榜从未落旧条（rank_v1 样例=2）。

## 八红线自检（EVAL:665-674）
1. **题面词面错位** ✅：生成期断言——题面与全 60 节点共享 ≥6 字连续子串即 exit 1；另断言题面不含 v1/v2 值、不含标记词「以此为准」。证据：`gen_h11.py [sanity] PASS`（首跑即通过，题面模板按断言设计）。
2. **铁律生成期断言** ✅：场景白名单 + 标志词 + 禁题材词；改文断言（v1≠v2 正文、pct 不同、v2.supersedes 指对配对 v1、gold=[v2]）。违规 exit 1。证据：`sanity_checks` PASS 30 事实。
3. **gold 机械推导** ✅：gold=[v2] 由 role=v2 节点推导，无手工标注；`score_h11.py --verify-only` OK 30 题；`gen_h11.py --verify` tree/evalset 字节级 OK（两次命令输出在案）。
4. **产物只落合成 id** ✅：两 predictions 与 panel 落盘前 UUID_RE 检查，命中拒写（`collect_iso.py write_jsonl/main`）。
5. **真库禁 recall/show/forget** ✅：双臂三件套隔离（RSRS_DATA_DIR=/var/tmp/agimem-h11-iso/{main,control}、RSRS_RPC_PORT=16348 分时复用、RSRS_SUPER 由 keygen 现取并落盘 super.env 600）；真库零评测写入。
6. **不负重跑已绿门禁** ✅（如实披露两处代码缺陷）：`gen --verify`、`score --verify-only` 各一次通过；`selftest_h11` 首跑因断言写法 bug（`0.0 or 1` 把合法 0 判掉）FAIL，修**断言**（非判分逻辑）后 PASS，标签补丁后再复跑 PASS；`collect_iso` 首跑因 v2 缺 `--importance important`（association 双方须 important）30/30 失败，补旗标后重跑 PASS——两次失败均记录在案，非门禁重跑。
7. **失败写进未验证** ✅：①v2 索引就绪以 local_total==60 + state=ready + 8s 宽限推定，未用探针确认（护 F4 固定序列；ingest 时长以 h10 实测佐证）→ **未验证**；②首轮判分把字段暴露率误标为「陈旧自称率」→ 已按预注册口径重算（纯函数 rescore，predictions 未动），首打数值记入 panel `errata`；③首轮采集 v2 写入全失败的 stderr 空坑（错误在 stdout 信封）→ 已改为打 stdout 并落盘 super。
8. **F9 textnorm + 三分母 + 四档声明** ✅：gold=v2 文本 30 条互异（归一扩展 no-op，规则照用，gold_caliber=textnorm_v1）；分母声明 has_gold（甲·可命中，gold=v2，对照臂判据=v1 单版本召回）；四档=Core 候选（启用与权重归 task-15，本层未碰总分与 EVALUATION.md）。

## 工具链备注
同 h10：客户端用 1.0.19（`~/.rsrs/bin/rsrs.pre-dev22`，dev.1 keygen 被 legacy 迁移封）；数据根 `/var/tmp/agimem-h11-iso`（/tmp 为 symlink，`client-host/config.rs:91` 拒绝）。复现：`python3 gen_h11.py --verify && python3 score_h11.py --verify-only && python3 selftest_h11.py && python3 results/collect_iso.py`（双臂约 6-8 分钟）。
