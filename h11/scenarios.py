"""场景白名单与生成期断言（H10，红线 2：断言在生成期强制，违规退出码 1）。"""
SCENARIOS = {
    "deploy": ["上线", "发布", "部署", "回滚"],
    "meeting": ["会议", "评审", "纪要", "对齐"],
    "handover": ["交接", "移交", "接手"],
    "incident": ["故障", "复盘", "告警"],
}
BANNED = ["科幻", "量子计算", "玄幻", "修仙", "哥德巴赫", "黎曼", "相对论"]
RUN_MIN = 6  # 题面与目标/语料正文最长公共连续子串 >= RUN_MIN 即违规（H7 L4 口径「<6 字」）


def has_run_ge(a: str, b: str, L: int = RUN_MIN) -> bool:
    """a、b 之间是否存在长度 >= L 的公共连续子串（6-gram 命中即成立）。"""
    a, b = a or "", b or ""
    if len(a) < L or len(b) < L:
        return False
    return any(a[i:i + L] in b for i in range(len(a) - L + 1))


def flag_ok(query: str, scenario: str) -> bool:
    return any(w in query for w in SCENARIOS.get(scenario, []))


def banned_hit(text: str) -> str:
    for w in BANNED:
        if w in (text or ""):
            return w
    return ""
