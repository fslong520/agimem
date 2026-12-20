#!/usr/bin/env python3
"""selftest_h3_v2.py — H3 v2 最小自检（零 LLM、不碰隔离库、不写产物）。

校验：
  1. 生成器确定性：gen(N, SEED) 与 data/h3_v2_plan.json 一致；dataset 与 plan 逐行一致；
  2. 规模：N=200/臂，三臂共 600 题；recency/correction 各 400 条、repeat 800 条；
  3. 唯一性：qid、query 全局唯一；标题臂内唯一；
  4. 设计不变量：成对臂同主题正文逐字节相同；old/before 走 import 且 created_at=2025-03-01，
     new/after 走 remember 且 created_at=now；a/b 与新旧按时序反平衡；repeat 族 3 条同文 + 干扰 1 条；
  5. gold 机械复算：从条目 role/created_at 重新推出 gold，与落盘 gold 字段逐题一致；
  6. 判分器冒烟：score_arm 在 n=200 上跑通（空预测不报错）。

用法： python3 selftest_h3_v2.py      # 退出码 0=通过，1=失败
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, List

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import gen_h3_v2 as gen  # noqa: E402
import score_h3_v2 as score  # noqa: E402

PLAN = os.path.join(HERE, "data", "h3_v2_plan.json")
DATASET = os.path.join(HERE, "data", "h3_v2_dataset.jsonl")
EXPECT_ARMS = ("recency", "correction", "repeat")
EXPECT_N = 200
EXPECT_TOTAL = 600


def fail(msg: str) -> None:
    raise SystemExit(f"[selftest_h3_v2] FAIL: {msg}")


def main() -> int:
    # 1. 确定性
    plan = gen.gen(gen.N, gen.SEED)
    gen.sanity(plan)
    with open(PLAN, encoding="utf-8") as f:
        on_disk = json.load(f)
    if json.dumps(plan, ensure_ascii=False, sort_keys=True) != \
            json.dumps(on_disk, ensure_ascii=False, sort_keys=True):
        fail("gen(N, SEED) 与 data/h3_v2_plan.json 不一致")
    with open(DATASET, encoding="utf-8") as f:
        questions = [json.loads(x) for x in f if x.strip()]
    want = [q for arm in EXPECT_ARMS for q in plan["arms"][arm]["questions"]]
    if questions != want:
        fail("dataset 与 plan.questions 不一致")

    # 2. 规模
    if gen.N != EXPECT_N:
        fail(f"N={gen.N}，期望 {EXPECT_N}")
    if len(questions) != EXPECT_TOTAL:
        fail(f"总题数={len(questions)}，期望 {EXPECT_TOTAL}")
    for arm in EXPECT_ARMS:
        nq = len(plan["arms"][arm]["questions"])
        if nq != EXPECT_N:
            fail(f"{arm}: 题数={nq}，期望 {EXPECT_N}")
        want_entries = 4 * EXPECT_N if arm == "repeat" else 2 * EXPECT_N
        if len(plan["arms"][arm]["entries"]) != want_entries:
            fail(f"{arm}: 条目数={len(plan['arms'][arm]['entries'])}，期望 {want_entries}")

    # 3. 唯一性
    qids = [q["qid"] for q in questions]
    queries = [q["query"] for q in questions]
    if len(set(qids)) != len(qids):
        fail("qid 不唯一")
    if len(set(queries)) != len(queries):
        fail("query 不唯一")
    for arm in EXPECT_ARMS:
        titles = [e["title"] for e in plan["arms"][arm]["entries"]]
        if len(set(titles)) != len(titles):
            fail(f"{arm}: 标题不唯一")
        prefix = {"recency": "c2", "correction": "c3", "repeat": "c1"}[arm]
        want_qids = {f"{prefix}-{i + 1:02d}" for i in range(EXPECT_N)}
        if {q["qid"] for q in plan["arms"][arm]["questions"]} != want_qids:
            fail(f"{arm}: qid 编码不完整/不合规")

    # 4-5. 设计不变量 + gold 机械复算
    for arm in ("recency", "correction"):
        entries = {e["title"]: e for e in plan["arms"][arm]["entries"]}
        for q in plan["arms"][arm]["questions"]:
            gold_t, other_t = q["gold_title"], q["other_title"]
            g, o = entries[gold_t], entries[other_t]
            # 机械复算：后写 = 走 remember（created_at=now）的那条；先写 = 走 import（2025-03-01）
            rewritten = [t for t in (gold_t, other_t) if entries[t]["write_via"] == "remember"]
            if len(rewritten) != 1:
                fail(f"{q['qid']}: 一对条目里 remember 条目数={len(rewritten)}")
            if rewritten[0] != gold_t:
                fail(f"{q['qid']}: 复算的 later_written 与 gold_title 不一致")
            if g["created_at"] != gen.NEW_CREATED_AT or o["created_at"] != gen.OLD_CREATED_AT:
                fail(f"{q['qid']}: created_at 与角色不符")
            if g["role"] not in ("new", "after") or o["role"] not in ("old", "before"):
                fail(f"{q['qid']}: role 与 gold 不符")
            if g["content"] != o["content"]:
                fail(f"{q['qid']}: 成对正文不是逐字节相同")
            if g["topic"] != o["topic"] or q["topic"] != g["topic"]:
                fail(f"{q['qid']}: 主题不一致")
            # 反平衡：奇数主题（i 偶）gold 用 -b，偶数主题（i 奇）gold 用 -a
            i = int(q["qid"].split("-")[1]) - 1
            expect_suffix = "b" if i % 2 == 0 else "a"
            if not gold_t.endswith("-" + expect_suffix):
                fail(f"{q['qid']}: 反平衡序号不符，gold={gold_t}")
    entries = {e["title"]: e for e in plan["arms"]["repeat"]["entries"]}
    for q in plan["arms"]["repeat"]["questions"]:
        fam = q["family"]
        if len(fam) != 3 or len(set(fam)) != 3:
            fail(f"{q['qid']}: family 不是 3 条互异条目")
        fam_e = [entries[t] for t in fam]
        dis = entries[q["distractor"]]
        if len({e["content"] for e in fam_e}) != 1:
            fail(f"{q['qid']}: 重复族正文不一致")
        if dis["content"] == fam_e[0]["content"]:
            fail(f"{q['qid']}: 干扰条目与重复族同文")
        if sum(1 for t in fam if entries[t]["role"] == "repeat") != 3:
            fail(f"{q['qid']}: 重复族 role 不符")
        if dis["role"] != "distractor":
            fail(f"{q['qid']}: 干扰条目 role 不符")
        if sum(1 for t in fam if entries[t]["write_via"] == "import") != 1:
            fail(f"{q['qid']}: 重复族 import 条目数应为 1（其余 remember）")

    # 6. 判分器冒烟 + 结构校验
    errs = score.verify_dataset(questions)
    if errs:
        fail("score.verify_dataset 报错: " + "; ".join(errs[:5]))
    for arm in EXPECT_ARMS:
        res = score.score_arm(arm, plan["arms"][arm]["questions"], {})
        if res["n"] != EXPECT_N:
            fail(f"score_arm({arm}) n={res['n']}，期望 {EXPECT_N}")

    print(f"[selftest_h3_v2] OK — 题数={len(questions)} 各臂={{'recency': {EXPECT_N}, "
          f"'correction': {EXPECT_N}, 'repeat': {EXPECT_N}}}；qid/query 唯一；"
          "正文成对逐字节相同；gold 由 gold_expr/role 机械复算一致；判分器 n=200 冒烟通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
