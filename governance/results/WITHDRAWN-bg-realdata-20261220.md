# 撤下声明：背景泄漏产物（2026-12-20）

以下产物因**背景库为真实真库采样**，在命中文本/判分 top1 中泄漏真实记忆正文、真实邮箱、真实库 UUID/账号名，违反「产物只落合成 id、无真库标识」边界，已于 2026-12-20 从本目录撤下。**撤下原件（8 份，含真库标识/正文）已彻底删除，不入仓、不再保留明文；前轮审计计数（484 UUID/10 邮箱等）为当时记录，现无法独立复验→旧集未验证**。下表文件名仅作撤下清单，**不得引用、不得回填**：

| 文件 | 问题 |
|---|---|
| **注：本表 8 个文件名现由 2026-12-20 合成背景重采版覆盖在位，旧内容（真库采样版）已删除；本表所指为旧内容，不得引用。** | — |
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

## 旧 m1 raw 删除（2026-12-21）

`results/machine-m1-rerun-20261121.raw.json` 含真实库 UUID：**2888 个唯一 UUID / 6337 处**；sha256 `65ecb9cd…b8df35`（git blob 复核）。全仓无运行时引用：原仅 `results/agimem-respire-20261121.json` 的 `artifact` 字段与 `results/agimem-report-k10-dualaxis-20261124.html` 散文提及，均已改为撤下注记。该文件已 `git rm` 删除、工作区不留明文；git 历史仍保留提交 `6e0d466` 的 blob（**未做历史重写，待裁**）。前轮 `/tmp/agimem-withdrawn-bg` 下 8 份副本已删除（目录当前不存在）。
