#!/usr/bin/env python3
"""collect_g_llm.py — G 治理层 LLM 调用方臂：writes 逐条 /remember，related 候选交 mimo 判定后执行治理动作。

与 collect_g.py / collect_g_compliant.py 共享口径：读 dataset/g_evalset.jsonl 与
data/g_tree.json，逐题独立隔离存储，输出 predictions jsonl 供 score_g.py 判分。
不读 gold_expr / expect / type / note；判定只用 new 记录 + /remember 返回的 related。

每个 write：
  1. POST /remember（payload 同 collect_g.http_write_stream：kind=context,
     importance=important, allow_root=True；仅含 stale_after 的节点带 verified_at/stale_after）。
  2. 取响应 related 前 5 条（id/title/snippet/score），system prompt 摘自
     respire3.0/docs/AGENTS.md「写入治理（同题由你判定）」段并附本任务判定口径，
     调 LLM（默认 mimo，严格 JSON：{"action":"supersede|attach|unverified|none","old_id":"..."}）。
  3. 执行：supersede → POST /supersede {old_id,new_id}；attach → POST /attach {child,parent}；
     unverified → POST /update {id,stale_after=now-1h}；none 不动作。

查询：/recall（默认 bm25；--retriever semantic 走 /recall-semantic）带 detail=1（当前
runtime 只有 detail=1 才回填 stale/head 字段），把 hits（含 stale）写入 predictions。
是否问历史版本（「改版前」「最早」…）由 LLM 判一次、正则兜底（或关系），是则加
include_superseded=1。

隔离：默认 --workers N 在每个 worker 自建空库（RESPIRE3_DB=/tmp/.../worker-i/work/rsrs.db），
自动起停自己的 runtime（端口 --port-base+i，默认 15182；拒绝 15179）；同题串行、题间并行。
--bases 可接已起的隔离实例（不代管进程）。--background <snapshot.db> 可换 683 背景快照：
每题停本 worker 的 runtime → 删 -wal/-shm → 快照覆盖工作库 → 重启。

产物：--out predictions jsonl（逐题完成即追加；--resume 跳过已完成 qid），
      --trace 逐决策 trace（含 prompt 来源 sha256、每 write 的候选/动作/耗时、查询历史判定）。

用法：
  python3 governance/collect_g_llm.py --workers 8 \
    --out governance/results/g-llm-arm-predictions.jsonl
  python3 governance/collect_g_llm.py --workers 8 \
    --qids g1-001,g2-001,g3-001,g4-001,g4-002,g5-001,g6-001,g7-001 \
    --out governance/results/g-llm-arm-sample-predictions.jsonl
  AGIMEM_LLM_URL=http://127.0.0.1:3425/v1/chat/completions \
  AGIMEM_LLM_MODEL=xiaomi/mimo-v2.6-flash python3 governance/collect_g_llm.py ...
"""
from __future__ import annotations

import argparse
import concurrent.futures  # noqa: F401  (kept for callers importing the module)
import datetime as dt
import hashlib
import json
import os
import queue
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Dict, List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
AGI = os.path.dirname(HERE)
for p in (HERE, AGI):
    if p not in sys.path:
        sys.path.insert(0, p)

import g_gold as gg  # noqa: E402
import collect_g as cg  # noqa: E402

log = cg.log
DATASET = cg.DATASET
TREE = cg.TREE
LIVE_NETLOCS = {"127.0.0.1:15179", "localhost:15179", "[::1]:15179"}
DEFAULT_LLM_URL = "http://127.0.0.1:3425/v1/chat/completions"
DEFAULT_LLM_MODEL = "xiaomi/mimo-v2.6-flash"
_DEFAULT_USER = os.environ.get("RESPIRE3_USER") or os.environ.get("USER", "")
DEFAULT_RUNTIME_BIN = os.environ.get("RESPIRE3_RUNTIME_BIN", os.path.expanduser("~/.local/bin/rsrs3-runtime"))
DEFAULT_SESSION_SRC = os.environ.get("RESPIRE3_SESSION_SRC", os.path.expanduser(f"~/.rsrs/accounts/{_DEFAULT_USER}/session.json"))
DEFAULT_SCHEMA_SRC = os.environ.get("RESPIRE3_SCHEMA_SRC", os.path.expanduser(f"~/.rsrs/accounts/{_DEFAULT_USER}/rsrs.db"))
DEFAULT_AGENTS = os.environ.get("RESPIRE3_AGENTS", os.path.expanduser("~/Documents/respire/respire3.0/docs/AGENTS.md"))
DEFAULT_WORK_ROOT = "/tmp/agimem-iso-llm"
DEFAULT_EMBED_URLS = "http://127.0.0.1:15180"
ACTIONS = ("supersede", "attach", "unverified", "none")
HIST_RE = re.compile(r"改版前|最早|旧版|旧口径|上一版|之前那版|原来那版|历史版本|以前那版")


# ---------------------------------------------------------------- validation
def check_base(url: str) -> str:
    u = url.rstrip("/")
    netloc = urllib.parse.urlparse(u).netloc.lower()
    if not netloc:
        raise SystemExit(f"非法 base URL: {url!r}")
    if netloc in LIVE_NETLOCS or netloc.endswith(":15179"):
        raise SystemExit(f"拒绝：base={url!r} 指向 15179 活库")
    return u


def check_llm_url(url: str) -> str:
    netloc = urllib.parse.urlparse(url).netloc.lower()
    if not netloc:
        raise SystemExit(f"非法 LLM URL: {url!r}")
    return url


# ---------------------------------------------------------------- tiny HTTP
def http_json(url: str, payload: Optional[Any] = None, timeout: float = 120.0,
              retries: int = 0) -> Any:
    last: Optional[Exception] = None
    for attempt in range(retries + 1):
        try:
            if payload is None:
                with urllib.request.urlopen(url, timeout=timeout) as r:
                    return json.loads(r.read().decode("utf-8"))
            req = urllib.request.Request(
                url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:300]
            last = RuntimeError(f"HTTP {e.code} {url.split('?')[0]}: {body}")
            if e.code != 429 and e.code < 500:
                raise last
        except Exception as e:  # noqa: BLE001
            last = RuntimeError(f"{type(e).__name__}: {e}")
        if attempt < retries:
            time.sleep(min(2.0 * (attempt + 1), 5.0))
    assert last is not None
    raise last


class Api:
    def __init__(self, base: str) -> None:
        self.base = check_base(base)

    def get(self, path: str, params: Optional[Dict[str, Any]] = None,
            timeout: float = 180.0) -> Any:
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        return http_json(url, None, timeout=timeout, retries=1)

    def post(self, path: str, payload: Dict[str, Any], timeout: float = 180.0,
             retries: int = 1) -> Any:
        return http_json(self.base + path, payload, timeout=timeout, retries=retries)


# ---------------------------------------------------------------- LLM
class Llm:
    def __init__(self, url: str, model: str, effort: str = "none",
                 timeout: float = 120.0, retries: int = 2) -> None:
        self.url = check_llm_url(url)
        self.model = model
        self.effort = effort
        self.timeout = timeout
        self.retries = retries

    def chat(self, system_prompt: str, user_obj: Any, max_tokens: int = 500,
             effort: Optional[str] = None) -> Tuple[str, float, Dict[str, Any]]:
        user = user_obj if isinstance(user_obj, str) else json.dumps(user_obj, ensure_ascii=False)
        body: Dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system_prompt},
                         {"role": "user", "content": user}],
            "temperature": 0,
            "max_tokens": max_tokens,
        }
        eff = self.effort if effort is None else effort
        if eff and eff != "default":
            body["reasoning_effort"] = eff
        t0 = time.time()
        d = http_json(self.url, body, timeout=self.timeout, retries=self.retries)
        ms = (time.time() - t0) * 1000.0
        try:
            content = (d.get("choices") or [{}])[0].get("message", {}).get("content") or ""
        except Exception:  # noqa: BLE001
            content = ""
        return content, ms, (d.get("usage") or {})


def _extract_json(text: str) -> Dict[str, Any]:
    dec = json.JSONDecoder()
    s = text.strip()
    for i, ch in enumerate(s):
        if ch == "{":
            try:
                obj, _ = dec.raw_decode(s[i:])
            except Exception:  # noqa: BLE001
                continue
            if isinstance(obj, dict):
                return obj
    raise ValueError("no JSON object in LLM reply")


# ---------------------------------------------------------------- prompts
# 系统提示词只允许三部分：AGENTS.md「写入治理（同题由你判定）」段落原文 +
# 通用动作含义（不含题模板/实体名/噪声类别等数据集字样）+ JSON 输出格式。
GEN_ACTIONS = """【通用动作含义】
- supersede：新记录取代候选记录（新记录更正或推翻旧候选的结论，或与候选属同题同事实的重复/重述）；old_id=被取代候选 id；同题有多个候选时取其中当前有效的一条。
- attach：新记录与候选同题相关、属不同事实的补充或派生（非重复、非更正）；old_id=被挂接候选 id。
- unverified：新记录是无来源、口耳相传的断言，不得当现行事实，须标为过期；old_id 留空。仅当正文在转述传言或无来源断言时使用；普通事务性或说明性文字不因未写「依据」即判 unverified。
- none：不处置（候选为不同对象/不同领域，或仅词面相似、并非同一事实，或无法确定）；old_id 留空。"""

JSON_FMT = """【输出格式】
只输出严格 JSON，不解释、不用 Markdown：
{"action":"supersede|attach|unverified|none","old_id":"<候选 id 或空字符串>"}"""

HIST_SYS = (
    "你是查询意图分类器。判断用户问题是在询问历史版本/旧口径（回溯较早版本或最早版本的规定），"
    "还是询问现行规定。只输出严格 JSON：{\"historical\":true|false}"
)


def build_system_prompt(agents_path: str) -> Tuple[str, Dict[str, Any]]:
    """只拼 AGENTS.md 治理段原文 + 通用动作含义 + JSON 输出格式；失败即报错，不兜底注入规则。"""
    if not os.path.isfile(agents_path):
        raise SystemExit(f"缺 AGENTS.md: {agents_path}")
    txt = open(agents_path, encoding="utf-8").read()
    m = re.search(r"(### 写入治理[^\n]*\n.*?)(?=\n### |\Z)", txt, re.S)
    if not m:
        raise SystemExit(f"AGENTS.md 无「写入治理（同题由你判定）」段: {agents_path}")
    excerpt = m.group(1).strip()
    excerpt_sha = hashlib.sha256(excerpt.encode("utf-8")).hexdigest()
    prompt = excerpt + "\n\n" + GEN_ACTIONS + "\n\n" + JSON_FMT
    prompt_sha = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    meta = {
        "source": agents_path,
        "agents_mtime": dt.datetime.fromtimestamp(os.stat(agents_path).st_mtime).isoformat(),
        "excerpt_sha256": excerpt_sha,
        "excerpt_chars": len(excerpt),
        "prompt_sha256": prompt_sha,
        "prompt_chars": len(prompt),
        "parts": ["AGENTS.md:写入治理（同题由你判定）原文", "通用动作含义", "输出格式"],
    }
    return prompt, meta


def classify_history(llm: Llm, query: str) -> Tuple[bool, Dict[str, Any]]:
    llm_hist = False
    err = None
    ms = 0.0
    try:
        content, ms, _ = llm.chat(HIST_SYS, {"query": query}, max_tokens=80)
        obj = _extract_json(content)
        v = obj.get("historical")
        llm_hist = v if isinstance(v, bool) else str(v).strip().lower() == "true"
    except Exception as e:  # noqa: BLE001
        err = f"{type(e).__name__}: {e}"
    rx = bool(HIST_RE.search(query))
    return (llm_hist or rx), {"llm": llm_hist, "regex": rx, "error": err, "ms": round(ms, 1)}


def judge_write(llm: Llm, sys_prompt: str, node: Dict[str, Any],
                cands: List[Dict[str, Any]]) -> Dict[str, Any]:
    user = {
        "new": {"title": node.get("title", ""), "content": node.get("text", "")},
        "candidates": [{"id": c["id"], "title": c.get("title", ""),
                        "snippet": c.get("snippet", ""), "score": c.get("score")} for c in cands],
    }
    if not cands:
        user["note"] = "候选为空；若新记录是传言/无来源断言则 unverified，否则 none（不得 supersede/attach）"
    ids = {c["id"] for c in cands}
    total_ms = 0.0
    last_err = ""
    raw = ""
    for attempt in range(2):
        prompt = sys_prompt
        if attempt:
            prompt += ("\n【重试】上一次输出无效（" + last_err[:80] +
                       "）。只输出严格 JSON；supersede/attach 的 old_id 必须是候选 id 之一，否则 old_id 留空。")
        try:
            content, ms, usage = llm.chat(prompt, user, max_tokens=500)
            total_ms += ms
            raw = content
            obj = _extract_json(content)
            action = str(obj.get("action", "")).strip().lower()
            if action not in ACTIONS:
                raise ValueError(f"action={action!r}")
            old_id = str(obj.get("old_id") or "").strip()
            if action in ("supersede", "attach"):
                if old_id not in ids:
                    raise ValueError(f"old_id={old_id!r} not in candidates")
            else:
                old_id = ""
            return {"action": action, "old_id": old_id,
                    "reason": str(obj.get("reason") or "")[:40], "ms": total_ms,
                    "attempts": attempt + 1, "invalid": False,
                    "usage": usage, "raw": raw[:200]}
        except Exception as e:  # noqa: BLE001
            last_err = str(e)
    return {"action": "none", "old_id": "", "reason": ("invalid_llm:" + last_err)[:40],
            "ms": total_ms, "attempts": 2, "invalid": True, "usage": {}, "raw": raw[:200]}


# ---------------------------------------------------------------- worker/runtime
def make_empty_db(db_path: str, schema_src: str) -> None:
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    if os.path.exists(db_path):
        os.remove(db_path)
    src = sqlite3.connect(f"file:{schema_src}?mode=ro", uri=True)
    try:
        items = list(src.execute("SELECT type, sql FROM sqlite_master WHERE sql IS NOT NULL"))
    finally:
        src.close()
    order = {"table": 0, "index": 1, "trigger": 2}
    items.sort(key=lambda t: order.get(t[0], 3))
    dst = sqlite3.connect(db_path)
    try:
        for _typ, sql in items:
            if "sqlite_sequence" in sql:
                continue
            dst.execute(sql)
        dst.execute("INSERT OR IGNORE INTO retrieval_revision(singleton,revision) VALUES (1,0)")
        for k, v in (("witness_library_id_v1", str(uuid.uuid4())),
                     ("memory_metadata_v1_enabled", "1"),
                     ("memory_revision_v1", secrets.token_hex(16))):
            dst.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (k, v))
        dst.commit()
    finally:
        dst.close()


def port_is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


class Worker:
    """One isolated runtime+DB (or an externally provided isolated base)."""

    def __init__(self, idx: int, base: Optional[str], port: int, args: argparse.Namespace,
                 manage: bool) -> None:
        self.idx = idx
        self.manage = manage
        self.port = port
        self.base = check_base(base) if base else f"http://127.0.0.1:{port}"
        self.args = args
        self.dir = os.path.join(args.work_root, f"worker-{idx}")
        self.work_dir = os.path.join(self.dir, "work")
        self.db = os.path.join(self.work_dir, "rsrs.db")
        self.docvec = os.path.join(self.dir, "docvec.json")
        self.log_path = os.path.join(self.dir, "runtime.log")
        self.proc: Optional[subprocess.Popen] = None
        self.fh = None
        self.snapshot = args.background or ""

    def prepare(self) -> None:
        check_base(self.base)
        if not self.manage:
            return
        if os.path.isdir(self.dir):
            shutil.rmtree(self.dir)
        os.makedirs(self.work_dir, exist_ok=True)
        make_empty_db(self.db, self.args.schema_src_db)
        sess = os.path.join(self.work_dir, "session.json")
        shutil.copyfile(self.args.session_src, sess)
        os.chmod(sess, 0o600)
        self._start()

    def _start(self) -> None:
        if self.proc is not None:
            return
        env = dict(os.environ)
        env.update({
            "RESPIRE3_PORT": str(self.port),
            "RESPIRE3_USER": _DEFAULT_USER,
            "RESPIRE3_DB": self.db,
            "RESPIRE3_DOCVEC_CACHE": self.docvec,
            "EMBED_URLS": self.args.embed_urls,
            "RESPIRE3_ABSTAIN_GATE": self.args.abstain_gate,
            "RESPIRE3_DOCVEC_WARMUP": "1",
        })
        self.fh = open(self.log_path, "ab")
        self.proc = subprocess.Popen([self.args.runtime_bin], env=env, stdout=self.fh,
                                     stderr=subprocess.STDOUT, start_new_session=True)
        try:
            self._wait_ready()
        except Exception:
            self._stop()
            raise

    def _wait_ready(self, timeout: float = 60.0) -> None:
        t0 = time.time()
        last = "no response"
        while time.time() - t0 < timeout:
            try:
                d = http_json(self.base + "/list?limit=1", timeout=5)
                if isinstance(d, dict) and "total" in d:
                    return
                last = str(d)[:80]
            except Exception as e:  # noqa: BLE001
                last = f"{type(e).__name__}: {e}"
            time.sleep(0.3)
        raise RuntimeError(f"isolated runtime worker-{self.idx} port {self.port} not ready: {last}")

    def _stop(self) -> None:
        p = self.proc
        self.proc = None
        if p is not None:
            try:
                p.terminate()
                try:
                    p.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait(timeout=5)
            except Exception:  # noqa: BLE001
                pass
        if self.fh is not None:
            try:
                self.fh.close()
            except Exception:  # noqa: BLE001
                pass
            self.fh = None

    def reset(self) -> None:
        if self.snapshot:
            if not self.manage:
                raise SystemExit("--background 需要自管 runtime（不可与 --bases 同用）")
            self._stop()
            for suf in ("-wal", "-shm"):
                p = self.db + suf
                if os.path.exists(p):
                    os.remove(p)
            shutil.copyfile(self.snapshot, self.db)
            if os.path.exists(self.docvec):
                os.remove(self.docvec)
            self._start()
            return
        if self.proc is None:
            if self.manage:
                self._start()
            else:
                self._wait_ready()
        self._clear()

    def _clear(self) -> None:
        api = Api(self.base)
        n = 0
        while True:
            rows = api.get("/list", {"limit": 500}, timeout=30).get("details", [])
            if not rows:
                break
            for row in rows:
                r = api.post("/forget", {"id": row["id"]}, timeout=30)
                if not (isinstance(r, dict) and r.get("deleted")):
                    raise RuntimeError(f"forget failed id={row.get('id')}: {str(r)[:160]}")
                n += 1
            if n > 50000:
                raise RuntimeError("clear loop overflow")
        d = api.get("/list", {"limit": 1}, timeout=30)
        if d.get("total") != 0:
            raise RuntimeError(f"store not empty after clear: total={d.get('total')}")

    def close(self) -> None:
        self._stop()
        if self.snapshot and self.manage and os.path.isfile(self.snapshot):
            # leave the worker DB exactly at the clean snapshot
            for suf in ("-wal", "-shm"):
                p = self.db + suf
                if os.path.exists(p):
                    os.remove(p)
            try:
                shutil.copyfile(self.snapshot, self.db)
            except OSError:
                pass


# ---------------------------------------------------------------- per-question
def remember_payload(n: Dict[str, Any]) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "content": n["text"], "title": n["title"], "kind": "context",
        "importance": "important", "allow_root": True,
    }
    if n.get("stale_after"):
        payload["verified_at"] = n.get("verified_at") or ""
        payload["stale_after"] = n.get("stale_after") or ""
    return payload


def iso_utc_now_minus(hours: float = 1.0) -> str:
    t = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)
    return t.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def recall_hits(api: Api, query: str, topk: int, retriever: str,
                include_superseded: bool) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    path = "/recall-semantic" if retriever == "semantic" else "/recall"
    params: Dict[str, Any] = {"q": query, "top": topk, "detail": "1"}
    if include_superseded:
        params["include_superseded"] = "1"
    d = api.get(path, params, timeout=180)
    if not isinstance(d, dict):
        raise RuntimeError(f"recall bad response: {str(d)[:160]}")
    if retriever == "semantic" and d.get("ok") is not True:
        raise RuntimeError(f"semantic degraded (ok != true): {str(d)[:160]}")
    raw = list(d.get("result") or [])
    details: Dict[str, Dict[str, Any]] = {}
    rows = api.get("/list", {"limit": 10000}, timeout=60).get("details") or []
    for row in rows:
        if row.get("id"):
            details[row["id"]] = row
    hits: List[Dict[str, Any]] = []
    for h in raw[:topk]:
        doc = details.get(h.get("id"), {})
        hit: Dict[str, Any] = {
            "text": doc.get("content") or h.get("head") or "",
            "title": doc.get("title") or h.get("title") or "",
            "score": h.get("score"),
        }
        if h.get("stale"):
            hit["stale"] = h["stale"]
        hits.append(hit)
    return hits, {"retriever": retriever, "raw_n": len(raw), "include_superseded": include_superseded}


def process_row(worker: Worker, row: Dict[str, Any], by_id: Dict[str, Dict[str, Any]],
                ctx: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]], Dict[str, Any]]:
    qid = row["qid"]
    t0 = time.time()
    api = Api(worker.base)
    llm: Llm = ctx["llm"]
    sys_prompt: str = ctx["sys_prompt"]
    worker.reset()
    trace: List[Dict[str, Any]] = []
    actions = {a: 0 for a in ACTIONS}
    actions_exec = {a: 0 for a in ACTIONS}
    allow: set = ctx.get("allow") or set(ACTIONS)
    invalid = 0
    writes = 0
    llm_calls = 0
    llm_ms = 0.0
    for wi, wid in enumerate(row["writes"]):
        n = by_id[wid]
        d = api.post("/remember", remember_payload(n), timeout=180, retries=1)
        if not isinstance(d, dict) or not d.get("id"):
            raise RuntimeError(f"remember failed: {str(d)[:200]}")
        nid = d["id"]
        related = d.get("related") or []
        cands = [{"id": r.get("id"), "title": r.get("title", ""),
                  "snippet": r.get("snippet", ""), "score": r.get("score")}
                 for r in related[:5] if r.get("id")]
        action, old_id, reason, dec_ms, inv, attempts = "none", "", "", 0.0, False, 0
        # 候选为空也要判定一次：G5 无来源传言的首条写入没有候选，但须判 unverified 标 stale。
        dec = judge_write(llm, sys_prompt, n, cands)
        llm_calls += 1
        llm_ms += dec["ms"]
        action, old_id, reason = dec["action"], dec["old_id"], dec["reason"]
        dec_ms, inv, attempts = dec["ms"], dec["invalid"], dec["attempts"]
        executed = action in allow
        if executed and action == "supersede":
            r = api.post("/supersede", {"old_id": old_id, "new_id": nid}, timeout=60)
            if not (isinstance(r, dict) and r.get("ok")):
                raise RuntimeError(f"supersede failed old={old_id} new={nid}: {str(r)[:160]}")
        elif executed and action == "attach":
            r = api.post("/attach", {"child": nid, "parent": old_id}, timeout=60)
            if not (isinstance(r, dict) and r.get("ok")):
                raise RuntimeError(f"attach failed child={nid} parent={old_id}: {str(r)[:160]}")
        elif executed and action == "unverified":
            r = api.post("/update", {"id": nid, "stale_after": iso_utc_now_minus(1.0)}, timeout=60)
            if not (isinstance(r, dict) and r.get("ok")):
                raise RuntimeError(f"update stale_after failed id={nid}: {str(r)[:160]}")
        actions[action] += 1
        if executed:
            actions_exec[action] += 1
        if inv:
            invalid += 1
        writes += 1
        trace.append({
            "ev": "write", "qid": qid, "idx": wi, "node": wid, "new_id": nid,
            "related_n": len(related), "candidates": [
                {"id": c["id"], "title": c["title"], "snippet": c["snippet"][:60],
                 "score": c["score"]} for c in cands],
            "action": action, "old_id": old_id, "reason": reason,
            "executed": executed,
            "llm_ms": round(dec_ms, 1), "attempts": attempts, "invalid": inv,
        })
    hist, hinfo = classify_history(llm, row["query"])
    llm_calls += 1
    llm_ms += float(hinfo.get("ms") or 0.0)
    hits, rinfo = recall_hits(api, row["query"], ctx["topk"], ctx["retriever"], hist)
    elapsed = time.time() - t0
    trace.append({
        "ev": "query", "qid": qid, "query": row["query"], "historical": hist,
        "history_info": hinfo, "hits_n": len(hits), "stale_hits": sum(1 for h in hits if h.get("stale")),
        "recall": rinfo, "elapsed_s": round(elapsed, 1),
    })
    pred: Dict[str, Any] = {"qid": qid, "hits": hits, "eviction_action": True}
    meta = ctx.get("row_meta") or {}
    pred.update(meta)
    stats = {"qid": qid, "writes": writes, "llm_calls": llm_calls,
             "llm_ms": round(llm_ms, 1), "actions": actions, "actions_exec": actions_exec,
             "invalid": invalid,
             "historical": hist, "hits": len(hits), "elapsed_s": round(elapsed, 1)}
    return pred, trace, stats


# ---------------------------------------------------------------- main
def append_jsonl(path: str, rows: List[Dict[str, Any]]) -> None:
    if not rows:
        return
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")


def load_pred_qids(path: str) -> set:
    out = set()
    if not os.path.isfile(path):
        return out
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except Exception:  # noqa: BLE001
                    continue
                if d.get("qid"):
                    out.add(d["qid"])
    except OSError:
        pass
    return out


def finalize_predictions(path: str, qids_order: List[str]) -> int:
    if not os.path.isfile(path):
        return 0
    by: Dict[str, Dict[str, Any]] = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except Exception:  # noqa: BLE001
                continue
            if d.get("qid"):
                by[d["qid"]] = d
    order = {q: i for i, q in enumerate(qids_order)}
    rows = sorted(by.values(), key=lambda r: order.get(r["qid"], len(order)))
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
    os.replace(tmp, path)
    return len(rows)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="G 治理层 LLM 调用方臂采集器（隔离实例；不碰 15179）")
    ap.add_argument("--dataset", default=DATASET)
    ap.add_argument("--tree", default=TREE)
    ap.add_argument("--out", default=os.path.join(HERE, "results", "g-llm-arm-predictions.jsonl"))
    ap.add_argument("--trace", default="")
    ap.add_argument("--topk", type=int, default=10)
    ap.add_argument("--qids", default="", help="逗号分隔，只跑这些题")
    ap.add_argument("--resume", action="store_true", help="跳过 out 里已有 qid")
    ap.add_argument("--retriever", choices=["bm25", "semantic"], default="bm25",
                    help="查询召回通道：默认 bm25(/recall)；semantic 走 /recall-semantic")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--port-base", type=int, default=15182,
                    help="自管 runtime 起始端口（worker i 用 port-base+i）；拒绝 15179")
    ap.add_argument("--bases", default="", help="逗号分隔的外部隔离 base（提供则不代管 runtime）")
    ap.add_argument("--work-root", default=DEFAULT_WORK_ROOT)
    ap.add_argument("--runtime-bin", default=DEFAULT_RUNTIME_BIN)
    ap.add_argument("--session-src", default=DEFAULT_SESSION_SRC)
    ap.add_argument("--schema-src-db", default=DEFAULT_SCHEMA_SRC,
                    help="建空库时只读读取 sqlite_master（默认账号库 schema，不读数据）")
    ap.add_argument("--embed-urls", default=DEFAULT_EMBED_URLS)
    ap.add_argument("--abstain-gate", choices=["on", "off"], default="off",
                    help="自管 runtime 的 RESPIRE3_ABSTAIN_GATE（默认 off：空库下 on 会因场景前缀 "
                         "oov_content_span 整题拒答，掩盖治理动作；对--bases 外部实例不生效）")
    ap.add_argument("--background", default="", help="干净背景快照 db；每题还原后重启（自管 runtime）")
    ap.add_argument("--llm-url", default=os.environ.get("AGIMEM_LLM_URL", DEFAULT_LLM_URL))
    ap.add_argument("--llm-model", default=os.environ.get("AGIMEM_LLM_MODEL", DEFAULT_LLM_MODEL))
    ap.add_argument("--llm-effort", default=os.environ.get("AGIMEM_LLM_EFFORT", "none"),
                    help="reasoning_effort（默认 none；default 表示不传）")
    ap.add_argument("--llm-timeout", type=float, default=120.0)
    ap.add_argument("--llm-max-retries", type=int, default=2)
    ap.add_argument("--agents-md", default=DEFAULT_AGENTS)
    ap.add_argument("--allow-actions", default="",
                    help="逗号分隔的可执行动作子集（supersede,attach,unverified,none）；"
                         "默认空=全部执行（与历史行为一致）。不在子集内的判定动作只记 trace、不发请求")
    ap.add_argument("--meta-arm", default="llm-mimo", help="predictions 每行 arm 元数据")
    ap.add_argument("--meta-round", default="", help="predictions 每行 round 元数据（空则省略）")
    ap.add_argument("--meta-background", default="", help="predictions 每行 background 元数据（空则空库=0）")
    ap.add_argument("--yes-isolated", action="store_true",
                    help="确认操作对象是隔离实例（必填）")
    args = ap.parse_args(argv)

    if not args.yes_isolated:
        print("本脚本只操作隔离实例；确认请加 --yes-isolated", file=sys.stderr)
        return 2

    allow = {a.strip() for a in args.allow_actions.split(",") if a.strip()}
    bad = allow - set(ACTIONS)
    if bad:
        print(f"--allow-actions 含未知动作: {sorted(bad)}（可选 {list(ACTIONS)}）", file=sys.stderr)
        return 2

    tree = gg.load_tree(args.tree)
    rows = cg.load_jsonl(args.dataset)
    by_id = tree["_by_id"]
    qids = {x.strip() for x in args.qids.split(",") if x.strip()} or None
    if qids:
        unknown = qids - {r["qid"] for r in rows}
        if unknown:
            print(f"未知 qid: {sorted(unknown)}", file=sys.stderr)
            return 2
    selected = [r for r in rows if (not qids or r["qid"] in qids)]
    if args.background and not os.path.isfile(args.background):
        print(f"--background 文件不存在: {args.background}", file=sys.stderr)
        return 2

    trace_path = args.trace or (os.path.splitext(args.out)[0] + "-trace.jsonl")
    sys_prompt, prompt_meta = build_system_prompt(args.agents_md)
    llm = Llm(args.llm_url, args.llm_model, effort=args.llm_effort,
              timeout=args.llm_timeout, retries=args.llm_max_retries)

    # ---- workers
    workers: List[Worker] = []
    if args.bases:
        bases = [b.strip() for b in args.bases.split(",") if b.strip()]
        if args.background:
            print("--background 不能与 --bases 同用", file=sys.stderr)
            return 2
        for i, b in enumerate(bases):
            workers.append(Worker(i, b, 0, args, manage=False))
        args.workers = len(workers)
    else:
        args.workers = max(1, int(args.workers))
        if args.port_base == 15179 or args.port_base <= 0:
            print("非法 --port-base（不得 15179）", file=sys.stderr)
            return 2
        for i in range(args.workers):
            port = args.port_base + i
            if not port_is_free(port):
                print(f"端口 {port} 已被占用；请换 --port-base（如 15185）", file=sys.stderr)
                return 2
            workers.append(Worker(i, None, port, args, manage=True))

    done_qids = load_pred_qids(args.out) if args.resume else set()
    todo = [r for r in selected if r["qid"] not in done_qids]
    if not args.resume:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        open(args.out, "w", encoding="utf-8").close()
        open(trace_path, "w", encoding="utf-8").close()
    else:
        os.makedirs(os.path.dirname(os.path.abspath(trace_path)), exist_ok=True)

    log(f"llm={args.llm_model} url={args.llm_url} effort={args.llm_effort}")
    log(f"workers={len(workers)} ports={args.port_base}..{args.port_base + len(workers) - 1} "
        f"retriever={args.retriever} background={args.background or 'empty'} "
        f"prompt_src={prompt_meta['source']} prompt_sha={prompt_meta['prompt_sha256'][:16]} "
        f"chars={prompt_meta['prompt_chars']}")
    log(f"selected={len(selected)} done_before={len(selected) - len(todo)} todo={len(todo)}")

    bg_tag: Any = args.meta_background.strip() if args.meta_background.strip() else None
    if bg_tag is None:
        bg_tag = 0 if not args.background else os.path.basename(args.background)
    elif str(bg_tag).isdigit():
        bg_tag = int(bg_tag)
    row_meta: Dict[str, Any] = {"arm": args.meta_arm, "background": bg_tag}
    if args.meta_round.strip():
        row_meta["round"] = args.meta_round.strip()
    meta_ev = {"ev": "meta", "ts": dt.datetime.now(dt.timezone.utc).isoformat(),
               "prompt": prompt_meta, "system_prompt": sys_prompt,
               "llm_model": args.llm_model,
               "llm_effort": args.llm_effort, "retriever": args.retriever,
               "allow_actions": sorted(allow) or "all",
               "runtime_bin": args.runtime_bin if not args.bases else "",
               "runtime_sha256": (hashlib.sha256(open(args.runtime_bin, "rb").read()).hexdigest()
                                  if (not args.bases and os.path.isfile(args.runtime_bin)) else ""),
               "runtime_mtime": (dt.datetime.fromtimestamp(os.stat(args.runtime_bin).st_mtime).isoformat()
                                 if (not args.bases and os.path.isfile(args.runtime_bin)) else ""),
               "row_meta": row_meta,
               "background": args.background or "", "workers": len(workers),
               "selected": [r["qid"] for r in selected]}
    append_jsonl(trace_path, [meta_ev])

    ctx = {"llm": llm, "sys_prompt": sys_prompt, "topk": args.topk,
           "retriever": args.retriever, "row_meta": row_meta,
           "allow": allow}
    lock = threading.Lock()
    q: "queue.Queue[Dict[str, Any]]" = queue.Queue()
    for r in todo:
        q.put(r)
    state = {"done": 0, "failed": 0, "writes": 0, "llm_calls": 0,
             "llm_ms": 0.0, "actions": {a: 0 for a in ACTIONS},
             "actions_exec": {a: 0 for a in ACTIONS}, "invalid": 0,
             "failures": [], "stats": []}
    t_start = time.time()

    def worker_loop(w: Worker) -> None:
        while True:
            try:
                row = q.get_nowait()
            except queue.Empty:
                return
            qid = row["qid"]
            try:
                pred, trace, stats = process_row(w, row, by_id, ctx)
            except Exception as e:  # noqa: BLE001
                with lock:
                    state["failed"] += 1
                    state["failures"].append({"qid": qid, "error": f"{type(e).__name__}: {e}"})
                    append_jsonl(trace_path, [{"ev": "error", "qid": qid,
                                               "error": f"{type(e).__name__}: {e}"}])
                    log(f"FAIL {qid}: {type(e).__name__}: {e}")
                q.task_done()
                continue
            with lock:
                append_jsonl(args.out, [pred])
                append_jsonl(trace_path, trace)
                state["done"] += 1
                state["writes"] += stats["writes"]
                state["llm_calls"] += stats["llm_calls"]
                state["llm_ms"] += stats["llm_ms"]
                for a in ACTIONS:
                    state["actions"][a] += stats["actions"][a]
                    state["actions_exec"][a] += stats["actions_exec"][a]
                state["invalid"] += stats["invalid"]
                state["stats"].append(stats)
                el = time.time() - t_start
                log(f"{qid} done hits={stats['hits']} writes={stats['writes']} "
                    f"actions={stats['actions']} hist={stats['historical']} "
                    f"q_elapsed={stats['elapsed_s']}s total={state['done']}/{len(todo)} "
                    f"elapsed={el:.1f}s")
            q.task_done()

    threads = [threading.Thread(target=worker_loop, args=(w,), name=f"llm-w{w.idx}", daemon=True)
               for w in workers]
    try:
        for w in workers:
            w.prepare()
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        for w in workers:
            w.close()

    elapsed = time.time() - t_start
    n_final = finalize_predictions(args.out, [r["qid"] for r in rows])
    summary = {
        "ev": "done", "elapsed_s": round(elapsed, 1), "done": state["done"],
        "failed": state["failed"], "failures": state["failures"],
        "writes": state["writes"], "llm_calls": state["llm_calls"],
        "llm_ms_total": round(state["llm_ms"], 1),
        "llm_ms_avg": round(state["llm_ms"] / state["llm_calls"], 1) if state["llm_calls"] else 0,
        "actions": state["actions"], "actions_exec": state["actions_exec"],
        "allow_actions": sorted(allow) or "all", "invalid": state["invalid"],
        "predictions_rows": n_final,
    }
    append_jsonl(trace_path, [summary])
    log("SUMMARY " + json.dumps(summary, ensure_ascii=False))
    return 0 if state["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
