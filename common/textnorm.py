"""文本归一与 gold 扩展 —— 评测口径 F9 的规范实现。

本模块是**对外规格的一部分**，不是内部脚本。第三方复现本评测时必须 import 本模块的
`normalize_text()` 与 `expand_gold()`，否则得到的分数与官方分数**不可比**。

口径标识
--------
    CALIBER_ID = "textnorm_v1"

任何评测报告都必须标注实际使用的口径（`gold_caliber` 字段）。标 `strict`（严格 id 匹配）
的分数属于**另一口径**，不得与官方分数并列比较。

为什么需要这条口径
------------------
同一事实在多个时间点各写一条时，两条的 `title+content` 完全（或归一后）相同。向量由文本
确定性生成 ⇒ 两条的向量相同 ⇒ 稠密检索**在数学上无法区分**它们。此时要求「命中某一个特定
id」是任意的：命中 A 而不命中 B 与检索能力无关，只与索引返回顺序有关。实测题库重复率：
H4 12.30% / H8 11.46% / H6 9.35% / H7 6.94% / H9 3.45% / H2 3.01%。

规则（F9）
---------
1. **归一**：`normalize_text(s)` = 去掉首尾空白后，把连续空白（含换行、制表、全角空格视为
   普通空白字符）折叠为单个半角空格。**其余字符一律不动**：不做大小写折叠、不做 Unicode
   NFKC、不去标点、不去重音、不做任何语言相关处理。
2. **文本键**：节点的文本键 = `text_key(title, content)` = 归一(title) + "\\n" + 归一(content)。
   分隔符用换行，避免「标题尾+正文首」直接拼接产生歧义。
3. **gold 集合扩展**：给定 gold id 集合 G 与全库 id→文本键映射 M，扩展后 gold 集合
   `expand_gold(G, M)` = { g ∈ G } ∪ { i | M[i] == M[g] 对某个 g ∈ G }。
4. **命中判据**：扩展后 gold 集合中**任一** id 出现在前 k 位即算命中；`hit@1` 要求扩展后
   gold 集合中任一 id 位于第 1 位。

`normalize_text` 是幂等的（`normalize_text(normalize_text(x)) == normalize_text(x)`），
因此把已经归一过的文本再传入 `expand_gold` 是安全的。

示例
----
>>> normalize_text("  认证\\n\\n  失败\\t重试  ")
'认证 失败 重试'
>>> normalize_text("")
''
>>> text_key("A", "B")
'A\\nB'

>>> M = {"n1": "重复事实\\n同一段正文", "n2": "重复事实\\n同一段正文", "n3": "别的事实\\n正文"}
>>> sorted(expand_gold({"n1"}, M))
['n1', 'n2']
>>> sorted(expand_gold({"n1", "n3"}, M))
['n1', 'n2', 'n3']
>>> expand_gold({"nope"}, M)          # 映射里没有的 id 原样保留，不做猜测
{'nope'}

用法（第三方接入）
------------------
    from common.textnorm import CALIBER_ID, normalize_text, text_key, expand_gold

    id_to_text = {n["id"]: text_key(n.get("title", ""), n.get("content", ""))
                  for n in nodes}
    for qid, gold_ids in gold.items():
        effective_gold = expand_gold(gold_ids, id_to_text)
        ...  # 用 effective_gold 判 hit@k，并在报告里写 gold_caliber = CALIBER_ID

红线上的一条：本模块只做「同一文本⇒同一身份」的判定，**不改变任何一层判分器的指标定义**
（precision/recall/F1 的分母分子仍按各层原定义计算，只是 gold 集合换成扩展后的集合）。
"""

from __future__ import annotations

import re
from typing import Iterable, Mapping

__all__ = [
    "CALIBER_ID",
    "CALIBER_DESCRIPTION",
    "normalize_text",
    "text_key",
    "expand_gold",
    "expand_gold_from_nodes",
]

#: 口径标识，写进产物与报告的 `gold_caliber` 字段。
CALIBER_ID = "textnorm_v1"

#: 一句话口径描述，供报告表头直接引用。
CALIBER_DESCRIPTION = (
    "gold 集合 = 与 gold 节点 title+content 归一后文本相同的全部节点 id 集合；"
    "命中判据 = 该集合中任一 id 出现在前 k 位"
)

# 只折叠空白：\s+ 覆盖空格、制表、换行、回车、换页、垂直制表与全角空格 U+3000。
_WS = re.compile(r"\s+")


def normalize_text(s: str | None) -> str:
    """按 F9 规则归一文本：首尾去空白，连续空白折叠为单个半角空格，其余字符不动。

    参数
    ----
    s : str | None
        任意原始文本；``None`` 视为空串。

    返回
    ----
    str
        归一后的文本。空输入返回空串（不返回 ``None``）。

    说明
    ----
    * 折叠的空白集合由 ``re`` 的 ``\\s`` 定义，包含 ``U+3000``（全角空格）。
    * 刻意**不做**大小写折叠 / NFKC / 标点剥离：那些是更深的口径变更，会改变「什么算
      同一文本」的语义，须另立口径编号，不得在 F9 内偷偷加入。
    * 幂等：``normalize_text(normalize_text(x)) == normalize_text(x)``。
    """
    return _WS.sub(" ", (s or "").strip())


def text_key(title: str | None, content: str | None) -> str:
    """节点文本键：``normalize_text(title) + "\\n" + normalize_text(content)``。

    用换行作分隔符（而非直接拼接），避免「标题结尾恰好等于正文开头」时两条不同节点
    被误判为同文本。``normalize_text`` 不会折叠换行以外的东西，所以分隔符是稳定的。

    注意：本函数的结果**不再是**可直接展示的文本（含一个换行），只用于身份比较。
    """
    return f"{normalize_text(title)}\n{normalize_text(content)}"


def expand_gold(
    gold_ids: Iterable[str],
    id_to_text: Mapping[str, str],
) -> set[str]:
    """把 gold id 集合扩展为「同归一文本的全部 id 集合」。

    参数
    ----
    gold_ids : Iterable[str]
        gold 节点 id 集合（可含重复，自动去重）。
    id_to_text : Mapping[str, str]
        **全库** id → 文本映射。值应为 ``text_key(title, content)`` 的结果；
        若传入的是原始未归一文本也能工作（内部会对值做一次 ``normalize_text``，
        因为它是幂等的），但为可复现性建议统一用 ``text_key`` 构造。

    返回
    ----
    set[str]
        扩展后的 gold 集合，**总是**包含传入的每个 id（映射里查不到的原样保留，
        不做猜测、不丢弃）。

    行为
    ----
    * 只有「归一后文本完全相同」才算同一身份；子串、前缀、语义相近都不算。
    * 若 ``id_to_text`` 是空的，返回退化为传入集合本身（等价 strict 口径），
      但**这属于降级使用**，报告里不得仍标 ``textnorm_v1``。
    """
    gold = {str(g) for g in gold_ids}
    if not gold or not id_to_text:
        return gold

    # 归一全部文本键；同一归一键归到一组 id
    groups: dict[str, set[str]] = {}
    for i, t in id_to_text.items():
        k = normalize_text(t)
        groups.setdefault(k, set()).add(str(i))

    out: set[str] = set(gold)
    for g in gold:
        t = id_to_text.get(g)
        if t is None:
            continue
        out |= groups.get(normalize_text(t), set())
    return out


def expand_gold_from_nodes(
    gold_ids: Iterable[str],
    nodes: Iterable[Mapping[str, object]],
) -> set[str]:
    """便捷封装：直接从节点列表（含 ``id``/``title``/``content``）构造映射并扩展。

    等价于先用 ``text_key`` 建 ``id_to_text`` 再调 ``expand_gold``，避免第三方各自
    写一遍映射构造而写出差异。
    """
    id_to_text = {
        str(n["id"]): text_key(n.get("title", ""), n.get("content", ""))  # type: ignore[arg-type]
        for n in nodes
        if "id" in n
    }
    return expand_gold(gold_ids, id_to_text)
