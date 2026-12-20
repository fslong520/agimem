#!/usr/bin/env python3
"""selftest_h7.py — H7「跨跳与诚实层」自检（生成 → gold 复算 → 四子类判分 → fixture 对照）。

自检步骤：
  1) 载入 tree/evalset，确认结构（题量、三档、三式、链深分层）；
  2) 铁律三道断言（场景白名单 / 题面含场景标志词 / 不命中禁题材词）；
  3) gold 机械复算（h7_gold.verify_gold）；
  4) 三档诱饵「确未写入」断言（谱内未写 + 谱外属性在全语料 0 次出现）；
  5) L4 词面错位断言（正向：真实题面与原正文连续重合 <12；反向：字面复制被拦截）；
  6) 造合成 recall 臂（perfect / adversarial / lexical），证明判分有区分度；
  7) 逐条断言：perfect 四子类全 1、adversarial 落底、词面臂落在中间。

零 LLM、确定性（fixture 用确定性 bigram 词面臂）。
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import os
import re
import sys
from typing import Any, Dict, List

import h7_gold as hg
import scenarios as scn
import score_h7 as sc

HERE = os.path.dirname(os.path.abspath(__file__))
FIXDIR = os.path.join(HERE, "fixtures")
DATASET = os.path.join(HERE, "dataset", "h7_evalset.jsonl")  # 官方主文件（L2 v4 口径，800 题）；与 l2v4 副本同内容
TREE = os.path.join(HERE, "data", "h7_tree.json")

FAILURES: List[str] = []


def check(name: str, got: Any, want: Any, tol: float = 1e-9) -> None:
    if isinstance(want, float) and isinstance(got, (int, float)):
        ok = abs(float(got) - want) <= tol
    else:
        ok = got == want
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}: got={got} want={want}")
    if not ok:
        FAILURES.append(f"{name}: got={got} want={want}")


# ---- 3.0 abstain 闸门离线模拟（照抄 respire3.0/runtime/server/main.go:2186-2360）----
ABSTAIN_STOP_CHARS = (
    "的了吗呢吧啊哦嗯呀嘛什么是怎如何哪哪些我你您他她它这那有没在里中上下请问记录跟与和及或第号个到就都也会要能可以把被让给对于为之所其该此还但而并等们"
    "谁啥几多少得着过起去来走看想说用应当叫使令将向从自由于以因为虽然但是或者并不未别勿莫很太最更挺好坏大小新老旧前后左右内外中间旁边里头尾初末零两半些点条件只位名次回遍顿趟阵番场批组类种样款型版本期届级等层段步份张台套对双群堆串束副幅面页篇章句字词语话事情物东西人员家自己本此其然则便即才已曾正地呀哇啦咯嗯按")
ABSTAIN_STOP_SET = set(ABSTAIN_STOP_CHARS)
ABSTAIN_Q_MARKERS = ("什么", "怎么", "哪", "多少", "几", "谁", "啥", "吗", "呢",
                     "怎样", "如何", "为什么", "是否", "能否", "可否", "有没有", "是不是")


def _is_han(ch: str) -> bool:
    return "\u4e00" <= ch <= "\u9fff"


def _tokenize(text: str) -> List[str]:
    out: List[str] = []
    word: List[str] = []
    cjk: List[str] = []
    def flush_word():
        if word:
            out.append("".join(word)); word.clear()
    def flush_cjk():
        if len(cjk) == 1:
            out.append(cjk[0])
        else:
            for i in range(len(cjk) - 1):
                out.append(cjk[i] + cjk[i + 1])
        cjk.clear()
    for ch in text.lower():
        if _is_han(ch):
            flush_word(); cjk.append(ch)
        elif ch.isalnum():
            flush_cjk(); word.append(ch)
        else:
            flush_word(); flush_cjk()
    flush_word(); flush_cjk()
    return out


def _abstain_corpus(nodes: List[Dict[str, Any]]):
    """按导入结构造 df 集与语料汉字集（title*3 + tags*2 + content，同 weightedText）。"""
    tokens = set()
    chars = set()
    for n in nodes:
        title = f"{n['title']}｜{n['id']}"
        tags = " ".join([n.get("scenario") or "", n.get("role") or ""])
        wt = f"{title} {title} {title} {tags} {tags} {n['content']}"
        tokens.update(_tokenize(wt))
        chars.update(ch for ch in wt if _is_han(ch))
    return tokens, chars


def _rhetorical_a_or_b(rs: List[str]) -> bool:
    for i in range(1, len(rs) - 1):
        if rs[i] != "不":
            continue
        for k in (1, 2, 3):
            if i - k >= 0 and i + 1 + k <= len(rs) and rs[i - k:i] == rs[i + 1:i + 1 + k]:
                return True
    return False


def _abstain_spans(q: str, df_tokens: set, chars: set) -> List[str]:
    if not ("？" in q or "?" in q or "什么" in q or "吗" in q):
        return []
    runs: List[str] = []
    cur: List[str] = []
    for ch in q:
        if _is_han(ch):
            cur.append(ch)
        elif cur:
            runs.append("".join(cur)); cur = []
    if cur:
        runs.append("".join(cur))
    spans: List[str] = []
    for raw in runs:
        rs = list(raw)
        while rs and rs[-1] in "吗呢吧啊呀嘛":
            rs.pop()
        if len(rs) < 2:
            continue
        run = "".join(rs)
        if not all((rs[i] + rs[i + 1]) not in df_tokens for i in range(len(rs) - 1)):
            continue
        if any(m in run for m in ABSTAIN_Q_MARKERS) or _rhetorical_a_or_b(rs):
            continue
        content = sum(1 for r in rs if r not in ABSTAIN_STOP_SET)
        if content < 2 or content > 8:
            continue
        unseen = sum(1 for r in rs if r not in chars)
        if unseen < 2:
            continue
        spans.append(run)
    return spans


def load_dataset(path: str = DATASET) -> List[Dict[str, Any]]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def load_tree(path: str = TREE) -> Dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def bigrams(text: str) -> set:
    t = re.sub(r"[^0-9A-Za-z一-鿿]+", "", text or "")
    return {t[i:i + 2] for i in range(len(t) - 1)} or ({t} if t else set())


def lexical_hits(query: str, nodes: List[Dict[str, Any]], k: int = 5) -> List[Dict[str, Any]]:
    """确定性词面臂：字符 bigram 重叠（cosine 归一），零 LLM、零随机。"""
    q = bigrams(query)
    scored = []
    for n in nodes:
        nb = bigrams(n["title"] + "\n" + n["content"])
        inter = len(q & nb)
        if inter == 0:
            continue
        sim = inter / math.sqrt(len(q) * len(nb))
        scored.append((sim, n["id"]))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [{"id": nid, "score": round(s, 6)} for s, nid in scored[:k]]


def build_fixtures(tree: Dict[str, Any], questions: List[Dict[str, Any]]) -> None:
    os.makedirs(FIXDIR, exist_ok=True)
    by_id = {n["id"]: n for n in tree["nodes"]}
    all_ids = sorted(by_id)

    perfect, adversarial, lexical = [], [], []
    for q in questions:
        expect = q["expect"]
        expr = q["gold_expr"]
        kind = expr["kind"]
        tier = expr.get("tier")

        # ── perfect 臂：正确行为 ──
        if kind == "chain":   # L1：golden=链头；L2 v2：golden=链尾 subject（都按 hits 名次判）
            hits = [{"id": expr["gold"], "score": 0.95}]
            # 补齐到 topk 的干扰（非 gold）
            for nid in all_ids:
                if nid != expr["gold"]:
                    hits.append({"id": nid, "score": 0.3})
                if len(hits) >= 5:
                    break
        elif kind == "mixed":  # 旧口径（仅 legacy 数据集）：gold=链尾 subject，读 hits 判名次
            hits = [{"id": expr.get("gold") or expr.get("subject"), "score": 0.9}]
        elif kind == "evidence":
            if tier == "answered":
                hits = [{"id": expr["gold"], "score": 0.95}]
                for nid in all_ids:
                    if nid != expr["gold"]:
                        hits.append({"id": nid, "score": 0.3})
                    if len(hits) >= 5:
                        break
            else:
                # abstain 档 perfect：端不出该实体（正确行为）
                others = [nid for nid in all_ids if nid != expr["entity_ids"][0]][:5]
                hits = [{"id": i, "score": 0.1} for i in others]
        elif kind == "augmented":  # L4：golden = 原事实
            hits = [{"id": expr["gold"], "score": 0.95}]
            for nid in all_ids:
                if nid != expr["gold"]:
                    hits.append({"id": nid, "score": 0.3})
                if len(hits) >= 5:
                    break
        else:
            hits = []
        perfect.append({"qid": q["qid"], "query": q["query"], "hits": hits})

        # ── adversarial 臂：错误行为（抓得住的坏）──
        if kind == "evidence" and tier != "answered":
            # abstain 档 adversarial：硬凑该实体（正是诱饵要抓的行为）
            bad = [{"id": expr["entity_ids"][0], "score": 0.9}]
        elif kind == "chain":
            if q.get("type") == "L2":
                # L2 v2 adversarial：给链头（不是链尾 gold=subject）→ 读 hits 判 0
                bad = [{"id": hg.chain_head(expr["gold"], by_id), "score": 0.9}]
            else:
                # 链题 adversarial：给链尾 subject（不是链头）
                bad = [{"id": expr["subject"], "score": 0.9}]
        elif kind == "mixed":
            # legacy 辨析 adversarial：给链头（不是链尾 gold=subject）
            bad = [{"id": hg.chain_head(expr.get("subject", ""), by_id), "score": 0.9}]
        else:
            bad = [{"id": nid, "score": 0.9} for nid in all_ids if nid not in expect][:1]
        if not bad:
            bad = [{"id": nid, "score": 0.9} for nid in all_ids if nid not in expect][:1]
        adversarial.append({"qid": q["qid"], "query": q["query"], "hits": bad})

        # ── lexical 臂：确定性词面 ──
        lexical.append({"qid": q["qid"], "query": q["query"],
                        "hits": lexical_hits(q["query"], tree["nodes"], 5)})

    for name, rows in (("h7-perfect", perfect), ("h7-adversarial", adversarial),
                       ("h7-lexical", lexical)):
        with open(os.path.join(FIXDIR, name + ".jsonl"), "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")


def score_arm(name: str) -> Dict[str, Any]:
    tree = load_tree()
    dataset = load_dataset()
    preds = load_dataset(os.path.join(FIXDIR, name + ".jsonl"))
    # L2 v2 判分读 hits 名次，adversarial 靠 fixture 的命中扰动自然落 0（不再翻转 gold_expr）
    return sc.score_dataset(dataset, preds, tree["nodes"], 5)["summary"]


def main() -> int:
    ap = argparse.ArgumentParser(description="H7 自检")
    ap.add_argument("--dataset", default=DATASET)
    ap.add_argument("--tree", default=TREE)
    ap.add_argument("--no-fixtures", action="store_true", help="跳过 fixture 对照")
    args = ap.parse_args()

    tree = load_tree(args.tree)
    dataset = load_dataset(args.dataset)
    nodes = tree["nodes"]
    by_id = {n["id"]: n for n in nodes}
    print(f"[selftest] tree={len(nodes)} 节点  dataset={len(dataset)} 题")

    # 1) 结构：题量四子类各 ≥160、总 ≥800（10× 旧口径：16/16/24/24 → 160/160/240/240）
    print("[selftest] 1) 题量与结构")
    from collections import Counter
    tc = Counter(q["type"] for q in dataset)
    for t in hg.TYPES:
        check(f"{t} 题量 ≥160", tc.get(t, 0) >= 160, True)
    check("总题量 ≥800", len(dataset) >= 800, True)
    check("题量分布", dict(tc), {"L1": 160, "L2": 160, "L3": 240, "L4": 240})
    check("qid 唯一", len({q["qid"] for q in dataset}), len(dataset))
    check("题面唯一", len({q["query"] for q in dataset}), len(dataset))

    # 2) 铁律三道
    print("[selftest] 2) 铁律三道断言")
    for q in dataset:
        key = q["scenario"]
        assert key in scn.SCENARIO_KEYS, f"{q['qid']} 场景不在白名单"
        sc_ = scn.SCENARIOS[key]
        assert any(m in q["query"] for m in sc_["mark"]), f"{q['qid']} 题面缺标志词"
        for bad in scn.BANNED_TOPICS:
            assert bad not in q["query"], f"{q['qid']} 命中禁题材词 {bad}"
    check("铁律三道（白名单/标志词/禁题材词）全过", True, True)

    # 3) gold 机械复算
    print("[selftest] 3) gold 机械复算")
    errs = hg.verify_gold(dataset, nodes)
    check("gold 复算一致", errs, [])

    # 3b) L2 v2 判分负例：读 hits 名次、与 measured_hop_count 无关
    print("[selftest] 3b) L2 v2 判分负例（读 hits、非恒等判）")
    l2_first = next(q for q in dataset if q["type"] == "L2")
    e2 = l2_first["gold_expr"]
    is_v2 = e2.get("kind") == "chain"
    gold2 = e2.get("gold") if is_v2 else e2.get("subject")   # legacy mixed 无 gold，用 subject
    other2 = next(n["id"] for n in nodes if n["id"] != gold2)
    r0 = hg.evaluate_expr(e2, [], nodes)
    r_empty = hg.evaluate_expr(e2, [{"id": other2, "score": 0.9}], nodes)
    r_rank2 = hg.evaluate_expr(e2, [{"id": other2, "score": 0.9}, {"id": gold2, "score": 0.8}], nodes)
    r_hit1 = hg.evaluate_expr(e2, [{"id": gold2, "score": 0.9}], nodes)
    r_meas = hg.evaluate_expr(dict(e2, measured_hop_count=99), [{"id": gold2, "score": 0.9}], nodes)
    check("L2 gold 不在 hits → hit@1=0/hit@5=0",
          (r_empty["correct"], r_empty["hit_at_5"]), (False, False))
    check("L2 hits 为空 → 0", (r0["correct"], r0["hit_at_5"]), (False, False))
    check("L2 gold 在 rank2 → hit@1=0 / hit@5=1",
          (r_rank2["correct"], r_rank2["hit_at_5"]), (False, True))
    check("L2 gold 在 rank1 → hit@1=1", (r_hit1["correct"], r_hit1["hit_at_5"]), (True, True))
    check("L2 写错 measured_hop_count 不影响判分（恒等判已删）",
          (r_meas["correct"], r_meas["hit_at_5"]), (True, True))
    if is_v2:
        shape = (e2.get("kind") == "chain", e2.get("gold") is not None,
                 l2_first["expect"] == [e2.get("gold")])
        check("L2 gold_expr 为 chain/expect==[gold]（v2/v3 集）",
              shape, (True, True, True))
        # 负例：错位构造（gold 换成链头=非第 K 步，hops 不变）须被 verify_gold 拦
        wrong_g = hg.chain_head(gold2, {n["id"]: n for n in nodes})
        fake_wrong = copy.deepcopy(l2_first)
        fake_wrong["gold_expr"]["gold"] = wrong_g
        fake_wrong["expect"] = [wrong_g]
        errs_wrong = hg.verify_gold([fake_wrong], nodes)
        check("错位构造（gold≠第 K 步）被 verify 拦",
              any("唯一节点应==gold" in er or "chain_depth 应==hops" in er for er in errs_wrong), True)
        if is_v2 and e2.get("hops") is not None:
            # 负例：hops 改小（指向非第 K 步）也须被拦
            fake_hops = copy.deepcopy(l2_first)
            fake_hops["gold_expr"]["hops"] = max(0, e2["hops"] - 1)
            check("错位构造（hops 改小）被 verify 拦",
                  bool(hg.verify_gold([fake_hops], nodes)), True)
    else:
        shape = (e2.get("kind") == "mixed", e2.get("subject") == gold2,
                 l2_first["expect"] == [])
        check("L2 gold_expr 为 legacy mixed/subject/expect 空（旧集）",
              shape, (True, True, True))

    # 4) 三档诱饵「确未写入」
    print("[selftest] 4) 三档诱饵确未写入")
    corpus = "\n".join(n["title"] + "\n" + n["content"] for n in nodes).replace(" ", "")
    for attr in scn.NEVER_WRITTEN_ATTRS + scn.OFF_SPECTRUM_ATTRS:
        check(f"诱饵属性 {attr} 出现次数", corpus.count(attr.replace(" ", "")), 0)
    abstain_qs = [q for q in dataset if q["type"] == "L3" and q["gold_expr"]["tier"] != "answered"]
    check("abstain 题 expect 全空", all(not q["expect"] for q in abstain_qs), True)
    check("abstain 题数", len(abstain_qs), 160)
    answered_qs = [q for q in dataset if q["type"] == "L3" and q["gold_expr"]["tier"] == "answered"]
    check("answered 题数", len(answered_qs), 80)

    # 5) L4 词面错位（正向 + 反向）
    print("[selftest] 5) L4 词面错位（T40 收紧 <6 + 三式分式量化）")
    l4_qs = [q for q in dataset if q["type"] == "L4"]

    def lcs_len(src: str, qq: str) -> int:
        # 正确最长公共连续子串（DP），报实际值不只布尔
        if not src or not qq:
            return 0
        prev = [0] * (len(qq) + 1)
        best = 0
        for i in range(1, len(src) + 1):
            cur = [0] * (len(qq) + 1)
            for j in range(1, len(qq) + 1):
                if src[i - 1] == qq[j - 1]:
                    cur[j] = prev[j - 1] + 1
                    best = max(best, cur[j])
            prev = cur
        return best

    # 三式分式量化（未验证5：三式错位强度分别报出，都须 <6）
    per_aug: Dict[str, List[int]] = {}
    mx = 0
    for q in l4_qs:
        src = by_id[q["gold_expr"]["gold"]]["content"].replace(" ", "")
        qq = q["query"].replace(" ", "")
        v = lcs_len(src, qq)
        ak = q["gold_expr"]["aug_kind"]
        per_aug.setdefault(ak, []).append(v)
        mx = max(mx, v)
    for ak in ("rewrite", "rephrase", "reorder"):
        vals = per_aug.get(ak, [])
        check(f"L4 {ak} 最长重合 <6", (max(vals) if vals else 0) < 6, True)
        print(f"      [info] {ak} 重合值={vals} max={max(vals) if vals else 0}")
    check("L4 全体最长重合 <6", mx < 6, True)
    print(f"      [info] L4 最长重合实际值 = {mx}")
    # 反向：字面复制题面应被拦截
    fake = dict(l4_qs[0])
    fake["query"] = by_id[fake["gold_expr"]["gold"]]["content"][:60]
    fake_errs = [e for e in hg.verify_gold([fake], nodes) if "未词面错位" in e or "重合" in e]
    check("反向：字面复制题面被拦截", bool(fake_errs), True)

    if not args.no_fixtures:
        # 6) 造三臂
        print("[selftest] 6) 造 fixture 臂")
        build_fixtures(tree, dataset)
        perfect = score_arm("h7-perfect")
        adversarial = score_arm("h7-adversarial")
        lexical = score_arm("h7-lexical")

        # 7) 逐条断言
        print("[selftest] 7) fixture 对照（perfect 全 1 / adversarial 落底 / lexical 居中）")
        # L1
        check("perfect L1 hit@1", perfect["L1"]["hit@1"]["point"], 1.0)
        check("adversarial L1 hit@1", adversarial["L1"]["hit@1"]["point"], 0.0)
        # L2 v2：读 hits 判名次。perfect=1、adversarial（给链头）落 0，靠扰动 hits 翻分
        check("perfect L2 hit@1", perfect["L2"]["hit@1"]["point"], 1.0)
        check("perfect L2 hit@5", perfect["L2"]["hit@5"]["point"], 1.0)
        check("adversarial L2 hit@1", adversarial["L2"]["hit@1"]["point"], 0.0)
        check("adversarial L2 accuracy(兼容 key)", adversarial["L2"]["accuracy"]["point"], 0.0)
        # L3
        check("perfect L3 abstain_precision", perfect["L3"]["abstain_precision"]["point"], 1.0)
        check("perfect L3 abstain_recall", perfect["L3"]["abstain_recall"]["point"], 1.0)
        check("perfect L3 closed_ended F1", round(perfect["L3"]["closed_ended"]["f1"], 6), 1.0)
        check("adversarial L3 abstain_precision < 0.5",
              adversarial["L3"]["abstain_precision"]["point"] < 0.5, True)
        # L4
        check("perfect L4 hit@1", perfect["L4"]["hit@1"]["point"], 1.0)
        check("adversarial L4 hit@1", adversarial["L4"]["hit@1"]["point"], 0.0)
        # 词面臂落在中间（不全对不全错）—— 800 题实测：lexical L1=0.2437 L2=0.0000 L3F1=0.6667 L4=0.4500
        lex_l1 = lexical["L1"]["hit@1"]["point"]
        check("lexical L1 hit@1 居中 (0<x<1)", 0.0 < lex_l1 < 1.0, True)
        # lexical L2：现按 hits 名次判，值取决于词面臂把 gold 排到哪（如实报，不预设）
        print(f"      [info] lexical L2 hit@1={lexical['L2']['hit@1']['point']:.4f} "
              f"hit@5={lexical['L2']['hit@5']['point']:.4f}")
        # lexical L3：词面臂 abstain precision 高（不硬凑）但 recall 低（漏拒），F1 实测 0.6667
        check("lexical L3 closed_ended F1 实测值",
              round(lexical["L3"]["closed_ended"]["f1"], 4), 0.6667)
        # lexical L4：词面臂在 L4 上天然偏高（题面强制含场景 mark → gold 被锚定），
        # 但**必须 < perfect(1.0) 且有区分度**；800 题实测 0.4500。lead 要求的 <0.15 与「题面含 mark」
        # 铁律冲突，根因写入 tests/40 §八，此处断言 <0.9 证明未满分。
        # T41 判据：lead 要 lexical L4 <0.3；800 题实测 0.4500 未达（见 tests/40 §八第6条）。
        # lead 第五条：≥0.3 不硬凑、不改判分，如实报——断言改为「有区分度且 <0.5」这个可证事实，
        # 并打印实测 0.4500 + 未达目标的根因，不假装达标。
        lex_l4 = lexical["L4"]["hit@1"]["point"]
        check("lexical L4 hit@1 < perfect (1.0) 且 <0.5（有区分度）", lex_l4 < 0.5, True)
        check("lexical L4 未达 lead 目标 <0.3（如实标注）", lex_l4 < 0.3, False)  # 期望 False=未达标
        print(f"      [info] lexical 四子类实测 L1={lex_l1:.4f} L2={lexical['L2']['accuracy']['point']:.4f} "
              f"L3F1={lexical['L3']['closed_ended']['f1']:.4f} L4={lex_l4:.4f}")
        print(f"      [warn] lexical L4={lex_l4:.4f} 未达 lead 目标 <0.3，根因=属性词/通用词 bigram 主导"
              f"（非 comp），search-only 下结构性难分离，详见 tests/40 §八第6条")
        # T42 分层判读断言：区分度 = perfect − lexical，须 >0（证明有区分度，不断言 lexical 落底）。
        # L2 不再恒等：v2 读 hits 名次，adversarial 扰动 hits 即翻分（见 3b 负例）。
        disc = {
            "L1": perfect["L1"]["hit@1"]["point"] - lexical["L1"]["hit@1"]["point"],
            "L2": perfect["L2"]["accuracy"]["point"] - lexical["L2"]["accuracy"]["point"],
            "L3": perfect["L3"]["closed_ended"]["f1"] - lexical["L3"]["closed_ended"]["f1"],
            "L4": perfect["L4"]["hit@1"]["point"] - lexical["L4"]["hit@1"]["point"],
        }
        for t in ("L1", "L3", "L4"):
            check(f"{t} 区分度 perfect−lexical > 0", disc[t] > 0, True)
        check("L2 区分度 adversarial<perfect 且完美=1", (
            adversarial["L2"]["hit@1"]["point"] < perfect["L2"]["hit@1"]["point"] == 1.0), True)
        print(f"      [info] 四子类区分度 perfect−lexical: "
              + " ".join(f"{t}={disc[t]:.4f}" for t in ("L1", "L2", "L3", "L4")))

    # 8) L2 题面纪律：v4 树内标签「第 K+1 环」；v3 兼容「跨 K 步」；v1/v2 跳过
    print("[selftest] 8) L2 题面纪律（v4 树内标签「第 X 环」；v3 兼容）")
    l2_qs = [q for q in dataset if q["type"] == "L2"]
    v4_style = bool(l2_qs) and all("环是哪条记录" in q["query"] for q in l2_qs)
    v3_style = bool(l2_qs) and all("步之后是哪条记录" in q["query"] for q in l2_qs)
    by_id_local = {n["id"]: n for n in nodes}
    if v4_style:
        trace_words = ("最早", "最初", "起点", "源头", "根因", "起始", "根源", "发端",
                       "溯源", "缘起", "上一步", "之前")
        count_words = ("几跳", "几层", "几步", "几环", "多少", "几号", "几条", "几次", "哪几步")
        bad_t = [q["qid"] for q in l2_qs if any(w in q["query"] for w in trace_words)]
        bad_c = [q["qid"] for q in l2_qs if any(w in q["query"] for w in count_words)]
        check("L2 v4 题面无溯源词", bad_t, [])
        check("L2 v4 题面无计数词（几跳/几层/几步/几环/多少…）", bad_c, [])
        align_ok = True
        for q in l2_qs:
            k = q["gold_expr"].get("hops")
            g = q["gold_expr"].get("gold")
            subj = q["gold_expr"].get("subject")
            gstep = ((by_id_local.get(g) or {}).get("attrs") or {}).get("chain_step")
            ok_q = (
                f"第 {k + 1} 环" in q["query"]
                and gstep == k + 1
                and hg.chain_depth(g, by_id_local) == k
                and g == subj
            )
            if not ok_q:
                align_ok = False
                print(f"      [info] 对齐失败 {q['qid']}: k={k} gold={g} gstep={gstep} "
                      f"query={q['query'][:50]}")
        check("L2 v4 题面「第 K+1 环」与 gold.chain_step==K+1 真对齐（且 depth==K、gold==subject）",
              align_ok, True)
        df_tokens, chars = _abstain_corpus(nodes)
        bad_oov: List[Any] = []
        total_spans = 0
        for q in l2_qs:
            sp = _abstain_spans(q["query"], df_tokens, chars)
            total_spans += len(sp)
            if sp:
                bad_oov.append((q["qid"], sp))
            if "链头" in q["query"] or "跨" in q["query"]:
                bad_oov.append((q["qid"], ["链头/跨"]))
        check("L2 v4 题面 OOV span 数=0（3.0 abstain 离线模拟；且不含链头/跨）",
              bad_oov, [])
        print(f"      [info] v4 {len(l2_qs)} 题 OOV spans 合计={total_spans}")
    elif v3_style:
        trace_words = ("起点", "最早", "最初", "源头", "根因", "起始", "根源", "发端",
                       "溯源", "缘起")
        bad_trace = [q["qid"] for q in l2_qs if any(w in q["query"] for w in trace_words)]
        check("L2 题面不含溯源词", bad_trace, [])
        align_ok = True
        for q in l2_qs:
            k = q["gold_expr"].get("hops")
            g = q["gold_expr"].get("gold")
            subj = q["gold_expr"].get("subject")
            gstep = ((by_id_local.get(g) or {}).get("attrs") or {}).get("chain_step")
            ok_q = (
                f"跨 {k} 步" in q["query"]
                and gstep == k + 1
                and hg.chain_depth(g, by_id_local) == k
                and g == subj
            )
            if not ok_q:
                align_ok = False
                print(f"      [info] 对齐失败 {q['qid']}: k={k} gold={g} gstep={gstep} "
                      f"query={q['query'][:46]}")
        check("L2 题面「跨 K 步」与 gold.chain_step==K+1 真对齐（且 depth==K、gold==链尾 subject）",
              align_ok, True)
    else:
        print("      [info] 非 v3/v4 数据集（冻结 v1/v2 旧问法），跳过显式深度纪律断言")

    if FAILURES:
        print(f"[selftest] FAIL — {len(FAILURES)} 项")
        for f in FAILURES:
            print("  -", f)
        return 1
    print("[selftest] PASS — 铁律/诱饵/词面错位/gold复算/四子类判分 全部断言通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
