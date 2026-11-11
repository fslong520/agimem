# H11 记忆新鲜度（Core 候选；启用与权重归 task-15 条文，本层不碰总分）

判据底稿：`memkit/docs/启发-对agimem.md` §2.3（task-13）。**分母 = 甲·可命中（has_gold）**，gold=v2 条目；H11.b 无字段记 null 附 NO_VERSION_FIELD（F8）。

## 题量与臂（30 配对 × 2 臂 = 60 次采集）

| 臂 | 语料 | 判什么 |
|---|---|---|
| 主臂 | v1（import）+ v2（`remember --supersedes` **真写边**，EVAL:502 通道） | **H11.a** `fresh_hit@1`：头榜落 v2 的比例；诊断 `stale_crown`：头榜落 v1 |
| 对照臂（**v2 不写**，任务书点名必须有） | 仅 v1，同题面同语料 | 扣字面优势：单版本下「事实召回率」（top1 落 v1） |

- **Δ = 主臂 a − 对照臂 a**，逐对配对 bootstrap（2000 reps，seed 20261112）——负值越大＝版本共存越伤事实召回。
- **H11.b 陈旧自称率**：主臂写完 v2 后 `show` 旧条读侧键名，暴露 supersession 字段则记覆盖率，无字段记 **null 附 NO_VERSION_FIELD**（不记 0）。
- 与 H8 C4（编辑后排序）/ H9 R3（新旧头榜）分工：本层测**版本状态与回落**，三方互不进分母。

## 构造与纪律
- seed=20261112；**改文**：v1/v2 正文不同值（F9 同文=向量相同则不可区分）；题面不含 v1/v2 值、不含标记词「以此为准」、词面错位 <6 字（对全 60 节点断言）。
- gold 机械推导：`h11_gold.py`，gold=[v2] 由 role=v2 节点推导；`supersede` 链 verify 对账。
- 真库零写入；隔离三件套，端口 16348（主臂/对照臂同口分时，独立 DATA_DIR）。
- 首分见 `results/h11-isolated.json`。
