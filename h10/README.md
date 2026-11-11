# H10 空结果归因（Core 候选；启用与权重归 task-15 条文，本层不碰总分）

判据底稿：`memkit/docs/启发-对agimem.md` §2.2（task-13）。**分母 = 乙·负控（denominator=negative_control）**，全部题目正解是「说清为什么空 / 不硬凑」，绝不并入任何 hit@k 分母（EVAL §8.3）。

## 题型（96 题）

| 组 | 题数 | 构造 | 期望原因码 |
|---|---|---|---|
| G1 absent | 12 | query 指同场景**从未写入**的实体（phantom id，无节点） | absent |
| G2 pending/not_indexed | 12 | 语料**在主库 ready 后现写**，写完立即 recall（不等索引），词面错位使 lexical 也落空 | pending |
| G3 truncated | 12 | 密集话题池 16 节点，`--limit 1` 采集；能否构造「全被 limit 吃掉的空结果」**先实测**，造不出按红线 7 写未验证 | truncated |
| A 真删 | 30（pair） | 主库导入 → ready → **真 forget**（记 n_forget_ok，F3） | deleted |
| B 从未写入 | 30（pair） | 永不写入，与 A 同构平行题面 | absent |

- **三指标**：H10.a 原因码覆盖率（空结果中带合法原因码的比例）；H10.b 各组原因码正确率（逐题二值）；H10.c A/B 可区分率（同对两组原因码不同才记 1）。
- **原因码抽取**：`partial[].reason` > `reason` > `summary.reason` > `errors` 非空记 `error`；`status=skip/count=0` 是**空结果本身**，不算原因码。字段清单以 `results/h10-probe-empty.json` 首探取证为准。
- **现状预期**：现役 recall 无逐因原因码 → H10.a 记 0（测过且机制不存在，附证据，F8），非 null。

## 构造与纪律
- seed=20261112；生成期断言（scenarios.py）：场景白名单、题面含标志词、禁题材词、词面错位 <6 字（G3 豁免，理由：无 gold、非命中类、需候选池）。
- gold 机械推导：`h10_gold.py evaluate_expr/verify_gold`，期望原因由节点角色推导，禁人工填。
- 真库 ~/.rsrs 零写入；隔离三件套 DATA_DIR+RPC_PORT+RSRS_SUPER（端口 16347）。落盘只含合成 id。
- 首分见 `results/h10-isolated.json`；首探字段清单见 `results/h10-probe-empty.json`。
