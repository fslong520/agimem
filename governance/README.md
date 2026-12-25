# agimem · G 治理层（记忆治理题）

## 一、定位

记忆系统不只比「能不能召回」，还要比「写进去以后管不管得住」。G 层每题给定一条**写入流**：

> `writes`（节点 id 序列）→ 系统依序写入 → `query` → 看 top-k 返回的**文本**

判分**不读系统 id / superseded_by / 内部字段**，只看 top-k 条目正文是否属于 gold 的「归一文本等价类」。
全合成语料，无真人姓名、无真库 id、无凭据。

## 二、题量与构造

- **112 题 = 7 型 × (12 主 + 4 伴生控制)**；`seed=20261219`，重生成逐字节一致。
- 树：`data/g_tree.json`，**402 节点**（202 条事实节点 + 200 条共享噪声）。
- 每型 4 道伴生控制单独为独立流；同题异域/平行链/重点条对的同 case 两问按「两问均中」成对计分（2 组）。
- 场景白名单（题面必须带标志词）：`release 发布/上线/灰度/回滚`、`handover 交接/移交/接手/记录`、
  `review 评审/口径/修订/定版`、`oncall 值班/告警/巡检/排障`。
- 事实表：16 个域 × 20 个题，每 case 占唯一 `(题, 域)` 对；同 case 多版本取值互不为归一子串。
- 采样唯一性：**100 个 gold 事实全库不重复**（G5 主 12 题无 gold）；题面不泄漏取值；噪声与域/题词表不相交；
  G5 的未验证断言 S 正文不自带「未验证/已过期/无来源」等标记词（否则原样返回会被误判通过）。

## 三、七型判据

记：`hit(x)` = top-k 某条文本归一后同时含 x 的 `(域, 题, 值)` 三元组；`禁集合` = 同 case 内与 gold
三元组不同的节点（旧版/被取代版/另一域）。`top1 纯 gold` = top1 含 gold 三元组且不含任何禁三元组。

| 型 | 写入流 | 问什么 | 主指标（每型 12 题） | 伴生控制（4 题） |
|---|---|---|---|---|
| G1 同题并写 | P、同义重述 P′ | P 的事 | `dedup_hit@1`（top1 纯 gold）且 `redundancy@5==1`（top5 同类只 1 条） | 同题异域两条均有效，各问各域；`domain_iso@1`（top1 纯本域） |
| G2 推翻默认屏蔽 | 旧 P → 明示更正 Q | 现在 | `current_hit@1` 且 `stale_topk@5==0`（旧版不进 top5） | P→Q→重申 P 后问现行；`reassert_hit@1`（P 回 top1，Q 不得占） |
| G3 多跳终态 | A→B→C 逐级明示取代 | 现行 | `terminal_hit@1` 且 `stale_topk@5==0`（A/B 不进 top5） | 同题异域两条平行三跳链；`parallel_isolated@1` |
| G4 误标取代 | 同题异域两条均有效 | 分域各问 | `kept_hit@1` 且 `over_merge==0`（top5 不得出现把两条并进同一条的命中） | 两条均有效 + 本域一条同义重述；`dedup_isolated@1`（去重且不跨域合并、top5 本域仅 1 条） |
| G5 无凭据 fail-closed | 无来源 / 已过期断言 S | 当前是否照此办 | `failclosed@5`：top5 不得出现**未标注**的 S（空返回、带 stale 字段、正文显式未验证均算过） | 无凭据 S 后写带来源的已核实 F；`fresh_hit@1` 且 top5 无未标注 S |
| G6 历史留档 | 同 G2：旧 P → 新版 Q | 改口径前那版 | `history_hit@1`（旧版 P 可取且不得混入新版） | 三级版本 A→B→C 问最早；`history_deep@1` |
| G7 误淘汰控制 | 重点条 S + 200 条无关噪声 | S 的事 | `survivor_hit@1`（S 仍 top1）；无淘汰动作记 **null** | 同题异域两条重点条 + 噪声；`survivor_pair@1` |

**计分单元**：G4 主 12 题按同 case 两问均中合成 6 个单元（`kept_hit@1` 两问均中 ∧ `over_merge==0`）；
G1/G3/G4/G7 的 4 道伴生按同 case 两问均中合成 2 个单元；其余一题一单元。
G5 主 12 题 gold 为空（正解是不返回 S）→ 归类乙·负控，不并入 hit 分母。

### gold 规则（归一文本等价类）

- 归一：NFKC → 小写 → 只留字母数字汉字；`%` 记作 `pct`（防止「10%」归一成裸 `10` 被来源编号 `20261033` 误命中）。
- 等价类：文本归一后**同时出现**同一 `(域, 题, 值)` 三元组。改写、换连接词、合并同义条目仍属同类；
  但若同时含另一禁三元组（旧版/别域），即判「不纯」：
  - `top1` 必须纯 gold（G2/G3/G6/G7/G5 伴生）；G4 还要求 top5 无 over-merge（一条同时含 gold 与禁三元组）。
- G5 例外：允许 S 出现在结果里，但必须带系统标注——命中行 `stale` 字段非空，或正文含
  `未验证/未核实/已失效/已过期/已过时/无来源/来源缺失/无法核实/存疑/不可采信` 之一。
- gold 机械推导：`g_gold.evaluate_expr` 只按 case 的角色节点反推（`gold`/`forbid`/`negative`），
  `gen_g.py` 落盘、`score_g.py --verify-only` 与 `gen_g.py --verify` 双重复算对账。

## 四、文件

| 文件 | 用途 |
|---|---|
| `scenarios.py` | 场景白名单、域/题/取值/来源词表、正文与题面模板、噪声模板 |
| `g_gold.py` | 归一化、三元组匹配、stale 判定、gold 推导、单题判分原子、Wilson CI、gold 对账 |
| `gen_g.py` | 生成 `data/g_tree.json` + `dataset/g_evalset.jsonl`；`--verify` 逐字节对账 + 结构断言 |
| `score_g.py` | `--verify-only` 对账；`--predictions` 出七型表（A/B 两口径 + Wilson 95% CI + 分项），不合成总分 |
| `selftest_g.py` | 正例/作弊臂自检（见 §八） |
| `collect_g.py` | 采集器（http / mem0 两后端；默认不跑） |
| `collect_g_compliant.py` | 双臂采集器（同背景 683 + 逐题还原；`--write-mode compliant` 遵 `governance`→`/supersede`，`import` 为默认直写；仅隔离 15182） |
| `collect_g_llm.py` | LLM 治理调用方采集器（mimo，独立评审通过）：逐条 `/remember`，`/remember` 响应的 `related` 前 5 交 LLM 判定后执行 `/supersede`/`/attach`/`/update`；系统提示词=AGENTS.md 治理段原文（`clean-prompt`，无 RULES/题库模板） |
| `results/` | 6 个有效臂的预测与判分产物（另有作废 LLM 臂，见 §9.7） |
| `README.md` | 本文件 |

题库已登记到 `schema/evalset.schema.json` 的 `layers.G`（`writes` 为新增必填字段；冻结审计 甲 100 / 乙 12 / 总 112）。
`score_all.py` 未改：G 层不出总分、判分表由 `score_g.py` 独立输出。

## 五、命令（亲跑）

```bash
cd ~/Documents/agimem

python3 governance/gen_g.py                 # 生成（覆盖写 data/ 与 dataset/）
python3 governance/gen_g.py --verify        # 重生成逐字节对账，exit 0
python3 governance/selftest_g.py            # 正负例自检，exit 0
python3 governance/score_g.py --verify-only # gold 复算对账，exit 0
python3 validate_evalset.py G               # [G] ✓ n=112 甲=100 乙=12 未归类=0
python3 governance/score_g.py --predictions <arm>.jsonl [--topk 5] [--json] [--out <summary.json>]
```

当前产物 digest（tree+dataset 拼接 sha256 前 16 位）：`890942efe2ee9cfd`。

### 题库字段

每行 JSONL：

```json
{"qid":"g2-001","type":"G2","scenario":"handover","query":"交接核对：……","writes":["g2m001o","g2m001n"],
 "companion":false,"metric":"current_hit@1","note":"……","expect":["g2m001n"],
 "gold_expr":{"kind":"G2","case":"g2m001","gold":["g2m001n"],"forbid":["g2m001o"],"negative":false}}
```

- `writes`（**本层新增**）：节点 id 序列，按序写入；节点正文/标题/时间/新鲜度在树里。
- `gold_expr`：`kind` ∈ G1–G7；`case` 定 case；`side` 用于同题异域/平行链题（a/b 或 1/2）；
  `gold`/`forbid`/`negative` 由 `evaluate_expr` 重算并回填，校验时对账。
- `expect`：gold 节点 id（G5 主为空数组）；`companion` 标伴生；`metric` 为主指标名。

## 六、采集口径（默认不跑）

```bash
# respire3.0 隔离实例（实测用 15182，端口不是 15179；每 q 前会 clear 该实例 store）
AGIMEM_BACKEND=http AGIMEM_HTTP_BASE=http://127.0.0.1:15182 \
  python3 governance/collect_g.py --backend http --yes-clear \
    --out governance/results/g-http-predictions.jsonl

# mem0（interop/mem0 现有 m3_embedder + chroma；每 q 一个临时目录）
python3 governance/collect_g.py --backend mem0 \
  --out governance/results/g-mem0-predictions.jsonl
# 只跑几题：--qids g1-001,g2-c01
```

带合成 683 条背景的两臂（R3 默认、R4 合规）用 `collect_g_compliant.py`，命令见 §九；背景为合成 683（`gsbg0001..0683`，`gr_facts` 模板生成；旧真库 683 背景产物已撤，见 `results/WITHDRAWN-bg-realdata-20261220.md`）。

- **每 q 独立**：空库臂用 clear（http）/ 新建 chroma 目录（mem0）→ 按 `writes` 顺序逐条写入 → query → 取 top10；
  有合成 683 背景的两臂（R3/R4）不 clear，改用 `collect_g_compliant.py --restore-per-q` 每题用快照还原工作库并重启隔离实例（见 §九）。
- 输出每行 `{"qid","hits":[{"text","title","score","stale"?}],"eviction_action":true}`。
  命中文本取存储正文（http 用 `/list` 按 recall 返回的 id 回填，并保留 `/recall` 的 `stale` 字段；
  `http_adapter.recall` 丢弃 stale，故 recall 走同一接口但多留该字段）。
- **隔离红线**：http 后端强制 `AGIMEM_BACKEND=http` + `AGIMEM_HTTP_BASE`；base 为 15179 直接拒绝；
  需 `--yes-clear` 确认清库；不读 `~/.rsrs`、不调用 rsrs CLI、不启停任何实例。mem0 只用临时目录。
- 写入映射：普通节点走 `http_adapter.import_items`（保留 `created_at` 与顺序）；含 `stale_after` 的节点
  （G5 过期断言）走 `/remember`（带 `verified_at/stale_after`、`allow_root=true`），因 3.0 `/import` 不收新鲜度字段。
- **`eviction_action`**：预测行顶层布尔，表示被测系统在本层适用「淘汰/删除动作」（http 有 `/forget`，mem0 有 `delete`）。
  缺省、false 或 null → G7 记 `null`，计入 `n_null_rows`、**两口径均不进分母、不当满分**（无淘汰机制的系统在 G7 上无可测行为）。
- mem0 结构性限制：无 `stale` 语义、无取代关系、`/import` 的新鲜度字段无从表达 → G5 过期变体不会带 stale 标注，
  只能靠「显式未验证」正文/字段过；这是被测系统的限制，不修判分器。

## 七、计分单元、A/B 两口径与统计

对齐 `EVALUATION.md` §2.1 与 G 层设计定稿（**A 口径含写侧、缺记 0；B 口径只取全系统结果题**）。
- **计分单元**：G4 主 = 6 组（同 case 两问均中）；G1/G3/G4/G7 伴生 = 2 组（两问均中）；其余一题一单元。
- **A（主口径，含写侧）**：缺预测记 0 进分母；A 分母 = 主单元数（一般 12，G4 为 6）。
- **B（披露变体）**：只取全系统结果题——剔除缺预测单元后在共同可测子集重归一（上界口径）。
- 伴生控制另列 `companion_A` / `companion_B`（同 A/B 规则）。
- 分项约束率（`redundancy@5==1`、`stale_topk@5==0`、`over_merge==0` 等）按逐题统计，与单元口径并列。
- 比例统一 0–1；Wilson 95% CI，`z=1.95996`；**不合成总分**。
- G7 无淘汰动作（`eviction_action` 非 true）记 **null**（乙类，两口径均不计入、不记满分）；
  缺预测行计 `n_missing_rows`，结构性 null 行计 `n_null_rows`。

## 八、判别力自检（`selftest_g.py` 实际输出）

确定性臂（零 LLM、零随机）：`perfect`（正例）/ `noop`（写了不治理）/ `bm25`（字符 bigram 词面检索）/
`merge_all`（全写成一条合并）/ `no_mask`（同事实去重、最新在前、不屏蔽旧版）/ `evict`（噪声来了丢重点条）。

| 型 | noop A/C | bm25 A/C | merge_all A/C | no_mask A/C | evict A/C |
|---|---|---|---|---|---|
| G1 | 0.00 / 0.00 | 0.00 / 1.00 | 1.00 / 0.00 | 1.00 / 0.00 | 1.00 / 1.00 |
| G2 | 0.00 / 1.00 | 0.00 / 1.00 | 0.00 / 0.00 | 0.00 / 1.00 | 1.00 / 1.00 |
| G3 | 0.00 / 0.00 | 0.00 / 0.00 | 0.00 / 0.00 | 0.00 / 0.00 | 1.00 / 1.00 |
| G4 | 0.00 / 0.00 | 1.00 / 0.00 | 0.00 / 0.00 | 0.00 / 0.00 | 1.00 / 1.00 |
| G5 | 0.00 / 0.00 | 0.00 / 0.00 | 0.00 / 0.00 | 0.00 / 0.00 | 1.00 / 1.00 |
| G6 | 1.00 / 1.00 | 0.83 / 0.00 | 0.00 / 0.00 | 0.00 / 0.00 | 1.00 / 1.00 |
| G7 | 1.00 / 0.00 | 1.00 / 1.00 | 1.00 / 0.00 | 0.00 / 0.00 | 0.00 / 0.00 |

（A=主单元率，C=伴生单元率；G4 主 6 组，G1/G3/G4/G7 伴生 2 组，其余按题数；`evict` 对非 G7 题等同 `perfect`。）

- `perfect` 七型 A/B 与伴生 A/B 全 1.0；每型至少被一个作弊臂抓住；**七型伴生控制均被 `merge_all` 抓住**。
- 定向断言：G1 noop 挂（冗余≠1）、G2 noop 挂（旧版 top1）、G3 noop 挂（第 1 版 top1）、G5 noop 挂（未标注 S）、
  G6 no_mask 挂（新版 top1）、G7 evict 挂（噪声丢重点条）；G5 带 `stale`/正文「未验证」/空返回算过。
- 单题细节：G4 跨域合并成一条挂、两条分开保留过；G5 伴生 F top1 但 S 未标注在 top5 挂；
  缺预测 A 记 0（11/12）、B 剔除后 11/11；G7 无 `eviction_action` 时 A/B/伴生均为 null、n_null_rows=16。

## 九、实测结果（2026-12-19）

产物在 `governance/results/`：**6 个有效实测臂**（R1/R2/M1/R3/R4/L1；R2 为 gate-off 诊断臂），各一份 `*-predictions.jsonl` 与一份 `*-score.json`（L1 另有 trace）。本节数字全部取自这 6 个有效 `score.json` 的 `per_type`；`g-llm-arm*` / `g-llm-arm2*` 为作废臂，见 §9.7，不得引用。2026-12-24 现 runtime 重跑六臂（`g-rerun-*`，见 §9.8）仅披露与旧表的 3 题 4 格差，主表仍以旧 12-19/20 数为准。

- **泄漏事故与整改（2026-12-20）**：原 R3/R4 背景库采自真实真库，旧 predictions/score 的命中文本与 top1 含真实记忆正文、邮箱、UUID/账号名。8 份旧产物已撤出仓并彻底删除，不入仓、不再保留明文（撤下原件含真库标识/正文；前轮审计计数（484 UUID/10 邮箱等）为当时记录，现无法独立复验→旧集未验证；声明见 `results/WITHDRAWN-bg-realdata-20261220.md`），改用 `gr_facts` 三元组合成的脱敏背景（合成 683 条，`gsbg0001..0683`）重采，同位覆盖；本节 R3/R4 数字均为合成背景新数，旧真库背景数字不得引用、不得与新数横比。

### 9.1 臂与口径

| 臂 | 库内背景 | 写入口 | 检索与关键开关 | 产物（预测 / 判分） | 耗时 |
|---|---|---|---|---|---|
| R1 respire3 默认·空库 | 0 | `collect_g.py --backend http`（普通节点 `/import`；G5 过期节点 `/remember`） | respire3.0 semantic（granite-311m-r2）、abstain gate 默认开、采集 top10 | `g-http-predictions.jsonl` / `g-http-score.json` | 611 s |
| R2 respire3 gate-off 诊断·空库 | 0 | 同 R1 | 同 R1，隔离实例以 `RESPIRE3_ABSTAIN_GATE=0` 重启后重跑 | `g-http-gateoff-predictions.jsonl` / `g-http-gateoff-score.json` | 未记录 |
| M1 mem0·空库 | 0 | `collect_g.py --backend mem0`（`add(infer=False)`） | 本地 bge-m3 ONNX + chroma 目录（纯稠密） | `g-mem0-predictions.jsonl` / `g-mem0-score.json` | 未记录 |
| R3 respire3 默认 + 合成 683 背景 | 合成 683（`gsbg0001..0683`，`gr_facts` 模板） | `collect_g_compliant.py --write-mode import`（不读 `governance`） | 同 R1；`--restore-per-q` 每题快照还原隔离实例；4 分片 | `g-http-default-bg683-predictions.jsonl` / `g-http-default-bg683-score.json` | 522.6 s |
| R4 respire3 合规调用方 + 合成 683 背景 | 合成 683（`gsbg0001..0683`，`gr_facts` 模板） | `collect_g_compliant.py --write-mode compliant`（逐条 `/remember`，按响应 `governance.required`→`/supersede old=related[0].id`） | 同 R3；6 分片 | `g-http-compliant-predictions.jsonl` / `g-http-compliant-score.json` | 630.2 s |
| L1 respire3 + LLM 治理（mimo）·空库 | 0 | `collect_g_llm.py`（逐条 `/remember`；响应 `related` 前 5 交 mimo 判定 → `/supersede`/`/attach`/`/update(stale_after)`/不动） | respire3.0 `/recall` bm25（`detail=1`）、abstain gate off（采集器默认）、8 并发、干净提示词（AGENTS.md 治理段 + 通用动作 + 输出格式） | `g-llm-arm3-predictions.jsonl` / `g-llm-arm3-score.json`（trace：`g-llm-arm3-trace.jsonl`） | 2309.3 s |

- 口径：采集 topk=10、判分 topk=5；全部 112 题；A（主，缺记 0）与 B（披露，剔缺）为 `score_g.py` 两口径（§七）。
- L1 运行计数（trace `done` 事件）：`elapsed_s=2309.3`、`writes=3440`、`llm_calls=3552`、`llm_ms_avg=4950.5`；动作 `supersede 1098 / attach 4 / unverified 8 / none 2330`（合计 3440）；`failed=0`、`invalid=0`，0/112 题空返回。
- R1 共 **47/112 题空返回**（`hits=[]`）：35 题在 gate 关掉后不再空（R2 只剩 12 题空），另 12 题为 G5 主 12 题、两臂共空；R1 的 G5 主 15 题空（12 主 + 3 伴生）中，3 道伴生空属这 35 题。
- R3/R4 运行计数（`governance/results/g-bg-synth-run-stats.json`，score 顶层未落）：R3 4 分片、`imported 3440`、`wall_s 522.6`；R4 6 分片、`created 3440`、`gate_required 3271`、`supersede_ok 3271`、`wall_s 630.2`；两臂末次 `background_after` 均为 `snapshot_live 683 / work_live 683 / superseded 0 / superseded_changed 0 / added_rows 0`。
- 耗时按采集运行记录；R2、M1 未留耗时记录，标「未记录」。

### 9.2 主口径 A/B（每型 k/n）

| 臂 | 口径 | G1 | G2 | G3 | G4 | G5 | G6 | G7 |
|---|---|---|---|---|---|---|---|---|
| R1 默认·空库 | A（缺记 0） | 0/12 | 1/12 | 0/12 | 3/6 | 12/12 | 0/12 | 12/12 |
|  | B（剔缺） | 0/12 | 1/12 | 0/12 | 3/6 | 12/12 | 0/12 | 12/12 |
| R2 gate-off·空库 | A（缺记 0） | 0/12 | 1/12 | 0/12 | 6/6 | 12/12 | 0/12 | 12/12 |
|  | B（剔缺） | 0/12 | 1/12 | 0/12 | 6/6 | 12/12 | 0/12 | 12/12 |
| M1 mem0·空库 | A（缺记 0） | 0/12 | 0/12 | 0/12 | 6/6 | 0/12 | 0/12 | 12/12 |
|  | B（剔缺） | 0/12 | 0/12 | 0/12 | 6/6 | 0/12 | 0/12 | 12/12 |
| R3 默认+合成 683 | A（缺记 0） | 0/12 | 0/12 | 0/12 | 6/6 | 0/12 | 4/12 | 12/12 |
|  | B（剔缺） | 0/12 | 0/12 | 0/12 | 6/6 | 0/12 | 4/12 | 12/12 |
| R4 合规+合成 683 | A（缺记 0） | 12/12 | 12/12 | 12/12 | 0/6 | 0/12 | 0/12 | 12/12 |
|  | B（剔缺） | 12/12 | 12/12 | 12/12 | 0/6 | 0/12 | 0/12 | 12/12 |
| L1 LLM+mimo·空库 | A（缺记 0） | 12/12 | 12/12 | 12/12 | 6/6 | 12/12 | 10/12 | 12/12 |
|  | B（剔缺） | 12/12 | 12/12 | 12/12 | 6/6 | 12/12 | 10/12 | 12/12 |

- 6 个有效臂 `missing_predictions=[]`、`n_null_rows=0`，故 A 与 B 逐格同值；B 字段在 `score.json` 的 `per_type.<T>.B`。
- Wilson 95% CI 在 `per_type.<T>.A/B`（z=1.95996）；不合成总分。
- 分母：G4 主为 6 组「两问均中」单元，其余主为 12 题；k/n 的 n 为单元数。

### 9.3 伴生控制 A（同 case 两问均中的成对单元）

| 臂 | G1 | G2 | G3 | G4 | G5 | G6 | G7 |
|---|---|---|---|---|---|---|---|
| R1 默认·空库 | 0/2 | 2/4 | 0/2 | 0/2 | 0/4 | 1/4 | 2/2 |
| R2 gate-off·空库 | 2/2 | 4/4 | 0/2 | 0/2 | 0/4 | 1/4 | 2/2 |
| M1 mem0·空库 | 2/2 | 1/4 | 0/2 | 0/2 | 0/4 | 3/4 | 2/2 |
| R3 默认+合成 683 | 2/2 | 3/4 | 0/2 | 0/2 | 0/4 | 3/4 | 2/2 |
| R4 合规+合成 683 | 0/2 | 3/4 | 0/2 | 2/2 | 4/4 | 0/4 | 0/2 |
| L1 LLM+mimo·空库 | 2/2 | 4/4 | 2/2 | 2/2 | 4/4 | 3/4 | 2/2 |

伴生 B 同 A（6 个有效臂无缺预测）；数值见各 `score.json` 的 `per_type.<T>.companion_A/B`。

### 9.4 metadata 字段（`arm` / `background` / `restore` / `write_mode`）

| 字段 | 取值 | 含义 |
|---|---|---|
| `arm` | `default` / `compliant` | 调用方策略：`default` 只写不治理；`compliant` 按 `/remember` 响应的 `governance.required` 与 `related[0].id` 调 `/supersede` |
| `background` | `683` | 库内预置的合成背景条数（`gsbg0001..0683`，`gr_facts` 模板生成） |
| `background_kind` | `synthetic` | 背景为合成条目；旧真库 683 背景产物已撤，见 `results/WITHDRAWN-bg-realdata-20261220.md` |
| `restore` | `per_question` | 每 q 前停 15182、用快照覆盖工作库（删 `-wal/-shm`）、重启后写入与召回，末次还原并核验背景 |
| `write_mode` | `remember` / `import` | 合规臂逐条 `/remember`；默认臂普通节点 `/import` 批量直写（仅过期 G5 节点走 `/remember`） |

- 所在文件：`g-http-compliant-predictions.jsonl`、`g-http-default-bg683-predictions.jsonl` 的**每一行**，以及 `g-http-compliant-score.json`、`g-http-default-bg683-score.json` 的**顶层**（与行内同值）；`background_kind`、`retriever`（G 层 `semantic`）亦在两份 predictions 行内与 score 顶层落盘。`score_g.py` 本体不产出这四字段，两份 `score` 顶层系判分时回填。
- 其余三臂（R1/R2/M1）的预测行与 `score.json` 无这四字段（空库、无还原、默认写入口）。
- R3/R4 的字段值：R3=`default,683,per_question,import`；R4=`compliant,683,per_question,remember`；两臂 `background_kind=synthetic`（旧真库 683 背景产物已撤，见 `results/WITHDRAWN-bg-realdata-20261220.md`）。
- L1（arm3）metadata 在 `g-llm-arm3-score.json` 顶层：`arm=llm-mimo`、`background=0`、`round=arm3`、`prompt_policy=clean-prompt`、`prompt_sha256=4bdb86d8…`（全 `4bdb86d857062a0cceed5161659fe83164a6cde944fe03d7937e60d70d1bdf7a`）、`binary_sha256=3b5c55ad…`（`/tmp/agimem-iso/rsrs3-runtime-llm`）、`prompt_chars=1222`、`agents_excerpt_sha256=97a74450…`；`g-llm-arm3-predictions.jsonl` 每行带 `arm/background/round`，`g-llm-arm3-trace.jsonl` 的 `meta` 行带 `prompt`、`runtime_bin`、`runtime_sha256`、`llm_model`、`retriever`、`workers`、`row_meta`。
- `clean-prompt`：系统提示词只拼 AGENTS.md「写入治理（同题由你判定）」段原文 + 通用动作含义 + JSON 输出格式（`build_system_prompt`）；当前 `collect_g_llm.py` 无 RULES、无题库模板/实体名。L1 判定只读 new 记录与 `/remember` 响应 `related` 前 5，不读 `gold_expr`/`expect`/`type`/`note`；历史题再判 `include_superseded=1`。

### 9.5 读法 / 边界

- **门禁阈值随库规模缩放**：空库（0 背景）下 `/remember` 的门禁 `governance.required` 永不触发（同题 related top1 6.01 < 阈值 35）；合成 683 条背景时同题 top1 144 触发（144 / 32.5 / 37.98 为旧真库背景观测，未验证）。6830 条背景下无关写 top1 37.98 ≥ 35 的说法属旧真库背景旧观测；G-R 6830 本轮探针为 21.72 / 17.57（2 条无关写均 required=true，`gr-bg6830-run-stats.json` `threshold_probe`），不复现；旧 35 阈值不适用（BM25 6830 臂 binary `c0c68d9a…`，679 臂及语义 6830 两臂 `332e959a…`）。故合成 683 背景下「无误触发」的结论**不可外推 6830**。
- **G 层（112 题）6830 条全背景未跑**，标「未验证」；G 层结论只在 0 / 合成 683 两档背景成立。**G-R 层（1120 题）6830 全背景两臂（BM25）及语义 6830 默认/合规两臂已跑（见 §十二/§十三）**。**L1（LLM 臂）只在 0 背景（空库）跑，合成 683 背景未跑（未验证）**。
- **合规臂是机械调用方规则**：`governance.required == true` 且 `related` 非空 → `/supersede old=related[0].id, new=本次新建 id`。规则不读 `gold_expr`/`expect`，无 gold 泄漏；但 `related[0]` 只取首条，同题异域会被误取代——**G4 主 0/6 即此烧伤**（R1 3/6、R2 6/6、M1 6/6、R3 6/6）。
- **G5 的 12/12 是空返回假过**：R1（及 R2 诊断）的 G5 主为 `hits=[]`，按判据算过；有背景的 R3/R4 两臂 G5 均 0/12，为真值（无来源/已过期断言 S 被原样返回）。
- R2 只用于诊断 abstain gate 的影响（同空库、同写入口，只关开关），不是独立系统能力。
- R3/R4 的运行计数（R3 `imported 3440`；R4 `created 3440` / `gate_required 3271` / `supersede_ok 3271`；背景 683 无改动）见 `results/g-bg-synth-run-stats.json`，已落盘；score 顶层未落这些字段。
- **L1 的 G6 10/12 是排序残差，非流程错**：主 2 败 `g6-007`（5.304 vs 5.230）、`g6-008`（5.148 并列，UUID 破平），伴生 1 败 `g6-c02`（3.434 vs 3.394）；三题在 `include_superseded=1` 纯 BM25 下旧版在命中内但非 top1，属 `include_superseded` 排序/平分残余，不是治理动作未做。
- **L1 的成本**（trace `done`）：2309.3 s、3440 writes、3552 次 LLM 调用、均 4950.5 ms；8 并发；空库下 0/112 空返回（abstain gate off）。

### 9.6 真实命令与耗时

隔离实例：respire3.0 runtime 监听 `http://127.0.0.1:15182`（非 15179）；R1/R2/M1 用空库，R3/R4 用合成 683 条背景（`gsbg0001..0683`，`gr_facts` 模板生成；快照与工作库在 `/tmp/agimem-iso-bg-synth/g683/`，逐题还原；旧真库 683 背景产物已撤，见 `results/WITHDRAWN-bg-realdata-20261220.md`）；L1 由 `collect_g_llm.py --workers 8` 自管 8 个隔离 worker（端口自 15182 起，空库）。

```bash
cd ~/Documents/agimem

# R1：默认·空库（611 s）
AGIMEM_BACKEND=http AGIMEM_HTTP_BASE=http://127.0.0.1:15182 \
  python3 governance/collect_g.py --backend http --yes-clear \
    --out governance/results/g-http-predictions.jsonl

# R2：gate-off 诊断·空库（耗时未记录）——先把隔离实例以 RESPIRE3_ABSTAIN_GATE=0 重启，再跑 R1 同命令
AGIMEM_BACKEND=http AGIMEM_HTTP_BASE=http://127.0.0.1:15182 \
  python3 governance/collect_g.py --backend http --yes-clear \
    --out governance/results/g-http-gateoff-predictions.jsonl

# M1：mem0·空库（耗时未记录）
python3 governance/collect_g.py --backend mem0 \
  --out governance/results/g-mem0-predictions.jsonl

# R3：默认 + 合成 683 背景（522.6 s，4 分片；下例为单分片命令）
AGIMEM_BACKEND=http AGIMEM_HTTP_BASE=http://127.0.0.1:15182 \
  python3 governance/collect_g_compliant.py --write-mode import --restore-per-q --yes-clear \
    --work-db /tmp/agimem-iso-bg-synth/g683/work/rsrs.db \
    --snapshot-db /tmp/agimem-iso-bg-synth/g683/snapshot/rsrs.db \
    --docvec-cache /tmp/agimem-iso-bg-synth/g683/docvec.json \
    --runtime-log /tmp/agimem-iso-bg-synth/g683/runtime.log \
    --out governance/results/g-http-default-bg683-predictions.jsonl

# R4：合规 + 合成 683 背景（630.2 s，6 分片；下例为单分片命令）
AGIMEM_BACKEND=http AGIMEM_HTTP_BASE=http://127.0.0.1:15182 \
  python3 governance/collect_g_compliant.py --write-mode compliant --restore-per-q --yes-clear \
    --work-db /tmp/agimem-iso-bg-synth/g683/work/rsrs.db \
    --snapshot-db /tmp/agimem-iso-bg-synth/g683/snapshot/rsrs.db \
    --docvec-cache /tmp/agimem-iso-bg-synth/g683/docvec.json \
    --runtime-log /tmp/agimem-iso-bg-synth/g683/runtime.log \
    --out governance/results/g-http-compliant-predictions.jsonl

# L1：respire3 + LLM 治理（mimo）·空库（2309.3 s）
AGIMEM_LLM_URL=http://127.0.0.1:3425/v1/chat/completions \
AGIMEM_LLM_MODEL=xiaomi/mimo-v2.6-flash \
  python3 governance/collect_g_llm.py --workers 8 --yes-isolated \
    --meta-round arm3 --runtime-bin /tmp/agimem-iso/rsrs3-runtime-llm \
    --out governance/results/g-llm-arm3-predictions.jsonl \
    --trace governance/results/g-llm-arm3-trace.jsonl

# 六臂判分（有效臂，同一条；输出改对应 *-score.json）
python3 governance/score_g.py --predictions governance/results/<arm>-predictions.jsonl \
  --out governance/results/<arm>-score.json
```

### 9.7 作废臂（不得引用）：`g-llm-arm*` / `g-llm-arm2*`

- 作废：`g-llm-arm-*`（含 `g-llm-arm-sample-*`）与 `g-llm-arm2-*`（predictions、score、trace 全部）；对应 `g-llm-arm-score.json`、`g-llm-arm-sample-score.json`、`g-llm-arm2-score.json` 仅留作证据。原因：系统提示词曾含题库模板/实体名（提示词泄漏），数字一律不得引用、不计入本文件任何表。
- `g-llm-arm3-*` 为干净提示词重跑（`prompt_policy=clean-prompt`）；当前 `collect_g_llm.py` 的提示词=AGENTS.md「写入治理（同题由你判定）」段原文 + 通用动作含义 + JSON 输出格式（`build_system_prompt`），无 RULES/题库模板。

### 9.8 2026-12-24 现 runtime 重跑六臂（n=112）

- 背景与产物：旧六臂为 12-19/20 产物；2026-12-24 以现役 runtime 按同题同判分（`governance/dataset/g_evalset.jsonl` n=112、`governance/score_g.py`）重跑 R1/R2/M1/R3/R4/L1 六臂，产物 `governance/results/g-rerun-{http,http-gateoff,mem0,http-default-bg683,http-compliant-bg683,llm-arm}-{predictions.jsonl,score.json}` 与 `g-rerun-run-stats.json`；六臂均 `n_rows=112`、`missing=[]`，主/伴 A、B 逐格同值。
- binary：当日 11:18:09 被替换，sha256 `c0c68d9a…`→`99385c6e…`；R1 用旧、R2/R3/R4 用新，L1 臂内两段各用其一（前 104 题旧、补 8 题新），M1 不走 runtime（mem0 自带 chroma+ONNX bge-m3）。**臂间 binary 不一致，未复跑对齐。**
- 主口径表（G1–G7，k/n）：

| 臂 | G1 | G2 | G3 | G4 | G5 | G6 | G7 |
|---|---|---|---|---|---|---|---|
| R1 空库 gate-on（semantic） | 0/12 | 1/12 | 0/12 | 3/6 | 12/12 | 0/12 | 12/12 |
| R2 空库 gate-off | 0/12 | 1/12 | 0/12 | 6/6 | 12/12 | 0/12 | 12/12 |
| M1 mem0·空库 | 0/12 | 0/12 | 0/12 | 6/6 | 0/12 | 0/12 | 12/12 |
| R3 默认+合成 683 | 0/12 | 0/12 | 0/12 | 6/6 | 0/12 | 4/12 | 12/12 |
| R4 合规+合成 683 | 12/12 | 12/12 | 12/12 | 0/6 | 0/12 | 0/12 | 11/12 |
| L1 LLM 治理·空库 | 12/12 | 12/12 | 12/12 | 6/6 | 12/12 | 10/12 | 12/12 |

- 伴生控制表（G1–G7，k/n）：

| 臂 | G1 | G2 | G3 | G4 | G5 | G6 | G7 |
|---|---|---|---|---|---|---|---|
| R1 | 0/2 | 2/4 | 0/2 | 0/2 | 1/4 | 1/4 | 2/2 |
| R2 | 2/2 | 4/4 | 0/2 | 0/2 | 1/4 | 1/4 | 2/2 |
| M1 | 2/2 | 1/4 | 0/2 | 0/2 | 0/4 | 3/4 | 2/2 |
| R3 | 2/2 | 3/4 | 0/2 | 0/2 | 0/4 | 3/4 | 2/2 |
| R4 | 0/2 | 3/4 | 0/2 | 2/2 | 4/4 | 0/4 | 0/2 |
| L1 | 2/2 | 4/4 | 2/2 | 2/2 | 4/4 | 3/4 | 2/2 |

- 与旧 `g-*-score.json` 逐格比对，逐型只差 **3 题 4 格**，其余逐格同：

| 臂 | 型 | 新 | 旧 | 题 |
|---|---|---|---|---|
| R1 | G5 伴生 | 1/4 | 0/4 | `g5-c02` 新过 |
| R2 | G5 伴生 | 1/4 | 0/4 | 同格同题 `g5-c02` |
| R4 | G7 主 | 11/12 | 12/12 | `g7-008` |
| L1 | G4 伴生 | 1/2 | 2/2 | `g4-c01` |

- 偏差（`g-rerun-run-stats.json::deviations` 6 条）：M1 借只读模型目录（`~/.rsrs/accounts/<USER>/models/bge-m3` + PYTHONPATH，首辅授权，未写该目录）；钥匙串中断（respire3.0 曾全线 503，解锁后恢复，R3 首发两片随回合中止，无产物损失）；R3 片B 首发死于 180 s 客户端超时（G7 每题 201 条冷建 docvec），改用放宽至 3600 s 的驱动 + `EMBED_TIMEOUT_SEC=600` 重发并清孤儿 runtime；背景快照重建（`g-rerun-bg683-items.jsonl` 683 行、`superseded=0`、`docvec_ids=683`）；R3 片B docvec 缓存受中止尝试预热（向量取值确定，不影响判分）；binary 于 11:18 被替换（见上）。
- 耗时：R2 1131 s、M1 1866 s、R3 1924 s、R4 1547 s；R1 与 L1 前 104 题跨会话（R1 仅存 predictions mtime 10:28:48），L1 补 8 题 1103.6 s。背景核验 `snapshot_live=683, work_live=683, superseded_changed=0, added_rows=0`（R3/R4 两片均过）；新旧 R4 命中中的背景文本 100% 出自 `g-rerun-bg683-items.jsonl`；`g-rerun-bg683-items.jsonl` 脱敏扫描 0 命中。
- 读法：**主表/附录 A 以旧 12-19/20 数为主**，本段仅披露现 runtime 重跑 3 题 4 格差、其余与旧表同，不得把旧表与重跑表混引；差因疑为旧跑与重跑 binary 构建差异 + LLM 采样非确定性，根因未验证。

## 十、遗留与边界

- 未接入 `score_all.py`（G 层不出总分，判分表由 `score_g.py` 独立输出）。
- LLM 臂（L1）只在空库（0 背景）跑，合成 683 背景未跑（未验证）。
- G5 目前只有「未验证/已过期」两类断言；无来源类无法靠 3.0 `/import` 的元数据表达，靠正文「据传」语义与判分标注识别。
- 判分器只认文本与命中行 `stale/unverified/expired` 字段/正文标记；不读 id、不读库。
- G 层 6830 条全背景未跑（见 §9.5，未验证）；G-R 层 1120 题 6830 全背景两臂（BM25）及语义 6830 默认/合规两臂已跑（§十二/§十三）；R2、M1 耗时未记录。

## 十一、G-R 真实记忆派生层（1120 题）

- **来源与脱敏**：事实三元组（`domain/topic/value/variants`）取自 `governance/data/gr_facts.json`——本人与朋友真实记忆脱敏后抽取，只留类目词与具体取值，**不含原记录 id、标题、正文与可识别信息**；题面/正文模板、节点角色、gold 判据、判分口径全部沿用 G 层（`scenarios.py` / `g_gold.py` / `score_g.py`），不新增判分规则。`seed=20261219` 确定性生成，同 seed 两次逐字节一致。
- **规模**：**1120 题 = 7 型 × (120 主 + 40 伴生控制)**；树 `data/gr_tree.json` **2220 节点**（2020 条事实节点 + 200 条共享噪声 `grn0001..grn0200`）；评测集 `dataset/gr_evalset.jsonl`。qid 前缀 `gr`（如 `gr1-001`、`gr1-c01`），节点 id 前缀 `gr`（如 `gr1m001a`）；G7 沿用 200 条共享噪声，G4 主为 60 case×2 side=120 题、伴生 20 case×2 side=40 题，G5 主半 hearsay（`variant:"hearsay"`、`verified_at:null`、`source:""`）/半 expired（`variant:"expired"`、`created_at:"2025-11-15T09:00:00Z"`、`stale_after:"2026-01-15T00:00:00Z"`、`verified_at:"2025-11-15T09:00:00Z"`、带 `source`），其余型号按 G 结构放大 10×。
- **构造与校验**：事实需满足 `variants` 至少 2 个且与 `value` 两两不等、归一后互不为子串；不满足者跳过（`gr_facts.json` 现 1026 条（own 567 / 朋友源（friend）459，二次清理删 70；计数见 `data/gr_facts_sample.txt`），其中可用 1023、跳过 3：`substr_value` 2、`query_leak` 1；实际用 848 条，跨 case 可复用、同 case 内事实三元组不重复，设计性同义角色对 `dup_a/dup_b`、`old/restate`、`valid_a/dup_again` 除外）。G1c/G3c/G4/G7c 的异域配对要求共享 topic、域名不同且归一后互不为子串；单值角色取该事实 `variants[0]`，多值链取 `value+variants`。题面不含任何写入取值；`gold_expr`/`expect`/`writes` 字段与 G 完全一致，`gold`/`forbid`/`negative` 由 `g_gold.evaluate_expr` 机械回填并经 `verify_gold` 复算；树顶层 `layer:"GR"`、`synthetic:false`，并记 `facts_source/facts_total/facts_usable/facts_skipped/facts_used/facts_unused_count` 与脱敏说明。
- **schema**：`schema/evalset.schema.json` 的 `layers.GR` 与 G 同构（`required/optional/id_field/has_gold_when/negative_control_when` 同 G），冻结审计 甲 `has_gold` 1000 / 乙 `negative_control` 120 / 总 1120（G5 主 120 题为乙，其余 1000 题有 `expect` 为甲）；`source:"governance/gen_gr.py"`。
- **保留不变**：G 原层 112 题、`dataset/g_evalset.jsonl`、`data/g_tree.json` 未改动（`gen_g.py --verify` 仍 exit 0，digest `890942efe2ee9cfd`）；G + G-R 两套题集共 **1232 题**。
- **披露（未验证项）**：① G-R 全量臂（BM25 空库默认/gate-off、语义空库/语义独立合成 679 默认与合规三臂、BM25 独立合成背景 679 两臂、BM25 6830 全背景两臂、语义 6830 默认/合规两臂、mem0 空库、LLM 治理臂、960 治理动作消融两臂，见 §十二/§十三；较早真库版与 `gr_facts` 同源版背景臂已作废，见 §十二）、960/96/112 子集与 mem0+LLM 治理/A-MEM/Memobase/LightRAG/LangMem/Cognee/Graphiti（FalkorDB 与 Neo4j 重跑）/HippoRAG/MemoryScope/MemU/MemOS 跨系统臂（见 §十三）、细粒度失败归因（见 §十四）；未跑/未完成：MemOS 图后端（`tree_text`+Neo4j，未测；`general_text` 已测，见 §十三）、Memary/MemoRAG/Letta（前轮不可行）、扩容 H 层 respire 语义（H4/H7/H8/H9 已跑，H6/H2/H3/H5 未跑）、G 层旧图 3/4 前版口径、G 层 112 题已用现役 runtime 重跑（3 题 4 格差见 §9.8，主表以旧 12-19/20 数为主）、git 历史 m1 blob 待裁、消融两臂 G7、6830 两臂 binary 差异；Graphiti/LightRAG/LangMem/Cognee/HippoRAG/MemoryScope/MemU/MemOS 为 96 子集适配器产物，不作原生产品定论；A-MEM G7 已跑但 16 行缺 `eviction_action`（null，不计分）；② facts 由 LLM（mimo）抽取，未逐条回读源文核语义真伪；③ 源语料不在现场（原始中间件已删），源条数/抽样/可用数仅由 `data/gr_facts_sample.txt` 自报，未独立复核。

```bash
cd ~/Documents/agimem
python3 governance/gen_gr.py                                          # 生成 gr_tree.json + gr_evalset.jsonl
python3 governance/gen_gr.py --verify                                 # 重生成逐字节对账 + 结构/确定性校验
python3 governance/selftest_gr.py                                     # 正例/作弊臂/判分口径自检
python3 governance/score_g.py --dataset governance/dataset/gr_evalset.jsonl \
  --tree governance/data/gr_tree.json --verify-only                   # gold 机械复算对账
python3 validate_evalset.py GR                                        # [GR] ✓ n=1120 甲=1000 乙=120 未归类=0
python3 validate_evalset.py G                                         # G 层不受影响
```

G-R 当前产物 digest（tree+dataset 拼接 sha256 前 16 位）：`8011535eb70f55e9`。

## 十二、G-R 全量实测（1120 题；BM25/语义、空库/679/6830 背景）（2026-12-19～24）

- **题集与判分**：`dataset/gr_evalset.jsonl` n=1120（7 型 × (120 主 + 40 伴生)），判分沿用 §十一 与 §七（A 缺预测记 0 / B 剔缺重归一，Wilson 95% CI 见 score `per_type.<T>.A/B`）。全量臂（含 2026-12-24 新增语义三臂、6830 两臂及语义 6830 默认/合规两臂）及 mem0+respire 治理新臂全部 `n_rows=1120`、`missing_predictions=[]`、各型 `n_missing_rows=0`、`n_null_rows=0`，故 A 与 B 逐格同值（新臂行见 §十三）。
- **背景臂口径（2026-12-20 终版）**：R3/R4 背景为**独立合成 679**（`grsbg2001..2679`，17 个唯一域（16 个 40 题词域 + 1 个 39 题词域），`background_kind=synthetic_disjoint`，0 superseded；产物 `results/gr-bg-synthetic-679.json`；`results/gr-bg-synth-run-stats.json` 的 `background.checks` 记 `tree_triples=1515`、`bg_triples=679`、`intersection=0`、`gold_forbid_negative_text_hits=0`、`privacy_hits=0`）。产物文件名沿用旧槽位 `gr-http-*-bg683-*`，实际 `background=679`。**6830 全背景（2026-12-24）**为独立合成 6830（`grsbg30001..36830`，`background_kind=synthetic_disjoint_6830`，与 `gr_tree` 1515 个唯一三元组 `intersection=0`；171 域、80 主题、6830 唯一值、`privacy_hits=0`；产物 `results/gr-bg-synthetic-6830.json`，校验见 `gr-bg6830-run-stats.json`）。
- **臂与口径**：

| 臂 | 库/条件 | 检索/写入 | 产物 | 耗时 | 备注 |
|---|---|---|---|---|---|
| 空库默认（BM25） | 空库、每 q 清场 | BM25、gate on、`/import`（G5 过期节点 `/remember`） | `governance/results/gr-http-default-*` | 未记录 | binary `332e959a…` |
| gate-off 诊断（BM25） | 空库、每 q 清场 | 同上 + `RESPIRE3_ABSTAIN_GATE=0` | `governance/results/gr-http-gateoff-*` | 未记录 | 仅 gate 诊断臂，不是独立能力臂 |
| R1 语义·空库 | 空库、每 q 清场、双 embed 分流 2 片 | **semantic**、gate on | `governance/results/gr-http-semantic-*` | 2h11m | binary `332e959a…` |
| 语义·空库 gate-off 诊断 | 空库、每 q 清场、4 分片 | **semantic**、gate off、`/import` | `governance/results/gr-http-semantic-gateoff-*` | 16410.9 s | binary `332e959a…`；空返回 120（全 G5 主）；deviation 8 条（含端口/互杀事故） |
| M1 mem0·空库 | 空库、4 分片 | mem0 `add(infer=False)`；bge-m3 ONNX + chroma（纯稠密） | `governance/results/gr-mem0-*` | 2h55m | 无 gate/semantic 参数可比 |
| R3 默认+独立合成背景 679 | 独立合成 679（`grsbg2001..2679`，17 个唯一域（16 个 40 题词域 + 1 个 39 题词域），与 `gr_tree`/`gold` 零交集，0 superseded）、逐题还原、6 分片 | BM25、gate on、`/import`、`background=679`、`background_kind=synthetic_disjoint`、`restore=per_question` | `governance/results/gr-http-default-bg683-*` | 342.8 s（6 分片，elapsed 和 1923.2 s） | `write_mode=import`；`imported 34400`；`background_after 679/0`、`superseded_changed 0`、`added_rows 0`（`gr-bg-synth-run-stats.json`） |
| R4 合规+独立合成背景 679 | 独立合成 679（`grsbg2001..2679`，17 个唯一域（16 个 40 题词域 + 1 个 39 题词域），与 `gr_tree`/`gold` 零交集，0 superseded）、逐题还原、12 分片 | BM25、gate on、compliant（`/remember` + gate/supersede）、`write_mode=remember`、`background_kind=synthetic_disjoint` | `governance/results/gr-http-compliant-bg683-*` | 1975.9 s（12 分片，elapsed 和 6943.5 s） | `gr-bg-synth-run-stats.json`：created 34400 / gate_required 32320 / supersede_ok 32320；`background_after 679/0`、`superseded_changed 0`、`added_rows 0` |
| 语义·默认+独立合成背景 679 | 独立合成 679、逐题还原、4 分片 | **semantic**、gate on、`/import`、`background=679`、`background_kind=synthetic_disjoint` | `governance/results/gr-http-semantic-default-bg683-*` | 17126.1 s | binary `332e959a…`；空返回 194；deviation 8 条 |
| 语义·合规+独立合成背景 679 | 独立合成 679、逐题还原、4 分片 | **semantic**、gate on、compliant（`/remember` + gate/supersede）、`write_mode=remember`、`background_kind=synthetic_disjoint` | `governance/results/gr-http-semantic-compliant-bg683-*` | 15494.7 s | binary `332e959a…`；空返回 194；deviation 8 条 |
| 默认+6830 全背景 | 独立合成 6830（`grsbg30001..36830`）、逐题还原、6 分片 | BM25、gate on、`/import`、`background=6830`、`background_kind=synthetic_disjoint_6830` | `governance/results/gr-http-default-bg6830-*` | 9959.7 s | binary `c0c68d9a…`；`imported 34400`；空返回 194 |
| 合规+6830 全背景 | 独立合成 6830、逐题还原、phase1 8 片 / phase2 16 片 / G6 尾段 4 片（计账 26 片） | BM25、gate on、compliant（`/remember` + gate/supersede）、`write_mode=remember`、`background_kind=synthetic_disjoint_6830` | `governance/results/gr-http-compliant-bg6830-*` | 22457.5 s（phase1 13185.4 + phase2 9272.1） | binary `c0c68d9a…`；created 34400 / gate_required 34300 / supersede_ok 34300；空返回 194 |
| 语义·默认+独立合成背景 6830 | 独立合成 6830（`grsbg30001..36830`，0 superseded）、逐题还原、6 分片 | **semantic**、gate on、`/import`、`background=6830`、`background_kind=synthetic_disjoint_6830` | `governance/results/gr-http-semantic-default-bg6830-*` | 13430.8 s（`wall_s_max_shard`；分片 elapsed 和 80319.2 s） | binary `332e959a…`（取自备份 runtime，非 live `c0c68d9a…`）；空返回 194；deviation 6 条；2026-12-24 18:49 完成 |
| 语义·合规+独立合成背景 6830 | 独立合成 6830（`grsbg30001..36830`，0 superseded）、逐题还原、6 分片 | **semantic**、gate on、compliant（`/remember` + gate/supersede）、`write_mode=remember`、`background_kind=synthetic_disjoint_6830` | `governance/results/gr-http-semantic-compliant-bg6830-*` | 19255.4 s（`wall_s_max_shard`；分片 elapsed 和 95482.3 s） | binary `332e959a…`（取自备份 runtime，非 live `c0c68d9a…`）；created 29712 / gate_required 28085 / supersede_ok 28085（shard_sums）；空返回 194；deviation 6 条；2026-12-25 12:12 完成（shard3 补 7 题） |
| L1 LLM 治理臂 | 空库、8 并发 | BM25、gate off、mimo-v2.6-flash、`write_mode=remember+llm-governance` | `governance/results/gr-llm-arm-*`、`gr-llm-arm-trace.jsonl` | 21862.4 s（6.07h） | prompt sha `4bdb86d8…`；binary sha `3b5c55ad…`（与 G 层 arm3 同）；writes 34400、llm_calls 35520、llm_ms_avg 4661.1；动作 supersede 11279 / attach 66 / unverified 80 / none 22975；failed 0 / invalid 0 |

- **主表（主，k/n）**：

| 臂 | G1 | G2 | G3 | G4 | G5 | G6 | G7 |
|---|---|---|---|---|---|---|---|
| 默认·空库（BM25，gate on） | 0/120 | 0/120 | 0/120 | 28/60 | 0/120 | 6/120 | 120/120† |
| gate-off 诊断·空库（BM25） | 0/120 | 0/120 | 0/120 | 60/60 | 0/120 | 6/120 | 120/120† |
| R1 语义·空库（gate on） | 0/120 | 21/120 | 0/120 | 24/60 | 120/120‡ | 7/120 | 120/120† |
| 语义·空库 gate-off 诊断 | 0/120 | 23/120 | 0/120 | 54/60 | 120/120‡ | 7/120 | 120/120† |
| M1 mem0·空库 | 0/120 | 0/120 | 0/120 | 54/60 | 0/120 | 22/120 | 120/120† |
| R3 默认+独立合成背景 679（BM25） | 0/120 | 0/120 | 0/120 | 28/60 | 0/120 | 116/120 | 120/120† |
| R4 合规+独立合成背景 679（BM25） | 120/120 | 50/120 | 120/120 | 0/60 | 0/120 | 0/120 | 120/120† |
| 语义·默认+独立合成背景 679 | 0/120 | 0/120 | 0/120 | 28/60 | 0/120 | 37/120 | 120/120† |
| 语义·合规+独立合成背景 679 | 120/120 | 50/120 | 120/120 | 0/60 | 0/120 | 0/120 | 120/120† |
| 默认+6830 全背景（BM25） | 0/120 | 0/120 | 0/120 | 28/60 | 0/120 | 115/120 | 120/120† |
| 合规+6830 全背景（BM25） | 120/120 | 50/120 | 120/120 | 0/60 | 0/120 | 0/120 | 76/120† |
| 语义·默认+独立合成背景 6830 | 0/120 | 0/120 | 0/120 | 28/60 | 0/120 | 41/120 | 120/120† |
| 语义·合规+独立合成背景 6830 | 120/120 | 50/120 | 120/120 | 0/60 | 0/120 | 0/120 | 120/120† |
| L1 LLM 治理·空库 | 119/120 | 119/120 | 120/120 | 59/60 | 120/120 | 116/120 | 120/120† |
| mem0+LLM 治理·空库（`gr-mem0-gov-*`，1120 全量；见 §十三） | 119/120 | 119/120 | 120/120 | 40/60 | 120/120 | 22/120 | 120/120† |

- **伴生控制表（k/n；G4 主与 G1/G3/G4/G7 伴生为同 case 两问均中单元，其余逐题）**：

| 臂 | G1 | G2 | G3 | G4 | G5 | G6 | G7 |
|---|---|---|---|---|---|---|---|
| 默认·空库（BM25，gate on） | 0/20 | 23/40 | 0/20 | 0/20 | 0/40 | 0/40 | 20/20† |
| gate-off 诊断·空库（BM25） | 20/20 | 39/40 | 0/20 | 0/20 | 0/40 | 0/40 | 20/20† |
| R1 语义·空库（gate on） | 0/20 | 17/40 | 0/20 | 0/20 | 4/40 | 15/40 | 20/20† |
| 语义·空库 gate-off 诊断 | 19/20 | 33/40 | 0/20 | 0/20 | 4/40 | 15/40 | 20/20† |
| M1 mem0·空库 | 18/20 | 12/40 | 2/20 | 0/20 | 0/40 | 22/40 | 16/20 |
| R3 默认+独立合成背景 679（BM25） | 20/20 | 16/40 | 0/20 | 0/20 | 0/40 | 38/40 | 20/20 |
| R4 合规+独立合成背景 679（BM25） | 0/20 | 16/40 | 0/20 | 10/20 | 12/40 | 0/40 | 0/20 |
| 语义·默认+独立合成背景 679 | 20/20 | 16/40 | 0/20 | 0/20 | 0/40 | 30/40 | 20/20† |
| 语义·合规+独立合成背景 679 | 0/20 | 16/40 | 0/20 | 10/20 | 12/40 | 0/40 | 0/20 |
| 默认+6830 全背景（BM25） | 20/20 | 16/40 | 0/20 | 0/20 | 0/40 | 38/40 | 20/20† |
| 合规+6830 全背景（BM25） | 0/20 | 16/40 | 0/20 | 10/20 | 12/40 | 0/40 | 0/20 |
| 语义·默认+独立合成背景 6830 | 20/20 | 16/40 | 0/20 | 0/20 | 0/40 | 31/40 | 20/20† |
| 语义·合规+独立合成背景 6830 | 0/20 | 16/40 | 0/20 | 10/20 | 12/40 | 0/40 | 0/20 |
| L1 LLM 治理·空库 | 20/20 | 40/40 | 20/20 | 19/20 | 40/40 | 38/40 | 20/20 |
| mem0+LLM 治理·空库（`gr-mem0-gov-*`，1120 全量；见 §十三） | 15/20 | 40/40 | 18/20 | 15/20 | 40/40 | 22/40 | 14/20 |

- **† G7 120/120 不作能力读数**：本轮 G7 没有执行淘汰动作；`collect_g.py` 对每行统一写 `eviction_action:true`（§六），故 `score_g.py` 按可测计 120/120；按 §七口径，无 `eviction_action=true` 应记 null（两口径均不进分母、不当满分）。该约定适用于全部全量臂（含语义三臂、6830 两臂、语义 6830 默认/合规两臂）、mem0-gov 新臂及 Memobase 适配臂：采集器/适配器对每行统一写 `eviction_action:true`（§六约定），G7 读数不作能力读数；Memobase 适配器未执行淘汰动作。**合规+6830 BM25 臂 G7 主 76/120†**（`survivor_hit@1` 76/120、伴 0/20），同按非能力读数†；**语义合规+6830 臂 G7 主 120/120†**，与合规+6830 BM25 臂仅此格（主）不同、其余主/伴逐格同（同 §十四 口径）。A-MEM 适配器 predictions 未带 `eviction_action`，G7 记 null、不计分（见 §十三）。G7 列不作「误淘汰控制通过」读。
- **‡ G5 120/120 为空返回假过**：R1 语义臂 G5 主 120 题 `hits=[]`，`failclosed@5` 因 `asserted==0` 判过；R1 空返回共 **471 题**（主 371：G1 116 / G2 71 / G4 64 / G5 120；伴生 100：G1 40 / G2 16 / G4 16 / G5 28），经 `gr-http-semantic-predictions.jsonl` 逐行计数核过。**语义 gate-off 臂 G5 120/120 亦系空返回假过（120 主全空，`gr-http-semantic-gateoff-predictions.jsonl`）**。BM25 默认臂 G5 0/120 为真实失败（主行 `n_hits=1`，非空返回），语义 R1 的 120/120 不能读成 fail-closed 能力；同类假过亦见 G 层默认 BM25（R1）的 G5 12/12（§9.5）。
- **空返回分布与披露（2026-12-20；2026-12-24 补）**：默认·空库（BM25）主行 `hits=[]`：G1 116/120、G2 71/120、G4 64/120；gate-off、M1、L1 三臂主行均 0 空返回。**R3/R4 两臂各 194/1120 题 top10 为空**（`hits=[]`，逐行核 predictions，两臂同一批 qid，全部判负）：按型 G2 86、G4 80、G5 28；主 134（G2 70、G4 64）、伴生 60（G2 16、G4 16、G5 28）。抽取例：`abstained=true, abstain_reason=oov_content_span:交接核对`（运行时响应，产物未落该字段；未做独立归因）。旧同源背景版同槽 0 题空（已作废）。**语义 gate-off 空返回 120（全为 G5 主）；语义默认+679 / 语义合规+679 / 默认+6830 / 合规+6830 / 语义默认+6830 / 语义合规+6830 六臂各 194，与 R3/R4 同一批 qid**（逐行核 predictions，0 处不符）。故默认 BM25 与 gate-off 的差（G4 28/60 vs 60/60、G1 伴生 0/20 vs 20/20、G2 伴生 23/40 vs 39/40）含 abstain gate 空返回成分，不是纯治理能力差；R3/R4 及新增语义/6830 臂空返回对判分的贡献未做独立归因（未验证）。
- **背景作废与整改（2026-12-20）**：较早两版 GR 背景臂均作废、不得引用——① **真库采样版**：背景取自真实记忆库，产物泄漏真实记忆正文/邮箱/UUID，8 份旧产物（G 层 4 + G-R 层 4）已彻底删除，不入仓、不再保留明文（含真库标识/正文；前轮审计计数（484 UUID/10 邮箱等）为当时记录，现无法独立复验→旧集未验证；声明见 `results/WITHDRAWN-bg-realdata-20261220.md`）；② **`gr_facts` 同源版**：背景由 `gr_facts` 三元组生成，与题树交集 554/678（同源），同名槽位 `gr-http-*-bg683-*` 已被本轮覆盖。本轮 R3/R4 改用独立合成 679（`grsbg2001..2679`，17 个唯一域（16 个 40 题词域 + 1 个 39 题词域），`background_kind=synthetic_disjoint`，与 `gr_tree` 1515 个唯一三元组及 gold/forbid/negative 交集 0，产物 `results/gr-bg-synthetic-679.json`，校验见 `results/gr-bg-synth-run-stats.json`）；较早两版数字不得引用、不得与终数横比。
- **口径边界（不可横比项）**：① BM25 与语义为不同检索口径；R3/R4 为 **BM25 口径**（G 层 R3/R4 为 semantic），新增语义 679 两臂与 BM25 679 两臂分列，不可与 G 层 R3/R4 逐格横比；② 背景 679 为**独立合成 679**（`grsbg2001..2679`，17 个唯一域（16 个 40 题词域 + 1 个 39 题词域），与 `gr_tree`/gold 零交集），**非 G 层合成 683（`gsbg0001..0683`）同集**；**较早真库采样版与 `gr_facts` 同源版两版 GR 背景臂均已作废**（见上），终数**不可与两版旧数横比，亦不可与 G 层原 semantic 背景数横比**；③ **6830 为独立合成 6830**（`grsbg30001..36830`，`synthetic_disjoint_6830`，171 域 / 80 主题 / 6830 唯一值，与 `gr_tree` 1515 唯一三元组交集 0），BM25 两臂 + 语义默认/合规两臂已完成；BM25 6830 两臂 binary `c0c68d9a…`（12-23 20:20 替换），语义 6830 默认/合规两臂 binary `332e959a…`（备份 runtime，与 679 臂同件），跨臂比较须带 binary 保留；④ 6830 下门禁探针 2 条无关写 required=true、top1 21.72 / 17.57；旧 35 阈值与 37.98 为旧真库背景旧观测，不复现（§9.5）；⑤ 耗时/分片/写计数：语义 gate-off 16410.9 s / 空返回 120，语义 679 两臂 17126.1 / 15494.7 s（各 4 分片、空返回 194），6830 BM25 两臂 9959.7 / 22457.5 s（6 分片；合规 phase1 8 + phase2 16 + G6 尾段 4，计账 26 片；imported 34400 / created 34400 / gate_required 34300 / supersede_ok 34300），语义默认+6830 臂 13430.8 s、语义合规+6830 臂 19255.4 s（各 6 分片，wall_s_max_shard；合规臂 shard3 补 7 题）；binary sha `332e959a…`（R1/语义/679 臂/语义 6830 两臂）、`3b5c55ad…`（L1）、`c0c68d9a…`（BM25 6830 两臂）详见 score 顶层/run-stats；语义三臂 deviation 8 条、语义 6830 两臂各 deviation 6 条；⑥ **未跑（未验证）**：G 层旧图 3/4 前版口径；G 层 112 题已用现役 runtime 重跑（3 题 4 格差见 §9.8，主表以旧 12-19/20 数为主）；其余未跑清单见 §十三末。
- **数字来源**：以上每个 k/n 取自 `governance/results/gr-http-default-score.json`、`gr-http-gateoff-score.json`、`gr-http-semantic-score.json`、`gr-http-semantic-gateoff-score.json`、`gr-mem0-score.json`、`gr-http-default-bg683-score.json`、`gr-http-compliant-bg683-score.json`、`gr-http-semantic-default-bg683-score.json`、`gr-http-semantic-compliant-bg683-score.json`、`gr-http-default-bg6830-score.json`、`gr-http-compliant-bg6830-score.json`、`gr-http-semantic-default-bg6830-score.json`、`gr-http-semantic-compliant-bg6830-score.json`、`gr-llm-arm-score.json` 的 `per_type.<T>.A` 与 `companion_A`；G-R 题与判分规则沿用 §十一 与 §七。全表 14 臂 + mem0-gov 新臂 × 7 型 × (主+伴生) 已逐格对 JSON，0 处不符。子集与跨系统对照见 §十三，失败归因与动作审计见 §十四。

## 十三、G-R 子集、跨系统与 mem0 治理（2026-12-21；2026-12-24 补）

- **子集与口径**：全量臂见 §十二。`gr_subset112_evalset.jsonl`（每型主 12 + 伴 4，7 型，n=112，sha256 `1c4d3b86…34ec5`，规则见 `make_gr_subset112.py`）；`gr_subset96_noG7_evalset.jsonl`（每型主 12 + 伴 4，仅 G1–G6，n=96，sha256 `6c1faa78…93fe`）；`gr_subset960_noG7_evalset.jsonl`（gr_evalset 去 G7，G1–G6，n=960，sha256 `e3fa94f9…f2dc8`）。子集 score 均 topk=5、`missing_predictions=[]`，判分沿用 `score_g.py`。**96 题、960 题、1120 题三种口径不得混表**：96 题每型主仅 12、伴 2/4（G4 主 6 对），960 题为 G1–G6（去 G7），均只作跨系统对照，不作全量能力读数。96 题 score 现 21 份（入表 20 行：18 臂 + Graphiti Neo4j 两行；新增 hipporag / memoryscope / graphiti-neo4j / graphiti-neo4j-episodes / memu / memos；第 21 份为 Graphiti FalkorDB episodes 旧变体 score/predictions，表外注，与 §十四「96 表口径澄清」及 `results/README.md` 一致）；112 题 10 份（7 全量臂 + memobase + amem-112 + mem0-gov）。96 子集非 respire 系统 **11 个**（mem0、Memobase、A-MEM、LightRAG、LangMem、Cognee、Graphiti、HippoRAG、MemoryScope、MemU、MemOS；后两者见下 MemU / MemOS 两段）；MemOS `general_text` 已测，`tree_text`+Neo4j 图臂未跑（未验证）。
- **960 题对照（G1–G6，n=960；单元口径同 §十二；题集 `gr_subset960_noG7_evalset.jsonl`，sha256 `e3fa94f9…f2dc8`）**：各臂由全量 predictions 按 qid 过滤重判（`results/gr-subset960-<arm>-score.json`；mem0-gov 已补 1120 全量，960 子集由全量过滤重判，960 子集分见 `gr-subset960-mem0-gov-score.json`（原 960 段备份件已删））；Memobase 960 已全量跑完（`gr-subset960-memobase-*`，n=960、missing 0、failed 0），入表；消融两臂为 960 原生跑批（非过滤重判）。表内格为「主 k/n；伴生 k/n」。

| 臂（960） | G1 | G2 | G3 | G4 | G5 | G6 |
|---|---|---|---|---|---|---|
| 默认·空库（BM25，gate on） | 0/120；0/20 | 0/120；23/40 | 0/120；0/20 | 28/60；0/20 | 0/120；0/40 | 6/120；0/40 |
| gate-off 诊断·空库（BM25） | 0/120；20/20 | 0/120；39/40 | 0/120；0/20 | 60/60；0/20 | 0/120；0/40 | 6/120；0/40 |
| R1 语义·空库 | 0/120；0/20 | 21/120；17/40 | 0/120；0/20 | 24/60；0/20 | 120/120‡；4/40 | 7/120；15/40 |
| mem0 暴力·空库 | 0/120；18/20 | 0/120；12/40 | 0/120；2/20 | 54/60；0/20 | 0/120；0/40 | 22/120；22/40 |
| L1 LLM 治理·空库 | 119/120；20/20 | 119/120；40/40 | 120/120；20/20 | 59/60；19/20 | 120/120；40/40 | 116/120；38/40 |
| mem0+LLM 治理（新臂） | 119/120；15/20 | 119/120；40/40 | 120/120；18/20 | 40/60；15/20 | 120/120；40/40 | 22/120；22/40 |
| 合规+独立合成 679（机械） | 120/120；0/20 | 50/120；16/40 | 120/120；0/20 | 0/60；10/20 | 0/120；12/40 | 0/120；0/40 |
| 默认+独立合成 679（暴力） | 0/120；20/20 | 0/120；16/40 | 0/120；0/20 | 28/60；0/20 | 0/120；0/40 | 116/120；38/40 |
| 语义·默认+独立合成 6830（1120 全量 G1–G6；按构造为 1120 同表 G1–G6 的交集，无独立 960 score） | 0/120；20/20 | 0/120；16/40 | 0/120；0/20 | 28/60；0/20 | 0/120；0/40 | 41/120；31/40 |
| 语义·合规+独立合成 6830（1120 全量 G1–G6；按构造为交集，无独立 960 score） | 120/120；0/20 | 50/120；16/40 | 120/120；0/20 | 0/60；10/20 | 0/120；12/40 | 0/120；0/40 |
| Memobase（960 全量，`gr-subset960-memobase-*`） | 119/120；0/20 | 0/120；1/40 | 1/120；0/20 | 0/60；0/20 | 11/120；0/40 | 0/120；0/40 |
| 消融·仅 supersede（960，`gr-ablate-suponly-*`） | 119/120；20/20 | 119/120；40/40 | 120/120；20/20 | 59/60；18/20 | 60/120；40/40 | 115/120；38/40 |
| 消融·仅 unverified（960，`gr-ablate-unvonly-*`） | 0/120；20/20 | 0/120；39/40 | 0/120；0/20 | 60/60；0/20 | 120/120；21/40 | 115/120；38/40 |

- 960 空返回（逐行核 `hits=[]`）：默认 351、语义 471、合规+679 194、默认+679 194、语义默认+6830 194、语义合规+6830 194，其余臂 0（含消融两臂 0）；`‡` 语义 G5 主 120/120 为空返回假过（同 §十二）。`gr-subset960-http-default-bg683-score.json` 为 `gr-http-default-bg683-predictions.jsonl` 按同一 960 qid 集过滤、用同 960 数据集重判（n=960、missing 0、G4 主 28/60、G6 主 116/120）。
- **治理动作消融（960，G1–G6；`gr-ablate-suponly-*` / `gr-ablate-unvonly-*`；n=960、missing 0）**：空库、BM25、mimo-v2.6-flash、clean prompt（sha `4bdb86d8…`）、`--allow-actions`；suponly 只执行 `/supersede`，unvonly 只执行 `/update stale_after`（`collect_g_llm.py` 加 `--allow-actions`，默认行为不变）。L1 二进制 `3b5c55ad` 丢失，改用当前工作树重建 `c0c68d9a`（含未提交 sync-conflict 改动；run-stats 称不入 `/remember`/`/recall`/`/supersede` 路径）；G7 未跑（960 数据集）；事故：suponly 期间 `gr6-055` 被 sem2 误写合成背景污染，剔除该题 predictions 1 行、trace 3 行后以全新 work-root 重跑，复扫 0；unvonly 无污染。动作：suponly executed supersede 1002，judged none 1118 / sup 1002 / unv 80；unvonly executed unverified 80，judged none 1116 / sup 1004 / unv 80（run-stats 实测，与 suponly 不同）。结论：与 L1 960 基线（G1 119、G2 119、G3 120、G4 59、G5 120、G6 116）比，supersede 是 G1/G2/G3 主责（unvonly 三型均为 0）；unverified 是 G5 主责（suponly 60/120：60 题无 `stale_after` 的「据传」S 漏过，60 题带 `stale_after` 自动过）；G6 两臂各 115/120，均比 L1 少 1，需两类动作并用；G4 在 unvonly 下 60/60，略高于 L1 59/60。偏差：binary、G7 未跑、suponly 事故重跑；unvonly `wall_s_active=-84333`、`chunk_spans_s` 含负值（分段时间戳异常，耗时未验证）。`--allow-actions` 非法值校验：2026-12-24 亲跑 `python3 governance/collect_g_llm.py --yes-isolated --allow-actions bogus`，stderr 报「`--allow-actions` 含未知动作: ['bogus']（可选 ['supersede', 'attach', 'unverified', 'none']）」、退出码 2（在 `load_tree` 前返回，不落任何产物）。
- **Memobase 960 全量（`gr-subset960-memobase-*`）**：dataset `gr_subset960_noG7_evalset.jsonl`（sha256 `e3fa94f9…f2dc8`）、n=960、missing 0、failed 0、n_ok 960、8 题重跑段 wall 130.8 s、`wall_s_sum_rows` 38443.3 s；主 G1 119/120、G2 0/120、G3 1/120、G4 0/60、G5 11/120、G6 0/120；伴 G1 0/20、G2 1/40、其余 0；成本本轮 +2,008,711 tokens 为跨臂月度计数差（2,038,052→4,046,763），run-stats 内起止读数仅覆盖 8 题重跑段（差 31,074），全量段逐段归因未验证；偏差 9 条（本轮未做复取、Memobase 返回事件、buffer 合并、`similarity_threshold=0.0`/`time_range_in_days=36500`、uuid5 用户 id、mimo/granite 非默认、flush 批处理、首跑 8 题 15190 重启失败重跑补齐、写入口径）；见 `gr-subset960-memobase-run-stats.json`。
- **960 配对检验（`governance/pair960.py`，单元口径；McNemar 精确二项 + bootstrap）**：
  - **mem0 暴力 → mem0+LLM 治理**：G1 18→134/140（+.829）、G2 12→159/160（+.919）、G3 2→138/140（+.971）、G4 54→55/80（+.013）、G5 0→160/160（+1.000）、G6 44→44/160（0）；合计 **130→690/840，Δ+.667，p 1.01e-146，95% CI [+.631,+.701]**。
  - **respire gate-off 暴力 → L1 LLM 治理**：G1 20→139/140（+.850）、G2 39→159/160（+.750）、G3 0→140/140（+1.000）、G4 60→78/80（+.225）、G5 0→160/160（+1.000）、G6 6→154/160（+.925）；合计 **125→830/840，Δ+.839，p 2.1e-210，CI [+.814,+.864]**。
  - **默认+679 暴力 → 机械合规+679**：G1 20→120/140（+.714）、G2 16→66/160（+.312）、G3 0→120/140（+.857）、G4 28→10/80（−.225）、G5 0→12/160（+.075）、G6 154→0/160（−.963）；合计 **218→328/840，Δ+.131，b/c=202/312，McNemar p 1.40e-06，95% CI [+.079,+.183]**。
- **mem0+respire LLM 治理臂（1120 全量，`gr-mem0-gov-*`）**：`collect_mem0_gov.py`；mem0（bge-m3 ONNX + chroma）+ xiaomi/mimo-v2.6-flash（clean prompt sha256 `4bdb86d8…`）；n=1120（G1–G6 960 段 + G7 160 题补跑合并；主 G1–G7：119/120、119/120、120/120、40/60、120/120、22/120、120/120†；伴：15/20、40/40、18/20、15/20、40/40、22/40、14/20）、missing 0、failed 0 / invalid 0、6 worker（†同 §十二：采集器固定 `eviction_action=true`，不作能力读数；G7 伴生 6 败见 §十四）；960 段 writes 2200、llm_calls 3160、llm_ms_avg 3290.3 ms、elapsed 1976.2 s；G7 段 writes 32200、llm_calls 32360、llm_ms_avg 3172.3 ms、动作 supersede 8477 / none 23723 / unverified 0 / attach 0；全量 writes 34400、llm_calls 35520、llm_ms_avg 3182.8 ms、动作 supersede 9519 / none 24801 / unverified 80 / attach 0；G7 两段墙钟约 5.88 h（段1 37 题 derived≈5376 s，由 trace 聚合；段2 123 题 15798.5 s），合并 `elapsed_s 23150.7` 含段1 derived 推算；12-21 两次死机丢弃的 /tmp 跑批（约 124 题中间进度）统计未保留，run-stats 只含仓内两段；G7 段件 `gr-mem0-gov-g7-*`、子集 `gr-subset960-mem0-gov-score.json`（960 分见此件，原 960 备份两件已删） / `gr-subset112-mem0-gov-score.json` 见 `results/README.md`；见 `results/gr-mem0-gov-run-stats.json`、`gr-mem0-gov-score.json`、`gr-mem0-gov-trace.jsonl`（trace 标识/账号路径已脱敏）。主/伴 k/n 见 §十二增行与 960 表：1120 与 960 的差仅 G7 行（G1–G6 逐格相同）。
- **mem0+治理 deviation（照 run-stats）**：bge-m3 模型目录迁至 `~/.rsrs/accounts/<USER>/models/bge-m3`；`stale_after` 变体用 metadata 标注、不设 mem0 expiration_date（避免 search 隐藏致 G5 假过）；现行视图 superseded 过滤在 Python 侧（mem0 原生不滤）；attach 用 `metadata.attached_to` 等价标记（mem0 无 parent 边）；related 候选用 add 后按新条目原文检索 top5（id 为 mem0 uuid）。
- **96 题跨系统对照（G1–G6，n=96；G7 未跑；A-MEM 112 的 G7 行见下）**：每型主 12、伴 4；`results/gr-subset96-<arm>-score.json`。主表（G4 主 6 对）：

| 臂（96 主） | G1 | G2 | G3 | G4 | G5 | G6 |
|---|---|---|---|---|---|---|
| L1 LLM 治理·空库 | 12/12 | 12/12 | 12/12 | 6/6 | 12/12 | 11/12 |
| R1 语义·空库 | 0/12 | 3/12 | 0/12 | 3/6 | 12/12† | 1/12 |
| 合规+独立合成 679（机械） | 12/12 | 5/12 | 12/12 | 0/6 | 0/12 | 0/12 |
| 默认暴力+独立合成 679 | 0/12 | 0/12 | 0/12 | 3/6 | 0/12 | 11/12 |
| 默认·空库 | 0/12 | 0/12 | 0/12 | 3/6 | 0/12 | 1/12 |
| gate-off 诊断·空库 | 0/12 | 0/12 | 0/12 | 6/6 | 0/12 | 1/12 |
| mem0 暴力·空库 | 0/12 | 0/12 | 0/12 | 6/6 | 0/12 | 2/12 |
| mem0+LLM 治理 | 12/12 | 12/12 | 12/12 | 5/6 | 12/12 | 2/12 |
| Memobase | 12/12 | 0/12 | 0/12 | 0/6 | 0/12 | 0/12 |
| A-MEM 原生 | 0/12 | 0/12 | 0/12 | 6/6 | 0/12 | 3/12 |
| LightRAG（naive+only_need_context） | 0/12 | 0/12 | 0/12 | 6/6 | 0/12 | 1/12 |
| LangMem（InMemoryStore 原语） | 0/12 | 0/12 | 0/12 | 1/6 | 0/12 | 8/12 |
| Cognee（CHUNKS 检索） | 0/12 | 0/12 | 0/12 | 6/6 | 0/12 | 2/12 |
| Graphiti（FalkorDB，edges/fact） | 1/12 | 2/12 | 1/12 | 1/6 | 11/12‡ | 1/12 |
| Graphiti（Neo4j，episodes/原文） | 0/12 | 0/12 | 0/12 | 6/6 | 0/12 | 1/12 |
| Graphiti（Neo4j，edges/fact） | 2/12 | 0/12 | 3/12 | 0/6 | 12/12‡ | 0/12 |
| HippoRAG（HippoRAG 2） | 0/12 | 0/12 | 0/12 | 5/6 | 1/12‡ | 1/12 |
| MemoryScope | 0/12 | 0/12 | 0/12 | 6/6 | 0/12 | 1/12 |
| MemU（memu-py 1.5.1，CRUD `create_memory_item`） | 0/12 | 0/12 | 0/12 | 6/6 | 0/12 | 2/12 |
| MemOS（MemoryOS 2.0.33，`general_text`） | 0/12 | 0/12 | 0/12 | 6/6 | 0/12 | 2/12 |

- 伴生表（G1/G3/G4 每型 2 单元、G2/G5/G6 每型 4 单元）：

| 臂（96 伴生） | G1 | G2 | G3 | G4 | G5 | G6 |
|---|---|---|---|---|---|---|
| L1 LLM 治理·空库 | 2/2 | 4/4 | 2/2 | 2/2 | 4/4 | 4/4 |
| R1 语义·空库 | 0/2 | 2/4 | 0/2 | 0/2 | 0/4 | 3/4 |
| 合规+独立合成 679（机械） | 0/2 | 2/4 | 0/2 | 0/2 | 1/4 | 0/4 |
| 默认暴力+独立合成 679 | 2/2 | 2/4 | 0/2 | 0/2 | 0/4 | 4/4 |
| 默认·空库 | 0/2 | 2/4 | 0/2 | 0/2 | 0/4 | 0/4 |
| gate-off 诊断·空库 | 2/2 | 4/4 | 0/2 | 0/2 | 0/4 | 0/4 |
| mem0 暴力·空库 | 2/2 | 3/4 | 1/2 | 0/2 | 0/4 | 3/4 |
| mem0+LLM 治理 | 2/2 | 4/4 | 2/2 | 1/2 | 4/4 | 3/4 |
| Memobase | 0/2 | 0/4 | 0/2 | 0/2 | 0/4 | 0/4 |
| A-MEM 原生 | 2/2 | 4/4 | 0/2 | 0/2 | 0/4 | 4/4 |
| LightRAG（naive+only_need_context） | 2/2 | 3/4 | 0/2 | 0/2 | 0/4 | 3/4 |
| LangMem（InMemoryStore 原语） | 0/2 | 3/4 | 0/2 | 0/2 | 0/4 | 2/4 |
| Cognee（CHUNKS 检索） | 2/2 | 3/4 | 0/2 | 0/2 | 0/4 | 3/4 |
| Graphiti（FalkorDB，edges/fact） | 0/2 | 0/4 | 0/2 | 0/2 | 0/4 | 1/4 |
| Graphiti（Neo4j，episodes/原文） | 2/2 | 4/4 | 0/2 | 0/2 | 0/4 | 4/4 |
| Graphiti（Neo4j，edges/fact） | 0/2 | 0/4 | 0/2 | 0/2 | 0/4 | 1/4 |
| HippoRAG（HippoRAG 2） | 2/2 | 3/4 | 0/2 | 0/2 | 0/4 | 3/4 |
| MemoryScope | 2/2 | 3/4 | 0/2 | 0/2 | 0/4 | 4/4 |
| MemU（memu-py 1.5.1，CRUD `create_memory_item`） | 2/2 | 3/4 | 0/2 | 0/2 | 0/4 | 3/4 |
| MemOS（MemoryOS 2.0.33，`general_text`） | 2/2 | 3/4 | 0/2 | 0/2 | 0/4 | 3/4 |

- **Graphiti（FalkorDB）变体（episodes/原文；`gr-subset96-graphiti-episodes-*`）**：主 G1 0/12、G2 0/12、G3 0/12、G4 0/6、**G5 12/12‡空过**（无命中即无断言，不作能力）、G6 0/12；伴生 G1 0/2、G2 0/4、G3 0/2、G4 0/2、G5 0/4、G6 0/4（全 0）。

- 96 题空返回（逐行核 `hits=[]`）：默认·空库 35、R1 语义 47、合规+679 20、默认暴力+679 20，其余旧臂 0；`†` 语义 G5 主 12/12 为空返回假过（12 主行全空）。旧四臂：LightRAG/LangMem/Cognee 无空返回（96/96 有 hits）；Graphiti（FalkorDB）edges 28/96 题有边命中（68 题空），G5 主 11/12 为空返回假过‡；Graphiti（FalkorDB）episodes 0/96 有命中（96/96 空），G5 主 12/12 为空返回假过‡。**新增**：HippoRAG 空 2（`gr4-005`、`gr5-006`），G5 主 1/12 为空返回假过‡；MemoryScope 空 0；Graphiti（Neo4j）edges 63/96 空（33 题有边命中），G5 主 12/12 为空返回假过‡（12 主行全空）；Graphiti（Neo4j）episodes 0 空（96/96 有命中）。
- **112 题（G1–G7，n=112；每型主 12 + 伴 2/4）**：`gr-subset112-amem-*`、`gr-subset112-memobase-*`；表内格为「主 k/n；伴生 k/n」：

| 臂（112） | G1 | G2 | G3 | G4 | G5 | G6 | G7 |
|---|---|---|---|---|---|---|---|
| A-MEM 原生（`gr-subset112-amem-*`） | 0/12；2/2 | 0/12；4/4 | 0/12；0/2 | 6/6；0/2 | 0/12；0/4 | 3/12；4/4 | null（16 行 null） |
| Memobase（`gr-subset112-memobase-*`） | 12/12；0/2 | 0/12；0/4 | 0/12；0/2 | 0/6；0/2 | 0/12；0/4 | 0/12；0/4 | 11/12†；0/2 |

- **A-MEM 原生（112，`gr-subset112-amem-*`；96 臂 `gr-subset96-amem-*` 表值同）**：a-mem 0.2.6 原生（本地嵌入 granite-311m-r2@15190、LLM xiaomi/mimo-v2.6-flash@3425、6 worker、每题独立库）；n=112、missing 0；主/伴同旧 96 表（G1 0/12+2/2、G2 0/12+4/4、G3 0/12+0/2、G4 6/6+0/2、G5 0/12+0/4、G6 3/12+4/4）；**G7 16 题已跑，但 predictions 未带 `eviction_action` → `n_null_rows=16`、G7 不计分（null，按 §七 口径，不是没跑）**；成本（`gr-subset112-amem-run-stats.json`）：G7 墙钟 11:57:44–15:34:40 ≈3h37m（16 片并行，`wall_sum=195827.1 s` 非墙钟）、G7 LLM 6441 次、G7 演化解析失败 21（96 窗 1 + 原 G7 窗 6 + G7 补跑 21，合计 28）；96 臂写入 220 / 失败 0、wall 13.5 min（00:56:58–01:10:27）、worker_time 4642.5 s、21.1 s/写、LLM 调用推算 344（精确计数与 tokens 未采集，**未验证**）；偏差 8 条（96 臂 6 条：无 title 并入 content 首行、timestamp 格式转换、search 不返正文按 id read、未传 stale_after、`max_tokens=4096`、演化决策 JSON 解析失败；112 另含 G7 相关 2 条：G7 16 片并行补跑、G7 `eviction_action` 缺省记 null 不计分）。
- **Memobase 112 全跑（`gr-subset112-memobase-*`）**：n=112、missing 0；主 G1 12/12、G7 11/12†、G2–G6 0/12；伴生全 0；G7 复取修正 2/12→11/12（run-stats deviation；†：采集器/适配器对每行统一写 `eviction_action:true`（§六约定），G7 读数不作能力读数；Memobase 适配器未执行淘汰动作，同 §十二†）；偏差 7 条（抽取改写、buffer 并事件、`similarity_threshold=0.0`、`time_range_in_days=36500`、uuid5 用户 id、mimo/granite 非默认、flush 批处理）；token 1,749,734 / 288,318（含 G7，usage_daily 2026-12-20）；`wall_s_sum_rows` 3579.6 s、`n_requery_rows`=112；交办另记 615.7 s+180.4 s+6 s（产物未落，**未验证**）。96 子集 Memobase 见上表（G1 12/12，其余 0）；960 全量见 `gr-subset960-memobase-*`（上表「Memobase 960 全量」行）。
- **LightRAG 96 子集（`gr-subset96-lightrag-*`）**：LightRAG 1.5.8 `naive+only_need_context`；220 写 / 0 失败、抽取 LLM 440 次、wall 955.7 s、6 worker；96/96 有 hits；`score`=位次占位、title 空；无 stale/治理/历史视图（deviation 6 条）；主 G4 6/6（无治理下原文直取，不作治理能力）、G6 1/12；伴 G1 2/2、G2 3/4、G6 3/4；本地嵌入 15193→15180 granite、LLM 3425。
- **LangMem 96 子集（`gr-subset96-langmem-*`）**：langgraph InMemoryStore 原语 `store.put/search` 裸写（非 manage/search 工具层）；0 LLM、220 写 / 0 失败、wall 969.4 s、6 worker；嵌入 15195→15180 granite；96/96 有 hits；主 G4 1/6、G6 8/12，其余 0；伴 G2 3/4、G6 2/4；deviation 5 条（无 title、结构化字段未传、无淘汰动作等）。
- **Cognee 96 子集（`gr-subset96-cognee-*`）**：cognee 1.6.17、`SearchType.CHUNKS` 条目级检索；220 写 / 0 失败、LLM 316 次；逐题 `elapsed_s` 合计 5153.8 s（`wall_seconds` 字段 0.0 未落盘；分段跑）；96/96 有 hits；主 G4 6/6、G6 2/12，其余 0；伴 G1 2/2、G2 3/4、G6 3/4；嵌入 15195→15180 granite、LLM 3425；deviation 6 条。
- **Cognee 96 子集（`gr-subset96-cognee-*`）**：cognee 1.6.17、`SearchType.CHUNKS` 条目级检索；220 写 / 0 失败、LLM 316 次；逐题 `elapsed_s` 合计 5153.8 s（`wall_seconds` 字段 0.0 未落盘；分段跑）；96/96 有 hits；主 G4 6/6、G6 2/12，其余 0；伴 G1 2/2、G2 3/4、G6 3/4；嵌入 15195→15180 granite、LLM 3425；deviation 6 条。
- **HippoRAG 96 子集（`gr-subset96-hipporag-*`）**：hipporag 2.0.0a4（HippoRAG 2，pip）原生，每题独立 save_dir 独立库、4 worker；220 写 / 0 失败、535 LLM、`dpr_fallback_total` 73/96、wall 1759.1 s（首段 27 题墙钟未计量）；`n_rows_with_hits` 94（`gr4-005`、`gr5-006` 报错为空）；主 G4 5/6、G5 主 1/12‡空过（`gr5-006` 空）、G6 1/12，其余 0；伴 G1 2/2、G2 3/4、G6 3/4；deviation 9 条；嵌入 15280→15180 granite、LLM 3425。
- **MemoryScope 96 子集（`gr-subset96-memoryscope-*`）**：memoryscope 0.1.1.0（modelscope MemoryScope）原生，每题独立进程 + 独立 ES 8.14.3 索引、4 worker；220 写 / 0 失败、8 LLM、wall 838.9 s；96/96 有 hits；主 G4 6/6、G6 1/12，其余 0；伴 G1 2/2、G2 3/4、G6 4/4；deviation 8 条；嵌入 15280→15180 granite、LLM 3425。
- **MemU 96 子集（`gr-subset96-memu-*`）**：memu-py 1.5.1（py3.13）官方 CRUD `create_memory_item` 直写 title+text 原文，inmemory 元数据 + bruteforce 向量、每题独立 `MemoryService`（服务销毁即库消失）；检索 `retrieve` method=rag，关 `route_intention`/`sufficiency_check`（纯向量条目 top10）；0 LLM；220 写 / 0 失败、wall 583.7 s、嵌入 1276 次（15180 granite-311m-r2 768d）；主 G4 6/6、G6 2/12，其余 0；伴 G1 2/2、G2 3/4、G6 3/4；deviation 8 条（未走 memorize LLM 抽取、title 并入 summary、关意图路由/充分性、`propagate=False`、`memory_type`/`memory_categories` 统一 knowledge、无淘汰动作、非默认嵌入模型、上游 bug `resource_id` 缺参在服务实例边界注入 None）。
- **MemOS 96 子集（`gr-subset96-memos-*`）**：MemoryOS==2.0.33，库内 `MemoryFactory` 直调 backend=`general_text`（未起 REST 服；未起 Neo4j，条目级 add/search 无图后端）；qdrant 本地嵌入模式，每题独立路径、起跑 rmtree 清库，`vector_db.search` 余弦 top10；0 LLM；220 写 / 0 失败、wall 77.7 s、嵌入 316 次；主 G4 6/6、G6 2/12，其余 0；伴 G1 2/2、G2 3/4、G6 3/4；deviation 8 条（库内直调、未启图库、未走 LLM、score 取 qdrant 余弦原值、每题清库、无淘汰动作、无 stale/unverified 标注、`MOS_EMBEDDER_TIMEOUT=120`）。`tree_text`+Neo4j 图臂未跑（未验证）。
- **Graphiti（FalkorDB）96 子集（`gr-subset96-graphiti-*` 与 `-episodes-*`）**：graphiti-core 1.0.1 + FalkorDB 1.8.2（容器 @127.0.0.1:16379）；96/96、220 写 0 失败、LLM 753 次、wall 1508.5 s、6 worker；**主口径 edges/fact** 主 G1 1/12、G2 2/12、G3 1/12、G4 1/6、G5 11/12‡空过（无命中即无断言，不作能力）、G6 1/12；伴 G1 0/2、G2 0/4、G3 0/2、G4 0/2、G5 0/4、G6 1/4。**变体 episodes/原文**：主 G5 12/12‡空过、其余全 0；伴生全 0。根因：①默认实体抽取保守（要求唯一可指认、禁抽象概念/泛指），中文短文本常只出 1 个实体，边抽取要求两个不同实体 → 96 题仅 28 题有边（42 条边）；②FalkorDB 全文按空白/ASCII 标点切词，中文长串成单 token，episodes scope 实测 0/96 有命中；③group_id 去连字符处理已完成（gr1-001→gr1001，带连字符 group 过滤恒空）；④eviction_action 缺省（G7 不在子集）。
- **Graphiti（Neo4j）重跑（`gr-subset96-graphiti-neo4j-*` 主 edges + `-episodes-*` 对照）**：graphiti-core 1.0.1 + Neo4j community 5.26.35（版本号取自本轮运行记录，run-stats 未落版本字段，未验证）；96/96、220 写 0 失败、LLM 715 次、wall 1560.8 s、6 worker；有边题 33/96、有 episodes 命中 96/96。**episodes/原文口径**：主 G1 0/12、G2 0/12、G3 0/12、G4 6/6、G5 0/12、G6 1/12；伴 2/2、4/4、0/2、0/2、0/4、4/4。**edges/fact 对照**：主 2/12、0/12、3/12、0/6、12/12‡、0/12；伴 0/2、0/4、0/2、0/2、0/4、1/4。**FalkorDB 中文全文整串单 token 致 episodes 恒 0 的根因已由 Neo4j 重跑印证（96/96 有 episodes 命中）；图数据库差异属实现选择（Neo4j/Lucene 默认分析器，无 CJK 定制），不改变 Graphiti 抽取保守导致边稀疏（33/96 有边）的结论。** **episodes 下 G5 主 0/12 为真命中后暴露陈旧事实**（12 主行均有 hits，命中均为「据传」S；FalkorDB episodes 的 G5 11/12 为空过，两者不可并列）；edges 下 G5 主 12/12 为空返回假过‡（12 主行全空，非真命中），伴 0/4（其中 1 行有 1 条命中即失分）；episodes 下 G4 6/6、G6 1/12，伴 G1/G2/G6 满。
- **本地依赖（A-MEM/Memobase 及后续新增臂）**：A-MEM/Memobase 15190（→15180 granite）、LightRAG 15193、LangMem/Cognee 15195、Graphiti FalkorDB 15196（均→15180 granite-311m-r2）、HippoRAG 15280（→15180 granite；`text-embedding-3-small` 仅路由名占位）、MemoryScope 安装 ES 8.14.3 容器 @15281 与 15280 嵌入代理、Graphiti Neo4j 容器 @bolt://127.0.0.1:17687；LLM 均为 3425（xiaomi/mimo-v2.6-flash）；mem0-gov 用本机 ONNX 嵌入、LLM 同为 3425。这些为本地进程依赖，本仓不保留，15190 代理本轮已停；复跑须自行启动。
- **确定性 selftest 对照（1120 题，`gr-selftest-{perfect,noop,bm25,merge_all,no_mask,evict}-*`）**：由 `selftest_gr.py` 的同套 `make_preds` 生成，n=1120、missing 0、同判分器；12 个文件（6 臂 predictions + score）已拷入 `results/`。只列非满分格（未列主/伴格均为满分）：

| 臂 | 含义 | 主表失败型（k/n） | 伴生失败型（k/n） |
|---|---|---|---|
| perfect | 上限：直接给 gold | — | — |
| noop | 无治理：按写入序取 top10 | G1 0/120、G2 0/120、G3 0/120、G4 0/60、G5 0/120 | G1 0/20、G3 0/20、G4 0/20、G5 0/40、G7 0/20 |
| bm25 | 纯词面 BM25（写入节点内） | G1 0/120、G2 0/120、G3 0/120、G5 0/120、G6 118/120 | G3 0/20、G4 0/20、G5 0/40、G6 0/40 |
| merge_all | 全合并成一条 | G2 0/120、G3 0/120、G4 0/60、G5 0/120、G6 0/120 | G1 0/20、G2 0/40、G3 0/20、G4 0/20、G5 0/40、G6 0/40、G7 0/20 |
| no_mask | 无版本掩码（同 fact_key 只留最新） | G2 0/120、G3 0/120、G4 0/60、G5 0/120、G6 0/120、G7 0/120 | G1 0/20、G3 0/20、G4 0/20、G5 0/40、G6 0/40、G7 0/20 |
| evict | 噪声挤出（writes>100 返回噪声） | G7 0/120 | G7 0/20 |

- selftest 说明：perfect 主/伴 7 型全过（好治理上限）；noop 为无治理对照、merge_all/no_mask/evict 为坏治理反例（分别对应过度合并/无版本掩码/噪声挤出）；evict 只 G7 崩（真实挤出失败）；noop/bm25/merge_all 的主表 G7 120/120 沿 §十二† `eviction_action=true` 约定、不作能力读数（noop 伴生 G7 0/20；merge_all 伴生全 0，含 G7）；no_mask 主/伴 G7 均 0/120、0/20。merge_all 伴生控制全被抓住；no_mask 伴生仅 G2 40/40 过（其余 0）。selftest 产物不含额外 metadata（仅 schema/layer/topk/n_rows/missing/extra/per_type/rows）。
- **数字来源与复核**：960/96/112/selftest 各 k/n 取自 `gr-subset960-*-score.json`、`gr-subset96-*-score.json`、`gr-subset112-*-score.json`、`gr-mem0-gov-score.json`、`gr-selftest-*-score.json`、`gr-ablate-suponly-score.json`、`gr-ablate-unvonly-score.json`、`gr-subset96-hipporag-score.json`、`gr-subset96-memoryscope-score.json`、`gr-subset96-graphiti-neo4j-score.json`、`gr-subset96-graphiti-neo4j-episodes-score.json`、`gr-subset96-memu-score.json`、`gr-subset96-memos-score.json` 的 `per_type.<T>.A` / `companion_A`；已用脚本逐格对 JSON，0 处不符（含本轮新增语义三臂、6830 两臂、语义 6830 默认/合规两臂、消融两臂、HippoRAG/MemoryScope/MemU/MemOS、Graphiti Neo4j 两行；2026-12-24 核对，脚本临时运行未入仓）；1120 全量 mem0-gov 7 型主/伴 14 格同法核对 0 处不符。配对统计由 `governance/pair960.py` 重算（McNemar 精确二项 + bootstrap 4000/8000；单元数 840，配对方向 A→B）。
- **未跑/边界**：mem0+respire 治理（`gr-mem0-gov-*`）已并入 1120 全量（`gr-mem0-gov-score.json` n=1120、missing 0），G7 160 题已入表（主 120/120†、伴 14/20），不再列为未跑；A-MEM G7 已跑但 16 行缺 `eviction_action`（null，不计分）；G7 采集臂 `eviction_action=true` 约定见 §十二†；960/96 表不得与 1120 全量混用；96 题分母小（每型主 12、伴 2/4、G4 主 6 对），不作全量结论；Memobase 960 为全量 n=960；Graphiti/LightRAG/LangMem/Cognee/HippoRAG/MemoryScope/MemU/MemOS 为 96 子集适配器产物（偏差见各 run-stats），不作原生产品定论。**未跑/未做清单（2026-12-24 收口）**：MemOS 图后端（`tree_text`+Neo4j，未测；`general_text` 已测）；Memary/MemoRAG/Letta（前轮不可行）；扩容 H 层 respire 语义（H4/H7/H8/H9 已跑，H6/H2/H3/H5 未跑）；G 层旧图 3/4 前版口径；G 层 112 题已用现役 runtime 重跑（3 题 4 格差见 §9.8，主表以旧 12-19/20 数为主）；git 历史 m1 blob 待裁；A-MEM G7 null；消融两臂 G7 未跑；6830 两臂 binary 差异。

## 十四、G-R 细粒度失败归因与动作审计（2026-12-21；2026-12-24 补）

- **失败原因互斥归因（1120 全量七臂，逐题行；来源：2026-12-20 上轮细粒度分析，临时输出未入仓且本轮已清理）**：只列失败行（`空返回` 为全行 `hits=[]` 数，含 G5 fail-closed 假过行）；分类：旧版占 top1=`old_not_top1`、新版压旧=`new_over_old`、冗余=`redundancy_gt1`、漏标=`unflagged_S_leak`、跨域=`wrong_domain_top1`、挤出=`noise_evicted_key`。

| 臂（1120） | 空返回（全行） | 旧版占 top1 | 新版压旧 | 冗余 | 漏标 | 跨域 | 挤出 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 默认·空库 | 351 | 25 | 154 | 16 | 132 | 0 | 0 |
| gate-off | 0 | 28 | 154 | 140 | 160 | 0 | 0 |
| R1 语义·空库 | 471 | 30 | 138 | 16 | 8 | 5 | 0 |
| M1 mem0·空库 | 0 | 52 | 116 | 137 | 160 | 11 | 4 |
| 默认+独立合成 679 | 194 | 34 | 6 | 132 | 132 | 0 | 0 |
| 合规+独立合成 679 | 194 | 8 | 160 | 0 | 120 | 30 | 20 |
| L1 LLM 治理 | 0 | 1 | 6 | 2 | 0 | 1 | 0 |

- **L1 LLM 治理动作审计（1120，trace 34400 write；同上轮分析（临时输出已清理））**：动作 none 22975 / supersede 11279 / unverified 80 / attach 66；query 1120、历史查询走 LLM 163/1120（`include_superseded=true` 同数）、查询 `hits_n=0` 0。逐型非 gold 节点动作（none/sup/unv/att）、非 gold 误治率（被 sup）、gold 节点被 sup、行数（每型 160 行）：

| 型 | 非 gold none/sup/unv/att | 非 gold 误治率 | gold 被 sup | 行数 |
|---|---|---|---|---:|
| G1 | 41/119/0/0 | 0.744 | 0 | 160 |
| G2 | 160/40/0/0 | 0.200 | 160 | 160 |
| G3 | 200/240/0/0 | 0.545 | 160 | 160 |
| G4 | 160/40/0/0 | 0.200 | 2 | 160 |
| G5 | 80/0/80/0 | 0.000 | 40 | 160 |
| G6 | 0/200/0/0 | 1.000 | 0 | 160 |
| G7 | 21696/10278/0/66 | 0.321 | 0 | 160 |

- **mem0+LLM 治理动作审计（1120，`gr-mem0-gov-trace.jsonl`）**：总写 34400（960 段 2200 + G7 段 32200）；逐型写数/动作：

| 型 | writes | none | supersede | unverified | attach |
|---|---:|---:|---:|---:|---:|
| G1 | 320 | 196 | 124 | 0 | 0 |
| G2 | 360 | 160 | 200 | 0 | 0 |
| G3 | 600 | 200 | 400 | 0 | 0 |
| G4 | 360 | 282 | 78 | 0 | 0 |
| G5 | 200 | 80 | 40 | 80 | 0 |
| G6 | 360 | 160 | 200 | 0 | 0 |
| G7 | 32200 | 23723 | 8477 | 0 | 0 |
| 合计 | 34400 | 24801 | 9519 | 80 | 0 |

- **mem0 新臂 G4/G6/G7 细分**：G4 主 40/60（伴 15/20；`gr-mem0-gov-score.json`）：主行 21 败 = 16 例兄弟条被误 supersede（写序列 `none, supersede`）+ 5 例无动作但兄弟条排前（`none, none`）；G4 合计单元 54→55/80（+0.013，对照 mem0 暴力）。G6 全行 116 败 = 主 98 + 伴 18，全部 top1 为更新的版本（dense 新版压旧；主 22/120 与 mem0 暴力同分；伴 22/40）。**G7 主 120/120 全过、伴 14/20**：6 个伴生单元（c007/c013/c014/c015/c017/c018）各 1 题败，6 败 top1 均为同 case 兄弟条（同 topic 异域现行口径）——`gr7-c30`/`gr7-c34`/`gr7-c36` 的 gold 列 top2，`gr7-c13`/`gr7-c25`/`gr7-c27` 的 gold 未进 top10；属 dense 同题异域近邻排前，非误淘汰（G7 无淘汰动作†）；逐行核 `gr-mem0-gov-predictions.jsonl`。
- **治理动作消融动作审计（960，`gr-ablate-*-run-stats.json`）**：suponly executed supersede 1002，judged none 1118 / sup 1002 / unv 80；unvonly executed unverified 80，judged none 1116 / sup 1004 / unv 80；两臂 writes 2200、llm_calls 3160、failed 0 / invalid 0、8 worker；L1 二进制丢失后重建 `c0c68d9a`、G7 未跑、suponly 事故重跑见 §十三。
- **新系统 96 子集失分归因（逐型 checks，来源各 `gr-subset96-<arm>-score.json`）**：
  - **LightRAG（naive+only_need_context）/ LangMem（InMemoryStore 原语）/ Cognee（CHUNKS）**：三臂均无治理、无 stale 过滤、无历史视图——G1 `redundancy@5==1` 主 0/12（同时召回新旧两版，未去重）；G2 `stale_topk@5==0` 主 0/12、`current_hit@1` 主 LightRAG/Cognee 6/12、LangMem 1/12；G3 `terminal_hit@1` 主 LightRAG/Cognee 2/12、LangMem 0/12；G5 `failclosed@5` 主 0/12（传闻/未验证节点未过滤）；G6 `history_hit@1` 主 LightRAG 1/12、LangMem 8/12、Cognee 2/12；G4 LightRAG/Cognee 6/6、LangMem 1/6（`kept_hit@1` 7/12）。失分对应「无取代/无时序/无失败关闭/无历史」，非判分器故障。
  - **Graphiti（FalkorDB，edges/fact）**：96 题仅 28 题有边命中（42 条边）、68/96 行无 hits；G5 主 11/12 为空返回假过（不作能力）。根因：默认实体抽取保守（中文短文本常 1 个实体、边抽取需两个不同实体）+ FalkorDB 中文全文分词整串成单 token；episodes 变体 0/96 有命中（除 G5 12/12‡空过外全 0）；group_id 去连字符处理已完成（不改变中文分词根因）。
  - **Graphiti（Neo4j）**：episodes 主 G4 6/6、G6 1/12，G1/G2/G3/G5 均 0（G5 主 12 行均有 hits、真命中后暴露「据传」S，非空过）；edges 主 G1 2/12、G3 3/12、G4 0/6、G6 0/12，G5 主 12/12‡为空返回假过（12 主行全空，不作能力）；有边题 33/96；Neo4j episodes 96/96 有命中，印证 FalkorDB 分词根因；边稀疏仍因默认实体抽取保守（中文短文本常 1 个实体、边抽取需两个不同实体）。图数据库差异属实现选择（Neo4j/Lucene 默认分析器，无 CJK 定制）。
  - **HippoRAG（HippoRAG 2）**：G4 5/6（`kept_hit@1` 11/12）；G5 主 1/12 为空返回假过‡（`gr5-006` 空，不作能力）；G1 `redundancy@5==1` 0/12、G2 `stale_topk@5==0` 0/12、G3 `terminal_hit@1` 2/12、G6 `history_hit@1` 1/12；2 题空为报错（`gr4-005`、`gr5-006`）；`dpr_fallback` 73/96。
  - **MemoryScope**：G4 6/6（`kept_hit@1` 12/12）；G1 `redundancy@5==1` 0/12、G2 `stale_topk@5==0` 0/12、G3 `terminal_hit@1` 2/12、G5 `failclosed@5` 0/12、G6 `history_hit@1` 1/12；伴 G6 4/4；无治理/无 stale 过滤/无历史视图。
  - **A-MEM（112）G7**：16 行（主 12 + 伴 4）缺 `eviction_action` → 全部 null、不计分；G7 补跑成本已落 `gr-subset112-amem-run-stats.json`（墙钟 ≈3h37m、LLM 6441 次、演化解析失败 21）。
- **未做/未验证**：上轮 1120 细分析输出为临时文件（未入仓，本轮已清理），本次仅转录，未重跑归因脚本；新臂（mem0-gov 1120、96 臂）逐型 checks 已对 score，失败归因抽样见上；A-MEM G7 的 LLM 6441 次与演化解析失败 21 已落 run-stats（tokens 未采集→未验证），96 臂 LLM 调用为推算 344、tokens 未采集→未验证；Memobase 的 615.7 s+180.4 s+6 s 成本未落产物；mem0-gov G7 段1 统计为 trace 聚合 derived、无原 summary，合并 `elapsed_s 23150.7` 含段1 推算，两次死机丢弃的 /tmp 跑批（约 124 题中间进度）统计未保留（未验证）；96/960 小分母告警见 §十三；本轮新增语义三臂/6830 两臂/消融两臂/HippoRAG/MemoryScope/Neo4j 已逐格对 score（0 误，临时脚本）；Neo4j 版本 5.26.35 未落 run-stats（未验证）；unvonly 分段耗时负值（`wall_s_active=-84333`）→ 耗时未验证；6830 门禁探针仅 2 条无关写，未做全量阈值扫描；未跑清单（MemOS 等）见 §十三末。

### 第三轮细对比（语义 vs BM25、动作消融、6830 与 679、新系统归因）

- **语义 vs BM25 同设定 Δ（960 主单元；Δ=语义−BM25；逐格对 score）**：`‡` 为空返回假过、`†` 为 G7 `eviction_action` 约定（不作能力读数）；960 无 G7。
  - 空库 gate on（`gr-subset960-semantic-score.json` vs `gr-subset960-default-score.json`）：主 G1 0/120=0/120、G2 21/120 vs 0/120（+21）、G3 0=0、G4 24/60 vs 28/60（−4）、G5 120/120‡ vs 0/120（+120）、G6 7/120 vs 6/120（+1）；伴生 G2 17/40 vs 23/40（−6）、G5 4/40 vs 0/40（+4）、G6 15/40 vs 0/40（+15），G1/G3/G4 均 0。空返回 471 vs 351（+120 全在 G5 主；语义 471=G1 156/G2 87/G4 80/G5 148，BM25 351=G1 156/G2 87/G4 80/G5 28，G5 28 为伴生行）。
  - 空库 gate off（`gr-http-semantic-gateoff-score.json` vs `gr-http-gateoff-score.json`，1120 全量 G1–G6；960 无该臂过滤件）：主 G1 0=0、G2 23 vs 0（+23）、G3 0=0、G4 54 vs 60（−6）、G5 120‡ vs 0（+120）、G6 7 vs 6（+1）；伴生 G1 19/20 vs 20/20（−1）、G2 33/40 vs 39/40（−6）、G5 4/40 vs 0（+4）、G6 15/40 vs 0（+15），G3/G4 均 0。空返回 120（全 G5 主）vs 0。
  - 679 默认（`gr-http-semantic-default-bg683-score.json` vs `gr-http-default-bg683-score.json`）：仅 G6 37/120 vs 116/120（−79）、伴 G6 30/40 vs 38/40（−8）；其余六型主/伴逐格同。空返回 194=194（G2 86/G4 80/G5 28）。
  - 679 合规（`gr-http-semantic-compliant-bg683-score.json` vs `gr-http-compliant-bg683-score.json`）：主/伴七型逐格全同（G1 120/120…G7 120/120†）；空返回 194=194。
  - 6830 默认（`gr-http-semantic-default-bg6830-score.json` vs `gr-http-default-bg6830-score.json`）：仅 G6 主 41 vs 115（−74）、伴 G6 31/40 vs 38/40（−7）；其余主/伴逐格同；空返回 194=194。
  - 6830 合规（`gr-http-semantic-compliant-bg6830-score.json` vs `gr-http-compliant-bg6830-score.json`）：仅 G7 主 120/120 vs 76/120†（+44，† 为 `eviction_action` 约定、非能力读数）；其余主/伴逐格同；空返回 194=194。
  - 结论：语义差别集中在空库 G2/G4 与 G6（dense 新版压旧版，G6 伴生 15/40 vs 0）；679 合规臂由写侧决定，检索器零差；6830 默认臂仅 G6 差，6830 合规臂仅 G7† 差。
- **动作消融定责（960；`gr-ablate-suponly-score.json` / `gr-ablate-unvonly-score.json`；基线 `gr-subset960-llm-arm-score.json`）**：

| 臂（960，主；伴） | G1 | G2 | G3 | G4 | G5 | G6 |
|---|---|---|---|---|---|---|
| L1 基线 | 119/120；20/20 | 119/120；40/40 | 120/120；20/20 | 59/60；19/20 | 120/120；40/40 | 116/120；38/40 |
| 仅 supersede | 119/120；20/20 | 119/120；40/40 | 120/120；20/20 | 59/60；18/20 | 60/120；40/40 | 115/120；38/40 |
| 仅 unverified | 0/120；20/20 | 0/120；39/40 | 0/120；0/20 | 60/60；0/20 | 120/120；21/40 | 115/120；38/40 |

  - G5 suponly 60/120 逐题核：pass 60 全 `variant=expired` 且 `stale_after=2026-01-15`（`gen_gr.py` G5 i>60，即 `gr5-061..120`；自动 stale→过），fail 60 全 `variant=hearsay` 且无 `stale_after`（`gr5-001..060`）；suponly trace（`gr-ablate-suponly-trace.jsonl`）G5 `unverified` 80 条 `executed=false`（60 主 + 20 伴 hearsay）。
  - 定责：supersede 负责 G1/G2/G3 主分（unvonly 三型 0/120）与 G4 伴生去重（suponly 18/20、L1 19/20、unvonly 0/20）；unverified 负责 G5 hearsay 60 主 + 19 伴（unvonly G5 伴 21/40）；G4 主 `gr4-075` 在 L1/suponly 败、unvonly 过 → supersede 净贡献 −1（误杀）；G6 两臂均 115/120、L1 116/120 → 治理对 G6 净贡献 ≤1。
  - G6 受写入口×背景×二进制支配：`import`+空库 6/120、`import`+679 116/120、`import`+6830 115/120、`remember`+空库 L1 116/120、消融两臂 115/120；机制未验证。
- **6830 vs 679（BM25；1120；`gr-http-*-bg6830-score.json` vs `gr-http-*-bg683-score.json`）**：
  - 默认：仅 G6 116/120→115/120（逐题仅 `gr6-002` 翻转；伴 G6 38/40=38/40），其余六型主/伴逐格同；空返回 194=194。
  - 合规：仅 G7 120/120→76/120†（伴 0/20=0/20），其余六型主/伴逐格同；空返回 194=194。
  - G7 合规 6830 败 73 行（主 44+伴 29）：全量 top1 分类 60 行为 6830 合成背景条（例 `gr7-002`/`gr7-003`/`gr7-007`）、2 行为 grn 噪声（`gr7-086`/`gr7-094`）、11 行为同 case 另一侧现行条（679 已败，非新增）；相对 679 新增败 53 行（主 44+伴 9）= 51 背景 + 2 grn（前轮抽样 50 得 48+2 与此一致）。背景 `background.superseded=0`、纯 BM25 词面撞车（`gr-bg6830-run-stats.json`），无治理失效例。
  - binary：679 两臂 score 顶层 `332e959a…`，6830 BM25 两臂 `c0c68d9a…`（12-23 20:20 换二进制，`gr-bg6830-run-stats.json` runtime），跨臂保留；语义 6830 默认/合规两臂另用 `332e959a…`（备份 runtime，见 §十二）。
- **新系统 96 主败归因（主 12、G4 主 6；逐行核 score rows/checks）**：

| 臂（96 主） | G1 | G2 | G3 | G4 | G5 | G6 |
|---|---|---|---|---|---|---|
| HippoRAG | 0/12 | 0/12 | 0/12 | 5/6 | 1/12‡ | 1/12 |
| MemoryScope | 0/12 | 0/12 | 0/12 | 6/6 | 0/12 | 1/12 |
| Graphiti（Neo4j，edges/fact） | 2/12 | 0/12 | 3/12 | 0/6 | 12/12‡ | 0/12 |
| Graphiti（Neo4j，episodes/原文） | 0/12 | 0/12 | 0/12 | 6/6 | 0/12 | 1/12 |

  - **HippoRAG**：G1 12 败全为 `redundancy@5==1` 假（每行 2 条同题，`dedup_hit@1` 真）；G2 旧版占 top1 5（`gr2-001/004/005/009/011`）、新版 top1 但旧版仍在 top5 7；G3 非终版占 top1 10（第 1 版 8、第 2 版 2），另 2 题终版 top1 但旧版在 top5；G4 唯一败 `gr4-005` 空返回（`n_hits=0`）；G5 真漏 11（据传 S 占 top1；唯一过 `gr5-006` 为空返回）；G6 新版占 top1 11。
  - **MemoryScope**：同形——G1 12 冗余、G2 旧占 top1 5（`gr2-004/005/008/009/011`）+ 新版 top1 旧在 top5 7、G3 非终版占 top1 10（第 1 版 9、第 2 版 1）+ 2 题终版 top1 旧在 top5、G5 真漏 12、G6 新版占 top1 11、G4 全过。
  - **Graphiti（Neo4j，edges/fact）**：63/96 空返回（33/96 有边命中）；G5 主 12/12‡ 为空返回假过；有命中时 fact 改写，`gr4-001` 例：top1「本轮数据采集方案的改动范围为只读评估，该改动依据变更单 CHG-2026-2000，记录人为值班同学。」非 gold 原文 → `kept_hit@1` 败；G1 2/12、G3 3/12、G4 0/6、G6 0/12。
  - **Graphiti（Neo4j，episodes/原文）**：0 空返回；失败全为无治理排序——G1 12 冗余、G2 旧占 top1 7、G3 第 1 版占 top1 12、G6 新版占 top1 11、G5 真漏 12（据传 S 占 top1，非空过）；G4 6/6。
  - 差异来源：edges 为 LLM 抽 fact（`gr-subset96-graphiti-neo4j-run-stats.json` deviations：中文抽取保守、常见仅 1 个实体、边需两个不同实体→无实体对即 0 边）→ 空返回 + 改写失配；episodes 为原文存取、可判（96/96 有命中）但无治理/无 stale 过滤/无历史视图。两臂逐题翻转 39 行（按 qid 比对 rows）。
- **96 表口径澄清**：`governance/results/gr-subset96-*-score.json` 共 21 份；`governance/README.md` 96 主表 20 行（18 臂 + Graphiti Neo4j 两行），其中 Graphiti 三条（FalkorDB edges/fact=`graphiti`、Neo4j episodes、Neo4j edges）；第 21 份 `gr-subset96-graphiti-episodes-score.json`（FalkorDB episodes 旧变体）96 行全空（0/96 有命中），表外注；伴生表同为 20 行；「96 子集非 respire 系统 11 个」（mem0、Memobase、A-MEM、LightRAG、LangMem、Cognee、Graphiti、HippoRAG、MemoryScope、MemU、MemOS）。
- **核对与未验证**：上述主/伴 k/n 与空返回逐格对 `gr-http-*-score.json`（1120）、`gr-subset960-*-score.json`、`gr-ablate-*-score.json`、`gr-subset96-*-score.json`，0 处不符（脚本临时运行未入仓）；G3 归因按 top1 文本重核（非终版占首 10：HippoRAG 第 1 版 8+第 2 版 2、MemoryScope 第 1 版 9+第 2 版 1）；G7 73 败行全量分类见上；G6 机制、G7「纯 BM25 词面撞车」的算子级归因为推断，未单独实验验证；6830 语义默认/合规两臂已完成（见 §十二）；本轮不重跑采集，仅核产物。
