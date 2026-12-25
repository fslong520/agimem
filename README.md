# agimem

给记忆系统打分的自研评测套件，面向 AGI 的类人记忆能力测量：**主体层 search-only、零 LLM 判分**；独立的第一主指标 H1 端到端答题与判分走外部模型（非零 LLM，含生成/判次噪声）。

除 H1 外不接答题模型，只看「召回到了什么」；gold 由题目构造机械推导，比例类指标一律给 Wilson 95% CI。
全部语料为合成数据，只跑隔离库，不读写任何真实用户库。

*agimem is a benchmark for memory systems: search-only, LLM-free scoring for the mechanism layers on synthetic corpora with mechanically derived gold and isolated stores — M (machine) and H (human-like) reported separately, never as one score.*

## 为什么做 agimem

现有的记忆评测大多在量「召回率 / hit@k / 问答准确率」——这些数字回答的是「要找的那条记录有没有被翻出来」，却回答不了另一半：**记忆能不能让 agent 像人一样用它**。召回率高，不代表记忆能让 agent 像人一样灵活地思考、更新：被反复提起的事实会不会更牢、被推翻的旧结论会不会退场、每次改版后是不是认最新版、没记过的属性会不会被硬编、同事的转述会不会压过实测、该忘的东西有没有忘掉——这些差别在 hit@k 里全部看不见，却决定记忆在真实工作里是「资产」还是「噪音」。

agimem 因此把「类人记忆机制」拆成可机械判分的层（H 维），并把「能不能用」单列为工程维（M 维）。除了独立的第一主指标 H1 端到端（答题与判分走外部模型），它不接答题模型、不做 LLM 判分，只用召回到了什么说话；所有语料是合成数据，只跑隔离库，比例类指标给 Wilson 95% CI。分低就说分低：产品没做到的能力写「未做到」，不写「接近人类」。

## 两个维度并列，不给总分

| 维度 | 回答的问题 | 子层 |
|---|---|---|
| **M** 机器向（工程效能） | 能不能用：召回准不准、快不快、贵不贵 | M1 召回率 / M2 速度 / M3 token 用量 |
| **H** 类人向（类人记忆，主线） | 像不像人：会不会强化、衰减、纠错、遗忘 | H1–H9 |

**两维度分开报，禁止合成一个单分。** 理由不是洁癖：子层的 gold 空间（合成短 id / 真库 UUID / 对话文本）、
题型（命中 vs 答对）、判分层（search-only vs 端到端 LLM judge）三者都不同，横比无意义。
维度内可纵向比，跨维度不可横比。详见 [EVALUATION.md](EVALUATION.md)。

## 怎么读分（先看五条，再看表）

1. **两个维度不开总分**：M 机器向（M1 召回 / M2 速度 / M3 token 用量）与 H 类人向（H1–H9）分开报，跨维度不可横比（见 [EVALUATION.md](EVALUATION.md)）。
2. **第一主指标是 H1 端到端答对**（2026-11-25 起），独立于四档、不进类人总分；类人总分是「次级参考（类人机制诊断，非答对）」。H1 不是零 LLM，分数含生成与判次噪声。
3. **A 主 / B 披露两口径并列**：A 把「结构缺失」按机制不存在记 0；B 把结构缺失剔除、在共同可测子集上重归一。对外必须两口径同时给。
4. **null ≠ 0**：null 是没测（附原因码），0 是测过并确认机制不存在（附证据），不许互替。
5. **四档归属**：Core 进类人总分；Diagnostic 只作辅助；Augment 单列（人类弱项、机器补强）；Retire 是度量方法错误、不是能力。

## 层目录

| 维度 | 子层 | 测什么 | 高分意味着什么 | 产物 |
|---|---|---|---|---|
| M | M1 召回率 | hit@1/3/5/10/20、MRR | 候选池捞得回、排序靠前（hit@20 是检索上限，不是答对率） | [machine/results/machine-scorecard.json](machine/results/machine-scorecard.json) |
| M | M2 速度 | 召回延迟 p50/p95/p99、吞吐、冷启动 | 交互可用（越低越好） | 同上（`machine-scorecard.md` 有人读版） |
| M | M3 token 用量 | 召回返回正文/标题 token、注入成本 | 每题上下文成本低（越低越好） | 同上 |
| H | H1 通用基准（端到端） | LoCoMo conv-0 五类题的检索层（session-hit）与端到端答题判分 | 记忆**真的帮模型答对**（第一主指标，非零 LLM）；session-hit 高只说明「找得到段」，不等于答对 | [results/locomo-session-hit.json](results/locomo-session-hit.json)、[results/locomo-e2e.json](results/locomo-e2e.json) |
| H | H2 因果记忆 | 链追溯 / 干预预警 / 取代感知 / 负样本噪声（**1220 题**；旧 122 题为扩前口径） | 能沿关系找因果、认出被取代的旧结论、告警不乱喊 | [results/causal-isolated-panel.md](results/causal-isolated-panel.md) |
| H | H3 记忆动力学 | 重复强化 / 时间衰减 / 错误纠偏 | 倾向给较新那条、重复条目更容易被召回（优势也可能来自同会话插入顺序，不能读成「真认 created_at」） | [results/human-dimension-v2.json](results/human-dimension-v2.json)、[human_memory/README.md](human_memory/README.md) |
| H | H4 刁钻工作场景 | 抗干扰 / 同名异事 / 隐含约束 / 旧结论失效 / 跨时一致 / 证据优先 | 真实工作里「该选哪条、该信哪条」稳；T6 高=按证据等级排序（实测压过转述），T2/T4 的 hit@k 高不可当能力（主指标 hit@1） | [tricky/results/panel-real.md](tricky/results/panel-real.md) |
| H | H5 多语言 | 同一记忆 zh/en/ja/es 是否等价 | 多语言不偏科、跨语召回不掉太狠、合并不丢事实 | [i18n/results/i18n-score.json](i18n/results/i18n-score.json) |
| H | H6 分水岭（人 vs 数据库） | 前瞻 / 错误记忆 / 主动遗忘 / 来源监控 / 时间线 / 重构性 | 数据库天然做不到、人类天然做得到的六件事：会为将来留意图、不把没记过的当记得、真删得掉、知道话是谁说的、按时间线答、答到要旨而非背原句 | [humanlike2/results/h6-isolated.json](humanlike2/results/h6-isolated.json) |
| H | H7 跨跳与诚实 | 多跳链 / 混跳辨析 / 缺证据拒答 / 换说法仍认得 | 沿关系链兑现完整链条；该拒就拒（少幻觉）；换措辞/换实例仍认得原事实 | [h7/results/h7-isolated.json](h7/results/h7-isolated.json) |
| H | H8 生长与遗忘 | 一次观察泛化 / 陈化 / 不被淹没 / 认最新版 | 只见过一次就会用、老记忆不被新信息冲掉、改过后给出的「现在是什么」是新的 | [h8/results/h8-iso-panel.json](h8/results/h8-iso-panel.json) |
| H | H9 推理与元认知 | 处方 / 反事实 / 动态更新 / 摘要 / 探针 / 跨来源 | 能「用记忆推理」：同因泛化、记得反事实绑定、跟得住新版本、知道自己记得什么/该不该说、分得清证据来源 | [h9/results/h9-score.json](h9/results/h9-score.json) |

各层自带 `README.md`（见 `h7/`、`h8/`、`h9/`、`tricky/`、`humanlike2/`、`human_memory/`），
写明题型、gold 来源、判分口径与本轮实测数字。总口径与全部实测值见 [EVALUATION.md](EVALUATION.md)。

## 如何复现

每层都是「生成器 → 题库 → 判分器 → 自检」四件套，链路自洽，可离线跑完：

```bash
python3 <layer>/gen_*.py            # 确定性 seed 生成语料与题库
python3 <layer>/gen_*.py --verify   # 重新生成并与落盘逐字节比对（确定性证明）
python3 <layer>/score_*.py --verify-only   # gold 与语料重算对账
python3 <layer>/selftest_*.py       # perfect / adversarial / lexical 三臂对照
```

要拿真实系统的分，需把它导入**隔离库**再 recall。隔离三件套（缺一即污染真实库）：

```bash
# 1) 独立目录 + 2) 独立端口 + 3) 独立 super，且清掉所有继承的 RSRS_/ONEMEMORY_/RESPIRE_
env -u RSRS_DATA_DIR ... \
  RSRS_DATA_DIR=/tmp/agimem-iso \
  RSRS_RPC_PORT=16345 \
  RSRS_SUPER=<keygen 现场生成> \
  RSRS_NO_AUTOSYNC=1 RSRS_UPDATE_CHECK=0 RSRS_ENGINE=cpu \
  RSRS_M3_DIR=~/.rsrs/models/bge-m3 RSRS_FEEDBACK=0 RSRS_ABLATE=hot \
  rsrs import items.json --json
```

三个必须知道的坑：

1. **就绪判据用 `embedding_model=m3` 且 `state=ready`**，不要用 `retrieval_index.worker_active`——
   后者只表示常驻 worker 进程还活着，恒为 true，拿它判就绪会白等到超时。
2. **import 立即返回，不等于可召回**。索引实测三档（CPU 引擎）：**83.6s（278 节点）/ 112.7s（144 节点）/ 140.8s（192 节点）**（均为旧题集（扩前）语料节点数）。
   注意 278 节点反而最快——耗时更多取决于机器负载而非节点数，别按节点数外推。
   等多久以**实际到达 `state=ready`** 为准，各层产物都记了 `waited_s` 可对照。
3. **`import` 不写父子边**，要 `rsrs attach <child> --parent <parent>` 逐条补；
   不补的话所有依赖树结构的题（多跳、取代、增量编辑）都会失真。

判分只吃 JSONL 预测文件：`{"qid":"...","hits":[{"id":"...","score":...}]}`，
与题库按 `qid` join，id 匹配用前缀双向语义（与 CLI bench 一致）。

## 公开结果 · 旧题集（扩前）granite 口径（历史）

口径：granite-311m-r2 / 768 维（CLS）/ k10（采集 top_k=20、判分 topk=10）/ 2026-12 轮（H7 为 12-16 v4 轮，其余层 12-14 轮）；只列 mem0 的实测值，不合成跨层总分，各层不可横比。

> **2026-12-19 扩容注**：H2–H9 题集已扩至约 10×（新 n 见 [EVALUATION.md](EVALUATION.md) §三/§8.3）；下表 n 与实测分均为**旧题集（扩前）口径**，不得与下节 BM25 重跑横比。

| 层 | 指标 | 结果 |
|---|---|---|
| H4 | humanlike_score | .4886（n=132，95% CI .4273–.5455） |
| H6 | composite | .6319（n=141） |
| H9 | composite | .4618（n=96） |
| H7 | L3 abstain_recall（abstain precision） | .1875（1.0）；L1/L2 因无 parent 边未跑 |
| H7 | L4 hit@1 / hit@5 | .125 / .5833 |
| H8 | C1 hit@1 / hit@5 | .4375 / .6875 |
| H8 | C3 not_buried@1 / @5 | .875 / 1.0 |
| H8 | C4 edited_hit@1 / @5 | .3125 / 1.0；C2 因无 created_at 未跑 |
| H1 | 端到端答对 overall（grok 臂、单轮、n=199） | .2940（95% CI .2364–.3516） |

出处：H4/H6/H9/H8 及 H7 旧轮见 [results/agimem-k10-mem0-20261214.json](results/agimem-k10-mem0-20261214.json)；H7 当前 v4 见 [results/agimem-k10-mem0-h7v4-20261216.json](results/agimem-k10-mem0-h7v4-20261216.json)；H1 见 [EVALUATION.md](EVALUATION.md) §2.0。H7 L1/L2 因 mem0 无 parent 边未跑（null，非 0）；H8 C2 因 mem0 拒写显式时间戳（created_at）未跑。

## 扩容后重跑（2026-12-19，respire3.0 隔离实例、BM25 口径）

口径：respire3.0 隔离实例 HTTP `/recall` **纯 BM25**（非语义、非 granite），采集 top=10（H3 原生 limit=5）；abstain gate 默认开；各层/各臂开跑前重建空库；未碰 live 15179。runtime binary sha256 `332e959ab4b5cf74f099a5c3a1e3b2f167c786fd053c8398a01947ac51f82f15`。题集为扩容后 8 层 12,710 题与 G-R 1,120 题。**本节与上节 granite 口径不可横比。**

8 层汇总产物：[results/k10-gr-exp-summary-bm25-8layers-20261219.json](results/k10-gr-exp-summary-bm25-8layers-20261219.json)（各层 `results/k10-gr-exp-{h2..h9}.json`、`results/k10-gr-exp-score-{h2..h9}.json`；早 4 层汇总 [results/k10-gr-exp-summary-bm25-20261219.json](results/k10-gr-exp-summary-bm25-20261219.json)）。

| 层 | n | 主指标（BM25 口径） |
|---|---|---|
| H2 因果 | 1220 | chain_hit@10 .8926 / chain_hit@1 .2206 / chain_cov@10 .5994；intervention_acc .565 / false_alarm_rate .87 / supersession_acc .69 / negative_noise_rate .5917 |
| H3 记忆动力学 | 600（3 臂×200） | recency、correction `later_first` 均 1.0；repeat `repeated_first` .52 / `repeated_beats_single` .52 / `distractor_top1` .48 |
| H4 刁钻工作场景 | 1320 | humanlike_score .2980 [.2811,.3141]；T1 hit@k .8182 / T2 hit@1 .0545 / T3 hit@1 .7364 / T4 hit@1 .1136 / T5 hit@1 .0 / T6 evidence_first_acc .0 |
| H5 多语言 | 5760 | D1 .2719（lang_range .0208）；D2 cross .1035（同语对照 .9958）；D3 hit .9906 / identity .9167 |
| H6 六道分水岭 | 1410 | composite .6160；P1 1.0 / P2 lure 1.0、AUC .9984 / P3 forgotten_hit 0（target_gone 1.0、collateral .8708）/ P4 .6958 / P5 0 / P6 1.0 |
| H7 跨跳与诚实 | 800 | L1 hit@1 .225 / L2 acc .156 / L3 abstain P .9875、R .4938 / L4 hit@1 .442 |
| H8 生长与遗忘 | 640 | C1 hit@1 .294 / C2 hit@1 1.0 / C3 not_buried@1 .35 / C4 edited_hit@1 0 |
| H9 推理与元认知 | 960 | composite .5219；R1 0 / R2 .40 / R3 1.0 / R4 .98125 / R5 .75 / R6 0 |
| G-R（gate on，默认臂） | 1120 | 主 G1–G7：0/120、0/120、0/120、28/60、0/120、6/120、120/120†；伴生：0/20、23/40、0/20、0/20、0/40、0/40、20/20† |
| G-R（gate-off 诊断臂） | 1120 | 主 G1–G7：0/120、0/120、0/120、60/60、0/120、6/120、120/120†；伴生：20/20、39/40、0/20、0/20、0/40、0/40、20/20† |

- G-R 产物：[governance/results/gr-http-default-predictions.jsonl](governance/results/gr-http-default-predictions.jsonl) / [gr-http-default-score.json](governance/results/gr-http-default-score.json)、[gr-http-gateoff-predictions.jsonl](governance/results/gr-http-gateoff-predictions.jsonl) / [gr-http-gateoff-score.json](governance/results/gr-http-gateoff-score.json)；两臂完整表与未跑臂见 [governance/README.md](governance/README.md) §十二。
- † G7：本轮无淘汰动作，按判分口径应记 null；`collect_g.py` 统一写 `eviction_action: true`，故 score 记 120/120，不能读作能力。G5 0/120 是返回「据传」未标注的真实失败（`n_hits=1`，不是空返回假过）。
- 口径注：H6 `/import` 去重跳过 288/2780 条同文重复（imported 2492），P3 映射按 uuid→(title,content)（120 个目标标题在 10× 语料与他人撞名）；H3 `later_first=1.0` 系 import 带 tags、remember 无 tags 致 BM25 文档长度差（`created_at` 不进打分），非时间效应；H2 `/import` 不收 `superseded_by`，`supersession_acc` 仅由 gold 命中判定；H5 为 6 个独立空 store、`/remember` 写 2160 条不合并，BM25 下跨语 D2 .1035 偏低属词面口径预期。
- H5 的 D2「同语对照」字段为 `D2_control_overall_hit@10`；H4 的 T1 主指标为 `hit_at_k`（其余 T2–T5 为 `hit@1`、T6 为 `evidence_first_acc`）。
- G-R 全量臂（BM25 空库默认/gate-off、R1 语义空库、M1 mem0 空库、R3/R4 独立合成背景 679（`grsbg2001..2679`，17 个唯一域（16 个 40 题词域 + 1 个 39 题词域），与 `gr_tree`/`gold` 零交集）、L1 LLM 治理臂；2026-12-24 补语义三臂/6830 两臂/语义 6830 默认臂/消融两臂）见 [governance/README.md](governance/README.md) §十二–§十四；G-R 较早两版背景臂（真库采样版、`gr_facts` 同源版）均作废，真库版声明见 [WITHDRAWN-bg-realdata-20261220.md](governance/results/WITHDRAWN-bg-realdata-20261220.md)（原件已彻底删除、旧集未验证）；R3/R4 新背景各 194/1120 题空返回，已披露。

- 2026-12-21 G-R 子集与跨系统（`governance/README.md` §十三–§十四）：960 题（G1–G6）mem0+LLM 治理 主 119/120,119/120,120/120,40/60,120/120,22/120、伴生 15/20,40/40,18/20,15/20,40/40,22/40；mem0 暴力→mem0+LLM 治理 130→690/840（Δ+.667，p 1.01e-146），gate-off 暴力→L1 125→830/840（Δ+.839），默认+679 暴力→机械合规+679 218→328/840（Δ+.131，p 1.40e-06）；Memobase 960 全量 n=960（missing 0/failed 0）主 G1 119/120、G3 1/120、G5 11/120，伴 G2 1/40；96 题 14 臂表新增（2026-12-24 扩为 18 臂 + Neo4j 两行） LightRAG/LangMem/Cognee/Graphiti（主 G4 6/6、1/6、6/6、1/6；G6 1/12、8/12、2/12、1/12；Graphiti G5 11/12‡空过；episodes 变体除 G5 12/12‡全 0）；A-MEM 112 主/伴同 96 表、G7 16 行缺 eviction_action → null（不计分）；Memobase 112 主 G1 12/12、G7 11/12†（采集器/适配器对每行统一写 `eviction_action:true`（§六约定），G7 读数不作能力读数；Memobase 适配器未执行淘汰动作，同 §十二†）；mem0+respire 治理已补 G7 160 题并合并 1120 全量（n=1120、missing 0）：主 G1–G6 119/120,119/120,120/120,40/60,120/120,22/120、G7 120/120†；伴生 15/20,40/40,18/20,15/20,40/40,22/40、G7 14/20；G7 段 writes 32200、llm_calls 32360、llm_ms_avg 3172.3 ms、动作 sup 8477 / none 23723 / unv 0 / att 0、两段墙钟≈5.88 h（段1 derived）、elapsed_s 23150.7（含段1 推算）、两次死机丢弃的 /tmp 跑批统计未保留；产物 `gr-mem0-gov-{predictions,trace,run-stats,score}` + `gr-mem0-gov-g7-*` 段件 + `gr-subset960/112-mem0-gov-score.json`；数据集 `gr_subset96_noG7_evalset.jsonl`（96，`6c1faa78…93fe`）、`gr_subset112_evalset.jsonl`（112，`1c4d3b86…34ec5`）、`gr_subset960_noG7_evalset.jsonl`（960，`e3fa94f9…f2dc8`）；新产出 `gr-subset112-amem-*`、`gr-subset96-{lightrag,langmem,cognee,graphiti,graphiti-episodes}-*`、`gr-subset960-memobase-*`、`gr-mem0-gov-*`；成本/偏差与细归因见 §十三/§十四。

- 2026-12-24 G-R 全量补齐（`governance/README.md` §十二–§十四）：语义三臂主 G1–G7 为 0,23,0,54/60,120/120‡,7,120/120†（gate-off）、0,0,0,28/60,0,37,120/120†（679 默认）、120,50,120,0/60,0,0,120/120†（679 合规）；6830 两臂主 0,0,0,28/60,0,115,120/120†（默认）、120,50,120,0/60,0,0,76/120†（合规）；语义 6830 默认臂主 0,0,0,28/60,0,41,120/120†、伴 20/20,16/40,0/20,0/20,0/40,31/40,20/20†（2026-12-24 18:49 完成，semantic、6830 背景、binary `332e959a…`）；语义 6830 合规臂主 120,50,120,0/60,0,0,120/120†、伴 0/20,16/40,0/20,10/20,12/40,0/40,0/20（2026-12-25 12:12 完成；与 BM25 合规 6830 仅 G7 主 120 vs 76 差，其余主/伴逐格同）；960 消融两臂主 119,119,120,59,60,115（仅 supersede）、0,0,0,60,120,115（仅 unverified）；96 子集新增 HippoRAG、MemoryScope、MemU、MemOS 与 Graphiti Neo4j episodes/edges；未跑清单（H6/H2/H3/H5 语义、MemOS 图后端等）见 §十三末。

- 2026-12-24 现 runtime 重跑 G 层 112 题六臂（`governance/README.md` §9.8，产物 `governance/results/g-rerun-*` + `g-rerun-run-stats.json`）：六臂均 n=112、missing=0；相对旧 `g-*-score.json` 逐型仅差 3 题 4 格——R1 G5 伴 1/4（旧 0/4，`g5-c02` 新过）、R2 同格同题、R4 G7 主 11/12（旧 12/12，`g7-008`）、L1 G4 伴 1/2（旧 2/2，`g4-c01`），其余逐格同。主表/附录 A 以旧 12-19/20 数为主；臂间 binary 于当日 11:18 由 `c0c68d9a…` 替换为 `99385c6e…`，R1 用旧、R2/R3/R4 用新、L1 臂内两段各用其一，偏差见 run-stats。

- 96 子集新增 MemU（memu-py 1.5.1，官方 CRUD `create_memory_item`，inmemory+bruteforce，纯向量条目 top10，0 LLM，wall 583.7 s）与 MemOS（MemoryOS 2.0.33，`MemoryFactory` `general_text` 直调、未起 REST/Neo4j，`vector_db.search` 余弦 top10，0 LLM，wall 77.7 s）：两臂主/伴同——主 G1 0/12、G2 0/12、G3 0/12、G4 6/6、G5 0/12、G6 2/12；伴 G1 2/2、G2 3/4、G3 0/2、G4 0/2、G5 0/4、G6 3/4（n=96、missing=0）。MemOS `tree_text`+Neo4j 图臂未跑（未验证）。

### H 层语义口径 4 层（2026-12-24，respire3.0 语义口径）

口径：respire3.0 隔离实例 HTTP `/recall-semantic`（**semantic**，非 BM25）；top=10；abstain gate 默认开（min_cos 未覆盖，granite-311m-r2 默认 0.84）；嵌入 granite-311m-r2 768d @15180；runtime binary sha256 `332e959a…`（与上节 BM25 重跑同件）；各层开跑前重建空库，未碰 live 15179。产物：`results/k10-gr-exp-sem-{h4,h7,h8,h9}.json`（summary）、`results/k10-gr-exp-sem-{h4,h7,h8,h9}-predictions.jsonl`、`results/k10-gr-exp-sem-score-{h4,h7,h8,h9}.json`。**本节与上节 BM25 口径不可横比**；H6/H2/H3/H5 语义口径未跑（未验证）。

| 层 | n | 语义口径主指标（`k10-gr-exp-sem-score-*`） | BM25 同题（`k10-gr-exp-score-*`） |
|---|---|---|---|
| H4 刁钻工作场景 | 1320 | humanlike_score .3357 [.3173,.3539]；T1 hit@k .8182 / T2 hit@1 .0591 / T3 hit@1 .7364 / T4 hit@1 .3545 / T5 hit@1 .0 / T6 evidence_first_acc .0045 | .2980 [.2811,.3141]；T1 .8182 / T2 .0545 / T3 .7364 / T4 .1136 / T5 .0 / T6 .0 |
| H7 跨跳与诚实 | 800 | L1 hit@1 .0938 / hit@5 .3438；L2 acc .2625；L3 abstain P .9868、R .4688（P 分母 76）；L4 hit@1 .475 / hit@5 .6083 | L1 .225 / .4813；L2 .1562；L3 P .9875、R .4938；L4 .4417 / .6208 |
| H8 生长与遗忘 | 640 | C1 hit@1 .2938 / hit@5 .5125；C2 hit@1 1.0；C3 not_buried@1 .3875；C4 edited_hit@1 .1437 / hit@5 .7625 | C1 .2938 / .4938；C2 1.0；C3 .35；C4 0 / .3 |
| H9 推理与元认知 | 960 | composite .50208；R1 0 / R2 .35625 / R3 .9375 / R4 .96875 / R5 .75 / R6 0 | .521875；R1 0 / R2 .40 / R3 1.0 / R4 .98125 / R5 .75 / R6 0 |

- 全型 hit@k：H4 T1–T6 语义 .8182/.8273/.85/.8318/.6818/.8182（`per_type.<T>.hit_at_k`）；H4 主指标口径同 BM25 表（T1 hit@k，T2–T5 hit@1，T6 evidence_first_acc）。
- abstained（顶层 `collect.abstained`）：H4 149、H9 19、H7 65、H8 32。
- 偏差/读法：H4 T4 hit@1 .1136→.3545（+.2409）、T5 hit@k .0273→.6818（T5 hit@1 仍 0）、T6 evidence_first_acc 0→.0045；H7 L1 hit@1 .225→.0938（−.1312）、L2 acc .1562→.2625（+.1063）、L3 R .4938→.4688（−.0250，P 分母 80→76）；H8 C4 edited_hit@1 0→.1437、hit@5 .3→.7625，C1 hit@5 .4938→.5125；H9 composite .521875→.502083（−.019792），R2 .40→.35625、R3 1.0→.9375、R4 .98125→.96875。均为单轮点估计，未做显著性/跨 seed 检验（未验证）。
- H 层未跑（未验证）：H6、H2、H3、H5 语义口径；H 层语义仅上述 4 层。

### mem0 扩容基线（2026-12-20，granite 口径）

口径：mem0ai 2.2.1 + chroma + 本地 granite-311m-r2 ONNX（768 维 / CLS / L2）；`add(infer=False)`；嵌入文本按 F5 冻结模板（`标题:{title} 标签:{tags} 内容:{content[:400]}`）；采集 top_k=20、判分 topk 10；各层独立隔离库，未碰 live 15179。**本节与上节 BM25 口径及旧题集不可横比。**

| 层 | n | 主指标（mem0 口径） |
|---|---|---|
| H6 六道分水岭 | 1410 | composite **.6090**（P1–P6 全量） |
| H7 跨跳与诚实 | 480 | L3 abstain_recall **.40**（64/160）；L4 hit@1 **.1125**（27/240）/ hit@5 **.2958**（71/240）；L1/L2 未跑（mem0 无 parent 边） |
| H8 生长与遗忘 | 480 | C1 hit@1 **.2563**（41/160）；C3 not_buried@1 **.3188**（51/160）；C4 edited_hit@1 **.1063**（17/160）；C2 未跑（mem0 拒写显式 created_at） |
| H9 推理与元认知 | 960 | composite **.3792**（R1–R6 全量） |
| H4 刁钻工作场景 | 1320 | 未跑（mem0 无现役 runner，未验证） |

产物：`interop/mem0/out/{h6..h9}-gr-exp-mem0-predictions.jsonl`、`interop/mem0/out/{h6..h9}-gr-exp-mem0-run-stats.json`、`results/mem0-gr-exp-{h6..h9}-score.json`。H7 只跑 L3/L4，H8 只跑 C1/C3/C4，H6/H9 全量；数值逐格取自 `results/mem0-gr-exp-*-score.json`。

## 贡献与边界

- 全部语料合成、脱敏：无真人姓名、无真库 id、无凭据。产物只落合成 id。
- 出题铁律：真实工作场景（部署/发布/对接/交接/开会定口径），禁科幻与纯数学题面；gold 必须机械可推导。
- 比例类指标一律 Wilson 95% CI；n 小的档位如实标注区间宽度，不拿点估计当结论。
- 分低就说分低。产品没做到的能力，写「未做到」，不写「接近人类」。

## 许可

[MIT](LICENSE) © 2026 记忆跃动团队

本仓库以 MIT 许可公开；复用、修改与再分发请保留版权与许可声明。
