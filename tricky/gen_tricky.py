#!/usr/bin/env python3
"""gen_tricky.py — H4「刁钻工作场景」层：确定性 seed 生成树与评测集，gold 机械推导。

用法：
    python3 gen_tricky.py                 # 写 data/tricky_tree.json + dataset/tricky_evalset.jsonl
    python3 gen_tricky.py --verify        # 重生成与既有文件比对（确定性证明）
    python3 gen_tricky.py --per-type 220  # 每类题量（缺省 220，6 类共 1320）

流程：
  1. scenarios.py 的六个刁钻模板 × 八个真实工作场景 → 场景记录（Respire 三段式）；
  2. gold 一律调 tricky_gold.evaluate_expr 从节点字段机械推导（无人工答案）；
  3. 落盘时同时写 gold_expr，score_tricky.py --verify-only 可复算对账；
  4. 铁律守门：场景白名单、题面必须带场景标志词、禁科幻/纯数学/纯图案/纯抽象。

脱敏：全合成，无真人姓名（只用「同事甲/值班同学」）、无真库 id、无凭据。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import sys
from typing import Any, Dict, List

import scenarios as scn
import tricky_gold as tg

HERE = os.path.dirname(os.path.abspath(__file__))
SEED = 20261109
PER_TYPE = 220
TREE_OUT = os.path.join(HERE, "data", "tricky_tree.json")
EVALSET_OUT = os.path.join(HERE, "dataset", "tricky_evalset.jsonl")

# 脱敏黑名单（合成语料不应命中）
BANNED_SNIPPETS = ["sk-", "password", "口令", "api key", "密钥串", "赵", "钱", "孙"]

# ---------------------------------------------------------------- 语义改写（task C, 2026-12-17）
# 目的：减少「纯词面 top-k 就能命中 gold」的题占比、补进需要语义理解的题面。
# 口径：只改题面（query），不改树/gold_expr/expect/总数/六类结构；每类前
# SEMANTIC_PER_TYPE 题（缺省 40 题，共 240/1320）用确定性同义/转述/指代改写，
# 与 gold 节点文本的字符-bigram 重合度降到 < lexical_baseline.OVERLAP_MAX（0.20）。
# 改写只做字面替换（无随机、无 LLM），保留场景白名单标志词和题目语义；
# 由 sanity_checks 里的标志词/禁词检查 + gen --verify 逐字段确定性兜底。
SEMANTIC_PER_TYPE = 40
SEMANTIC_RULES = [
    # 通用题面模板 → 同义转述
    ("这次", "这回"), ("上次", "早先"),
    ("里又有人提议把", "里头又冒出个念头想把"), ("顺手改掉", "随手换掉"),
    ("到底能不能动", "这样行得通吗"), ("该按哪条约束来", "该照哪条规矩办"),
    ("里说的「", "里提到的「"), ("要按它执行", "得照它去办"),
    ("对应的到底是哪条记录？（同名还有别的场合用过）",
     "到底讲的是哪回事？（同样的叫法别处也提过）"),
    ("要改", "得动"), ("（改造工单 #", "（改动单 #"),
    ("）。文档上只写了主配置、没说别的坑，实际上有什么隐含规矩必须先处理？",
     "）。纸面只提了基础设置、未提别的坑，暗地里藏着哪些讲究得先办？"),
    ("这次要定", "这回要定"),
    ("以前有过相反的结论，现在按哪条生效？", "早先有过相反说法，眼下以哪条为准？"),
    ("半年前（", "半年以前（"), ("口径修订第", "标准改版第"),
    ("定的「", "敲定的「"),
    ("」结论，现在还成立吗？当前有效的是哪条？", "」那套说法，如今还算数吗？眼下认哪一条？"),
    ("前（联调记录 #", "之前（协同调试单 #"), ("同事说「", "同事讲「"),
    ("应该没事」，但我们这边实测过。该信哪条、按哪条处理？",
     "应该没事」，可咱这边真试过。信谁、照谁办？"),
    # 八个场景名 → 仍含白名单标志词的转述（每个替换串保留至少一个 mark）
    ("部署上线", "上线那摊"), ("灰度发布", "灰度那摊"),
    ("接口对接", "对接那摊"), ("同事交接", "交接那摊"),
    ("开会定口径", "周会那摊"), ("线上排障", "告警那摊"),
    ("数据迁移", "割接那摊"), ("权限审批", "审批那摊"),
    ("的发布单（#", "那批要发的单子（#"),
    # 组件/参数/取值的同义转述（不改数字/版本号等事实锚点，避免题目不可答）
    ("结算服务", "算账业务"), ("风控服务", "挡风险业务"),
    ("对账接口", "核账口子"), ("定时任务", "计划调度"),
    ("日志索引", "运行记录检索"), ("生产库账号", "线上库的登录身份"),
    ("推荐服务", "内容推送业务"), ("支付回调", "付款通知"),
    ("配置中心", "配置管理"), ("查询接口", "查数口子"),
    ("监控看板", "观测大屏"), ("消息队列", "异步通道"),
    ("用户档案", "用户资料"), ("发布平台", "发布系统"),
    ("搜索服务", "检索业务"), ("会员服务", "注册用户体系"),
    ("指标口径", "度量标准"), ("镜像 tag", "容器版本号"),
    ("放量档位", "投放台阶"), ("签名方式", "落款办法"),
    ("告警接收人", "提醒通知给谁"), ("时区口径", "时差标准"),
    ("连接池上限", "池容量顶线"), ("字符集", "文本编码"),
    ("令牌轮换", "访问凭据更换"), ("重试次数", "再试上限"),
    ("灰度比例", "放量占比"), ("分批大小", "每批条数"),
    ("有效期限", "能管多久"), ("观察窗口", "盯守时段"),
    ("并发上限", "同时在跑的上限"), ("权限级别", "放行等级"),
    ("对比指标", "对照度量"), ("P99 延迟", "P99 时延"),
    ("只读", "只能查看"), ("那个接口", "那一类口子"),
    ("临时开关", "应急闸"), ("第二套口径", "另一套说法"),
    ("灰度第一批", "试点头一拨"), ("5000 行", "五千条"),
    # ---- 2026-12-19 扩 10×：新增实体/属性/同名物/批次后缀的同义转述 ----
    # 批次后缀（保证首 N 题仍为语义必需子集）
    ("（第二批）", "（轮次二）"), ("（第三批）", "（轮次三）"), ("（第四批）", "（轮次四）"),
    ("（第五批）", "（轮次五）"), ("（第六批）", "（轮次六）"), ("（第七批）", "（轮次七）"),
    # 重名物（含既有未覆盖项）
    ("V2 方案", "第二版草案"), ("回滚脚本", "退回指令集"), ("老配置", "旧设置"),
    ("那套脚本", "那组作业"), ("第一版流程", "首版次序"), ("临时白名单", "应急放行名录"),
    ("旧口径说明", "早先说法纪要"), ("演练预案", "演习脚本"), ("备份策略", "副本留底规矩"),
    ("值班表", "排班册"), ("告警规则", "提醒约定"), ("验收清单", "核验条目"),
    ("变更窗口", "切换时段"), ("应急联系人", "应急联络人"),
    # 组件（新增）
    ("订单服务", "下单业务"), ("网关服务", "流量入口"), ("会员服务", "权益中心"),
    ("库存服务", "库存线"), ("发票服务", "发票侧"), ("通知服务", "通知通道"),
    ("风控网关", "拦截规则口"), ("配置服务", "配置线"), ("鉴权服务", "验权业务"),
    ("物流服务", "运送业务"), ("优惠券服务", "券业务"), ("报表服务", "报表线"),
    ("消息网关", "消息入口"), ("广告服务", "广告侧"), ("内容服务", "素材业务"),
    ("直播服务", "直播侧"), ("榜单服务", "排行口"), ("站内信服务", "内部通知业务"),
    ("定价服务", "定价侧"), ("回调接口", "回调口子"), ("通知接口", "消息入口"),
    ("支付接口", "结算通道"), ("地图接口", "定位通道"), ("物流接口", "物流口子"),
    ("发票接口", "报销入口"), ("鉴权接口", "鉴权口子"), ("短信接口", "短信通道"),
    ("值班手册", "轮值簿册"), ("发布手册", "发布册"), ("巡检脚本", "巡检作业"),
    ("备份任务", "备份作业"), ("变更记录", "变更册"), ("联系人清单", "联络册"),
    ("应急手册", "应急册"), ("统计规范", "口径章法"), ("命名规范", "叫法规则"),
    ("验收标准", "达标尺子"), ("数据字典", "数据词表"), ("报表模板", "表单模版"),
    ("埋点规范", "采集口径约定"), ("发布流程", "发布次序"), ("告警规范", "告警约定"),
    ("值班制度", "值班约定"), ("数据库主库", "主库本体"), ("网关集群", "流量节点组"),
    ("缓存集群", "高速缓冲池"), ("任务调度", "排程中心"), ("订单数据库", "下单库"),
    ("日志服务", "运行记录"), ("监控系统", "观测体系"), ("文件存储", "文件仓库"),
    ("历史订单表", "旧订单台账"), ("交易流水表", "往来账款表"), ("商品目录", "商品清单"),
    ("优惠券表", "券表"), ("账单表", "账目表"), ("消息记录", "消息表"),
    ("订单明细表", "下单条目"), ("退款记录", "退款表"), ("日志系统", "日志平台"),
    ("数据库实例", "库实例"), ("对象存储", "对象仓"), ("跳板机账号", "远程入口凭据"),
    ("发布令牌", "发布凭据"), ("监控平台", "监控台"), ("凭据管理服务", "凭证总栈"),
    # 属性名（新增）
    ("端口", "监听口"), ("启动参数", "起服参数"), ("健康检查路径", "体检地址"),
    ("时区变量", "时差设置"), ("存活探针超时", "保活探测时限"), ("最大堆内存", "堆空间上限"),
    ("副本数", "实例份数"), ("优雅停机时长", "退场等候时间"), ("连接超时", "连线时限"),
    ("日志级别", "记录等级"), ("容器镜像仓库", "镜像仓"), ("启动超时", "起服时限"),
    ("滚动批次", "滚动批数"), ("回滚开关", "退回闸"), ("放量节奏", "推广步调"),
    ("止损阈值", "止损警戒线"), ("分桶键", "分组键"), ("对照人群比例", "对照人群占比"),
    ("灰度白名单", "灰度名单"), ("埋点口径", "记录标准"), ("回滚超时", "退回时限"),
    ("验证指标", "核验度量"), ("字段名", "栏位名"), ("请求方法", "调用方式"),
    ("幂等键", "去重键"), ("响应超时", "应答时限"), ("限流阈值", "流量闸门槛"),
    ("版本号", "版本标记"), ("错误码映射", "错误码对照"), ("报文格式", "消息体样式"),
    ("证书有效期", "凭据时效"), ("定时任务时间", "计划调度时刻"), ("账号权限", "账号放行范围"),
    ("脚本路径", "脚本位置"), ("日志目录", "日志位置"), ("值班电话", "值班联系方式"),
    ("巡检频率", "巡检间隔"), ("备份保留", "备份留存期"), ("脚本入口", "脚本起始点"),
    ("告警级别", "提醒等级"), ("文档位置", "文档存放处"), ("交接清单", "移交名册"),
    ("统计口径", "统计标准"), ("时间窗口", "时间范围"), ("金额单位", "金额计量"),
    ("统计周期", "统计时段"), ("金额精度", "金额小数位"), ("去重规则", "去重办法"),
    ("日期格式", "日期写法"), ("比例单位", "比例计量"), ("空值口径", "空值处理"),
    ("归属口径", "计入主体标准"), ("评审结论", "评审结果"), ("慢查询阈值", "慢语句警戒线"),
    ("积压告警线", "积压提醒线"), ("重试退避", "重试退让"), ("线程池大小", "线程池容量"),
    ("队列积压阈值", "队列积压警戒线"), ("缓存命中率", "缓冲接通占比"),
    ("慢查询上限", "慢语句时限"), ("告警收敛窗口", "告警合并时段"), ("超时上限", "时限上限"),
    ("重试间隔", "再试空档"), ("日志保留", "日志留存"), ("主键策略", "主键方案"),
    ("校验方式", "核对办法"), ("停写窗口", "停写时段"), ("批量写入并发", "批量写入同时数"),
    ("增量同步延迟", "增量同步滞后"), ("回滚方案", "退回方案"), ("索引重建方式", "结构重搭方案"),
    ("目标表分区", "目标表分区法"), ("数据校验抽样", "数据核对抽样"), ("双写时长", "双写持续期"),
    ("切换开关", "切换闸"), ("权限级别", "放行等级"), ("审批人", "核准人"),
    ("缓存有效期", "临时数据时效"), ("有效期", "有效时长"), ("审计留痕", "审计记录"), ("授权范围", "授权边界"),
    ("复核人", "复审人"), ("申请理由", "申请缘由"), ("权限回收", "放行权撤销"),
    ("操作记录", "操作留档"), ("临时提权时长", "临时提权持续期"), ("审批链路", "审批路径"),
    ("访问来源", "访问出处"),
    # 参数名（新增参数 + 既有未覆盖项）
    ("超时时间", "超时时长"), ("心跳间隔", "脉动空档"), ("缓存有效期", "临时数据时效"),
    ("批处理窗口", "成批作业时段"), ("队列上限", "队列容量"), ("降级阈值", "兜底门槛"),
    ("日志保留天数", "记录存放期限"),
    # T6 题面取值（避免取值数字/英文留下词面锚点）
    ("snake_case", "下划线风格"), ("Asia/Shanghai", "东八区时区"),
    ("kill-switch", "总闸开关"), ("/opt/ops/check.sh", "运维检查入口脚本"),
    ("下单转化率", "成交比例"), ("2 小时", "两个钟头"), ("指数退避", "倍数递延"),
    ("JSON", "结构化报文"), ("按天", "逐日"), ("INFO", "提示级别"),
    # 兜底：残留单选词
    ("超时", "时限"),
]

_CN_DIGITS = "零一二三四五六七八九"


def _cn_date(m) -> str:
    """2026-07-06 → 二零二六年七月六号（同义保持日期含义，打断数字 bigram 词面重合）。"""
    y, mo, d = m.group(1), int(m.group(2)), int(m.group(3))
    def num(n: int) -> str:
        if n <= 10:
            return "十" if n == 10 else _CN_DIGITS[n]
        if n < 20:
            return "十" + _CN_DIGITS[n - 10]
        if n % 10 == 0:
            return _CN_DIGITS[n // 10] + "十"
        return _CN_DIGITS[n // 10] + "十" + _CN_DIGITS[n % 10]
    year = "".join(_CN_DIGITS[int(c)] for c in y)
    return f"{year}年{num(mo)}月{num(d)}号"


def semantic_paraphrase(query: str) -> str:
    """确定性同义/转述/指代改写（仅字面替换 + 日期转中文，无随机、无 LLM）。"""
    import re
    out = query
    for src, dst in SEMANTIC_RULES:
        out = out.replace(src, dst)
    out = re.sub(r"(\d{4})-(\d{2})-(\d{2})", _cn_date, out)
    return out


def build(seed: int = SEED, per_type: int = PER_TYPE,
          id_offset: Dict[str, int] | None = None,
          qid_start: int = 1) -> Dict[str, Any]:
    rng = random.Random(seed)
    alloc = scn.Alloc()
    # 续写：节点号接在既有树各场景最大号之后，避免与既有题的 trk id 相撞。
    if id_offset:
        for key, n in id_offset.items():
            alloc.n[key] = n
    nodes: List[Dict[str, Any]] = []
    questions: List[Dict[str, Any]] = []

    qi = 0  # 跨题型全局计数：让八场景在题集上尽量均分（铁律之外的可读性要求）
    for qtype in tg.ALL_TYPES:
        builder = scn.BUILDERS[qtype]
        for i in range(per_type):
            scenario = scn.SCENARIO_KEYS[qi % len(scn.SCENARIO_KEYS)]
            qi += 1
            recs, q = builder(rng, alloc, scenario, qid_start + i)
            nodes.extend(recs)
            q["qid"] = f"{qtype.lower()}-{qid_start + i:03d}"
            # 语义改写只作用于规范主集（qid_start==1）每类前 SEMANTIC_PER_TYPE 题；续写切片不受影响。
            if qid_start == 1 and i < SEMANTIC_PER_TYPE:
                q["query"] = semantic_paraphrase(q["query"])
            questions.append(q)

    tree = {
        "version": "1.0",
        "synthetic": True,
        "seed": seed,
        "generator": "gen_tricky.py",
        "scenario_whitelist": [scn.SCENARIOS[k]["name"] for k in scn.SCENARIO_KEYS],
        "note": ("全合成脱敏刁钻工作场景树：仅用于 agimem H4 类人记忆评测。"
                 "八个真实工作场景白名单，六类刁钻点。无真人姓名、无真库 id、无凭据。"),
        "nodes": nodes,
    }
    tree["_by_id"] = {n["id"]: n for n in nodes}
    # 生成期把 gold 机械推出来（与 score --verify-only 同一实现）
    for q in questions:
        gold = tg.evaluate_expr(tree, q["gold_expr"])
        q["expect"] = gold["expect"]
        q["label"] = gold["label"]
    del tree["_by_id"]
    return {"tree": tree, "questions": questions}


def sanity_checks(doc: Dict[str, Any], per_type: int) -> None:
    tree = doc["tree"]
    questions = doc["questions"]
    nodes = tree["nodes"]
    by_id = {n["id"]: n for n in nodes}

    # 1) 题量与分布
    # 下限按本次请求的题量：默认 1320（每类 220）与任意续写切片都要能过。
    if len(questions) != per_type * len(tg.ALL_TYPES):
        raise SystemExit(f"题量应为 {per_type * len(tg.ALL_TYPES)}: {len(questions)}")
    for t in tg.ALL_TYPES:
        n = sum(1 for q in questions if q["type"] == t)
        if n != per_type:
            raise SystemExit(f"{t} 题量应为 {per_type}，实为 {n}")

    # 2) 铁律：场景白名单 + 题面必须带该场景标志词 + 禁题材词
    whitelist = set(tree["scenario_whitelist"])
    for q in questions:
        key = q["scenario"]
        if key not in scn.SCENARIO_KEYS:
            raise SystemExit(f"{q['qid']}: 场景不在白名单 {key}")
        sc = scn.SCENARIOS[key]
        if sc["name"] not in whitelist:
            raise SystemExit(f"{q['qid']}: 场景名不在白名单 {sc['name']}")
        if not any(m in q["query"] for m in sc["mark"]):
            raise SystemExit(f"{q['qid']}: 题面缺少场景标志词 {sc['mark']}: {q['query'][:40]}")
        for bad in scn.BANNED_TOPICS:
            if bad in q["query"]:
                raise SystemExit(f"{q['qid']}: 题面命中被禁题材词 {bad!r}")

    # 3) gold 可机械复现 + expect 都在树内 + 唯一
    verifier = dict(tree)
    verifier["_by_id"] = by_id
    for q in questions:
        gold = tg.evaluate_expr(verifier, q["gold_expr"])
        if list(gold["expect"]) != list(q["expect"]):
            raise SystemExit(f"{q['qid']}: expect 与重算不一致 {gold['expect']} vs {q['expect']}")
        if not q["expect"]:
            raise SystemExit(f"{q['qid']}: gold 为空")
        for e in q["expect"]:
            if e not in by_id:
                raise SystemExit(f"{q['qid']}: expect 不在树内 {e}")

    # 4) 去重：qid 唯一、题面唯一；节点 id 唯一且前缀与主树 snt… 不相交
    qids = [q["qid"] for q in questions]
    if len(qids) != len(set(qids)):
        raise SystemExit(f"qid 重复: {[x for x in qids if qids.count(x) > 1][:2]}")
    queries = [q["query"] for q in questions]
    if len(queries) != len(set(queries)):
        dup = [x for x in queries if queries.count(x) > 1][:2]
        raise SystemExit(f"题面重复: {dup}")
    ids = [n["id"] for n in nodes]
    if len(ids) != len(set(ids)):
        raise SystemExit("节点 id 重复")
    for nid in ids:
        if not nid.startswith("trk"):
            raise SystemExit(f"节点 id 前缀异常（不得与主树 snt 相交）: {nid}")

    # 5) 脱敏：黑名单 + UUID 形态
    blob = json.dumps(doc, ensure_ascii=False)
    for b in BANNED_SNIPPETS:
        if b in blob:
            raise SystemExit(f"脱敏自检失败：命中疑似敏感片段 {b!r}")
    import re
    if re.search(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", blob):
        raise SystemExit("脱敏自检失败：命中 UUID 形态")


def dump(doc: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(TREE_OUT), exist_ok=True)
    os.makedirs(os.path.dirname(EVALSET_OUT), exist_ok=True)
    with open(TREE_OUT, "w", encoding="utf-8") as f:
        json.dump(doc["tree"], f, ensure_ascii=False, indent=2)
        f.write("\n")
    with open(EVALSET_OUT, "w", encoding="utf-8") as f:
        for q in doc["questions"]:
            f.write(json.dumps(q, ensure_ascii=False, sort_keys=True) + "\n")


def digest(doc: Dict[str, Any]) -> str:
    payload = json.dumps({"tree": doc["tree"], "questions": doc["questions"]},
                         ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


def verify_existing(seed: int, per_type: int) -> int:
    fresh = build(seed, per_type)
    sanity_checks(fresh, per_type)
    if not (os.path.exists(TREE_OUT) and os.path.exists(EVALSET_OUT)):
        print(f"[verify] FAIL — 缺 {TREE_OUT} 或 {EVALSET_OUT}，先跑 gen_tricky.py")
        return 1
    with open(TREE_OUT, encoding="utf-8") as f:
        tree = json.load(f)
    with open(EVALSET_OUT, encoding="utf-8") as f:
        questions = [json.loads(x) for x in f if x.strip()]
    ok = True
    if json.dumps(tree, ensure_ascii=False, sort_keys=True) != \
       json.dumps(fresh["tree"], ensure_ascii=False, sort_keys=True):
        print("[verify] FAIL — data/tricky_tree.json 与 seed 重生成不一致")
        ok = False
    if json.dumps(questions, ensure_ascii=False, sort_keys=True) != \
       json.dumps(fresh["questions"], ensure_ascii=False, sort_keys=True):
        print("[verify] FAIL — dataset/tricky_evalset.jsonl 与 seed 重生成不一致")
        ok = False
    if ok:
        print(f"[verify] OK — seed={seed} per_type={per_type} 重生成与落盘一致"
              f"（digest={digest(fresh)}，{len(tree['nodes'])} 节点 / {len(questions)} 题）")
        return 0
    return 1


def main() -> int:
    ap = argparse.ArgumentParser(description="H4 刁钻工作场景：确定性生成")
    ap.add_argument("--seed", type=int, default=SEED)
    ap.add_argument("--per-type", type=int, default=PER_TYPE)
    ap.add_argument("--verify", action="store_true", help="重生成与既有文件比对")
    ap.add_argument("--extend", action="store_true",
                    help="在既有题集之后续写同等题量，落到 *_v2，不覆盖主集")
    args = ap.parse_args()

    if args.verify:
        return verify_existing(args.seed, args.per_type)

    id_offset = None
    qid_start = 1
    tree_out, eval_out = TREE_OUT, EVALSET_OUT
    if args.extend:
        with open(TREE_OUT, encoding="utf-8") as f:
            base_tree = json.load(f)
        with open(EVALSET_OUT, encoding="utf-8") as f:
            base_qs = [json.loads(x) for x in f if x.strip()]
        id_offset = {}
        for n in base_tree["nodes"]:
            key = n["scenario"]
            num = int(n["id"][4:])
            id_offset[key] = max(id_offset.get(key, 0), num)
        # 每类既有题号的最大值 + 1，六类必须对齐（如每类 220 → 从 221 起）。
        starts = {}
        for q in base_qs:
            starts[q["type"]] = max(starts.get(q["type"], 0), int(q["qid"].split("-")[1]))
        if len(set(starts.values())) != 1:
            raise SystemExit(f"既有题号不齐，不能续写: {starts}")
        qid_start = next(iter(starts.values())) + 1
        tree_out = os.path.join(HERE, "data", "tricky_tree_v2.json")
        eval_out = os.path.join(HERE, "dataset", "tricky_evalset_v2.jsonl")

    doc = build(args.seed, args.per_type, id_offset, qid_start)
    if args.extend:
        doc["tree"]["seed"] = args.seed
        doc["tree"]["note"] = (
            "T25 续写切片：seed 与主集不同，节点号接在既有树之后。"
            "与 data/tricky_tree.json 合并才是完整树；本文件不含主集题目。"
        )
        doc["tree"]["continues"] = "data/tricky_tree.json"
        for q in doc["questions"]:
            q["origin"] = "v2"
    sanity_checks(doc, args.per_type)
    # 续写不走 dump()，避免覆盖主集。
    if args.extend:
        os.makedirs(os.path.dirname(tree_out), exist_ok=True)
        with open(tree_out, "w", encoding="utf-8") as f:
            json.dump(doc["tree"], f, ensure_ascii=False, indent=2)
            f.write("\n")
        with open(eval_out, "w", encoding="utf-8") as f:
            for q in doc["questions"]:
                f.write(json.dumps(q, ensure_ascii=False, sort_keys=True) + "\n")
        doc["_outs"] = (tree_out, eval_out)
    else:
        dump(doc)
    counts: Dict[str, int] = {}
    for q in doc["questions"]:
        counts[q["type"]] = counts.get(q["type"], 0) + 1
    scen_counts: Dict[str, int] = {}
    for q in doc["questions"]:
        scen_counts[q["scenario"]] = scen_counts.get(q["scenario"], 0) + 1
    tree_rel, eval_rel = doc.get("_outs", (TREE_OUT, EVALSET_OUT))
    print(f"[gen_tricky] 写出 {os.path.relpath(tree_rel, HERE)}: "
          f"{len(doc['tree']['nodes'])} 节点 / 8 场景白名单")
    print(f"[gen_tricky] 写出 {os.path.relpath(eval_rel, HERE)}: "
          f"{len(doc['questions'])} 题 (seed={args.seed}, digest={digest(doc)})")
    for t in tg.ALL_TYPES:
        print(f"  - {t} {tg.TYPE_NAMES[t]}: {counts.get(t, 0)}")
    print("  - 场景分布: " + " | ".join(
        f"{scn.SCENARIOS[k]['name']}={scen_counts.get(k, 0)}" for k in scn.SCENARIO_KEYS))
    print("[gen_tricky] 铁律守门通过（场景白名单/题面标志词/禁题材词）；gold 机械复算一致；脱敏自检通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
