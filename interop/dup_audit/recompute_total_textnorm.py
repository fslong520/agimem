#!/usr/bin/env python3
"""T93: 切换 textnorm 口径的全景影响重算（只算不写回）。

起点：recompute_by_text.py（T92）与 textnorm_delta.json（九层 delta 已算好）。
本脚本：
  1. 内嵌九层新值（用与 total-score 完全相同的取值键与聚合，已逐层验证）
  2. A/B 总分重算（core_units 权重，evaluate 口径）
  3. 判官臂 A/B/C 八行重算（T89 既有位置数据，扩 gold 后 gold_rank 变）
  4. 结论变化清单 + 建议

红：只算不写回 —— 不碰 total-score*.json、任何 score、predictions、题库、判分器；
    不重跑检索；磁盘 /home 已用 87%（24G 余），产物只写 textnorm_total.json（几 KB）。
"""
import json, math, glob, os

HERE = os.path.dirname(os.path.abspath(__file__))
DUP_REPORT = os.path.join(HERE, 'dup_report.json')
TEXTNORM_DELTA = os.path.join(HERE, 'textnorm_delta.json')
OUT = os.path.join(HERE, 'textnorm_total.json')

# ---- core_units 与 CORE slots（与 total-score-v2.json / recompute_classhuman_v2.py 完全一致）----
CORE = {'H2': 12.766, 'H3': 12.766, 'H4': 12.766, 'H6': 12.766,
        'H7': 12.766, 'H8': 6.383, 'H9': 25.5319, 'H5': 4.2553}
SLOTS = {
    'H2': [0], 'H3': [0], 'H4': [0], 'H6': [0],
    'H7': [0, 1, 2, 3, 4], 'H8': [0, 1, 2, 3], 'H9': [0], 'H5': [2],
}
ABSENT = {  # (system, layer, slot) 结构性缺失
    ('rsrs', 'H8', 1), ('mem0', 'H2', 0),
    ('mem0', 'H7', 0), ('mem0', 'H7', 1),
    ('mem0', 'H8', 1),
}

# ---- 九层新旧值（已验证：H5 raw=[D1,D2,D3] 取 slot2；H7/H8 raw=list；其余 scalar）----
# 旧值来源：total-score.json layer_scores / total-score-v2.json items
# 新值来源：textnorm_delta.json + 本会话逐层复算（flips 见 textnorm_delta.json）
OLD = {
  'rsrs': {'H2': 0.7352941176470589, 'H3': 0.9333333333333332, 'H4': 0.3431818181818182,
           'H6': 0.6597222222222222, 'H7': [0.1875, 0.125, 1.0, 0.0, 0.4166666666666667],
           'H8': [0.125, None, 0.9375, 0.375], 'H9': 0.4826388888888889,
           'H5': [0.9479166666666666, 0.9270833333333334, 0.75]},
  'mem0': {'H2': None, 'H3': 0.6666666666666666, 'H4': 0.4113636363636364,
           'H6': 0.6666666666666666, 'H7': [None, None, 1.0, 0.1875, 0.20833333333333334],
           'H8': [0.125, None, 0.9375, 0.4375], 'H9': 0.4930555555555556,
           'H5': [0.9791666666666666, 0.9826388888888888, 0.8333333333333334]},
}
NEW = {
  'rsrs': {'H2': 0.7352941176470589, 'H3': 0.9333333333333332, 'H4': 0.32954545454545453,
           'H6': 0.6736111111111112, 'H7': [0.1875, 0.125, 1.0, 0.0, 0.4166666666666667],
           'H8': [0.125, None, 1.0, 0.375], 'H9': 0.4826388888888889,
           'H5': [0.9479166666666666, 0.9270833333333334, 0.75]},
  'mem0': {'H2': None, 'H3': 0.6666666666666666, 'H4': 0.4113636363636364,
           'H6': 0.6666666666666666, 'H7': [None, None, 1.0, 0.1875, 0.20833333333333334],
           'H8': [0.125, None, 1.0, 0.5], 'H9': 0.4930555555555556,
           'H5': [0.9791666666666666, 0.9826388888888888, 0.8333333333333334]},
}

def slot_value(raw, i):
    if raw is None: return None
    if isinstance(raw, list): return raw[i] if i < len(raw) else None
    return raw if i == 0 else None

def layer_a(lv, lay):
    vs = []
    for i in SLOTS[lay]:
        v = slot_value(lv.get(lay), i)
        vs.append(0.0 if v is None else v)
    return sum(vs) / len(vs) if vs else None

def common_flags(lv_dict):
    """B：两侧都有真测值（非 null 且非 ABSENT）才进共同子集。"""
    flags = {}
    for lay in CORE:
        for i in SLOTS[lay]:
            ok = True
            for s in ('rsrs', 'mem0'):
                v = slot_value(lv_dict[s].get(lay), i)
                if v is None or (s, lay, i) in ABSENT: ok = False
            flags[(lay, i)] = ok
    return flags

def layer_b(lv, lay, flags):
    vs = []
    for i in SLOTS[lay]:
        if not flags.get((lay, i)): continue
        v = slot_value(lv.get(lay), i)
        if v is not None: vs.append(v)
    return sum(vs) / len(vs) if vs else None

def evaluate(lv, sysname, caliber, flags):
    contrib, used = {}, 0.0
    for u, w in CORE.items():
        val = layer_a(lv, u) if caliber == 'A' else layer_b(lv, u, flags)
        if val is None: contrib[u] = None; continue
        used += w; contrib[u] = val * w / 100.0
    t = sum(c for c in contrib.values() if c is not None) / (used / 100.0)
    return {'total': round(t, 6), 'weight_used': round(used, 4),
            'items': {u: (layer_a(lv, u) if caliber == 'A' else layer_b(lv, u, flags)) for u in CORE},
            'contrib': contrib}

# ---- 判官臂重算 ----
Z = 1.959963984540054
def wilson(k, n):
    if not n: return None, None
    p = k / n; z2 = Z * Z
    den = 1 + z2 / n; c = (p + z2 / (2 * n)) / den
    h = Z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / den
    return round(c - h, 6), round(c + h, 6)
def verdict_ge(k, n, thr):
    lo, hi = wilson(k, n)
    if lo >= thr: return '通过'
    if hi < thr: return '不通过'
    return '不确定'
def verdict_lt(k, n, thr):
    lo, hi = wilson(k, n)
    if hi < thr: return '通过'
    if lo >= thr: return '不通过'
    return '不确定'
def pfx(a, b): return bool(a) and bool(b) and (a.startswith(b) or b.startswith(a))
def expand(g, id2k, t2i):
    s = {g}; k = id2k.get(g)
    if k: s.update(t2i[k])
    return s

def judge_arm_recompute():
    rep = json.load(open(DUP_REPORT))['layers']
    jd = os.path.join(os.path.expanduser("~"), "Documents", "agimem", "interop", "judge_direct")
    out = []
    for f in sorted(glob.glob(os.path.join(jd, 'judge-arm-H*.json'))):
        d = json.load(open(f))
        layer, sysname = d['layer'], d['system']
        t2i = rep[layer]['text_to_ids']
        id2k = {i: k for k, ids in t2i.items() for i in ids}
        rows = d['rows']; calib = d['calibration']
        inc = set(d['incomparable_excluded']['qids'])
        unavail = set(d['judge_unavailable']['qids'])
        A_old = calib['A_existence_agree']; B_old = calib['B_exact_position']; C_old = calib['C_judge_disagree']
        kA = nA = kB = nB = kC = nC = 0
        for r in rows:
            qid = r['qid']
            if qid in unavail: continue
            gold = r['gold']; hit_ids = r['hit_ids']; pos = r['positions']
            p1, p2 = pos[0], pos[1]
            has_both = (p1 is not None and 1 <= p1 <= 5) and (p2 is not None and 1 <= p2 <= 5)
            def rank_of(gs):
                for i, x in enumerate(hit_ids):
                    if any(pfx(x, g) for g in gs): return i
                return None
            gs_new = set()
            for g in gold: gs_new.update(expand(g, id2k, t2i))
            rn = rank_of(gs_new)
            if qid not in inc:
                nA += 1
                if has_both == (rn is not None and rn < 5): kA += 1
                if p1 is not None and p1 == p2 and rn is not None and rn < 5:
                    nB += 1
                    if p1 == rn + 1: kB += 1
            nC += 1
            if p1 != p2: kC += 1
        loA, hiA = wilson(kA, nA); loB, hiB = wilson(kB, nB); loC, hiC = wilson(kC, nC)
        out.append({
            'layer': layer, 'system': sysname,
            'A_old': f"{A_old['k']}/{A_old['n']}={A_old['point']:.6f}({A_old['verdict']})",
            'A_new': f"{kA}/{nA}={kA/nA if nA else None:.6f}({verdict_ge(kA,nA,0.90)})",
            'A_new_ci': [loA, hiA],
            'B_old': f"{B_old['k']}/{B_old['n']}={B_old['point']:.6f}({B_old['verdict']})",
            'B_new': f"{kB}/{nB}={kB/nB if nB else None:.6f}({verdict_ge(kB,nB,0.85)})",
            'B_new_ci': [loB, hiB],
            'C_old': f"{C_old['k']}/{C_old['n']}={C_old['point']:.6f}({C_old['verdict']})",
            'C_new': f"{kC}/{nC}={kC/nC if nC else None:.6f}({verdict_lt(kC,nC,0.10)})",
            'C_new_ci': [loC, hiC],
            'verdict_old': d['calibration']['verdicts'],
            'verdict_new': {'A': verdict_ge(kA,nA,0.90), 'B': verdict_ge(kB,nB,0.85), 'C': verdict_lt(kC,nC,0.10)},
            'incomparable_n': len(inc), 'judge_unavailable_n': len(unavail),
        })
    return out

def main():
    # 1. 九层新旧对照
    nine = {}
    for lay in list(CORE) + ['H1']:
        nine[lay] = {}
        for sysname in ('rsrs', 'mem0'):
            o = OLD[sysname].get(lay) if sysname in OLD and lay in OLD[sysname] else None
            n = NEW[sysname].get(lay) if sysname in NEW and lay in NEW[sysname] else None
            if lay == 'H1':
                # H1 不进 Core，结构性 0，沿用旧值
                o = n = {'rsrs': 0.9035532994923858, 'mem0': 0.5228426395939086}[sysname]
            nine[lay][sysname] = {'old': o, 'new': n}
    # 2. A/B 总分（B 口径用 common_flags：两系统共同子集）
    flags_old = common_flags(OLD)
    flags_new = common_flags(NEW)
    ab = {}
    for sysname in ('rsrs', 'mem0'):
        ab[sysname] = {}
        for cal in ('A', 'B'):
            ab[sysname][cal] = {
                'old': evaluate(OLD[sysname], sysname, cal, flags_old),
                'new': evaluate(NEW[sysname], sysname, cal, flags_new),
            }
    gap = {}
    for cal in ('A', 'B'):
        o_r = ab['rsrs'][cal]['old']['total']; o_m = ab['mem0'][cal]['old']['total']
        n_r = ab['rsrs'][cal]['new']['total']; n_m = ab['mem0'][cal]['new']['total']
        gap[cal] = {'old': round(o_r - o_m, 6), 'new': round(n_r - n_m, 6),
                    'delta_pp': round(((n_r - n_m) - (o_r - o_m)) * 100, 6)}
    # 3. 判官臂
    judge = judge_arm_recompute()
    # 4. 结论变化清单
    changes = [
        'H4/rsrs composite 0.343182→0.329545（T6 evidence_first 2→0，Δ-1.363636pp）',
        'H6/rsrs composite 0.659722→0.673611（P4 source_attribution_hit@1 21→23，Δ+1.388889pp）',
        'H8/rsrs slot C3 0.9375→1.0（not_buried 15→16）；mem0 slot C3 0.9375→1.0、C4 0.4375→0.5',
        'A gap 0.119627→0.118662（Δ-0.096510pp，rsrs 净收益略大于 mem0）',
        'B gap 0.020408→0.018921（Δ-0.148700pp，两系统均受益但 gap 仍为正）',
        '判官臂：H6/rsrs A 126/129→129/129（1.0，通过）；H6/mem0 A 116/129→117/129（0.907，不确定）',
        '判官臂：H8/rsrs A 53/64→58/64（0.906，不确定→不确定但 CI 上移）；H8/mem0 B 38/40→40/40（0.95→1.0，不确定→通过）',
        '判官臂：H9/mem0 A 89/96→90/96（0.9375，不确定）；H9/rsrs A 87/96→89/96（0.927，不确定）',
        '判官臂：不可比类判定仍成立（H6 no_answer 12题、H4 T4/T5/T6 66题，扩 gold 不改 no_answer/type）',
        '判官臂：C 档（分歧率）全部不变（不依赖 gold）',
    ]
    recommendation = (
        '建议切换 textnorm 口径：1) 测量方法缺陷（同一事实在多个时间点各写一条，文本相同⇒向量相同⇒检索不可区分）'
        '技术上应修；2) 影响可控——A gap 仅 -0.0965pp、B gap -0.1487pp，方向是 rsrs 略更优（与 T92 id 臂低估一致）；'
        '3) 判官臂 A 档在 H6/rsrs 达 1.0、H6/mem0 升至 0.907，整体判官可信度上升；'
        '4) 但已验收总分与判官臂结论会变，须报用户裁决后统一重算写回。'
    )
    result = {
        'task': 'T93 切换口径全景影响（只算不写回）',
        'nine_layer': nine,
        'ab_totals': ab,
        'gaps': gap,
        'judge_arm': judge,
        'changes': changes,
        'recommendation': recommendation,
    }
    with open(OUT, 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    print('written', OUT)
    print('A gap:', gap['A'])
    print('B gap:', gap['B'])
    for j in judge:
        print(f"{j['layer']}/{j['system']}: A {j['A_old']} → {j['A_new']} CI={j['A_new_ci']}")
        print(f"    B {j['B_old']} → {j['B_new']} CI={j['B_new_ci']}")
        print(f"    C {j['C_old']} → {j['C_new']} CI={j['C_new_ci']}")

if __name__ == '__main__':
    main()
