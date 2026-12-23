#!/usr/bin/env python3
"""复现现场自检（T104 / task-99 交付物）

用途：在一台新机器上，跑复现前先用它回答「我这台机器到底像不像当初那台」。
它只做**只读检查**：不建库、不跑检索、不改任何产物。任何一项 FAIL 都不建议继续往下跑。

用法：
    python3 check_env.py                # 静态检查（默认，不联网）
    python3 check_env.py --network      # 追加一次真实网关调用（1 次 LLM 调用，验证模型与凭据）

判据来源：`results/campaign-20261111/mem0/h6-score.json` 的 `provenance` 段（digest / mem0_version /
embedder / top_k / scorer_sha），不是凭记忆抄的版本号。

退出码：0 全通过；1 有 FAIL；2 有 WARN 但无 FAIL（可继续但需人判）。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.request

BENCH = os.environ.get("RESPIRE_BENCH", os.path.join(os.path.expanduser("~"), "Documents", "respire", "respire-benchmark"))
AGIMEM = os.environ.get("AGIMEM_HOME", os.path.join(os.path.expanduser("~"), "Documents", "agimem"))
CAMPAIGN = os.path.join(BENCH, "results/campaign-20261111")

PY_EXPECT = "3.12"
VENVS = {
    "mem0-h6": {
        "path": os.path.expanduser("~/.venvs/mem0-h6"),
        "pins": {"mem0ai": "2.2.1", "chromadb": "1.5.9", "openai": "3.48.0", "qdrant-client": "1.20.0"},
    },
    "hy": {
        "path": os.path.expanduser("~/.venvs/hy"),
        "pins": {"openai": "2.54.0", "tiktoken": "0.14.0", "rank-bm25": "0.2.2", "jieba": "0.42.1"},
    },
}
GATEWAY = "http://127.0.0.1:3425/v1"
MODEL = "commandcode/z-ai/glm-5.3-flash"

PATHS = [
    (os.path.join(AGIMEM, "tricky/dataset/tricky_evalset.jsonl"), "H4 题库"),
    (os.path.join(AGIMEM, "humanlike2/dataset/h6_evalset.jsonl"), "H6 题库"),
    (os.path.join(AGIMEM, "h8/dataset/h8_evalset.jsonl"), "H8 题库"),
    (os.path.join(AGIMEM, "h9/dataset/h9_evalset.jsonl"), "H9 题库"),
    (os.path.join(CAMPAIGN, "mem0/h6/h6-predictions-top5.jsonl"), "H6/mem0 遗忘臂预测（正解文件）"),
    (os.path.join(CAMPAIGN, "mem0/h6/h6-predictions.DEPRECATED-no-forget.jsonl"),
     "H6/mem0 废弃预测（应存在但不得用于遗忘臂）"),
    (os.path.join(CAMPAIGN, "mem0/h6-score.json"), "H6/mem0 官方分数（provenance 真值源）"),
    (os.path.join(CAMPAIGN, "rsrs/h4-predictions.jsonl"), "H4/rsrs 预测"),
    (os.path.join(CAMPAIGN, "hy/h1-score.json"), "H1/hy 分数"),
]

EXPECT = {"corpus_digest": "174a99acf0d1f638", "question_digest": "1fe26c42fdff2a19",
          "scorer_sha": "36b7ddae9f9b4f8d", "mem0_version": "2.2.1 + chromadb 1.5.9",
          "embedder": "bge-m3 ONNX quantized / 1024 / CLS / L2 / 512"}

results: list[tuple[str, str, str]] = []   # (状态, 项, 说明)


def add(status: str, item: str, note: str) -> None:
    results.append((status, item, note))


def check_python() -> None:
    v = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    add("PASS" if v.startswith(PY_EXPECT) else "FAIL", "Python 版本", f"{v}（期望 {PY_EXPECT}.x）")


def check_venvs() -> None:
    for name, cfg in VENVS.items():
        py = os.path.join(cfg["path"], "bin/python")
        if not os.path.exists(py):
            add("FAIL", f"venv {name}", f"缺 {py}")
            continue
        code = (
            "import importlib.metadata as md, json\n"
            "out={}\n"
            "for d in md.distributions():\n"
            "    n=(d.metadata['Name'] or '').lower()\n"
            "    if n: out.setdefault(n, d.version)\n"
            "print(json.dumps(out))\n"
        )
        r = subprocess.run([py, "-c", code], capture_output=True, text=True)
        if r.returncode != 0:
            add("FAIL", f"venv {name}", f"无法枚举包：{r.stderr.strip()[:120]}")
            continue
        have = json.loads(r.stdout)
        ver = subprocess.run([py, "-V"], capture_output=True, text=True).stdout.strip()
        add("PASS", f"venv {name} 可用", f"{ver}，{len(have)} 个 dist")
        for pkg, want in cfg["pins"].items():
            got = have.get(pkg)
            if got is None:
                add("FAIL", f"{name}:{pkg}", f"缺失（期望 {want}）")
            elif got != want:
                add("WARN", f"{name}:{pkg}", f"实装 {got} ≠ 期望 {want}")
            else:
                add("PASS", f"{name}:{pkg}", got)


def check_paths() -> None:
    for p, label in PATHS:
        if os.path.exists(p):
            add("PASS", f"路径 {label}", os.path.relpath(p, BENCH))
        else:
            add("FAIL", f"路径 {label}", f"缺 {p}")


def check_provenance() -> None:
    p = os.path.join(CAMPAIGN, "mem0/h6-score.json")
    if not os.path.exists(p):
        add("FAIL", "provenance 对账", "缺 h6-score.json")
        return
    prov = (json.load(open(p, encoding="utf-8")) or {}).get("provenance") or {}
    for k, want in EXPECT.items():
        got = prov.get(k)
        add("PASS" if got == want else "FAIL", f"provenance:{k}", f"{got!r}（期望 {want!r}）")


def check_gateway(network: bool) -> None:
    try:
        with urllib.request.urlopen(GATEWAY.rstrip("/") + "/models", timeout=5) as fh:
            body = fh.read(200)
        add("PASS", "网关可达", f"{GATEWAY} → {body[:60]!r}")
    except Exception as e:  # noqa: BLE001
        add("FAIL", "网关可达", f"{GATEWAY} 不可达：{type(e).__name__}: {e}")
        return
    if not network:
        add("WARN", "真实模型调用", "未执行（加 --network 才跑；本项此时一律算「未验证」）")
        return
    payload = json.dumps({"model": MODEL, "temperature": 0.0, "max_tokens": 8,
                          "messages": [{"role": "user", "content": "只回复两个字：收到"}]}).encode()
    req = urllib.request.Request(GATEWAY.rstrip("/") + "/chat/completions", data=payload,
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as fh:
            data = json.loads(fh.read())
        txt = (data["choices"][0]["message"]["content"] or "").strip()
        if txt:
            add("PASS", "真实模型调用", f"{MODEL} → {txt[:30]!r}")
        else:
            # 已知现象：网关偶发返回空 content（T97 判官跑里占 1.5%，重试即通）
            add("WARN", "真实模型调用", f"{MODEL} 返回空内容（网关抖动，重跑一次通常即通）")
    except Exception as e:  # noqa: BLE001
        add("FAIL", "真实模型调用", f"{type(e).__name__}: {e}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--network", action="store_true", help="追加一次真实网关 LLM 调用")
    args = ap.parse_args()
    check_python()
    check_venvs()
    check_paths()
    check_provenance()
    check_gateway(args.network)
    w = max(len(i) for _, i, _ in results) + 1
    for st, item, note in results:
        print(f"[{st}] {item.ljust(w)} {note}")
    nf = sum(1 for s, _, _ in results if s == "FAIL")
    nw = sum(1 for s, _, _ in results if s == "WARN")
    print(f"\n合计 {len(results)} 项：PASS {len(results)-nf-nw} / WARN {nw} / FAIL {nf}")
    print("结论：" + ("现场可用，可进入 README-REPRODUCE 步骤四" if nf == 0 and nw == 0
                   else ("有 WARN，需人判是否继续" if nf == 0 else "现场不符，禁止继续复现")))
    return 0 if nf == 0 and nw == 0 else (1 if nf else 2)


if __name__ == "__main__":
    raise SystemExit(main())
