# respire 在 agimem 上偏低：是不是口径问题？

## 问题与用途
陛下 2026-11-22 质疑：agimem 报告里 respire（H4 0.3432 / H6 0.6597 / H8.C4 0.375）不低于或低于 mem0，与 respire 论文主结果 0.7073 的强表现不符，"是不是口径问题"。要判定：低分是**评测口径不公/错配**，还是**公平口径下客观如此**，并给陛下可接受的解释框架。

## 当前答案（暂定，等三路研究与独立复核）
待填。三路子问题并行：A 两家口径公平性核查、B H4/H6/H8.C4 逐子类归因、C 0.7073 与 agimem 可比性。

## 主 agent 已独立发现的硬线索（待子agent确认）
1. ~~H4 题库版本/分母不同~~ **已自查排除**：mem0 H4 n=132（复用 campaign），respire H4.primary=0.343182 也取自 **campaign-20261110/rsrs/h4-score.json 的 132 题值**（n_dataset=132, humanlike_score=0.3431818）——**两家 H4 同为 132 题同版题库，报告的 0.3432 vs 0.4114 在此维度口径一致**。respire JSON 里的 264 题（tricky-264-isolated）只是本地另一份重算产物（old132=0.3045/new132=0.3727/merged264=0.3386），非报告引用值。故 H4 低分不是题库版本错配。
2. **H2 的 k 标注矛盾——已自查定性：0.7353 实为 hit@5（self-excluded），JSON 与报告标 hit@10 是误标**。源产物 `results/causal-236-isolated.json` 里 0.735294 同时出现在 `score/metrics/chain_hit_at_k`（topk=100 的 chain_hit）和 `selfhit/self_excluded_hit_at_5`（排除自命中后 hit@5，k=100）；`score.py:397` 把它打印为 `hit@{topk}`（topk=100）。EVALUATION.md:167 定稿"因果链 hit@5 (0.7353)"指 self_excluded_hit@5，正确。respire JSON 写"hit@10（k=100 内进前10）"是臆测误标；左都验收让改成 hit@10、翰林院已改——**报告当前 hit@10 错误，应改回 hit@5（标注 self-excluded，检索 k=100）**。
3. **F5 模板**：mem0 H4 复用 campaign（模板可能非 F5 对齐版），mem0 H6/H7/H8/H9 本轮改齐 F5；respire 侧按 F5/R3 规则。需核 H4 campaign mem0 是否已 F5 对齐（EVALUATION F5: mem0-obsolete-id-in-text 旧版作废）。

3. **H4 两家计算路径不同**（待确认是否等价）：respire 0.3432 = campaign-20261110/rsrs/h4-score.json 原生 summary.humanlike_score；mem0 0.4114 = 工部本轮用 tricky/score_tricky.py 重算（campaign mem0 的 h4-score.json summary 为空）。两者都用 score_tricky.py（判分器 sha/题库/树 digest 一致、工部称逐位可复现），但一个读原生一个重算，需确认同一 scorer 版本。

## 覆盖范围
- 已查：两份结果 JSON、EVALUATION.md 口径规则（null/不可比/F1/F5）、公平口径记忆 b77d198e、CJK 分治记忆 e562da9d、campaign H4 两份原始产物、causal-236/H2 源产物、score.py。
- 未覆盖：三路子agent研究进行中；独立复核未做。
- 同口径实战统计（主 agent 自算，两份 JSON）：H 层可比 6 项——respire 赢 2（H9 .4826>.4618、H7·L4@1 .375>.333）、mem0 赢 3（H4 .4114>.3432、H6 .7153>.6597、H7·L4@5 .667>.625）、H8.C1 .125/C3 .9375 打平。即 agimem 内部并非 respire 全面落后，而是互有胜负。

## 关键未知
- ~~H4 题库版本~~ 已排除；~~0.7353 的 k~~ 已定为 self_excluded_hit@5（报告需修回）。
- **H1 就是 LoCoMo conv-0 端到端**（199 题、外部 LLM judge，EVALUATION.md:133）——report respire H1 overall=0.5603，而论文公平口径 0.7073 是同数据集 conv-0 但不同配置（冷启动+hot消融+4判均值 vs 这版 2026-11-09 旧产物）。**差 0.147 是"respire 应该更好"直觉的真正来源**。且 EVALUATION.md:86/148 已把 H1 检索/端到端整体降为 Diagnostic 辅助、不计入类人总分——即 agimem 主分本就不靠这个数字。需在结论里讲清：H1 的 0.5603 是旧配置诊断值，不是 respire 在 LoCoMo 上的最新/最优口径。

## 复用条件
agimem@/home/fslong/Documents/agimem，产物 2026-11-21，EVALUATION.md 核对 2026-11-21；核查日期 2026-11-22。

## 子问题B（H层逐子类根因，只读子agent返回）核心结论
- H4 拖后腿按加权损失：T2(.191)>T4(.143)>T6(.136)>T5(.116)>T3(.064)>T1(.007)。共同短板非"检索不到"（hit@k 高：T2 .5/T4 1.0/T5 .9545/T6 .8636），而是"首选/排序不对"（hit@1 低）。
- **T6 证据优先=口径错配**：evidence_grade 未进嵌入模板（F1/F5 仅 title/tags/content），EVAL:215 明写两侧 T6 不可比、0 对总分影响恒为 0 → 换口径 respire 更好。
- T4/T5=部分口径（import 通道硬清空 supersedes，真写边时取代准确率 1.000）+部分真实机制（排序不认链尾）；T2=题型/能力边界（场景常识绑定，mem0 也仅 .09）。
- **H6 差距 100% 来自 P5 时序**：(.4167-.0833)/6=.0556 恰等于 composite 差 .0556，其余五类逐位相同。P5 verdict=neither（respire top-1 不听 created_at 0/12、不听插入顺序 0/12）→ 真实机制差距：respire 不建时间轴索引。P3 定稿 .6597 为干净版（n_forget_ok=12）。
- **H8.C4 真实排序机制差距**：新版进前5 .75（写入没问题），缺口在排序——respire 排序不读 superseded_by，旧版压新版；与 H4 T4/T5 同源。mem0 两轮 C4 .4375/.5 抖动 < CI 半宽，勿过度解读。
- 三条真实差距同源：**respire 排序层不使用 superseded_by/created_at/evidence_grade 结构化字段**——机制缺陷非题目出偏。respire 强项（H2 因果链 .7353、H5 四语 .9375）恰不在偏低层。

## 子问题C（0.7073可比性，只读子agent返回）核心结论
- **是口径问题，两把尺子量两件事**。0.7073 出处 tests/27-current-binary-lomo.md:1,33-44：LoCoMo conv-0 199题、端到端 LLM（glm-5.3-flash答题+4判均值 0/0.5/1）、检索 limit20、冷启动+hot消融；同尺 Mem0 0.6464/Hy 0.6828。
- 五维差异（EVAL:12,19-26,533-545）：语料(真199 vs 全合成仅H1用LoCoMo)、LLM答题(是 vs 零LLM search-only)、判分(4判均值 vs 机械id)、检索单元(session vs 合成节点)、指标(端到端答对 vs 逐格机制)。
- **决定性证据**：agimem 自己 H1（同为conv-0 199题端到端）仅 0.5603，EVALUATION.md:545 写死"与历史0.6991不可并表：网关/判次/模型都换了"——体系自身拒绝与论文对齐。
- 陛下直觉另源：记忆 e562da9d 的 0.7056 实为 **session命中率（检索半边）**，端到端仅 0.4447；命中≠答对（R-2 陷阱）。
- agimem 口径内 respire 非全输：H9/H1 胜、H4/H6 负、H7/H8 互有胜负、H2/H3/H5 结构不可比；composite n=96~141 CI宽勿过度解读。

## 子问题A（两家runner口径公平性，只读子agent返回）核心结论 —— 修正部分判断
- ✅ **判分/分母/top_k 完全一致**：同一份 score 脚本（mem0 provenance.scopers sha 逐位=agimem 本地 5 脚本，实测 sha256）；分母 H4 132/H6 141/H8.C4 16 两家逐项一致；top_k=20/score_topk=5 同；add(infer=False) vs import 均 1:1 原样入库、gold 归一到同一合成 id 空间→等价。null≠0、T6/R6 不可横比、M 层不并排等规则均遵守。
- ⚠️ **确凿的不同构（新发现）**：respire 侧向量文本 title 带「｜合成id」+正文带场景尾注（collect_h6.py:57-58、collect_iso.py:108、tests/48:147）；mem0 本轮裸 title（run_layer_mem0.py:64-72，自称已改齐 F5）。F1 允许 H4 带 id、F5 只冻三段式没冻字段内容——漏洞在此。id/尾注是判别性 token，对排序有系统性影响（**方向未实测，标推测**）。
- **H4 例外公平**：两家都复用 campaign-20261110、mem0 campaign 模板也带｜trkA0001 → H4 两边模板相同 → H4 差距(-.0682)判为**客观差距**（T2/T4/T5 排序能力）。
- **H6(-.0556)/H8.C4(-.125) 无法干净拆分**：模板不同构的口径贡献未知（未做对照重跑）；H6 另有跨轮抖动 .6667→.7153（±5pp 噪声），-.0556 与噪声同量级。
- 唯一确凿 bug：**F5 执行不齐**（没冻 title/content 字段内容）。改法（需授权、A未改）：让 h6/h8 的 mem0 node_text 也带｜id+尾注逐字节对齐后重跑，或改 rsrs 采集为裸值重跑（代价大）；修后差距缩小=口径贡献，不缩=客观差距。

## 终裁已出 + 新开案（2026-11-22 11:49）
独立复核者(b725ef75)返回并推翻部分阶段结论，已逐条核实并向陛下更正：可比8项按同轮官方值 respire 赢1(H7·L4@1)/mem0赢5/平2；H9 跨轮混用(respire .4826 vs mem0 campaign .4931 实为输)；H2 检索 k=5 非100(k=100是Wilson成功数)。报告已修(表3.2/图2/§3.3/§四同轮值、可比8项、H2 hit@5、补三缺口)，源 JSON H2.primary.name 已同步改为 hit@5，经左都验收 PASS 可交差。

**新开案（陛下质疑：respire 应大部分赢）**：旁证——amb120 同 k 值 respire 全赢 mem0(k5 .575>.567、k20 .725>.650)，与 agimem 的"respire 输多"矛盾。发现关键未控变量：**top_k 不对称**——mem0 检索 top_k=20(原生缺省,interop/mem0/README.md:53-54 自承 abstain 类对 top_k 极敏感、"池子越大诱饵越易被带出、rsrs 历史多用 top5、两边必须连 top_k 一起报")，respire 各层 --limit 5(tricky/collect_tricky.py:31、isolated_lib.py:179 等)；判分统一 k=5 但 mem0 从20取前5、respire 从5取前5，召回池差4倍。另有召回器非同构(rsrs 语义+关键词+热度混合 vs mem0 chroma 纯稠密 BM25 off)、mem0 跨轮抖动。需正式研究：top_k 不对等是否系统性压低 respire，控制变量后 respire 是否大部分赢。

## 新开案进展 · 机制派回报（决定性，证伪 top_k 假设）
机制派(28705738)纯只读，实跑判分对照，结论：
- **判分 --topk=5 是从检索结果取前5（[:topk]）**：score.py:213、score_tricky.py:199、score_h7.py:90、score_h8.py:87；H6/H9 不截断按 rank==0 判。mem0 检索20取前5、respire 检索5即前5 → **第6-20名判分前已丢弃**，检索池4倍差对报告分几乎无影响。
- **实跑对照**：同一 scorer，top20文件 vs top5文件(topk=5)→ H6 composite 同为0.7153、H7 L3/L4 全指标逐位同、H8 C1/C3/C4 逐位同。**top_k 20→5 对 H6/H7/H8/H4 报告分零影响**。唯一例外 H9 R5「unrecorded拒答」扫全列表(h9_gold.py:87-94)，但报告 mem0 H9 0.4618 用的是 top5 文件、两家都在5条上判→对称。
- 召回路：RSRS_ABLATE=hot 只置零 feedback 热度轴，kw 词面轴(:478)+semantic(:511)仍开(search.rs)；mem0 chroma 纯稠密 BM25 off → respire 确为混合检索，但词面优势在这些层帮不上（H4 T6/H6 P5/H8 C4 都是排序不结构化字段，非检索不到）。
- amb120 旁证：respire k5 .575/k20 .725，mem0 k5 .5667/k20 .65，同k全赢且更吃大k(+.075>+.008)——与"top_k不对称压低respire"方向**相反**；但端到端 vs search-only 不同量纲，不能直接解释1胜5负。
- **总判**：top_k 不对称对已报告分数几乎无贡献（实跑证伪），非1胜5负主因。真口径混杂=嵌入模板不同构(respire带｜id+尾注 vs mem0裸title，方向未实测=推测)。可能翻转(供实证重点)：H9(jitter>Δ)、H7·L4@5(小样本CI重叠)、H6(Δ=跨轮抖动幅度)；稳健真机制差距：H8.C4(Δ-.125)、H4(同模板客观)、H6·P5(不建时间轴)。

## 新开案进展 · 实证派回报（真跑，与机制派互证）
实证派(70a662fe)真跑 mem0 top-k=5 对照臂（/tmp/agimem-mem0-k5，未写受保护路径），结论：
- **H0 成立**：四层 k20 与 k5 预测文件前5条逐条完全相同（id+score，diff=0；141/48/48/96题全检）。k20/k5 分数：H6 .7153/.7153、H7 L3 .25/.25、H8 C1 .125/.125 C4 .5/.5、H9 .4618/.4618。**8项胜负格局完全不变（resp 1胜5负2平）**，陛下"k对齐后resp多赢"假设被真数据否定。
- 原因：判分指标全是 top-k≤5 窗口指标（H7/H8 scorer 内部截 hits[:topk]、h6 --topk 仅元数据、h9 scorer 无 topk，源码 score_h6.py:352/score_h7.py:90/score_h8.py:87/score_h9.py:160-191），召回池5vs20不影响前5排序。
- 唯一k敏感项 H6 P3 collateral_hit（全池）：k20=1.0→k5=0.5833，但不进composite、不改变胜负。
- **口径瑕疵**：H9 存档 .4618 实为 top5 截断文件判分；全20-hit文件判分=.4201（/tmp沙箱复现）；k5新跑恰=.4618。H9两轮差异根因更可能是判分输入文件口径而非top_k——建议报告标注。
- 未验证：H7 L1/L2、H8 C2 结构性不可复现；H4 沿用campaign不属本runner未纳入。
- 证据：/tmp/agimem-mem0-k5/RESULT.md 等；受保护路径 mtime 未变。

## 口径最终定案（2026-11-22，陛下裁定，覆盖前面所有 top_k 讨论）
之前整个"top_k 证伪"研究建立在**错误口径前提**上：判分把 mem0 召回20砍成前5、respire只召回5。陛下指出这是错的——"都是按召回20对比""agent 选5条是 agent 的事"，即记忆系统应在召回层被评价，不该用下游砍前5定义召回能力。查证：mem0 2.2.1 `Memory.search` 原生默认 top_k=20（只是库默认参数，非"人们都这么用"，真实应用由下游按token预算定）。
- 陛下先定"都召回20、判分hit@20"，后改判 **10**（"20太多、1/5都召回了"）——**最终口径：两家都召回10、判分hit@10**。
- 之前"top_k不对称证伪"实验在错误的砍前5口径下做，结论作废；以 k10 重跑为准（task-24 respire --limit10重采+hit@10判分、task-25 mem0 取前10判分）。
- 预期：命中判定从 hit@1 移到 hit@10 召回层，复核者已发现 respire hit@k 召回不弱（H4 hit@k 2胜2负2平）、短板在 hit@1——k10 重跑或印证陛下"respire应大部分赢"。**结果以真跑为准不预设**。

## 新开案终裁（独立复核 32b60b94 已过，三处修正已纳入）—— 注：此节基于砍前5的错误口径，已被上节覆盖
两派互证 + 独立复核通过核心：**top_k 不对称被实跑证伪，不是 respire 1胜5负的原因**（score 均 [:topk] 取前5、四层 k20/k5 前5条 diff=0、8项格局不变）。独立复核三处修正：
1. **撤回"稳健真差距"措辞**：Wilson 95% 算 H4/H6.P5/H8.C4/H7L4@5 全部 CI 重叠、无一 p<.05 → 改称"点估计差距、小样本 CI 重叠、方向性提示"；机制解释（排序不读 created_at/superseded_by/evidence_grade/chain-tail）仍是最合理假说但非统计显著。
2. **amb120 论证补强**：数字修正 k5→k20 resp +.15(非+.075)>mem0 +.0833；amb120 是同题/同LLM/同judge 的公平对比、respire 全赢是真信号，不能只以"量纲不同"打发——应述为"测的能力面不同：端到端可用语义补偿排序缺陷，机制分专测排序是否读结构化字段，两者不矛盾"。
3. **H9 口径根因标推测**：.4201(full20)/.4618(top5) 实跑复现，差异100%来自 R5.probe_unrecorded_resist；报告值 .4618 两家都在5条窗口判、对称不错；但"两轮 .4931→.4618 根因=文件口径"标推测（campaign .4931 是第三口径）。

嵌入模板缺口（respire带｜id+尾注 vs mem0裸title，方向未实测）非决定性：H4两家同模板(campaign mem0也带｜trkA0001)→H4最大权重差距不受混杂；仅影响H6/H8.C4归因。

**陛下直觉成立的角落（如实交代）**：(a)端到端口径 amb120/论文0.7073 respire确实大部分赢；(b)召回宽松口径 hit@k(resp T2 .5/T4 1.0/T5 .95，score_tricky.py:261-266主指标取hit@1"碰巧进top-k不算")respire不输；(c)H9全20-hit文件判则 resp .4826>mem0 .4201 翻转。
**H4同模板臂召回 vs 首选分解（复核者补证，决定性）**：campaign两份 h4-score.json 的 hit@k（召回窗口，resp/mem0）：T1 .9545/1.0(mem0胜)、T2 .5/1.0(mem0胜)、T3 1.0/.9545(resp胜)、T4 1.0/.9091(resp胜)、T5 .9545/.9545(平)、T6 .8636/.8636(平)→ **hit@k 口径 respire 2胜2负2平，召回层不系统性弱**。mem0 总分优势(.4114 vs .3432)几乎全来自 hit@1 首选排序(T2 .0455<.0909、T3 .6818<.7727、T5 .2273<.4091、T4 .0455<.1818)。坐实"deficit 在排序不在检索"——答复须区分"检索召回(resp不弱)"vs"首选排序(resp弱)"两个能力面，不笼统说 respire 输。
**独立回答陛下**：agimem 8项 respire 1胜5负2平数字无误，但多数"负"是小样本不显著的 hit@1 排序短板、非评测不公；陛下"应大部分赢"在端到端能力层成立、在agimem机制分层不成立——报告把两层面混进一个"赢/输"叙事才是陛下不满的根源。
