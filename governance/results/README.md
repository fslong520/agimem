# G 治理层实测产物（2026-12-19）

本目录 G 层 6 个有效实测臂（R1/R2/M1/R3/R4/L1），每臂一份 `*-predictions.jsonl` 与一份 `*-score.json`。数字与 `../README.md` §九 一致；
判分口径见 `../README.md` §七（A 缺预测记 0 / B 剔除缺预测重归一；Wilson 95% CI，z=1.95996；不合成总分）。
另有作废 LLM 臂产物（`g-llm-arm*`、`g-llm-arm2*`），不得引用，见文末。

**背景整改（2026-12-20）**：R3/R4 原真库背景产物（G 层 4 份、G-R 层 4 份，共 8 份）已撤出仓并彻底删除，不入仓、不再保留明文（含真库标识/正文；前轮审计计数（484 UUID/10 邮箱等）为当时记录，现无法独立复验→旧集未验证），声明见 [WITHDRAWN-bg-realdata-20261220.md](WITHDRAWN-bg-realdata-20261220.md)。G 层 R3/R4 用 `gr_facts` 模板合成背景 683 重采（`gsbg0001..0683`，`background_kind=synthetic`）；G-R 层较早两版背景臂（真库采样版、`gr_facts` 同源版，同源版与题树交集 554/678）均作废，终版改用独立合成背景 679（`grsbg2001..2679`，17 个唯一域（16 个 40 题词域 + 1 个 39 题词域），`background_kind=synthetic_disjoint`，与 `gr_tree`/`gold` 零交集，见 `gr-bg-synthetic-679.json`），同名槽位覆盖；旧背景数字一律不得引用。

**标识脱敏**：LLM 臂 trace（`g-llm-arm-trace.jsonl`、`g-llm-arm2-trace.jsonl`、`g-llm-arm3-trace.jsonl`、`g-llm-arm-sample-trace.jsonl`、`gr-llm-arm-trace.jsonl`）中的隔离实例记录 UUID 已按确定性映射替换为 `iso-00001` 起的合成 id（跨文件一致，引用同步，其余字段与数字未改）；`gr-mem0-gov-trace.jsonl` 的 29438 个唯一隔离 UUID（138559 处，候选 `id` / `old_id`）已按字典序确定性映射为 `mem-00001..mem-29438`（同一 UUID 全文一致；1120 全量合并后 35525 行逐行 JSON 可解析，动作/分数/时间字段未改；无绝对账号路径、真库 UUID 残留）。本轮新产物（`gr-mem0-gov-*`、`gr-subset96-*`、`gr-subset112-*`、`gr-subset960-*`、`gr-selftest-*`）中的绝对账号路径已替换为 `<HOME>/…` 或仓内相对路径；结果目录无真库 UUID；`gr-mem0-gov-trace.jsonl` 已脱敏（mem-00001..29438）。

| 臂 | 预测 | 判分 | 背景 | 关键 metadata |
|---|---|---|---|---|
| R1 respire3 默认·空库 | `g-http-predictions.jsonl` | `g-http-score.json` | 0 | 无（空库 `/import`；G5 过期节点 `/remember`） |
| R2 gate-off 诊断·空库 | `g-http-gateoff-predictions.jsonl` | `g-http-gateoff-score.json` | 0 | 无（同 R1，`RESPIRE3_ABSTAIN_GATE=0`） |
| M1 mem0·空库 | `g-mem0-predictions.jsonl` | `g-mem0-score.json` | 0 | 无（`add(infer=False)`） |
| R3 respire3 默认 + 合成 683 背景 | `g-http-default-bg683-predictions.jsonl` | `g-http-default-bg683-score.json` | 合成 683（`gsbg0001..0683`） | `arm=default, background=683, background_kind=synthetic, restore=per_question, write_mode=import` |
| R4 respire3 合规 + 合成 683 背景 | `g-http-compliant-predictions.jsonl` | `g-http-compliant-score.json` | 合成 683（`gsbg0001..0683`） | `arm=compliant, background=683, background_kind=synthetic, restore=per_question, write_mode=remember` |
| L1 respire3 + LLM 治理（mimo）·空库 | `g-llm-arm3-predictions.jsonl` | `g-llm-arm3-score.json` | 0 | `arm=llm-mimo, background=0, round=arm3, prompt_policy=clean-prompt, prompt_sha256=4bdb86d8…, binary_sha256=3b5c55ad…`；trace `g-llm-arm3-trace.jsonl`（2309.3 s / 3440 writes / 3552 calls / 均 4950.5 ms） |

- 6 个有效臂均 `missing_predictions=[]`、`n_null_rows=0`，A 与 B 逐格同值；逐列数字见 `../README.md` §9.2/§9.3。
- R3/R4 的预测每一行与 score 顶层带 `arm/background/restore/write_mode`（`../README.md` §9.4）；L1 的 score 顶层带 prompt/二进制 metadata；其余三臂无。
- 命令与耗时见 `../README.md` §9.6；R2、M1 耗时未记录。
- R3/R4 运行计数（`g-bg-synth-run-stats.json`）：R3 4 分片 `imported 3440`、wall 522.6 s；R4 6 分片 `created 3440` / `gate_required 3271` / `supersede_ok 3271`、wall 630.2 s；`background_after` 683/0、`superseded_changed 0`、`added_rows 0`。
- G6：L1 主 10/12 + 伴生 3/4，3 败（`g6-007`/`g6-008` 主，`g6-c02` 伴生）为 `include_superseded=1` 纯 BM25 排序/平分残差（旧版在命中内非 top1），非流程错（`../README.md` §9.5）。
- L1 只在空库跑，合成 683 背景未跑（未验证）。
- 复核：README §9.2/§9.3 的每个 k/n 已与对应 `score.json` 的 `per_type.<T>.A/B/companion_A` 逐格比对，0 处不符。

## G-R 层（1120 题，2026-12-19～20）

7 臂 score 均 `n_rows=1120`、`missing_predictions=[]`、各型 `n_null_rows=0`，A/B 同值；题集 `governance/dataset/gr_evalset.jsonl`，判分口径见 `../README.md` §七，完整表与边界见 `../README.md` §十二。摘要按「主 G1–G7；伴生 G1–G7」顺序。

| 臂 | 预测 | 判分 | 口径 / 关键 metadata | 数字摘要（主；伴生） |
|---|---|---|---|---|
| 默认·空库（BM25，gate on） | `gr-http-default-predictions.jsonl` | `gr-http-default-score.json` | 空库每 q 清场、BM25、gate on、`/import`、binary `332e959a…` | 0/120, 0/120, 0/120, 28/60, 0/120, 6/120, 120/120†；0/20, 23/40, 0/20, 0/20, 0/40, 0/40, 20/20† |
| gate-off 诊断·空库（BM25） | `gr-http-gateoff-predictions.jsonl` | `gr-http-gateoff-score.json` | 同默认 + `RESPIRE3_ABSTAIN_GATE=0`；仅 gate 诊断 | 0/120, 0/120, 0/120, 60/60, 0/120, 6/120, 120/120†；20/20, 39/40, 0/20, 0/20, 0/40, 0/40, 20/20† |
| R1 语义·空库（gate on） | `gr-http-semantic-predictions.jsonl` | `gr-http-semantic-score.json` | semantic、gate on、空库每 q 清场、双 embed 分流 2 片、binary `332e959a…`、2h11m；空返回 471（主 371：G1 116/G2 71/G4 64/G5 120） | 0/120, 21/120, 0/120, 24/60, 120/120‡, 7/120, 120/120†；0/20, 17/40, 0/20, 0/20, 4/40, 15/40, 20/20† |
| M1 mem0·空库 | `gr-mem0-predictions.jsonl` | `gr-mem0-score.json` | mem0 `add(infer=False)`、bge-m3 ONNX + chroma、4 分片、2h55m | 0/120, 0/120, 0/120, 54/60, 0/120, 22/120, 120/120†；18/20, 12/40, 2/20, 0/20, 0/40, 22/40, 16/20 |
| R3 默认+独立合成背景 679（BM25） | `gr-http-default-bg683-predictions.jsonl` | `gr-http-default-bg683-score.json` | `arm=default, background=679, background_kind=synthetic_disjoint, restore=per_question, write_mode=import, retriever=bm25, abstain_gate=on, binary=332e959a…, shards=6`；独立合成 679（`grsbg2001..2679`，17 个唯一域（16 个 40 题词域 + 1 个 39 题词域），0 superseded，与 `gr_tree`/`gold` 零交集）；342.8 s；`imported 34400`（`gr-bg-synth-run-stats.json`） | 0/120, 0/120, 0/120, 28/60, 0/120, 116/120, 120/120†；20/20, 16/40, 0/20, 0/20, 0/40, 38/40, 20/20 |
| R4 合规+独立合成背景 679（BM25） | `gr-http-compliant-bg683-predictions.jsonl` | `gr-http-compliant-bg683-score.json` | `arm=compliant, background=679, background_kind=synthetic_disjoint, restore=per_question, write_mode=remember, retriever=bm25, abstain_gate=on, binary=332e959a…, shards=12`；1975.9 s；`gr-bg-synth-run-stats.json`：created 34400 / gate_required 32320 / supersede_ok 32320、`background_after 679/0`、`superseded_changed 0`、`added_rows 0` | 120/120, 50/120, 120/120, 0/60, 0/120, 0/120, 120/120†；0/20, 16/40, 0/20, 10/20, 12/40, 0/40, 0/20 |
| L1 LLM 治理·空库 | `gr-llm-arm-predictions.jsonl` | `gr-llm-arm-score.json` | 空库、8 并发、mimo-v2.6-flash、`prompt_sha256=4bdb86d8…`、`binary_sha256=3b5c55ad…`（与 G 层 arm3 同）、21862.4 s（6.07h）、writes 34400、llm_calls 35520、llm_ms_avg 4661.1、动作 supersede 11279 / attach 66 / unverified 80 / none 22975、failed 0 / invalid 0；trace `gr-llm-arm-trace.jsonl` | 119/120, 119/120, 120/120, 59/60, 120/120, 116/120, 120/120†；20/20, 40/40, 20/20, 19/20, 40/40, 38/40, 20/20 |

- † G7 的 `eviction_action:true` 系采集器统一写入的字段约定（`../README.md` §六/§七），不作能力读数。
- ‡ R1 的 G5 120/120 为空返回假过（G5 主 120 题 `hits=[]`）；R1 空返回共 471 题（伴生 100：G1 40/G2 16/G4 16/G5 28）。默认·空库（BM25）、gate-off 诊断、M1、L1 四臂主行无空返回；R3/R4 空返回见下条。同类假过亦见 G 层默认 BM25（R1）的 G5 12/12（`../README.md` §9.5）。
- 空返回披露：R3/R4 各 194/1120 题 `hits=[]`（同一批 qid，全部判负；G2 86、G4 80、G5 28；主 134：G2 70/G4 64，伴生 60：G2 16/G4 16/G5 28）；抽取例 `abstained=true, abstain_reason=oov_content_span:交接核对`（运行时响应，未做独立归因）。
- 口径边界：G-R 的 R3/R4 为 BM25 口径（G 层 R3/R4 为 semantic），不可逐格横比；背景为独立合成 679（`grsbg2001..2679`，17 个唯一域（16 个 40 题词域 + 1 个 39 题词域），与 `gr_tree`/`gold` 零交集），非 G 层合成 683（`gsbg0001..0683`）同集；G-R 较早两版背景臂（真库采样版、`gr_facts` 同源版，同源版与题树交集 554/678）均作废（真库版声明 [WITHDRAWN](WITHDRAWN-bg-realdata-20261220.md)，原件已彻底删除、旧集未验证），终数不可与旧数或 G 层原 semantic 背景数横比；G-R 语义合成背景双臂、语义 R2 gate-off 未跑（未验证）。
- 复核：以上 7 臂每个 k/n 已与对应 `score.json` 的 `per_type.<T>.A` / `companion_A` 逐格比对，0 处不符。

## G-R 子集、跨系统与确定性对照（2026-12-21）

- **960 题（G1–G6）**：`gr-subset960-<arm>-score.json`，`<arm>` ∈ {default, gateoff, semantic, compliant-bg683, http-default-bg683, mem0, mem0-gov, llm-arm} 为全量 predictions 按 qid 过滤重判（`gr-subset960-http-default-bg683-score.json`：`gr-http-default-bg683-predictions.jsonl` 按 960 qid 过滤重判，n=960、missing 0，主 G1–G6 0/120、0/120、0/120、28/60、0/120、116/120，伴生 20/20、16/40、0/20、0/20、0/40、38/40）；`gr-mem0-gov-*` 为 1120 全量新臂（`collect_mem0_gov.py`；`gr-mem0-gov-predictions.jsonl` 1120 行、`gr-mem0-gov-trace.jsonl` 35525 行、`gr-mem0-gov-score.json` n=1120/missing 0、`gr-mem0-gov-run-stats.json`；G1–G6 960 段 + G7 160 题补跑合并，G7 主 120/120†、伴 14/20；960 段 writes 2200、llm_calls 3160、llm_ms_avg 3290.3 ms、elapsed 1976.2 s；G7 段 writes 32200、llm_calls 32360、llm_ms_avg 3172.3 ms、动作 sup 8477 / none 23723 / unv 0 / att 0；全量 writes 34400、llm_calls 35520、llm_ms_avg 3182.8 ms、动作 sup 9519 / none 24801 / unv 80 / att 0；G7 两段墙钟≈5.88 h（段1 37 题 derived≈5376 s、段2 123 题 15798.5 s），`elapsed_s 23150.7` 含段1 derived 推算；12-21 两次死机丢弃的 /tmp 跑批（约 124 题中间进度）统计未保留；G7 段件 `gr-mem0-gov-g7-{predictions.jsonl,trace.jsonl,run-stats.json}`、子集 `gr-subset960-mem0-gov-score.json`（960 分见此件，原 960 备份两件已删） / `gr-subset112-mem0-gov-score.json`（G7 主 12/12†、伴 2/2（†同 §十二）））；`gr-subset960-memobase-*` 为 Memobase 960 全量（`gr-subset960-memobase-{predictions,run-stats,score}`，n=960、missing 0、failed 0，dataset `../dataset/gr_subset960_noG7_evalset.jsonl` sha256 `e3fa94f9…f2dc8`；主 G1 119/120、G2 0/120、G3 1/120、G4 0/60、G5 11/120、G6 0/120，伴 G1 0/20、G2 1/40、其余 0；本轮 +2,008,711 tokens 为跨臂月度计数差（2,038,052→4,046,763），run-stats 内起止读数仅覆盖 8 题重跑段（差 31,074），全量段逐段归因未验证、`wall_s_sum_rows` 38443.3 s、偏差 9 条（本轮未做复取、写入口径等，照 run-stats））。旧「96 条占位预测/864 missing/禁用」记录已随 960 全量重跑失效，不再适用。
- **数据集行**：`gr_subset96_noG7_evalset.jsonl`（n=96，sha256 `6c1faa78…93fe`）；`gr_subset112_evalset.jsonl`（n=112，sha256 `1c4d3b86…34ec5`）；`gr_subset960_noG7_evalset.jsonl`（n=960，sha256 `e3fa94f9…f2dc8`）。
- **96 题（G1–G6）**：`gr-subset96-<arm>-score.json` 14 臂（amem、http-default、http-gateoff、http-semantic、mem0、mem0-gov、http-default-bg683、http-compliant-bg683、llm-arm、memobase、lightrag、langmem、cognee、graphiti）；`gr-subset96-{amem,lightrag,langmem,cognee,graphiti}-{predictions,run-stats}.json`；Graphiti 另有 `gr-subset96-graphiti-episodes-{predictions,score}.json`（episodes 变体，与 edges 主口径分列）；数据集 `../dataset/gr_subset96_noG7_evalset.jsonl`；G7 不在 96 子集（A-MEM 112 的 G7 见下）。新四臂成本/偏差见各 `run-stats`：LightRAG wall 955.7 s/6 worker/440 LLM、LangMem 969.4 s/6 worker/0 LLM、Cognee 逐题 elapsed 合计 5153.8 s/316 LLM、Graphiti 1508.5 s/6 worker/753 LLM（96 题仅 28 题有边、42 条边）。
- **112 题**：`gr-subset112-<arm>-score.json` 10 份（7 全量臂 + memobase + amem-112 + mem0-gov）、`gr-subset112-memobase-{predictions,run-stats}.json`、`gr-subset112-amem-{predictions,run-stats}.json`、`gr-subset112-subset-stats.json`（源/子集 sha 与 qid 表）；Memobase 主 G1 12/12、G7 11/12†（复取修正 2→11/12；†：采集器/适配器对每行统一写 `eviction_action:true`（§六约定），G7 读数不作能力读数；Memobase 适配器未执行淘汰动作，同 §十二†），其余主 0、伴生全 0，token 1,749,734/288,318；A-MEM 112 主/伴同 96 表，G7 16 行已跑但缺 `eviction_action` → `n_null_rows=16`、不计分（null，非没跑），G7 墙钟 ≈3h37m、LLM 6441 次、演化解析失败 21；mem0-gov 112 子集 `gr-subset112-mem0-gov-score.json` G7 主 12/12†、伴 2/2。
- **确定性 selftest（1120 题）**：`gr-selftest-{perfect,noop,bm25,merge_all,no_mask,evict}-{predictions.jsonl,score.json}`（12 文件，`selftest_gr.py` 同套 `make_preds`/`score_g.py`，n=1120、missing 0）；perfect 7 型主/伴全过，失败型别与上限下限见 `../README.md` §十三。
- **口径/复核**：960/96/112 子集不得与 1120（或相互）混表；小分母见 `../README.md` §十三。新表全部 k/n 已与对应 score 的 `per_type.<T>.A` / `companion_A` 逐格比对，0 处不符；细归因与动作审计见 `../README.md` §十四。

## 作废臂（不得引用）

`g-llm-arm-*`（含 `g-llm-arm-sample-*`）与 `g-llm-arm2-*` 及其 score（`g-llm-arm-score.json`、`g-llm-arm-sample-score.json`、`g-llm-arm2-score.json`）作废：
系统提示词曾含题库模板/实体名（提示词泄漏）。`g-llm-arm3-*` 为干净提示词重跑；当前 `collect_g_llm.py` 无 RULES/题库模板，提示词=AGENTS.md「写入治理（同题由你判定）」段原文 + 通用动作含义 + JSON 输出格式。
