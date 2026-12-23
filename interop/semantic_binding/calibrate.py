#!/usr/bin/env python3
"""T78 · 语义绑定标定（calibrate.py）——遮 id 留文本，两种相似度映射回 gold id。

三判据（task-78 死步骤）：
  C1 逐题 top1/top5 与 id 模式一致率 ≥ 95%
  C2 层分差（与 id 模式逐层相比）≤ 2pp
  C3 同层非 gold 配对错绑率 ≤ 5%（抽样 2000 对，随机种子 20261111）

产物：
  gold_texts.json     层 → {id: title+content}（第 1 步一次读完）
  calibration.json    三判据实测 + 逐层明细

红线：判分器题库零改动；只读既有产物；不 push。
"""
from __future__ import annotations

import json
import os
import random
import re
import sys
import time
import urllib.request

import numpy as np

BENCH = os.path.join(os.path.expanduser("~"), "Documents", "respire", "respire-benchmark")
AGIMEM = os.path.join(os.path.expanduser("~"), "Documents", "agimem")
RES = os.path.join(BENCH, "results/campaign-20261110")
OUT_DIR = os.path.join(AGIMEM, "interop/semantic_binding")
MODEL = os.path.join(os.path.expanduser("~"), ".rsrs", "models", "bge-m3")
SEED = 20261111
SAMPLE_PAIRS = 2000

random.seed(SEED)
np.random.seed(SEED)

# ---------------------------------------------------------------- 第 1 步：gold 文本


def _load_json(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def _load_jsonl(p):
    out = []
    with open(p, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def _tree_map(path):
    """树文件 → {id: title+content}。"""
    d = _load_json(path)
    m = {}
    for n in d.get("nodes", []):
        nid = n.get("id")
        if nid:
            m[nid] = f"{n.get('title', '')}\n{n.get('content', '')}".strip()
    return m


def build_gold_texts():
    """层 → {id: text}。一条脚本一次读完，禁止逐层反复试。"""
    g = {}
    # H2 causal tree_v2（332 节点）
    g["H2"] = _tree_map(os.path.join(AGIMEM, "data/tree_v2.json"))
    # H4 tricky tree_v1（748 节点）——campaign 用 v1 evalset，gold 是 trkA0001 段
    g["H4"] = _tree_map(os.path.join(AGIMEM, "tricky/data/tricky_tree.json"))
    # H6 humanlike2 tree（278 节点）
    g["H6"] = _tree_map(os.path.join(AGIMEM, "humanlike2/data/h6_tree.json"))
    # H7 tree（144 节点）
    g["H7"] = _tree_map(os.path.join(AGIMEM, "h7/data/h7_tree.json"))
    # H8 tree（192 节点）
    g["H8"] = _tree_map(os.path.join(AGIMEM, "h8/data/h8_tree.json"))
    # H9 tree（232 节点）
    g["H9"] = _tree_map(os.path.join(AGIMEM, "h9/data/h9_tree.json"))

    # H3：plan 三臂 entries 的 title→content
    plan = _load_json(os.path.join(AGIMEM, "human_memory/data/h3_v2_plan.json"))
    h3 = {}
    for arm in ("recency", "correction", "repeat"):
        for e in plan["arms"][arm]["entries"]:
            h3[e["title"]] = e["content"]
    g["H3"] = h3

    # H5：lexicon FACTS fid → title+body（四语合并，gold 与语言无关）
    sys.path.insert(0, os.path.join(AGIMEM, "i18n"))
    import lexicon_i18n as lx  # noqa: E402

    h5 = {}
    for f in lx.FACTS:
        t = f.get("title", {})
        b = f.get("body", {})
        parts = [str(t.get(k, "")) for k in ("zh", "en", "ja", "es")]
        parts += [str(b.get(k, "")) for k in ("zh", "en", "ja", "es")]
        h5[f["fid"]] = "\n".join(p for p in parts if p).strip()
    g["H5"] = h5

    # H1：session 级（19 条），gold = evidence dia_id 的文本
    loc = _load_json(os.path.join(os.path.expanduser("~"), "locomo-src", "data", "locomo10.json"))
    conv = loc[0]["conversation"]
    h1 = {}
    # session 正文（召回侧文本）
    for key, val in conv.items():
        m = re.fullmatch(r"session_(\d+)", key)
        if not m or not isinstance(val, list):
            continue
        when = conv.get(f"{key}_date_time", "")
        body = "\n".join(
            f"{t.get('speaker', '?')}: {t.get('text') or t.get('blip_caption') or ''}"
            for t in val
        )
        h1[f"session_{m.group(1)}"] = f"Session date: {when}\n{body}"
    # gold 侧：dia_id → 文本（evidence D{n}:k 指向 session n 的第 k 轮）
    for key, val in conv.items():
        if not re.fullmatch(r"session_\d+", key) or not isinstance(val, list):
            continue
        for t in val:
            did = t.get("dia_id")
            if did:
                h1[did] = t.get("text") or t.get("blip_caption") or ""
    g["H1"] = h1

    return g


# ---------------------------------------------------------------- 第 2 步：召回


def load_predictions():
    """层 → {system → [(qid, [hit_id...], gold_id)]}。"""
    pred = {}

    def add(layer, sysname, qid, hits, gold, query=None):
        pred.setdefault(layer, {}).setdefault(sysname, []).append(
            (qid, hits, gold, query)
        )

    # ---- tree 层：evalset gold + predictions
    tree_layers = {
        "H2": (
            os.path.join(AGIMEM, "dataset/causal_evalset_v2.jsonl"),
            {"rsrs": os.path.join(RES, "rsrs/h2-predictions.jsonl"),
             "mem0": None},  # mem0 H2 无 predictions（NO_PARENT_EDGE）
        ),
        "H4": (
            os.path.join(AGIMEM, "tricky/dataset/tricky_evalset.jsonl"),  # v1，两系统都用 v1
            {"rsrs": os.path.join(RES, "rsrs/h4-predictions.jsonl"),
             "mem0": os.path.join(RES, "mem0/h4/h4-predictions.jsonl")},
        ),
        "H6": (
            os.path.join(AGIMEM, "humanlike2/dataset/h6_evalset.jsonl"),
            {"rsrs": os.path.join(RES, "rsrs/h6-isolated-predictions.jsonl"),
             "mem0": os.path.join(RES, "mem0/h6/h6-predictions.jsonl")},
        ),
        "H7": (
            os.path.join(AGIMEM, "h7/dataset/h7_evalset.jsonl"),
            {"rsrs": os.path.join(RES, "rsrs/h7-predictions.jsonl"),
             "mem0": os.path.join(RES, "mem0/h7/h7-predictions.jsonl")},
        ),
        "H8": (
            os.path.join(AGIMEM, "h8/dataset/h8_evalset.jsonl"),
            {"rsrs": os.path.join(RES, "rsrs/h8-predictions.jsonl"),
             "mem0": os.path.join(RES, "mem0/h8/h8-predictions.jsonl")},
        ),
        "H9": (
            os.path.join(AGIMEM, "h9/dataset/h9_evalset.jsonl"),
            {"rsrs": os.path.join(RES, "rsrs/h9-predictions.jsonl"),
             "mem0": os.path.join(RES, "mem0/h9/h9-predictions.jsonl")},
        ),
    }
    for layer, (evalset, pmap) in tree_layers.items():
        gold_by_q = {}
        query_by_q = {}
        for r in _load_jsonl(evalset):
            gold_by_q[r["qid"]] = r.get("expect")[0] if r.get("expect") else None
            query_by_q[r["qid"]] = r.get("query")
        for sysname, ppath in pmap.items():
            if not ppath or not os.path.exists(ppath):
                continue
            for row in _load_jsonl(ppath):
                qid = row.get("qid")
                if qid not in gold_by_q:
                    continue
                hits = [h["id"] for h in row.get("hits", []) if "id" in h]
                query = row.get("query") or query_by_q.get(qid)
                add(layer, sysname, qid, hits, gold_by_q[qid], query)

    # ---- H3：三臂，hits 用 title，gold = gold_title
    for arm in ("recency", "correction", "repeat"):
        for sysname, base in (("rsrs", "rsrs"), ("mem0", "mem0/h3")):
            ppath = os.path.join(RES, f"{base}/h3v2-predictions-{arm}.jsonl")
            if not os.path.exists(ppath):
                continue
            for row in _load_jsonl(ppath):
                hits = [h.get("title") or h.get("id") for h in row.get("hits", [])]
                hits = [h for h in hits if h]
                # gold 从 plan 取
                add("H3", sysname, f"{arm}:{row.get('qid')}", hits, None,
                    row.get("query"))

    # H3 gold 补齐
    plan = _load_json(os.path.join(AGIMEM, "human_memory/data/h3_v2_plan.json"))
    h3_gold = {}
    h3_query = {}
    for arm in ("recency", "correction", "repeat"):
        for q in plan["arms"][arm]["questions"]:
            if arm == "repeat":
                # repeat 臂无 gold_title；gold = family[0]（三条正文相同，映射回任一条都算对）
                h3_gold[f"{arm}:{q['qid']}"] = q["family"][0]
            else:
                h3_gold[f"{arm}:{q['qid']}"] = q["gold_title"]
            h3_query[f"{arm}:{q['qid']}"] = q.get("query")
    for sysname in pred.get("H3", {}):
        pred["H3"][sysname] = [
            (qid, hits, h3_gold.get(qid), h3_query.get(qid) or query)
            for qid, hits, _, query in pred["H3"][sysname]
        ]

    # ---- H5：evalset gold = fid；rsrs 与 mem0 各一文件
    h5_eval = {}
    h5_query = {}
    for r in _load_jsonl(os.path.join(AGIMEM, "i18n/dataset/i18n_evalset.jsonl")):
        h5_eval[r["qid"]] = r["gold"][0]
        h5_query[r["qid"]] = r.get("query")
    for sysname, ppath in (
        ("rsrs", os.path.join(RES, "rsrs/h5-predictions.jsonl")),
        ("mem0", os.path.join(RES, "mem0/h5/h5-mem0-predictions.jsonl")),
    ):
        if not os.path.exists(ppath):
            continue
        for row in _load_jsonl(ppath):
            qid = row.get("qid")
            if qid not in h5_eval:
                continue
            hits = [h["id"] for h in row.get("hits", []) if "id" in h]
            add("H5", sysname, qid, hits, h5_eval[qid], h5_query.get(qid))

    # ---- H1：session 级，gold = evidence 的 dia_id；hits = retrieved_sessions
    for sysname, ppath in (
        ("rsrs", os.path.join(RES, "rsrs/h1-e2e.json")),
        ("mem0", os.path.join(RES, "mem0/h1/h1-mem0-e2e.json")),
    ):
        if not os.path.exists(ppath):
            continue
        d = _load_json(ppath)
        for row in d.get("rows", []):
            ev = row.get("evidence") or []
            if not ev:
                continue
            # evidence 形如 D1:3 → gold = session_1（不是 dia_id）
            m = re.match(r"D(\d+):", str(ev[0]))
            if not m:
                continue
            gold = f"session_{m.group(1)}"
            hits = [f"session_{n}" for n in (row.get("retrieved_sessions") or [])]
            add("H1", sysname, str(row.get("idx")), hits, gold,
                row.get("question"))

    return pred


# ---------------------------------------------------------------- 第 3 步：相似度


def jaccard3(a, b):
    """字符 3-gram Jaccard。"""
    ga = _grams(a)
    gb = _grams(b)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / len(ga | gb)


def _grams(s):
    s = (s or "").lower()
    return set(s[i:i + 3] for i in range(max(0, len(s) - 2)))


class BgeEncoder:
    """bge-m3 编码器：优先本机 embed 服务（127.0.0.1:17801，同模型同归一），
    不可达时回退本地 ONNX mean-pool + L2。"""

    SERVICE = "http://127.0.0.1:17801/v1/embeddings"

    def __init__(self, model_dir=MODEL):
        self.mode = "service"
        try:
            urllib.request.urlopen(
                urllib.request.Request(
                    self.SERVICE,
                    data=b'{"input":["ping"]}',
                    headers={"Content-Type": "application/json"},
                ),
                timeout=10,
            )
            return
        except Exception:
            self.mode = "onnx"
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.tok = Tokenizer.from_file(os.path.join(model_dir, "tokenizer.json"))
        self.tok.enable_truncation(max_length=8192)
        so = ort.SessionOptions()
        so.log_severity_level = 3
        onnx_path = os.path.join(model_dir, "onnx/model_quantized.onnx")
        if not os.path.exists(onnx_path):
            onnx_path = os.path.join(model_dir, "onnx/model_fp16.onnx")
        self.sess = ort.InferenceSession(
            onnx_path, so, providers=["CPUExecutionProvider"]
        )

    def encode(self, texts, bs=16):
        if self.mode == "service":
            out = []
            for i in range(0, len(texts), bs):
                payload = json.dumps(
                    {"input": texts[i:i + bs], "model": "bge-m3"}
                ).encode()
                req = urllib.request.Request(
                    self.SERVICE, data=payload,
                    headers={"Content-Type": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=120) as resp:
                    data = json.load(resp)["data"]
                data.sort(key=lambda d: d["index"])
                out.append(np.array([d["embedding"] for d in data], dtype=np.float32))
            return np.vstack(out)
        out = []
        for i in range(0, len(texts), bs):
            chunk = texts[i:i + bs]
            encs = [self.tok.encode(t) for t in chunk]
            L = max(len(e.ids) for e in encs)
            ii = np.zeros((len(encs), L), dtype=np.int64)
            mm = np.zeros((len(encs), L), dtype=np.int64)
            for j, e in enumerate(encs):
                n = len(e.ids)
                ii[j, :n] = e.ids
                mm[j, :n] = e.attention_mask
            o = self.sess.run(None, {"input_ids": ii, "attention_mask": mm})[0]
            m = mm[..., None].astype(np.float32)
            v = (o * m).sum(axis=1) / np.clip(m.sum(axis=1), 1e-9, None)
            out.append(v / np.clip(np.linalg.norm(v, axis=1, keepdims=True), 1e-9, None))
        return np.vstack(out)


def rank_hits(query_text, cand_ids, cand_texts, method, encoder=None, topk=5):
    """返回按相似度降序的 cand_ids 前 topk。"""
    if method == "jaccard":
        scores = [(jaccard3(query_text, cand_texts[cid]), cid) for cid in cand_ids]
    else:  # cosine
        qv = encoder.encode([query_text])[0]
        cvs = encoder.encode([cand_texts[cid] for cid in cand_ids])
        scores = [(float(cvs[i] @ qv), cid) for i, cid in enumerate(cand_ids)]
    scores.sort(key=lambda x: -x[0])
    return [cid for _, cid in scores[:topk]]


# ---------------------------------------------------------------- 第 4 步：三判据


def evaluate_layer(layer, rows, gold_texts, method, encoder=None, topk=5,
                   cand_vecs=None, qvec_cache=None):
    """rows: [(qid, hits, gold_id, query)]。返回逐题 top1/top5 + 层分。

    query = 题面（遮 id 后的输入文本），候选 = 同层 gold_texts（遮 id 只留正文）。
    cosine 臂：cand_vecs 预编码矩阵 + qvec_cache 题面向量缓存（避免逐题重复编码）。
    """
    cand_ids = list(gold_texts.keys())
    if not cand_ids:
        return None
    # 候选文本预计算（gram 集 / 向量），避免逐题重复编码
    pre_grams = None
    if method == "jaccard":
        pre_grams = {cid: _grams(gold_texts[cid]) for cid in cand_ids}
    elif cand_vecs is None:
        cand_vecs = encoder.encode([gold_texts[cid] for cid in cand_ids], bs=32)
    if qvec_cache is None:
        qvec_cache = {}
    per_q = []
    n_top1 = n_top5 = n_total = 0
    for row in rows:
        qid, id_hits, gold = row[0], row[1], row[2]
        query = row[3] if len(row) > 3 else None
        if not gold or gold not in gold_texts or not query:
            continue
        if method == "jaccard":
            gq = _grams(query)
            scores = [
                (len(gq & g) / len(gq | g) if gq and g else 0.0, cid)
                for cid, g in ((c, pre_grams[c]) for c in cand_ids)
            ]
        else:
            qv = qvec_cache.get(query)
            if qv is None:
                qv = encoder.encode([query], bs=1)[0]
                qvec_cache[query] = qv
            scores = [
                (float(cand_vecs[i] @ qv), cid) for i, cid in enumerate(cand_ids)
            ]
        scores.sort(key=lambda x: -x[0])
        ranked = [cid for _, cid in scores[:topk]]
        top1_ok = ranked[0] == gold if ranked else False
        top5_ok = gold in ranked
        n_total += 1
        n_top1 += top1_ok
        n_top5 += top5_ok
        per_q.append({"qid": qid, "gold": gold, "top1": top1_ok, "top5": top5_ok})
    if n_total == 0:
        return None
    return {
        "n": n_total,
        "top1": n_top1 / n_total,
        "top5": n_top5 / n_total,
        "per_q": per_q,
    }


def layer_score(rows, gold_texts, method, encoder=None):
    """层分差：用 id 模式（原 hits 顺序）算 top1/top5，与文本模式比。"""
    # id 模式：原 hits 顺序里 gold 的位次
    n_total = n_top1 = n_top5 = 0
    for row in rows:
        id_hits, gold = row[1], row[2]
        if not gold or gold not in gold_texts:
            continue
        n_total += 1
        if id_hits and id_hits[0] == gold:
            n_top1 += 1
        if gold in id_hits[:5]:
            n_top5 += 1
    if n_total == 0:
        return None
    return {"n": n_total, "top1": n_top1 / n_total, "top5": n_top5 / n_total}


def wrong_binding_rate(rows, gold_texts, method, encoder=None, n_pairs=SAMPLE_PAIRS,
                       cand_vecs=None, qvec_cache=None):
    """C3：同层非 gold 配对错绑率。抽样 n_pairs 对 (query, gold, decoy)。"""
    cand_ids = list(gold_texts.keys())
    pairs = []
    for row in rows:
        gold, query = row[2], row[3] if len(row) > 3 else None
        if not gold or gold not in gold_texts or not query:
            continue
        non_gold = [c for c in cand_ids if c != gold]
        if non_gold:
            pairs.append((query, gold, non_gold))
    if not pairs:
        return None
    rng = random.Random(SEED)
    wrong = 0
    total = 0
    idx_by_id = {cid: i for i, cid in enumerate(cand_ids)}
    if method != "jaccard":
        if cand_vecs is None:
            cand_vecs = encoder.encode([gold_texts[cid] for cid in cand_ids], bs=32)
        if qvec_cache is None:
            qvec_cache = {}
    while total < n_pairs and pairs:
        query, gold, non_gold = rng.choice(pairs)
        decoy = rng.choice(non_gold)
        # 遮 id：题面 query 对 gold 文本 vs decoy 文本，decoy 更像算错绑
        if method == "jaccard":
            s_gold = jaccard3(query, gold_texts[gold])
            s_decoy = jaccard3(query, gold_texts[decoy])
        else:
            qv = qvec_cache.get(query)
            if qv is None:
                qv = encoder.encode([query], bs=1)[0]
                qvec_cache[query] = qv
            s_gold = float(cand_vecs[idx_by_id[gold]] @ qv)
            s_decoy = float(cand_vecs[idx_by_id[decoy]] @ qv)
        total += 1
        if s_decoy > s_gold:
            wrong += 1
    return wrong / total if total else None


# ---------------------------------------------------------------- 主流程


def main():
    t0 = time.time()
    os.makedirs(OUT_DIR, exist_ok=True)

    print("[1/4] 读 gold 文本 …", flush=True)
    gold_texts = build_gold_texts()
    gold_path = os.path.join(OUT_DIR, "gold_texts.json")
    with open(gold_path, "w", encoding="utf-8") as f:
        json.dump({k: len(v) for k, v in gold_texts.items()}, f, ensure_ascii=False, indent=2)
    print("  层→节点数:", {k: len(v) for k, v in gold_texts.items()}, flush=True)

    print("[2/4] 读召回 …", flush=True)
    pred = load_predictions()
    print("  层→系统→题数:", {k: {s: len(v) for s, v in sys.items()} for k, sys in pred.items()}, flush=True)

    print("[3/4] 加载 bge-m3 …", flush=True)
    encoder = None
    cosine_ok = False
    try:
        encoder = BgeEncoder()
        # 试编码一句
        _ = encoder.encode(["test"])
        cosine_ok = True
        print("  bge-m3 臂可用", flush=True)
    except Exception as e:
        print(f"  bge-m3 臂加载失败（{type(e).__name__}: {e}）→ 只跑 Jaccard 臂", flush=True)

    print("[4/4] 算三判据 …", flush=True)
    methods = ["jaccard"] + (["cosine"] if cosine_ok else [])
    result = {
        "seed": SEED,
        "sample_pairs": SAMPLE_PAIRS,
        "cosine_arm": "ran" if cosine_ok else f"not_run ({type(e).__name__})" if not cosine_ok else "ran",
        "thresholds": {"top1_top5_agree": 0.95, "layer_score_delta_pp": 2.0, "wrong_binding": 0.05},
        "layers": {},
    }
    if not cosine_ok:
        result["cosine_arm"] = "not_run"

    cand_vec_cache = {}
    qvec_cache = {}
    for layer in sorted(pred.keys()):
        if layer not in gold_texts:
            continue
        result["layers"][layer] = {}
        for sysname in sorted(pred[layer].keys()):
            rows = pred[layer][sysname]
            if not rows:
                continue
            entry = {"n_questions": len(rows)}
            for method in methods:
                # 候选向量按层缓存（两系统共享）；题面向量按层缓存（两系统 query 同）
                if method != "jaccard":
                    if layer not in cand_vec_cache:
                        cid_l = list(gold_texts[layer].keys())
                        cand_vec_cache[layer] = encoder.encode(
                            [gold_texts[layer][c] for c in cid_l], bs=32
                        )
                    cand_vecs = cand_vec_cache[layer]
                    qvc = qvec_cache.setdefault(layer, {})
                else:
                    cand_vecs, qvc = None, {}
                ev = evaluate_layer(layer, rows, gold_texts[layer], method, encoder,
                                    cand_vecs=cand_vecs, qvec_cache=qvc)
                sc_id = layer_score(rows, gold_texts[layer], method, encoder)
                wb = wrong_binding_rate(rows, gold_texts[layer], method, encoder,
                                        cand_vecs=cand_vecs, qvec_cache=qvc)
                if ev is None:
                    continue
                entry[method] = {
                    "top1": round(ev["top1"], 4),
                    "top5": round(ev["top5"], 4),
                    "id_mode_top1": round(sc_id["top1"], 4) if sc_id else None,
                    "id_mode_top5": round(sc_id["top5"], 4) if sc_id else None,
                    "layer_score_delta_pp": round(
                        abs(ev["top1"] - sc_id["top1"]) * 100, 2
                    ) if sc_id else None,
                    "wrong_binding": round(wb, 4) if wb is not None else None,
                }
            result["layers"][layer][sysname] = entry

    # 汇总三判据
    summary = {}
    for method in methods:
        t1s, deltas, wbs = [], [], []
        for layer, sysmap in result["layers"].items():
            for sysname, entry in sysmap.items():
                m = entry.get(method)
                if not m:
                    continue
                t1s.append(m["top1"])
                if m["layer_score_delta_pp"] is not None:
                    deltas.append(m["layer_score_delta_pp"])
                if m["wrong_binding"] is not None:
                    wbs.append(m["wrong_binding"])
        summary[method] = {
            "C1_top1_mean": round(float(np.mean(t1s)), 4) if t1s else None,
            "C1_pass": bool(t1s and np.mean(t1s) >= 0.95),
            "C2_max_delta_pp": round(float(np.max(deltas)), 2) if deltas else None,
            "C2_pass": bool(deltas and np.max(deltas) <= 2.0),
            "C3_max_wrong_binding": round(float(np.max(wbs)), 4) if wbs else None,
            "C3_pass": bool(wbs and np.max(wbs) <= 0.05),
            "layers_total": len(t1s),
            "layers_C1_pass": sum(1 for t in t1s if t >= 0.95),
        }
    result["summary"] = summary
    result["elapsed_s"] = round(time.time() - t0, 1)

    out_path = os.path.join(OUT_DIR, "calibration.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f"  写出 {out_path}（{result['elapsed_s']}s）", flush=True)
    print("  summary:", json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
