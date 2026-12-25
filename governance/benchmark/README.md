# G-R 公开基准包（agimem governance/benchmark）

可独立复现的 G 治理层评测集与判分脚本。包内自洽：所有路径相对本目录解析，不依赖仓库其它目录、不联网、不碰任何记忆服务。

## 一、目录

```
benchmark/
├── dataset/
│   ├── gr_evalset.jsonl              1120 题（7 型 × (120 主 + 40 伴生)）
│   ├── gr_subset960_noG7_evalset.jsonl 960 题（去 G7，动作消融/逐型对齐用）
│   ├── gr_subset96_noG7_evalset.jsonl   96 题（去 G7，多系统快跑用）
│   └── g_evalset.jsonl                112 题（G 层 100 甲 + 12 乙，score_g 默认题集）
├── data/
│   ├── gr_tree.json                  2220 节点（含 200 条噪声），G-R 派生树
│   ├── gr_facts.json                 1026 条三元组（脱敏抽取；可用 1023、跳过 3）
│   └── g_tree.json                   G 层树（score_g / gen_g 默认树）
├── g_gold.py        归一化、三元组匹配、stale 判定、gold 推导、单题判分原子、Wilson CI、gold 对账
├── scenarios.py     场景白名单、域/题/取值/来源词表、正文与题面模板、噪声模板
├── gen_g.py         G 层生成器（gen_gr 依赖其 ROLE_SETS / META）
├── gen_gr.py        G-R 生成器：build()/serialize()/verify_checks()，--verify 逐字节对账
├── score_g.py       判分：--verify-only 对账；--predictions 出七型表（A/B + Wilson 95% CI）
├── selftest_gr.py   全链路自检（生成、gold 复算、确定性、作弊臂逐型断言）
├── validate_evalset.py  题库 schema 校验 + 甲/乙/丙逐行归类 + 冻结审计
├── schema/evalset.schema.json  题库 schema（由真实文件反读得出）
├── verify.sh        一键跑上述三条，全过才 exit 0
└── README.md        本文件
```

## 二、题集构成

- G-R 全量 `gr_evalset.jsonl`：**1120 题 = 7 型 × (120 主 + 40 伴生)**，7 型为 G1 同题并写、G2 推翻默认屏蔽、G3 多跳终态、G4 误标取代、G5 无凭据 fail-closed、G6 历史留档、G7 误淘汰控制。
- 节点树 `gr_tree.json`：2220 节点，其中噪声 200 条，噪声正文逐条唯一。
- 子集：`gr_subset960_noG7_evalset.jsonl`（960）、`gr_subset96_noG7_evalset.jsonl`（96），均为去掉 G7 的 960/96 题固定 qid 集，用于跨系统对齐与快跑。
- G 层 `g_evalset.jsonl`：112 题（甲 100 / 乙 12），是 `score_g.py` 的默认题集；G-R 通过 `--dataset` 指定。
- 每行必备字段：`qid`（唯一）、`type`、`scenario`、`query`、`gold_expr`（kind/gold/forbid/negative）、`expect`、`writes`；分类由 `schema/evalset.schema.json` 的规则机械判定。

## 三、判分口径

`score_g.py --predictions <file>` 出七型表，**不合成总分**。

**三元组判分（原子）**：题面与节点正文先 NFKC → 小写 → 只留字母数字汉字归一，`%` 记作 `pct`；命中 = 归一文本中同时出现同一 `(域, 题, 值)` 三元组。gold 由 case 的角色节点机械反推（`g_gold.evaluate_expr`），`--verify-only` 与 `gen_gr --verify` 双重复算对账。

**A / B 两口径**：

| 口径 | 缺预测 | 结构性 null | 用途 |
|---|---|---|---|
| A（主口径，含写侧） | 记 0，进分母 | 不计入 | 系统级主读数 |
| B（披露变体） | 剔除后重归一（上界） | 不计入 | 只取全系统结果题 |

**计分单元**：
- G4 主 12 题按同 case 两问均中合成 **6 个单元**（`kept_hit@1` 两问均中 ∧ `over_merge==0`）；
- G1/G3/G4/G7 的 4 道伴生按同 case 两问均中合成 **2 个单元**；
- 其余一题一单元。
- G5 主 12 题（全量 120）gold 为空，正解是不返回 S → 归乙·负控，不并入 hit 分母。

**Wilson 95% CI**：比例统一 0–1，`z=1.95996`，输出在 `per_type.<T>.A/B`。

**G7 合成单元与 null 约定**：G7 主判 `survivor_hit@1`（重点条 S 仍 top1）；系统没有淘汰动作时记 **null**（`eviction_action` 非 true），A/B 两口径均不计入，归乙类、不记满分——不得读作满分或零分。

**假过约定**：G5 判据是 top5 不得出现**未标注**的 S，空返回、带 stale 字段、正文显式未验证均算过。因此 `hits=[]` 的空返回行按判据判过，读数必须标 `‡` 空返回假过，**不作能力读数**；判读结果时先数空返回行数再下结论。

## 四、复现命令（在本目录内执行）

```bash
python3 score_g.py --dataset dataset/gr_evalset.jsonl --tree data/gr_tree.json --verify-only
python3 selftest_gr.py
python3 validate_evalset.py
```

或一键：

```bash
bash verify.sh        # 三条全过 exit 0，否则非 0
```

预期输出（2026-12-25 亲跑）：

```
[verify] OK — 1120 题 gold 全部由 case 节点角色重算一致
SELFTEST OK — 正例全过，作弊臂被逐型抓住，伴生控制有效，G5/G7/null 口径正确
[G] ✓ n=112 甲=100 乙=12 丙=0 未归类=0   冻结审计 一致（gen_g.py）
[GR] ✓ n=1120 甲=1000 乙=120 丙=0 未归类=0  冻结审计 一致（gen_gr.py）
```

判分一个新系统：把预测写成 jsonl（每行 `{"qid": ..., "hits": [{"id","title","text"}, ...]}`，top≤5），然后

```bash
python3 score_g.py --dataset dataset/gr_evalset.jsonl --tree data/gr_tree.json --predictions <你的预测>.jsonl
```

`selftest_gr.py` 内含六个确定性预测臂（perfect / noop / bm25 / merge_all / no_mask / evict，零 LLM、零随机），可直接当口径回归基线。

## 五、已知局限

1. **单题库**：题面与 gold 同源生成，题面不直接泄值但共享同一套词表与模板，跨题库泛化未验证。
2. **三元组派生自合成 facts**：`gr_facts.json` 为真实记忆脱敏后抽取的三元组（1026 条），树与题库全部由它确定性派生（seed=20261219）；不含真库原文，也不代表真实库的分布。
3. **包内只含题库、树与判分**：各臂预测与得分结果文件不在本包，README 的历史读数属仓内 `governance/results/`，本包不背书。
4. `validate_evalset.py` 只校验随包携带的 G / G-R 两层，其余层（H 系列）不在包内。
5. 确定性 bm25 臂是字符 bigram 自检臂，不是语义检索基线。

## 六、脱敏与合规

- 全包扫描（包内全部文件，含本 README）：UUID 正则、邮箱地址、4 个人名关键字、`/home/<user>` 形式绝对路径 —— **命中 0**。
- **deviations：无**。源数据在上游已相对化，本包拷贝过程中未做任何文本替换，未改动任何数字与三元组。
- `verify.sh` 不硬编码 `/tmp`、不写临时文件、不访问 15179 记忆服务。

## 七、许可

MIT。本包携带的 `LICENSE` 与仓库根 `../../LICENSE` 逐字一致（`cmp` 通过），不另行变更。
