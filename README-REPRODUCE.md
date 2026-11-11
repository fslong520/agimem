# 复现指南（T104 / task-99）

本包位于 `agimem/`，回答一件事：**换一台机器，能不能把 `results/campaign-20261111/` 的分数重算出来，以及哪些数根本重算不出来。**
能重算的部分给出命令；不能重算的部分见 [`REPRODUCIBILITY.md`](REPRODUCIBILITY.md)（三档分类，逐条注明）。

> 口径前提：**A/B 双口径**——A 用于「像不像人的记忆」（主口径，用户已裁定），B 用于「能不能干活」；
> **禁止无声明权重混成一个总分**；**判官臂不得并入 A**；**Hy 不参与 id 臂 hit@k 同栏比较**（详见 `tests/65`）。

---

## 步骤一 · 建两个 venv（不能合并）

两套依赖互斥（`openai` 3.48 vs 2.54），必须分环境：

```bash
python3.12 -m venv ~/.venvs/mem0-h6      # mem0 存储/检索层
python3.12 -m venv ~/.venvs/hy           # Hy 抽取式层 + 判官调用
~/.venvs/mem0-h6/bin/python -m pip install -r requirements-mem0-h6.txt
~/.venvs/hy/bin/python      -m pip install -r requirements-hy.txt
```

实装版本见 `requirements-mem0-h6.txt` / `requirements-hy.txt`（由两个既有 venv 的 `dist-info` 实读生成，非凭记忆；
`requirements.txt` 只是入口说明——两套依赖互斥，**不能合成一个文件直接装**）。
关键钉子：`mem0ai==2.2.1`、`chromadb==1.5.9`、`openai==3.48.0`（mem0-h6）；`openai==2.54.0`、`tiktoken==0.14.0`（hy）。

**已知坑（本机实测）**：`~/.venvs/mem0-h6/bin/pip` 不存在（该 venv 建时没装 pip）。
先 `python3.12 -m ensurepip --upgrade` 再 `-m pip install`，或直接重建 venv。`~/.venvs/hy/bin/pip` 存在（pip 26.3）。

## 步骤二 · 配网关与凭据

- 网关：**`http://127.0.0.1:3425/v1`**（本机 magpie）；模型：**`commandcode/z-ai/glm-5.3-flash`**。
- 凭据：**不在本包、不在任何产物里**。只以环境变量/网关侧配置注入；明文凭据清单位于
  `respire-benchmark/真库明文凭据清单.md`（指针，勿复制内容到脚本或日志）。
- 真库 `~/.rsrs` **禁碰**：所有复现跑用隔离库（`isolated_lib.py` 的 profile 三件套：独立 root/port/tag）。

## 步骤三 · 现场自检（先跑这个，FAIL 就别往下走）

```bash
cd agimem && python3 check_env.py --network
```

本机实跑结果（2026-11-11，节选，全量见 `tests/65`）：**26 PASS / 1 WARN / 0 FAIL**。
唯一 WARN 是「真实模型调用返回空内容」——网关偶发抖动（T97 判官跑里约 1.5%，同题重跑即通），不是配置错。

判据来源是 `results/campaign-20261111/mem0/h6-score.json` 的 `provenance`：
`corpus_digest=174a99acf0d1f638`、`question_digest=1fe26c42fdff2a19`、`scorer_sha=36b7ddae9f9b4f8d`、
`mem0_version="2.2.1 + chromadb 1.5.9"`、`embedder="bge-m3 ONNX quantized / 1024 / CLS / L2 / 512"`、`top_k=20`。**digest 不符即现场不对，不要继续。**

## 步骤四 · 跑三套系统（产出 predictions，不产出分数）

```bash
# (1) mem0 层：每层一次，top_k=20、primary top-5
python3 agimem/interop/mem0/run_layer_mem0.py --layer H6 \
        --store /tmp/agimem-mem0/h6 --top-k 20 --out-dir agimem/interop/mem0/out

# (2) H6 遗忘臂（隔离库 + 真删）：必须用 --run 才真跑
python3 agimem/humanlike2/collect_h6.py --run --limit 5 --port 16341 --root /tmp/agimem-h6-iso
#    产出 h6-predictions-top5.jsonl（top-5 版，遗忘臂正解文件）

# (3) 判官臂（可选，独立口径，不并入 A）
python3 agimem/interop/judge_direct/judge_direct_v2.py \
        --layers H4,H6,H8,H9 --systems rsrs,mem0 --judges 2 --workers 8
```

- **H6/mem0 必须用 `h6-predictions-top5.jsonl`**。`h6-predictions.DEPRECATED-no-forget.jsonl` 是 no-forget 轮次（`cmp` 与
  `h6-INVALID-no-forget-predictions.jsonl` 同源），用它算遗忘/负控指标会得到假成绩（实测 hit@5 0.9645 vs 正确 0.7943）。
- rsrs 检索层入口在 `respire-benchmark/scripts/retrieval/`（该目录脚本参数**未逐一核实**，以 `--help` 为准；
  本包不复制其命令行，避免给出没跑过的命令）。
- Hy 抽取式层的入口在 `agimem/interop/judge_direct/judge_hy_extractive*.py`（同上，**参数未核实**）。

## 步骤五 · 跑判分（不要自写入口）

判分统一走 **`score_all.py`（gongbu-shangshu-5 / task-98 交付）**。本包**只提供依赖与现场校验**，不提供第二套判分入口——
两套入口并存必然产生两套分数，正是要避免的事。若 `score_all.py` 尚未就位，按各层既有 scorer 单跑：
`humanlike2/score_h6.py`（H6）、`agimem/score.py`（通用层），并记录 `scorer_sha`。

## 步骤六 · 对账（六步里最容易被跳过的一步）

1. `check_env.py` 全 PASS（或 WARN 已人工判过）。
2. `provenance.corpus_digest` / `question_digest` / `scorer_sha` 与本包记录一致。
3. 各层分数落在 `REPRODUCIBILITY.md` 声明的档位内：
   - 「**可复现**」层：应逐位一致（mem0/rsrs 检索层 maxΔ=0）；
   - 「**单次快照**」层：**允许不同**，只核对量级与结构，不得据此宣称「复现成功」；
   - 「**不可复现**」层：不核对数值。
4. 对不上时，先查 digest，再查版本（`requirements.txt` 的钉子），最后才怀疑代码。

---

## 硬编码绝对路径清单

`absolute-paths.tsv`（85 个文件 / 187 处，按 `grep -rn '/home/fslong' --include=*.py` 实扫）：

| 分类 | 文件数 | 说明 |
|---|---|---|
| 已改可覆盖 | 3 | `check_env.py`、`judge_v2_analyze.py`、`recompute_by_text.py` → 改为 `RESPIRE_BENCH` / `AGIMEM_HOME` / `RESPIRE_CAMPAIGN` 环境变量，默认值不变 |
| 待改（复现链） | 22 | `agimem/interop/*`、`humanlike2/*`、`h4/h8/h9/*`、`locomo/*` 等复现链入口；本次不动他人在跑的代码，逐条列在 tsv |
| 仅归档 | 60 | `scripts/retrieval/*`、`bench-embedding/*` 等一次性实验/探针脚本，复现链不经过 |

> 复现时若新机器路径不同，**优先用环境变量覆盖**（已改的 3 个文件支持），其余 22 个需改代码或把仓库放到 `/home/fslong/Documents/` 同位置。
