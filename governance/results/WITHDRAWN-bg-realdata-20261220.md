# 撤下声明：背景泄漏产物（2026-12-20）

以下产物因**背景库为真实真库采样**，在命中文本/判分 top1 中泄漏真实记忆正文、真实邮箱、真实库 UUID/账号名，违反「产物只落合成 id、无真库标识」边界，已于 2026-12-20 从本目录撤下。**撤下原件（8 份，含真库标识/正文）已彻底删除，不入仓、不再保留明文；前轮审计计数（484 UUID/10 邮箱等）为当时记录，现无法独立复验→旧集未验证**。下表文件名仅作撤下清单，**不得引用、不得回填**：

| 文件 | 问题 |
|---|---|
| `gr-http-default-bg683-predictions.jsonl` | 679 条真库背景的命中正文/UUID/邮箱/真名 |
| `gr-http-compliant-bg683-predictions.jsonl` | 同上 |
| `gr-http-default-bg683-score.json` | 行内 top1 文本含真实背景正文 |
| `gr-http-compliant-bg683-score.json` | 行内 top1 文本含真实背景正文/邮箱 |
| `g-http-default-bg683-predictions.jsonl` | 683 条真库背景的命中正文/UUID/邮箱/真名 |
| `g-http-compliant-predictions.jsonl` | 同上 |
| `g-http-default-bg683-score.json` | 行内 top1 文本含真实背景正文 |
| `g-http-compliant-score.json` | 行内 top1 文本含真实背景正文/邮箱 |

替代产物现分两口径：G 层 R3/R4 用 `gr_facts` 模板合成背景 683 重采（`gsbg0001..0683`，`g-bg-synth-run-stats.json` 及 `g-http-*-bg683-*`）；G-R 层 R3/R4 终版用独立合成背景 679（`grsbg2001..2679`，17 个唯一域（16 个 40 题词域 + 1 个 39 题词域），`background_kind=synthetic_disjoint`，与 `gr_tree`/`gold` 零交集；`gr-bg-synthetic-679.json`、`gr-bg-synth-run-stats.json` 及 `gr-http-*-bg683-*`）。

另：G-R 层早先的 `gr_facts` 同源背景版（`grsbg0001..0679`，与题树交集 554/678）亦作废、不得引用；其同名槽位产物已被独立合成 679 终版覆盖。
