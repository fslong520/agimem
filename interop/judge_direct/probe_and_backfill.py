#!/usr/bin/env python3
"""T89 · 受控验证 + 补齐（单变量：max_tokens / thinking 分开测）

首辅 T89 批准的一次性受控验证，用于**修测量故障**而非调参凑阈值：
  第 1 步  max_tokens 256→512（回归 H1 e2e 判官同款预算），thinking 默认不动
  第 2 步  512 + thinking:{type:"disabled"}（仅判定根因，不自动推广）
  第 3 步  用有效配置补齐其余出错题；成功题一律不重跑
  第 4 步  离线通道重算（rescore.py），仍失败标 judge_unavailable

失败槽位判定以 judge_raw 是否 `__error__` 前缀为准（positions 的 None 也可能是判官真判 NONE）。

红线：prompt 正文 / temperature / 判次 / 聚合规则 / 阈值一律不动。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import judge_direct as jd  # noqa: E402


def chat_budget(messages, max_tokens: int, thinking_disabled: bool) -> str:
    """与 e2e.chat 同网关同 temperature，仅预算/开销参数可调。"""
    base, key = jd.e2e._magpie()
    body: Dict[str, Any] = {"model": jd.MODEL, "messages": messages,
                           "max_tokens": max_tokens, "temperature": 0.0}
    if thinking_disabled:
        body["thinking"] = {"type": "disabled"}
    data = json.dumps(body).encode()
    req = urllib.request.Request(base + "/chat/completions", data=data,
                                 headers={"Authorization": f"Bearer {key}",
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        d = json.loads(r.read())
    txt = (d["choices"][0]["message"].get("content") or "").strip()
    if not txt:
        raise RuntimeError("empty content")
    return txt


def err_slots(row: Dict[str, Any]) -> List[int]:
    raws = list(row.get("judge_raw") or [])
    return [i for i, x in enumerate(raws) if str(x).startswith("__error__")]


def collect(dirpath: str, combos: Optional[List[str]], only_err: bool = True
            ) -> List[Tuple[str, str, str, str, int, List[str]]]:
    """(file, layer, sys, qid, slot, hit_ids)"""
    out = []
    for p in sorted(glob.glob(os.path.join(dirpath, "judge-arm-*.json"))):
        if "summary" in os.path.basename(p):
            continue
        doc = json.load(open(p, encoding="utf-8"))
        layer, sysname = doc["layer"], doc["system"]
        key = f"{layer}/{sysname}"
        if combos and key not in combos:
            continue
        for r in doc["rows"]:
            slots = err_slots(r)
            if only_err and not slots:
                continue
            for s in (slots if only_err else [0, 1]):
                out.append((p, layer, sysname, r["qid"], s,
                            [str(x) for x in (r.get("hit_ids") or [])]))
    return out


def prompt_for(layer: str, qid: str, hit_ids: List[str], texts) -> Optional[List[Dict[str, str]]]:
    ds = {r["qid"]: r for r in jd.load_jsonl(jd.LAYERS[layer]["evalset"])}
    q = ds.get(qid) or {}
    keep = [i for i in hit_ids if i in texts]
    passages = [texts[i][:jd.EXCERPT_MAX] for i in keep]
    if not passages:
        return None
    return jd.pos_prompt(q.get("query") or "", passages)


def run_batch(todo, texts, max_tokens: int, thinking_disabled: bool,
              workers: int, wait_s: int) -> List[Dict[str, Any]]:
    def work(item) -> Dict[str, Any]:
        p, layer, sysname, qid, slot, hit_ids = item
        msgs = prompt_for(layer, qid, hit_ids, texts.get(layer, {}))
        rec = {"file": p, "layer": layer, "system": sysname, "qid": qid, "slot": slot,
               "ok": False, "pos": None, "raw": "", "err": "", "chars": 0}
        if msgs is None:
            rec["err"] = "no_passage_text"
            return rec
        for attempt in (1, 2):
            try:
                txt = chat_budget(msgs, max_tokens, thinking_disabled)
                rec.update({"ok": True, "pos": jd.parse_pos(txt), "raw": txt[:200],
                            "chars": len(txt)})
                return rec
            except Exception as e:  # noqa: BLE001
                rec["err"] = f"{type(e).__name__}: {e}"
                if attempt == 1:
                    time.sleep(wait_s)
        return rec

    t0 = time.time()
    out = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for i, r in enumerate(ex.map(work, todo), 1):
            out.append(r)
            if i % 8 == 0 or i == len(todo):
                ok = sum(1 for x in out if x["ok"])
                print(f"  {i}/{len(todo)} 有内容={ok} {time.time()-t0:.0f}s", flush=True)
    return out


def apply_back(results: List[Dict[str, Any]]) -> int:
    """只回填成功且原本是失败的槽位。"""
    n = 0
    for r in results:
        if not r["ok"]:
            continue
        doc = json.load(open(r["file"], encoding="utf-8"))
        row = next(x for x in doc["rows"] if x["qid"] == r["qid"])
        pos = list(row.get("positions") or []) + [None, None]
        raw = list(row.get("judge_raw") or []) + ["", ""]
        errs = list(row.get("judge_err") or [])
        s = r["slot"]
        if str(raw[s]).startswith("__error__"):
            pos[s] = r["pos"]
            raw[s] = r["raw"]
            row["positions"] = pos[:2]
            row["judge_raw"] = raw[:2]
            row["judge_err"] = errs
            row["backfilled"] = True
            with open(r["file"], "w", encoding="utf-8") as f:
                json.dump(doc, f, ensure_ascii=False, indent=1)
            n += 1
    return n


def main() -> int:
    ap = argparse.ArgumentParser(description="T89 受控验证 / 补齐判官失败调用")
    ap.add_argument("--dir", default=HERE)
    ap.add_argument("--combos", default="", help="逗号分隔，如 H4/mem0；空=全部")
    ap.add_argument("--exclude-combos", default="")
    ap.add_argument("--max-tokens", type=int, default=512)
    ap.add_argument("--thinking-disabled", action="store_true")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--wait", type=int, default=20)
    ap.add_argument("--apply", action="store_true", help="回填到 judge-arm-*.json")
    ap.add_argument("--log", default="")
    args = ap.parse_args()

    texts = json.load(open(os.path.join(HERE, "gold_texts_full.json"), encoding="utf-8"))
    combos = [c.strip() for c in args.combos.split(",") if c.strip()] or None
    excl = {c.strip() for c in args.exclude_combos.split(",") if c.strip()}
    todo = [t for t in collect(args.dir, combos)
            if not excl or f"{t[1]}/{t[2]}" not in excl]
    print(f"[plan] max_tokens={args.max_tokens} thinking_disabled={args.thinking_disabled} "
          f"待补槽位={len(todo)} 涉及题={len({(t[1], t[2], t[3]) for t in todo})}", flush=True)
    if not todo:
        print("[plan] 无待补槽位", flush=True)
        return 0

    res = run_batch(todo, texts, args.max_tokens, args.thinking_disabled,
                    args.workers, args.wait)
    ok = [r for r in res if r["ok"]]
    bad = [r for r in res if not r["ok"]]
    print(f"[result] 有内容={len(ok)}/{len(res)}  仍空={len(bad)}", flush=True)
    if ok:
        print(f"  成功样本: {[(r['qid'], r['slot'], r['pos']) for r in ok[:6]]}", flush=True)
    if bad:
        print(f"  仍空样本: {[(r['qid'], r['slot'], r['err'][:40]) for r in bad[:6]]}", flush=True)
    if args.apply:
        n = apply_back(res)
        print(f"[apply] 回填 {n} 个槽位到 judge-arm-*.json", flush=True)
    if args.log:
        with open(os.path.join(HERE, args.log), "w", encoding="utf-8") as f:
            json.dump({"max_tokens": args.max_tokens,
                       "thinking_disabled": args.thinking_disabled,
                       "n_slots": len(res), "n_ok": len(ok), "n_empty": len(bad),
                       "ok_detail": [{"layer": r["layer"], "system": r["system"],
                                      "qid": r["qid"], "slot": r["slot"], "pos": r["pos"]}
                                     for r in ok],
                       "empty_detail": [{"layer": r["layer"], "system": r["system"],
                                         "qid": r["qid"], "slot": r["slot"], "err": r["err"]}
                                        for r in bad]},
                      f, ensure_ascii=False, indent=1)
        print(f"[log] {args.log}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
