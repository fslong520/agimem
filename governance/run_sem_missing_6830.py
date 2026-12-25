#!/usr/bin/env python3
"""run_sem_missing_6830.py — G-R 语义 6830 背景两臂跑批驱动（run_sem_missing.py 复制改造）。

两臂（均 AGIMEM_HTTP_RETRIEVER=semantic、GR 1120 题、隔离实例、binary sha256 332e959a…）：
  default-bg6830    独立合成 6830 背景逐题还原、/import → gr-http-semantic-default-bg6830-*
  compliant-bg6830  独立合成 6830 背景逐题还原、/remember+gate/supersede → gr-http-semantic-compliant-bg6830-*

本轮用途（2026-12-25，12-24 死机后补缺）：compliant-bg6830 臂 6 分片 part 共 1113 行，
缺 7 题（gr7-c04/c10/c16/c22/c28/c34/c40，全在 shard3，shard3-stats 随死机未落盘）；
本脚本重建 6830 快照 + docvec 预热后补跑该 7 题，再合并判分。

TMP=/tmp/agimem-sem6830c（每片唯一 wdir/端口；20261224 共用 wdir 互杀教训）。
端口：build 15260、compliant 15261+（shard3=15264）、default 15271+（本轮不跑）。
其余协议（part 断点续跑、restore-per-q、metadata 补写、verify/prune/cleanup）同 679 脚本。

子命令：prep | build-snapshot | run | merge | verify | prune | cleanup
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import uuid
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))            # .../agimem/governance
AGI = os.path.dirname(HERE)
RES = os.path.join(HERE, "results")
DS = os.path.join(HERE, "dataset", "gr_evalset.jsonl")
TR = os.path.join(HERE, "data", "gr_tree.json")
DS_REL = "governance/dataset/gr_evalset.jsonl"
TR_REL = "governance/data/gr_tree.json"
BG_ART = os.path.join(RES, "gr-bg-synthetic-6830.json")

TMP = "/tmp/agimem-sem6830c"
BIN_SRC = os.path.expanduser("~/.local/share/rsrs3-bak/rsrs3-runtime.bak-20261223-165947")
BIN = os.path.join(TMP, "bin", "rsrs3-runtime")
BIN_SHA = "332e959ab4b5cf74f099a5c3a1e3b2f167c786fd053c8398a01947ac51f82f15"
BIN_LABEL = "<HOME>/.local/share/rsrs3-bak/rsrs3-runtime.bak-20261223-165947"
os.environ["EMBED_TIMEOUT_SEC"] = "600"  # 运行时 embed 客户端超时 120s→600s（G7 高并发风暴防降级）
ACCT = os.path.basename(os.path.expanduser("~"))  # 账户名不硬编码：与本机 home 目录同名
SESSION_SRC = os.path.expanduser(f"~/.rsrs/accounts/{ACCT}/session.json")

SCHEMA_SRC = os.path.expanduser(f"~/.rsrs/accounts/{ACCT}/rsrs.db")  # 只读 sqlite_master 取 schema
BUILD_PORT = 15260
EMBEDS = ["http://127.0.0.1:15180", "http://127.0.0.1:15181"]
CHUNK = 30
N_SHARDS = 6
LIVE_NETLOCS = {"127.0.0.1:15179", "localhost:15179", "[::1]:15179"}

ARMS: Dict[str, Dict[str, Any]] = {
    "default-bg6830": dict(prefix="gr-http-semantic-default-bg6830", kind="compliant",
                           cli_mode="import", row_write_mode="import", gate="on",
                           background=6830, restore="per_question",
                           arm="default", port0=15271),
    "compliant-bg6830": dict(prefix="gr-http-semantic-compliant-bg6830", kind="compliant",
                             cli_mode="compliant", row_write_mode="remember", gate="on",
                             background=6830, restore="per_question",
                             arm="compliant", port0=15261),
}
ARM_ORDER = ["default-bg6830", "compliant-bg6830"]

# 死机缺的 7 题（part3 内 180/187，全部 i%6==3）；merge 后抽这 7 行落 /tmp 证据件
FIX7 = ["gr7-c04", "gr7-c10", "gr7-c16", "gr7-c22", "gr7-c28", "gr7-c34", "gr7-c40"]

DEVIATIONS = [
    "binary 取自 <HOME>/.local/share/rsrs3-bak/rsrs3-runtime.bak-20261223-165947"
    "（sha256 332e959a…，与 679 三臂/语义 6830 默认臂同件）；live rsrs3-runtime 为 c0c68d9a…，本臂未用。",
    "http_adapter._get/_post 客户端超时 180/300s→3600s 仅进程内 monkeypatch"
    "（collect_g.main 逻辑未改）；G7 每题 201 条冷建 docvec 曾超 180s 首轮全崩，同法。",
    "2026-12-25 08:08 机器死机重启、/tmp 清空：compliant 6 片 part 已落仓内共 1113 行保住，"
    "缺 7 题（gr7-c04/c10/c16/c22/c28/c34/c40，全在 shard3）且 shard3-stats 未落盘"
    "（cmd_run 只在整片结束时写 stats）；本轮重建 6830 快照后仅补该 7 题，"
    "run-stats 的 shard_sums 只含可得 chunk（shard0/1/2/4/5 全量 + shard3 补跑 7 题），原 shard3 180 题 chunk 计时不可复原。",
    "background_kind=synthetic_disjoint_6830（6830 合成背景，与 679 臂 synthetic_disjoint 区分）；"
    "行内与 score metadata：background=6830、retriever=semantic、abstain_gate=on、restore=per_question。",
    "分片 round-robin（qid 序 i%6）、6 片、embed 按片奇偶分流 15180/15181；"
    "本轮仅 shard3 补跑，端口 15264（build 15260），wdir /tmp/agimem-sem6830c 随片唯一。",
    "score 顶层字段判分后回填（score_g.py 本体不产出）；elapsed_s 取各 shard wall_s 最大值"
    "（与 679 臂/语义 6830 默认臂同口径）。",
]


def log(*a: Any) -> None:
    print(f"[sem {time.strftime('%H:%M:%S')}]", *a, flush=True)


def load_jsonl(path: str) -> List[Dict[str, Any]]:
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def atomic_jsonl(path: str, rows: List[Dict[str, Any]]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
    os.replace(tmp, path)


def jload(path: str) -> Any:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def jdump(path: str, obj: Any) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for blk in iter(lambda: f.read(1 << 20), b""):
            h.update(blk)
    return h.hexdigest()


def session_user() -> str:
    return str(jload(SESSION_SRC).get("user") or "").strip()


def make_empty_db(db_path: str, schema_src: str = SCHEMA_SRC) -> None:
    """建空库（schema 级复制，照 collect_g_llm.make_empty_db）：runtime 对不存在的
    db 文件报 503「no such file」不会自建，必须先落一个空库文件。"""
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


def hget(url: str, timeout: float = 30.0) -> Any:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def hpost(url: str, payload: Any, timeout: float = 900.0) -> Any:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data,
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def wait_ready(base: str, timeout: float = 180.0,
               proc: Optional[subprocess.Popen] = None) -> None:
    t0 = time.time()
    last = "no response"
    while time.time() - t0 < timeout:
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(f"runtime 中途亡 rc={proc.returncode}（{base} bind/启动失败）")
        try:
            d = hget(base + "/list?" + urllib.parse.urlencode({"limit": 1}), timeout=5)
            if isinstance(d, dict) and "total" in d:
                r = hget(base + "/recall-semantic?" + urllib.parse.urlencode({"q": "ready", "top": 1}),
                         timeout=60)
                if r.get("ok") is True:
                    return
                last = f"semantic ok={r.get('ok')}"
            else:
                last = f"list: {str(d)[:80]}"
        except Exception as e:  # noqa: BLE001
            last = f"{type(e).__name__}: {e}"
        time.sleep(0.5)
    raise RuntimeError(f"runtime not ready in {timeout:.0f}s ({last})")


def probe_gate(base: str, q: Optional[str] = None) -> Dict[str, Any]:
    """gate 探针：语义端点只在拦下时注入 abstained/abstain_reason（writeSemanticAbstain）。
    用 gr1-001 查询（R1 gate-on 空返回题）——gate on 应 abstained=true，gate off 应无该字段。"""
    if q is None:
        rows = load_jsonl(DS)
        q = next((r["query"] for r in rows if r["qid"] == "gr1-001"), "zzqxm7bwv9k")
    try:
        d = hget(base + "/recall-semantic?" +
                 urllib.parse.urlencode({"q": q, "top": 3}), timeout=120)
        return {"ok": d.get("ok"), "abstained": d.get("abstained"),
                "abstain_reason": d.get("abstain_reason"), "n_hits": len(d.get("result") or [])}
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}


def our_runtime_pids() -> List[int]:
    pids = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            cmd = open(f"/proc/{pid}/cmdline", "rb").read().decode("utf-8", "replace")
        except OSError:
            continue
        if BIN in cmd and "rsrs3" in cmd:
            pids.append(int(pid))
    return pids


def kill_port(port: int) -> int:
    """只杀监听本片端口、且 cmdline 含我方 BIN 的 runtime。20261224 互杀事故教训：
    分片重试期禁用「按 BIN 全局杀 runtime」（会把其余分片的 runtime 一并端掉，
    12 片同秒全灭 rc=-9；对应函数已删，仅留此教训）。"""
    pids: List[int] = []
    try:
        out = subprocess.run(["ss", "-ltnp", "sport", "=", f":{port}"],
                             capture_output=True, text=True, timeout=5).stdout
        pids = [int(m) for m in re.findall(r"pid=(\d+)", out)]
    except Exception:  # noqa: BLE001
        return 0

    def _mine(pid: int) -> bool:
        try:
            return BIN in open(f"/proc/{pid}/cmdline", "rb").read().decode("utf-8", "replace")
        except OSError:
            return False

    n = 0
    for pid in pids:
        if _mine(pid):
            try:
                os.kill(pid, 15)
                n += 1
            except ProcessLookupError:
                pass
    if n:
        time.sleep(2.0)
        for pid in pids:
            if _mine(pid):
                try:
                    os.kill(pid, 9)
                except ProcessLookupError:
                    pass
    return n


def assert_port_free(port: int) -> None:
    """端口预检：已被他人占用即刻报错，绝不把请求打到别人的库（20261223 事故教训）。"""
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        if s.connect_ex(("127.0.0.1", port)) == 0:
            raise RuntimeError(f"端口 {port} 已被占用，拒绝启动（防串库）")


def start_runtime(port: int, embed: str, gate: str, db: str, docvec: str,
                  log_path: str) -> subprocess.Popen:
    assert_port_free(port)
    env = os.environ.copy()
    env.update({
        "RESPIRE3_PORT": str(port), "RESPIRE3_USER": session_user(),
        "RESPIRE3_DB": db, "RESPIRE3_DOCVEC_CACHE": docvec,
        "EMBED_URLS": embed, "RESPIRE3_ABSTAIN_GATE": gate,
        "RESPIRE3_DOCVEC_WARMUP": "1",
    })
    fh = open(log_path, "a", encoding="utf-8")
    proc = subprocess.Popen([BIN], env=env, stdout=fh, stderr=subprocess.STDOUT,
                            start_new_session=True)
    proc._sem_fh = fh  # type: ignore[attr-defined]
    time.sleep(1.0)
    if proc.poll() is not None:
        raise RuntimeError(f"runtime 启动即亡 rc={proc.returncode}（端口 {port} bind 失败？）")
    # 600s：共享 embed 风暴下 warmup 可达 568s（20261224 实测），180s 会误判启动失败
    wait_ready(f"http://127.0.0.1:{port}", timeout=600.0, proc=proc)
    return proc


def stop_runtime(proc: Optional[subprocess.Popen]) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)
    finally:
        fh = getattr(proc, "_sem_fh", None)
        if fh:
            fh.close()


def patch_adapter_timeouts() -> Any:
    """进程内放宽 http_adapter 客户端超时 180/300s→3600s（G7 嵌入风暴下 docvec
    整建实测可到 ~600s+，900s 仍可能被 recall HTTP 超时打断）；其余逻辑不动。"""
    if AGI not in sys.path:
        sys.path.insert(0, AGI)
    import http_adapter as ha  # noqa: E402  env 已在调用前设置

    def _get(path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        url = ha.BASE + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        with urllib.request.urlopen(url, timeout=3600) as r:
            return json.loads(r.read().decode("utf-8"))

    def _post(path: str, payload: Any) -> Any:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(ha.BASE + path, data=data,
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=3600) as r:
            return json.loads(r.read().decode("utf-8"))

    ha._get, ha._post = _get, _post
    return ha


def shard_dir(arm: str, shard: int) -> str:
    return os.path.join(TMP, "shards", f"{arm}-s{shard}")


def ensure_bg_shard_files(arm: str, shard: int) -> None:
    """背景臂：工作库目录 + session.json + 预热 docvec 缓存副本。"""
    d = shard_dir(arm, shard)
    os.makedirs(d, exist_ok=True)
    sess = os.path.join(d, "session.json")
    if not os.path.exists(sess):
        shutil.copyfile(SESSION_SRC, sess)
    docvec = os.path.join(d, "docvec.json")
    pre = os.path.join(TMP, "gr6830", "docvec.prebuilt.json")
    if not os.path.exists(docvec):
        if not os.path.exists(pre):
            raise SystemExit(f"缺预热 docvec：{pre}（先跑 build-snapshot）")
        shutil.copyfile(pre, docvec)


def part_path(arm: str, shard: int) -> str:
    return os.path.join(RES, f"{ARMS[arm]['prefix']}-part{shard}.jsonl")


def shardstats_path(arm: str, shard: int) -> str:
    return os.path.join(RES, f"{ARMS[arm]['prefix']}-shard{shard}-stats.json")


def merge_part(part: str, chunk_rows: List[Dict[str, Any]], order: List[str]) -> None:
    rows: Dict[str, Dict[str, Any]] = {r["qid"]: r for r in load_jsonl(part)}
    for r in chunk_rows:
        rows[r["qid"]] = r
    oset = set(order)
    extra = [q for q in rows if q not in oset]
    if extra:
        log("WARN part 内非数据集 qid:", extra[:5])
    atomic_jsonl(part, [rows[q] for q in order if q in rows])


# ---------------------------------------------------------------- 子命令
def cmd_prep(_a: argparse.Namespace) -> int:
    os.makedirs(os.path.join(TMP, "bin"), exist_ok=True)
    os.makedirs(os.path.join(TMP, "logs"), exist_ok=True)
    os.makedirs(os.path.join(TMP, "chunks"), exist_ok=True)
    os.makedirs(os.path.join(TMP, "gr6830", "snapshot"), exist_ok=True)
    os.makedirs(os.path.join(TMP, "gr6830", "work"), exist_ok=True)
    if not os.path.exists(BIN) or sha256_file(BIN) != BIN_SHA:
        shutil.copyfile(BIN_SRC, BIN)
        os.chmod(BIN, 0o755)
    got = sha256_file(BIN)
    if got != BIN_SHA:
        log(f"FAIL binary sha {got} != {BIN_SHA}")
        return 1
    sess_dst = os.path.join(TMP, "gr6830", "work", "session.json")
    if not os.path.exists(sess_dst):
        shutil.copyfile(SESSION_SRC, sess_dst)
        os.chmod(sess_dst, 0o600)
    for arm in ARM_ORDER:
        for i in range(N_SHARDS):
            d = shard_dir(arm, i)
            os.makedirs(d, exist_ok=True)
            s = os.path.join(d, "session.json")
            if not os.path.exists(s):
                shutil.copyfile(SESSION_SRC, s)
                os.chmod(s, 0o600)
    log(f"prep ok: bin sha256={got[:16]}… user={session_user()} shards={len(ARM_ORDER)}x{N_SHARDS}")
    return 0


def cmd_build_snapshot(_a: argparse.Namespace) -> int:
    work_db = os.path.join(TMP, "gr6830", "work", "rsrs.db")
    snap = os.path.join(TMP, "gr6830", "snapshot", "rsrs.db")
    docvec = os.path.join(TMP, "gr6830", "docvec.json")
    art = jload(BG_ART)
    entries = art.get("entries") or []
    if len(entries) != 6830:
        log(f"FAIL 背景产物 entries={len(entries)} != 6830")
        return 1
    for p in (work_db, work_db + "-wal", work_db + "-shm"):
        if os.path.exists(p):
            os.remove(p)
    make_empty_db(work_db)
    if os.path.exists(docvec):
        os.remove(docvec)
    base = f"http://127.0.0.1:{BUILD_PORT}"
    proc = start_runtime(BUILD_PORT, EMBEDS[1], "on", work_db, docvec,
                         os.path.join(TMP, "logs", "build-snapshot.log"))
    keep = {"runtime": False}
    try:
        total0 = hget(base + "/list?" + urllib.parse.urlencode({"limit": 1})).get("total")
        if total0 != 0:
            log(f"FAIL 起库即非空 total={total0}（防串库断言）")
            return 1
        for i in range(0, len(entries), 100):
            batch = [{"title": e["title"], "content": e["text"], "kind": "context",
                      "importance": "important"} for e in entries[i:i + 100]]
            d = hpost(base + "/import", {"items": batch})
            if d.get("imported") != len(batch):
                log(f"FAIL import batch {i}: {d}")
                return 1
        total = hget(base + "/list?" + urllib.parse.urlencode({"limit": 1})).get("total")
        if total != 6830:
            log(f"FAIL list total={total} != 6830")
            return 1
        # 先触发/等待 docvec 冷建（6830 条，实测约 20–45 分钟；若已在他处建，本请求立即
        # 返回 in-progress，轮询至建成——建成后走磁盘缓存快路径），再做 gate 探测
        # （避免探测请求自己抢跑冷建、超时打断）。
        built = False
        # 6830 冷建实测 >22 分钟（20261225 首次 30 次探针≈16 分钟即放弃、runtime 被杀进度不落盘）：
        # 首探阻塞 900s 等建，其后每 ~11s 一次快速 in-progress，预算放到 240 次 ≈ +44 分钟。
        for attempt in range(1, 241):
            try:
                d = hget(base + "/recall-semantic?" +
                         urllib.parse.urlencode({"q": "冷备演练的冷启预热耗时", "top": 3}), timeout=900)
            except Exception as e:  # noqa: BLE001
                log(f"docvec build probe attempt{attempt} exc {e}")
                time.sleep(10)
                continue
            if d.get("ok") is True:
                log(f"docvec 冷建 ok（attempt={attempt}, hits={len(d.get('result') or [])}）")
                built = True
                break
            if attempt % 10 == 0:
                log(f"docvec build attempt{attempt} ok={d.get('ok')} msg={str(d.get('message'))[:80]}")
            time.sleep(10)
        if not built:
            raise _ProbeGiveUp()
        g = probe_gate(base)
        log(f"gate-on 探针（gr1-001 查询，binary 332e959a…，期望 abstained=true）: {g}")
    except _ProbeGiveUp:
        # 探针预算耗尽但 warmup 建线程仍在跑：保留 runtime（start_new_session 独立会话），
        # 让它建完自行落 docvec.json，稍后用 snapshot-only 收尾——杀掉即前功尽弃
        # （20261225 三次冷建被探针放弃杀掉、进度 0 落盘的教训）。
        keep["runtime"] = True
        log("探针预算耗尽：runtime 保留继续冷建；建完 docvec.json 后跑 `snapshot-only` 收尾")
        return 2
    finally:
        if not keep["runtime"]:
            stop_runtime(proc)
    return _finalize_snapshot(work_db, snap, docvec)


class _ProbeGiveUp(Exception):
    pass


def _finalize_snapshot(work_db: str, snap: str, docvec: str) -> int:
    """WAL 收口 → 复制快照 → 行数/ superseded / docvec ids 校验 → 落 docvec.prebuilt。"""
    # WAL 收口后复制快照
    try:
        con = sqlite3.connect(work_db)
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.close()
    except sqlite3.Error as e:
        log(f"WAL checkpoint: {e}")
    shutil.copyfile(work_db, snap)
    con = sqlite3.connect(f"file:{snap}?mode=ro", uri=True)
    n = con.execute("SELECT COUNT(*) FROM memories WHERE COALESCE(deleted,0)=0").fetchone()[0]
    sup = con.execute(
        "SELECT COUNT(*) FROM memories WHERE COALESCE(deleted,0)=0 AND COALESCE(superseded_by,'')!=''"
    ).fetchone()[0]
    con.close()
    dv = jload(docvec)
    n_ids = len(dv.get("ids") or [])
    if n != 6830 or sup != 0 or n_ids != 6830:
        log(f"FAIL snapshot check rows={n} superseded={sup} docvec_ids={n_ids}")
        return 1
    shutil.copyfile(docvec, os.path.join(TMP, "gr6830", "docvec.prebuilt.json"))
    log(f"snapshot ok: rows=6830 superseded=0 docvec_ids=6830 → {snap}")
    return 0


def cmd_snapshot_only(_a: argparse.Namespace) -> int:
    """build-snapshot 的收尾段：确认 docvec.json 已由 warmup 落盘后，停 build runtime、
    收口 WAL、复制快照并校验（不重导、不重建）。"""
    work_db = os.path.join(TMP, "gr6830", "work", "rsrs.db")
    snap = os.path.join(TMP, "gr6830", "snapshot", "rsrs.db")
    docvec = os.path.join(TMP, "gr6830", "docvec.json")
    if not os.path.exists(docvec):
        log(f"FAIL docvec 未落盘（{docvec}）——冷建未完成，继续等")
        return 1
    n_kill = kill_port(BUILD_PORT)
    time.sleep(2.0)
    log(f"snapshot-only: 停 build runtime {n_kill} 个，docvec 已在 → 收尾")
    return _finalize_snapshot(work_db, snap, docvec)


def cmd_run(a: argparse.Namespace) -> int:
    cfg = ARMS[a.arm]
    port = cfg["port0"] + a.shard
    embed = EMBEDS[a.shard % 2]
    base = f"http://127.0.0.1:{port}"
    if base.split("//")[1] in LIVE_NETLOCS:
        log("FAIL 拒绝活库端口")
        return 1
    os.environ["AGIMEM_BACKEND"] = "http"
    os.environ["AGIMEM_HTTP_BASE"] = base
    os.environ["AGIMEM_HTTP_RETRIEVER"] = "semantic"
    os.environ["AGIMEM_ISO_EMBED_URLS"] = embed
    os.environ["RESPIRE3_USER"] = session_user()
    patch_adapter_timeouts()

    order = [r["qid"] for r in load_jsonl(DS)]
    if a.qids:
        todo0 = [q.strip() for q in a.qids.split(",") if q.strip()]
        unknown = set(todo0) - set(order)
        if unknown:
            log(f"FAIL 未知 qid {sorted(unknown)}")
            return 1
    else:
        todo0 = order[a.shard::a.shards]
    part = part_path(a.arm, a.shard)
    done = {r["qid"] for r in load_jsonl(part)}
    todo = [q for q in todo0 if q not in done]
    stats_path = shardstats_path(a.arm, a.shard)
    st = jload(stats_path) if os.path.exists(stats_path) else {
        "arm": a.arm, "shard": a.shard, "port": port, "embed": embed,
        "retriever": "semantic", "gate": cfg["gate"], "chunks": [], "failed_qids": [],
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    if st.get("failed_qids"):
        # 上一轮失败不带入本轮账（这些 qid 不在 part，本轮会重跑；避免误报 rc=1）
        st.setdefault("prev_failed_qids", []).extend(st["failed_qids"])
        st["failed_qids"] = []
    if not todo:
        log(f"{a.arm} shard{a.shard}: 无待跑 qid（done={len(done)}），跳过")
        st.setdefault("note", "all done before this invocation")
        jdump(stats_path, st)
        return 0
    chunks = [todo[i:i + CHUNK] for i in range(0, len(todo), CHUNK)]
    log(f"{a.arm} shard{a.shard} port={port} embed={embed} todo={len(todo)} "
        f"chunks={len(chunks)} (done={len(done)})")
    t_run = time.time()
    rc = (_run_clear(a, cfg, port, embed, part, st, chunks, order)
          if cfg["kind"] == "clear" else
          _run_compliant(a, cfg, port, embed, part, st, chunks, order))
    st["wall_s"] = round(time.time() - t_run, 1)
    st["ended_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    jdump(stats_path, st)
    log(f"{a.arm} shard{a.shard}: rc={rc} wall={st['wall_s']}s "
        f"failed={len(st['failed_qids'])}")
    return rc


def _run_clear(a: argparse.Namespace, cfg: Dict[str, Any], port: int, embed: str,
               part: str, st: Dict[str, Any], chunks: List[List[str]],
               order: List[str]) -> int:
    import collect_g as cg  # noqa: E402

    d = shard_dir(a.arm, a.shard)
    os.makedirs(d, exist_ok=True)
    sess = os.path.join(d, "session.json")
    if not os.path.exists(sess):
        shutil.copyfile(SESSION_SRC, sess)
    db = os.path.join(d, "rsrs.db")
    if not os.path.exists(db):
        make_empty_db(db)
    docvec = os.path.join(d, "docvec.json")
    rlog = os.path.join(TMP, "logs", f"{a.arm}-s{a.shard}-rt.log")
    try:
        proc = start_runtime(port, embed, "0", db, docvec, rlog)
    except Exception as e:  # noqa: BLE001
        log(f"{a.arm}-s{a.shard} 初始 runtime 启动失败：{type(e).__name__}: {e}")
        kill_port(port)
        return 1
    try:
        for k, ch in enumerate(chunks):
            ok = False
            elapsed = 0.0
            for attempt in (1, 2):
                outp = os.path.join(TMP, "chunks",
                                    f"{cfg['prefix']}-s{a.shard}-c{k}-{attempt}.jsonl")
                t0 = time.time()
                try:
                    rc = cg.main(["--backend", "http", "--yes-clear", "--dataset", DS,
                                  "--tree", TR, "--qids", ",".join(ch), "--out", outp])
                except Exception as e:  # noqa: BLE001
                    log(f"{a.arm}-s{a.shard} chunk{k} attempt{attempt} EXC {type(e).__name__}: {e}")
                    rc = 1
                elapsed = round(time.time() - t0, 1)
                if rc == 0 and os.path.exists(outp):
                    ok = True
                    break
                log(f"{a.arm}-s{a.shard} chunk{k} attempt{attempt} rc={rc} → 重启 runtime 重试")
                stop_runtime(proc)
                kill_port(port)
                try:
                    proc = start_runtime(port, embed, "0", db, docvec, rlog)
                except Exception as e:  # noqa: BLE001
                    log(f"{a.arm}-s{a.shard} chunk{k} attempt{attempt} 重启失败：{type(e).__name__}: {e}")
                    break
            if not ok:
                st["failed_qids"].extend(ch)
                st["chunks"].append({"chunk": k, "n_qids": len(ch), "ok": False,
                                     "elapsed_s": elapsed})
                log(f"{a.arm}-s{a.shard} chunk{k} 两次失败，记录并继续")
                continue
            crows = load_jsonl(outp)
            merge_part(part, crows, order)
            n_empty = sum(1 for r in crows if not r.get("hits"))
            st["chunks"].append({"chunk": k, "n": len(crows), "n_empty": n_empty,
                                 "elapsed_s": elapsed, "ok": True})
            log(f"{a.arm}-s{a.shard} chunk{k} ok n={len(crows)} empty={n_empty} "
                f"{elapsed}s ({len(ch)} qids)")
            os.remove(outp)
        st["gate_probe"] = probe_gate(f"http://127.0.0.1:{port}")
        log(f"{a.arm}-s{a.shard} gate 探测: {st['gate_probe']}")
    finally:
        stop_runtime(proc)
        kill_port(port)
    return 0 if not st["failed_qids"] else 1


def _run_compliant(a: argparse.Namespace, cfg: Dict[str, Any], port: int, embed: str,
                   part: str, st: Dict[str, Any], chunks: List[List[str]],
                   order: List[str]) -> int:
    ensure_bg_shard_files(a.arm, a.shard)
    import collect_g_compliant as cgc  # noqa: E402

    cgc.BACKGROUND = 6830  # 行内 background 对齐 6830（collector 常量 BACKGROUND=683，仅本进程生效）

    # 身份校验：IsoRuntime._wait_ready 原实现只看 HTTP 就绪——端口被占时会把他人
    # server 当就绪并往别人库里写（20261223 事故）。包装成「就绪且我方进程仍活」。
    _orig_wr = cgc.IsoRuntime._wait_ready

    def _wr(self, timeout: float = 180.0) -> None:  # noqa: ANN001, ANN202
        _orig_wr(self, timeout)
        if self.proc is None or self.proc.poll() is not None:
            raise RuntimeError(f"隔离 runtime 启动即亡 rc={getattr(self.proc, 'returncode', None)} "
                               f"（端口 {self.port} bind 失败/被占？防串库）")

    cgc.IsoRuntime._wait_ready = _wr  # type: ignore[method-assign]

    stats_box: Dict[str, Any] = {}
    orig_collect = cgc.collect

    def wrap(rows, by_id, args, qids):  # noqa: ANN001, ANN202
        r = orig_collect(rows, by_id, args, qids)
        stats_box["last"] = r
        return r

    cgc.collect = wrap  # type: ignore[assignment]
    d = shard_dir(a.arm, a.shard)
    argv_base = [
        "--write-mode", cfg["cli_mode"], "--restore-per-q", "--yes-clear",
        "--dataset", DS, "--tree", TR,
        "--work-db", os.path.join(d, "rsrs.db"),
        "--snapshot-db", os.path.join(TMP, "gr6830", "snapshot", "rsrs.db"),
        "--docvec-cache", os.path.join(d, "docvec.json"),
        "--runtime-log", os.path.join(TMP, "logs", f"{a.arm}-s{a.shard}-rt.log"),
        "--runtime-bin", BIN, "--port", str(port), "--base", f"http://127.0.0.1:{port}",
    ]
    try:
        for k, ch in enumerate(chunks):
            ok = False
            elapsed = 0.0
            last_stats: Optional[Dict[str, Any]] = None
            for attempt in (1, 2):
                outp = os.path.join(TMP, "chunks",
                                    f"{cfg['prefix']}-s{a.shard}-c{k}-{attempt}.jsonl")
                stats_box.pop("last", None)
                t0 = time.time()
                try:
                    assert_port_free(port)
                    rc = cgc.main(argv_base + ["--qids", ",".join(ch), "--out", outp])
                except Exception as e:  # noqa: BLE001
                    log(f"{a.arm}-s{a.shard} chunk{k} attempt{attempt} EXC {type(e).__name__}: {e}")
                    rc = 1
                elapsed = round(time.time() - t0, 1)
                last_stats = stats_box.get("last")
                if rc == 0 and os.path.exists(outp):
                    ok = True
                    break
                log(f"{a.arm}-s{a.shard} chunk{k} attempt{attempt} rc={rc} → 清孤儿 runtime 重试")
                kill_port(port)
            if not ok:
                st["failed_qids"].extend(ch)
                st["chunks"].append({"chunk": k, "n_qids": len(ch), "ok": False,
                                     "elapsed_s": elapsed})
                log(f"{a.arm}-s{a.shard} chunk{k} 两次失败，记录并继续")
                continue
            crows = load_jsonl(outp)
            merge_part(part, crows, order)
            n_empty = sum(1 for r in crows if not r.get("hits"))
            entry = {"chunk": k, "n": len(crows), "n_empty": n_empty,
                     "elapsed_s": elapsed, "ok": True}
            if isinstance(last_stats, dict):
                entry["stats"] = last_stats
                st["last_stats"] = last_stats
            st["chunks"].append(entry)
            log(f"{a.arm}-s{a.shard} chunk{k} ok n={len(crows)} empty={n_empty} "
                f"{elapsed}s ({len(ch)} qids) stats={json.dumps(last_stats, ensure_ascii=False)[:160]}")
            os.remove(outp)
    finally:
        kill_port(port)
        cgc.collect = orig_collect  # type: ignore[assignment]
    return 0 if not st["failed_qids"] else 1


def _fill_score_top(arm: str, score_path: str, wall_s: float) -> None:
    cfg = ARMS[arm]
    sc = jload(score_path)
    sc.update({
        "abstain_gate": cfg["gate"],
        "arm": cfg["arm"],
        "background": cfg["background"],
        "binary": "rsrs3-runtime",
        "binary_sha256": BIN_SHA,
        "dataset": DS_REL,
        "elapsed_s": round(wall_s, 1),
        "eval_layer": "GR",
        "predictions": f"governance/results/{cfg['prefix']}-predictions.jsonl",
        "restore": cfg["restore"],
        "retriever": "semantic",
        "shards": N_SHARDS,
        "tree": TR_REL,
        "write_mode": cfg["row_write_mode"],
    })
    if cfg["background"]:
        sc["background_kind"] = "synthetic_disjoint_6830"
    jdump(score_path, sc)


def cmd_merge(a: argparse.Namespace) -> int:
    cfg = ARMS[a.arm]
    order = [r["qid"] for r in load_jsonl(DS)]
    oset = set(order)
    rows: Dict[str, Dict[str, Any]] = {}
    parts = sorted(p for p in os.listdir(RES)
                   if p.startswith(f"{cfg['prefix']}-part") and p.endswith(".jsonl"))
    if not parts:
        log(f"FAIL 无 part 文件：{cfg['prefix']}-part*")
        return 1
    for p in parts:
        for r in load_jsonl(os.path.join(RES, p)):
            if r["qid"] in rows:
                log(f"WARN 跨片重复 qid {r['qid']}（{p}）")
            rows[r["qid"]] = r
    missing = [q for q in order if q not in rows]
    extra = [q for q in rows if q not in oset]
    if extra:
        log(f"FAIL 非数据集 qid {extra[:5]}")
        return 1
    # metadata 行内补写
    for r in rows.values():
        if cfg["kind"] == "clear":
            r["abstain_gate"] = "off"
            r["arm"] = "gateoff"
            r["background"] = 0
            r["retriever"] = "semantic"
            r["restore"] = "none"
            r["write_mode"] = "import"
        else:
            r["background"] = 6830
            r["background_kind"] = "synthetic_disjoint_6830"
            r["retriever"] = "semantic"
            r["abstain_gate"] = "on"
    final = os.path.join(RES, f"{cfg['prefix']}-predictions.jsonl")
    atomic_jsonl(final, [rows[q] for q in order if q in rows])
    n = len([q for q in order if q in rows])
    log(f"{a.arm}: predictions n={n} missing={len(missing)} parts={len(parts)} → {final}")
    if missing:
        log(f"FAIL 缺 qid {missing[:10]}")
        return 1

    # 死机补跑 7 题证据件（/tmp，字段与 predictions 行一致）
    if cfg["prefix"].endswith("compliant-bg6830"):
        fix7_rows = [rows[q] for q in FIX7 if q in rows]
        if len(fix7_rows) == len(FIX7):
            atomic_jsonl(os.path.join(TMP, "compliant-7.jsonl"), fix7_rows)
            log(f"补跑 7 题证据件 → {TMP}/compliant-7.jsonl (n={len(fix7_rows)})")
        else:
            log(f"WARN 补跑 7 题未齐（{len(fix7_rows)}/{len(FIX7)}），不落证据件")

    # 判分（score_g.py CLI：--json --out，与首辅指定命令一致）
    score_path = os.path.join(RES, f"{cfg['prefix']}-score.json")
    pr = subprocess.run(
        [sys.executable, os.path.join(HERE, "score_g.py"),
         "--dataset", DS, "--tree", TR, "--predictions", final,
         "--json", "--out", score_path],
        capture_output=True, text=True, timeout=900)
    tail = [ln for ln in (pr.stdout or "").strip().splitlines()
            if '"n_rows"' in ln or '"missing_predictions"' in ln
            or '"extra_predictions"' in ln or '"layer"' in ln]
    for line in tail[:8]:
        log("score:", line.strip())
    if pr.returncode != 0:
        log(f"FAIL score_g rc={pr.returncode} err={pr.stderr[-400:]}")
        return 1
    sc = jload(score_path)
    if sc.get("n_rows") != 1120 or sc.get("missing_predictions"):
        log(f"FAIL score n_rows={sc.get('n_rows')} missing={sc.get('missing_predictions')}")
        return 1

    # 空返回统计（†假过读数用）
    empty: Dict[str, Dict[str, int]] = {}
    for q, r in rows.items():
        if r.get("hits"):
            continue
        t = "G" + q[2]
        m = "companion" if "-c" in q else "main"
        empty.setdefault(t, {"main": 0, "companion": 0})[m] += 1
    empty_total = sum(v["main"] + v["companion"] for v in empty.values())

    # run-stats
    shard_stats = []
    for i in range(N_SHARDS):
        p = shardstats_path(a.arm, i)
        if os.path.exists(p):
            shard_stats.append(jload(p))
    walls = [s.get("wall_s", 0) for s in shard_stats]
    failed = [q for s in shard_stats for q in s.get("failed_qids", [])]
    totals: Dict[str, Any] = {"n_predictions": n, "empty_hits_total": empty_total,
                              "empty_hits_by_type": empty, "failed_qids": failed}
    last = next((s.get("last_stats") for s in reversed(shard_stats)
                 if s.get("last_stats")), None)
    if isinstance(last, dict):
        totals.update({k: last.get(k) for k in
                       ("imported", "created", "gate_required", "supersede_calls",
                        "supersede_ok", "forgotten", "background_after") if k in last})
        sums = {"imported": 0, "created": 0, "gate_required": 0, "supersede_ok": 0,
                "elapsed_s_sum": 0.0}
        for s in shard_stats:
            for c in s.get("chunks", []):
                cs = c.get("stats") or {}
                for k in ("imported", "created", "gate_required", "supersede_ok"):
                    sums[k] += int(cs.get(k, 0) or 0)
                sums["elapsed_s_sum"] += float(c.get("elapsed_s", 0) or 0)
        sums["elapsed_s_sum"] = round(sums["elapsed_s_sum"], 1)
        totals["shard_sums"] = sums
    stats = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "layer": "GR",
        "arm": cfg["arm"],
        "retriever": "semantic",
        "background": {
            "rows": cfg["background"],
            "kind": ("synthetic_disjoint_6830" if cfg["background"] == 6830 else
                     "synthetic_disjoint" if cfg["background"] else "none"),
            "superseded": 0,
            "artifact": "governance/results/gr-bg-synthetic-6830.json" if cfg["background"] else None,
            "snapshot": f"{TMP}/gr6830/snapshot/rsrs.db (temp, removed after run)"
                        if cfg["background"] else None,
        },
        "binary": {"path": BIN_LABEL, "sha256": BIN_SHA},
        "embed_urls": EMBEDS,
        "shards": N_SHARDS,
        "chunk_size": CHUNK,
        "wall_s_max_shard": max(walls) if walls else None,
        "shard_stats": shard_stats,
        "totals": totals,
        "score": f"governance/results/{cfg['prefix']}-score.json",
        "predictions": f"governance/results/{cfg['prefix']}-predictions.jsonl",
        "deviations": DEVIATIONS,
    }
    rs_path = os.path.join(RES, f"{cfg['prefix']}-run-stats.json")
    jdump(rs_path, stats)
    _fill_score_top(a.arm, score_path, max(walls) if walls else 0.0)
    log(f"{a.arm}: score+run-stats 落盘 → {score_path} / {rs_path}; "
        f"empty_total={empty_total} failed={len(failed)}")
    return 0


PRIVACY_PATTERNS = [
    ("uuid", re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")),
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    # 脱敏目标从运行环境取：本机 home 与账户名，源码不再内嵌用户名/家目录字面量
    ("home_path", re.compile(re.escape(os.path.expanduser("~")))),
    ("acct_name", re.compile(re.escape(ACCT))),
]


def cmd_verify(a: argparse.Namespace) -> int:
    cfg = ARMS[a.arm]
    order = [r["qid"] for r in load_jsonl(DS)]
    final = os.path.join(RES, f"{cfg['prefix']}-predictions.jsonl")
    score_path = os.path.join(RES, f"{cfg['prefix']}-score.json")
    rs_path = os.path.join(RES, f"{cfg['prefix']}-run-stats.json")
    checks: List[tuple] = []

    def chk(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, ok, detail))

    chk("predictions 存在", os.path.exists(final), final)
    chk("score 存在", os.path.exists(score_path))
    chk("run-stats 存在", os.path.exists(rs_path))
    rows = load_jsonl(final)
    qids = [r.get("qid") for r in rows]
    chk("n==1120", len(rows) == 1120, str(len(rows)))
    chk("qid 唯一", len(set(qids)) == len(qids), f"unique={len(set(qids))}")
    chk("qid 集合==数据集", set(qids) == set(order),
        f"missing={len(set(order) - set(qids))} extra={len(set(qids) - set(order))}")
    chk("每行含 hits+eviction_action",
        all("hits" in r and r.get("eviction_action") is True for r in rows))
    sc = jload(score_path)
    chk("score n_rows==1120", sc.get("n_rows") == 1120, str(sc.get("n_rows")))
    chk("score missing==[]", sc.get("missing_predictions") == [],
        str(sc.get("missing_predictions")))
    chk("score retriever=semantic", sc.get("retriever") == "semantic")
    chk("score abstain_gate", sc.get("abstain_gate") == cfg["gate"], str(sc.get("abstain_gate")))
    if cfg["background"]:
        chk("score background=6830", sc.get("background") == 6830)
        chk("score background_kind", sc.get("background_kind") == "synthetic_disjoint_6830")
        rs_kind = (((jload(rs_path).get("background") or {}).get("kind")
                    if os.path.exists(rs_path) else None))
        chk("run-stats background.kind==score background_kind",
            rs_kind == sc.get("background_kind"),
            f"run-stats={rs_kind!r} score={sc.get('background_kind')!r}")
        rowsup = [r for r in rows if r.get("background") != 6830]
        chk("行内 background=6830", not rowsup, f"bad={len(rowsup)}")
    chk("binary_sha256=332e959a…", sc.get("binary_sha256") == BIN_SHA)
    # 脱敏
    for path in (final, score_path, rs_path):
        try:
            text = open(path, encoding="utf-8").read()
        except OSError as e:
            chk(f"读取 {os.path.basename(path)}", False, str(e))
            continue
        for name, pat in PRIVACY_PATTERNS:
            hits = pat.findall(text)
            chk(f"脱敏 {os.path.basename(path)} 无 {name}", not hits,
                f"n={len(hits)} sample={hits[:2]}")
    bad = [c for c in checks if not c[1]]
    for name, ok, detail in checks:
        log(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail and not ok else ""))
    log(f"verify {a.arm}: {'PASS' if not bad else 'FAIL'} ({len(checks) - len(bad)}/{len(checks)})")
    return 0 if not bad else 1


def cmd_prune(_a: argparse.Namespace) -> int:
    n = 0
    for arm in ARM_ORDER:
        pre = ARMS[arm]["prefix"]
        for p in os.listdir(RES):
            if (p.startswith(pre + "-part") and p.endswith(".jsonl")) or \
               (p.startswith(pre + "-shard") and p.endswith("-stats.json")):
                os.remove(os.path.join(RES, p))
                n += 1
    log(f"prune: 删除 {n} 个分片临时件（part/shard-stats），保留 predictions/score/run-stats")
    return 0


def cmd_cleanup(_a: argparse.Namespace) -> int:
    n = 0
    for p in [BUILD_PORT] + [cfg["port0"] + s
                             for cfg in ARMS.values() for s in range(N_SHARDS)]:
        n += kill_port(p)
    leftover = our_runtime_pids()
    shutil.rmtree(TMP, ignore_errors=True)
    try:
        h = hget("http://127.0.0.1:15179/api/health", timeout=5)
        log(f"15179 health: {h}")
    except Exception as e:  # noqa: BLE001
        log(f"15179 health FAIL: {e}")
        return 1
    log(f"cleanup: kill {n} 个隔离 runtime, leftover={leftover}, rm {TMP} "
        f"exists={os.path.exists(TMP)}")
    return 0 if not leftover and not os.path.exists(TMP) else 1


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="G-R 语义三臂跑批驱动")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("prep")
    sub.add_parser("build-snapshot")
    p_run = sub.add_parser("run")
    p_run.add_argument("--arm", required=True, choices=ARM_ORDER)
    p_run.add_argument("--shard", type=int, default=0)
    p_run.add_argument("--shards", type=int, default=N_SHARDS)
    p_run.add_argument("--qids", default="")
    for name in ("merge", "verify"):
        p = sub.add_parser(name)
        p.add_argument("--arm", required=True, choices=ARM_ORDER)
    sub.add_parser("snapshot-only")
    sub.add_parser("prune")
    sub.add_parser("cleanup")
    a = ap.parse_args(argv)
    return {"prep": cmd_prep, "build-snapshot": cmd_build_snapshot, "run": cmd_run,
            "merge": cmd_merge, "verify": cmd_verify, "snapshot-only": cmd_snapshot_only,
            "prune": cmd_prune, "cleanup": cmd_cleanup}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
