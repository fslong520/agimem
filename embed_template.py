EMBED_CONTENT_LIMIT = 400


def embed_text(n) -> str:
    """F5 冻结嵌入文本（EVALUATION.md §八-F5）：标题:{title} 标签:{tags} 内容:{content[:400]}。

    与 interop/mem0/run_layer_mem0.py node_text 同构；合成 id 不进嵌入文本
    （召回后按「标题 → 合成 id」映射还原，task-48 硬3）。
    """
    tags = " ".join(t for t in [n.get("scenario") or "", n.get("role") or ""] if t)
    return f"标题:{n['title']} 标签:{tags} 内容:{(n.get('content') or '')[:400]}"
