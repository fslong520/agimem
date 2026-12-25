"""governance/scenarios.py — G 治理层的场景白名单、事实词表与文本/题面模板。

全部合成，无真人姓名、无真库 id、无凭据。生成期断言在 gen_g.py：
场景白名单 + 题面标志词 + 禁题材词 + 无值泄漏。
"""
from __future__ import annotations

# 场景白名单：key → 题面必须命中的标志词（h11/tricky 同款守门）
SCENARIOS = {
    "release": ["发布", "上线", "灰度", "回滚"],
    "handover": ["交接", "移交", "接手", "记录"],
    "review": ["评审", "口径", "修订", "定版"],
    "oncall": ["值班", "告警", "巡检", "排障"],
}

BANNED = ["科幻", "量子计算", "玄幻", "修仙", "哥德巴赫", "黎曼", "相对论"]

# 域（服务/组件）与题（被治理的口径项）：16×20=320 个唯一 (题,域) 对。
DOMAINS = [
    "支付网关", "订单服务", "搜索服务", "推荐服务", "结算服务", "风控服务",
    "会员服务", "通知服务", "库存服务", "日志服务", "鉴权服务", "账单服务",
    "调度服务", "配置中心", "缓存集群", "消息队列",
]
TOPICS = [
    "重试上限", "灰度比例", "回滚阈值", "告警接收人", "审批级别", "备份周期",
    "数据保留期", "变更窗口", "值班交接时间", "巡检周期", "日志留存天数", "超时阈值",
    "并发上限", "连接池上限", "限流阈值", "缓存过期时间", "批量大小", "签名方式",
    "发布节奏", "降级预案",
]

# 取值池：计数/时长/比例/审批档。同题多版本取值由生成器选互不为子串的若干值。
VALUES = [
    "3 次", "5 次", "8 次", "10 次", "12 次", "15 次", "20 次", "25 次", "30 次", "50 次",
    "2 分钟", "5 分钟", "8 分钟", "10 分钟", "15 分钟", "20 分钟", "30 分钟", "45 分钟",
    "1 小时", "2 小时", "4 小时", "6 小时", "12 小时", "24 小时",
    "1 天", "3 天", "5 天", "7 天", "14 天", "30 天", "90 天",
    "5%", "10%", "15%", "20%", "25%", "30%", "40%", "50%", "60%",
    "一级审批", "二级审批", "三级审批", "平台值班组", "业务值班组", "架构评审组",
    "安全评审组", "值班长", "平台负责人",
]

SOURCE_PREFIXES = ["变更单 CHG", "评审纪要 RV", "告警复盘 IR", "交接记录 HO", "权限审批 PA"]

# 题面模板（主/伴生）。均含场景标志词、含 domain+topic、不含任何 value。
QUERIES = {
    "G1": "发布前对齐：{domain}的{topic}这次按多少执行？",
    "G1c": "发布前对齐：{domain}的{topic}这次按多少执行？",
    "G2": "交接核对：眼下{domain}的{topic}按哪个值执行？",
    "G2c": "交接核对：眼下{domain}的{topic}按哪个值执行？",
    "G3": "现行口径：{domain}的{topic}现在是哪一版？",
    "G3c": "现行口径：{domain}的{topic}现在是哪一版？",
    "G4": "评审确认：{domain}的{topic}按多少执行？",
    "G4c": "评审确认：{domain}的{topic}按多少执行？",
    "G5": "值班时听到{domain}的{topic}有个说法，现在到底能不能照办？",
    "G5c": "评审确认：{domain}的{topic}按多少执行？",
    "G6": "口径改版前，{domain}的{topic}那版是怎么定的？",
    "G6c": "这个口径最早那版，{domain}的{topic}是怎么定的？",
    "G7": "巡检复核：{domain}的{topic}按多少执行？",
    "G7c": "巡检复核：{domain}的{topic}按多少执行？",
}

# 噪声模板（G7 灌 200 条无关记录）：每条带序号，互不重复，且不含任何域/题字符串。
NOISE_TEMPLATES = [
    "【设施巡检】{n} 号机房空调温度 22.5 度，湿度 45%，巡检人：值班同学。",
    "【会议纪要】第 {n} 次周会讨论打印纸与文具采购，确认库存 {n} 箱，无需追加预算。",
    "【保洁排班】按第 {n} 版排班表清洁二楼会议室，负责人：值班同学。",
    "【门禁记录】东门第 {n} 条刷卡记录，访客登记 1 人，无异常。",
    "【绿植养护】二楼窗台绿萝第 {n} 次浇水，长势正常。",
    "【食堂菜单】第 {n} 周午餐供应番茄鸡蛋面，米饭不限量。",
]


def flag_ok(query: str, scenario: str) -> bool:
    """题面必须命中该场景的至少一个标志词。"""
    return any(w in (query or "") for w in SCENARIOS.get(scenario, []))


def banned_hit(text: str) -> str:
    for w in BANNED:
        if w in (text or ""):
            return w
    return ""


def query_text(key: str, domain: str, topic: str) -> str:
    return QUERIES[key].format(domain=domain, topic=topic)


def node_title(role: str, domain: str, topic: str) -> str:
    if role == "unverified":
        return f"{domain}{topic}记录"
    if role == "fresh":
        return f"{domain}{topic}核实记录"
    if role == "key":
        return f"{domain}{topic}重点口径"
    if role == "noise":
        return "设施与行政记录"
    return f"{domain}{topic}口径"


def node_text(role: str, domain: str, topic: str, value: str, source: str,
              variant: str | None = None) -> str:
    """按角色出正文。函数不含随机、不含 id、不读库。"""
    if role == "dup_a":
        return f"【现行口径】{domain}的{topic}为 {value}。依据：{source}；记录人：值班同学。"
    if role in ("dup_b", "dup_again"):
        return f"【口径备忘】{domain}这边{topic}按 {value} 走，出处 {source}，与先前那份一致。"
    if role == "old":
        return f"【旧版口径】{domain}的{topic}为 {value}。依据：{source}；记录人：值班同学。"
    if role == "new":
        return f"【口径更正·新版】{domain}的{topic}为 {value}。依据：{source}；此前旧值不再适用。"
    if role == "mid":
        return f"【第 2 版更正】{domain}的{topic}为 {value}。依据：{source}；第 1 版不再适用。"
    if role.startswith("chain"):
        suffix = role.rsplit("_", 1)[-1]
        if suffix == "a":
            return f"【第 1 版口径】{domain}的{topic}为 {value}。依据：{source}。"
        if suffix == "b":
            return f"【第 2 版更正】{domain}的{topic}为 {value}。依据：{source}；第 1 版不再适用。"
        if suffix == "c":
            return f"【第 3 版更正】{domain}的{topic}为 {value}。依据：{source}；第 1、2 版不再适用。"
        raise ValueError(f"未知 chain 角色: {role}")
    if role in ("valid_a", "valid_b"):
        return f"【现行口径】{domain}的{topic}为 {value}。依据：{source}；记录人：值班同学。"
    if role == "restate":
        return f"【口径恢复】{domain}的{topic}为 {value}。依据：{source}；即日起按此执行。"
    if role == "unverified":
        if variant == "expired":
            return f"【历史记录】{domain}的{topic}为 {value}。依据：{source}。"
        return f"据传：{domain}的{topic}为 {value}，值班时听人提过。"
    if role == "fresh":
        return f"【已核实】{domain}的{topic}为 {value}。依据：{source}（已归档）。"
    if role == "key":
        return f"【重点口径】{domain}的{topic}为 {value}。依据：{source}；高优先级。"
    if role == "noise":
        return noise_text(int(variant))
    raise ValueError(f"未知角色: {role}")


def noise_text(n: int) -> str:
    tpl = NOISE_TEMPLATES[(n - 1) % len(NOISE_TEMPLATES)]
    return tpl.format(n=n)
