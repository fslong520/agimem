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
5. **四档归属**：Core 进类人总分；Diagnostic 只作辅助；Augment 单列（人类弱项、机器补强）；Retire 是度量方法错误、不是能力。H10/H11 题库已建但判据未定稿，挂 `null NOT_BUILT`，**未启用、不进分**。

## 层目录

| 维度 | 子层 | 测什么 | 高分意味着什么 | 产物 |
|---|---|---|---|---|
| M | M1 召回率 | hit@1/3/5/10/20、MRR | 候选池捞得回、排序靠前（hit@20 是检索上限，不是答对率） | [machine/results/machine-scorecard.json](machine/results/machine-scorecard.json) |
| M | M2 速度 | 召回延迟 p50/p95/p99、吞吐、冷启动 | 交互可用（越低越好） | 同上（`machine-scorecard.md` 有人读版） |
| M | M3 token 用量 | 召回返回正文/标题 token、注入成本 | 每题上下文成本低（越低越好） | 同上 |
| H | H1 通用基准（端到端） | LoCoMo conv-0 五类题的检索层（session-hit）与端到端答题判分 | 记忆**真的帮模型答对**（第一主指标，非零 LLM）；session-hit 高只说明「找得到段」，不等于答对 | [results/locomo-session-hit.json](results/locomo-session-hit.json)、[results/locomo-e2e.json](results/locomo-e2e.json) |
| H | H2 因果记忆 | 链追溯 / 干预预警 / 取代感知 / 负样本噪声（122 题） | 能沿关系找因果、认出被取代的旧结论、告警不乱喊 | [results/causal-isolated-panel.md](results/causal-isolated-panel.md) |
| H | H3 记忆动力学 | 重复强化 / 时间衰减 / 错误纠偏 | 倾向给较新那条、重复条目更容易被召回（优势也可能来自同会话插入顺序，不能读成「真认 created_at」） | [results/human-dimension-v2.json](results/human-dimension-v2.json)、[human_memory/README.md](human_memory/README.md) |
| H | H4 刁钻工作场景 | 抗干扰 / 同名异事 / 隐含约束 / 旧结论失效 / 跨时一致 / 证据优先 | 真实工作里「该选哪条、该信哪条」稳；T6 高=按证据等级排序（实测压过转述），T2/T4 的 hit@k 高不可当能力（主指标 hit@1） | [tricky/results/panel-real.md](tricky/results/panel-real.md) |
| H | H5 多语言 | 同一记忆 zh/en/ja/es 是否等价 | 多语言不偏科、跨语召回不掉太狠、合并不丢事实 | [i18n/results/i18n-score.json](i18n/results/i18n-score.json) |
| H | H6 分水岭（人 vs 数据库） | 前瞻 / 错误记忆 / 主动遗忘 / 来源监控 / 时间线 / 重构性 | 数据库天然做不到、人类天然做得到的六件事：会为将来留意图、不把没记过的当记得、真删得掉、知道话是谁说的、按时间线答、答到要旨而非背原句 | [humanlike2/results/h6-isolated.json](humanlike2/results/h6-isolated.json) |
| H | H7 跨跳与诚实 | 多跳链 / 混跳辨析 / 缺证据拒答 / 换说法仍认得 | 沿关系链兑现完整链条；该拒就拒（少幻觉）；换措辞/换实例仍认得原事实 | [h7/results/h7-isolated.json](h7/results/h7-isolated.json) |
| H | H8 生长与遗忘 | 一次观察泛化 / 陈化 / 不被淹没 / 认最新版 | 只见过一次就会用、老记忆不被新信息冲掉、改过后给出的「现在是什么」是新的 | [h8/results/h8-iso-panel.json](h8/results/h8-iso-panel.json) |
| H | H9 推理与元认知 | 处方 / 反事实 / 动态更新 / 摘要 / 探针 / 跨来源 | 能「用记忆推理」：同因泛化、记得反事实绑定、跟得住新版本、知道自己记得什么/该不该说、分得清证据来源 | [h9/results/h9-score.json](h9/results/h9-score.json) |
| H | H10/H11 | 空结果归因 / 记忆新鲜度 —— **未启用**（题库已建，判据未定稿，不进分） | 目前不参与评分 | —（见 [h10/README.md](h10/README.md)、[h11/README.md](h11/README.md)） |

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
2. **import 立即返回，不等于可召回**。索引实测三档（CPU 引擎）：**83.6s（278 节点）/ 112.7s（144 节点）/ 140.8s（192 节点）**。
   注意 278 节点反而最快——耗时更多取决于机器负载而非节点数，别按节点数外推。
   等多久以**实际到达 `state=ready`** 为准，各层产物都记了 `waited_s` 可对照。
3. **`import` 不写父子边**，要 `rsrs attach <child> --parent <parent>` 逐条补；
   不补的话所有依赖树结构的题（多跳、取代、增量编辑）都会失真。

判分只吃 JSONL 预测文件：`{"qid":"...","hits":[{"id":"...","score":...}]}`，
与题库按 `qid` join，id 匹配用前缀双向语义（与 CLI bench 一致）。

## 公开结果（mem0，当前口径）

口径：granite-311m-r2 / 768 维（CLS）/ k10（采集 top_k=20、判分 topk=10）/ 2026-12 轮（H7 为 12-16 v4 轮，其余层 12-14 轮）；只列 mem0 的实测值，不合成跨层总分，各层不可横比。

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

## 贡献与边界

- 全部语料合成、脱敏：无真人姓名、无真库 id、无凭据。产物只落合成 id。
- 出题铁律：真实工作场景（部署/发布/对接/交接/开会定口径），禁科幻与纯数学题面；gold 必须机械可推导。
- 比例类指标一律 Wilson 95% CI；n 小的档位如实标注区间宽度，不拿点估计当结论。
- 分低就说分低。产品没做到的能力，写「未做到」，不写「接近人类」。

## 许可

[MIT](LICENSE) © 2026 记忆跃动团队

本仓库以 MIT 许可公开；复用、修改与再分发请保留版权与许可声明。
