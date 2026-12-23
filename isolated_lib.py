#!/usr/bin/env python3
"""isolated_lib.py — H2 因果层（agimem 根目录版）：把合成因果树写进**隔离 rsrs 库**再采集召回。

复制自 `tricky/isolated_lib.py`（不 import 它、不改它），差异只在用途说明与调用方。

做法（复制 `human_memory/run_human_dimension.py` 的 profile 思路，不 import、不改它）：

  env = 过滤掉所有 RSRS_/ONEMEMORY_/RESPIRE_ 前缀的 os.environ
  env.update(RSRS_DATA_DIR=<本臂独立目录>, RSRS_RPC_PORT=<独立端口>,
             RSRS_SUPER=<占位>, RSRS_NO_AUTOSYNC=1, RSRS_UPDATE_CHECK=0,
             RSRS_ENGINE=cpu, RSRS_M3_DIR=<m3 目录>, RSRS_FEEDBACK=0, RSRS_ABLATE=hot)
  rsrs keygen --json            → 取回真 super
  rsrs --runtime-internal --stop → 停掉 keygen 拉起的占位 super runtime
  rsrs import <dump.json> --json → 一次性写入全部合成节点
  rsrs recall <q> --titles --limit 5 --json → 逐题采集
  rsrs --runtime-internal --stop → 收尾

纪律：
- **绝不碰 `~/.rsrs`**：data dir 指向 /tmp 下本臂目录，端口独立，super 独立；
- 不改全局 `rsrs config`，不启停宿主 runtime（只停自己这个隔离端口的 runtime）；
- `RSRS_ABLATE=hot` 沿用 tests/27 纪律：不消融则热轴写回会污染同库复跑；
- 落盘脱敏：命中标题用 `｜<trk 条目号>` 映射回合成 id，未映射的命中写 `extNNNN` 占位，
  仓里不出现隔离库 UUID。

写入去重坑：`rsrs import` 会吞掉**正文完全相同**的条目，因此每条正文尾部附
`（条目 <trk id>）` 保证唯一；标题尾部也附 `｜<trk id>`，使召回标题可直接解析回合成 id。

用法：
    python3 isolated_lib.py [--root /tmp/agimem-tricky-iso] [--port 16140] [--limit 5]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional

# Optional respire3.0 HTTP backend (additive). CLI remains the default; the
# old-respire comparison runs are untouched when AGIMEM_BACKEND is not "http".
try:
    import http_adapter as _http  # noqa: E402
except ImportError:  # pragma: no cover
    _http = None

HERE = os.path.dirname(os.path.abspath(__file__))
TREE = os.path.join(HERE, "data", "tricky_tree.json")
DATASET = os.path.join(HERE, "dataset", "tricky_evalset.jsonl")
OUT_DIR = os.path.join(HERE, "results")
M3_DEFAULT = os.path.expanduser("~/.rsrs/models/bge-m3")
TITLE_SEP = "｜"


def run(args: List[str], env: Dict[str, str], timeout: int = 600, check: bool = True):
    if env.get("RSRS_DATA_DIR") and args and args[0] == "rsrs":
        # task-38 新二进制闸：隔离库一律跑本机新编 rsrs（PATH 前置已被 supervise
        # 子进程剥离，见 autostart/supervise.rs:90；显式路径在父/子两进程都成立）。
        fresh = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "newbin", "rsrs")
        if os.path.isfile(fresh):
            args = [fresh] + list(args[1:])
    p = subprocess.run(args, env=env, capture_output=True, text=True, timeout=timeout)
    if check and p.returncode != 0:
        sys.stderr.write(f"[fail] {' '.join(args[:3])} rc={p.returncode}\n"
                         f"{p.stdout[-500:]}\n{p.stderr[-400:]}\n")
    return p


def parse_env(stdout: str) -> Optional[Dict[str, Any]]:
    brace = stdout.find("{")
    if brace < 0:
        return None
    try:
        return json.loads(stdout[brace:])
    except json.JSONDecodeError:
        return None


def _replace_runtime_manifest(iso: str, newrt: str) -> str:
    """把隔离树 dev.31 runtime 换成 newrt（c6a520f1），同步 runtime.json /
    core-runtime.json / CLI 哈希清单（与 h8/results/collect_iso.py replace_runtime
    同一实测链：verify_files 要求 files[] 条目、binary sha 三方一致）。"""
    import hashlib as _h
    import shutil as _sh

    def _sha(path):
        h = _h.sha256()
        with open(path, "rb") as f:
            for blk in iter(lambda: f.read(1 << 20), b""):
                h.update(blk)
        return h.hexdigest()

    man_p = os.path.join(iso, "bin", "runtime.json")
    man = json.load(open(man_p, encoding="utf-8"))
    ver = man["version"]
    vdir = os.path.join(iso, "bin", "runtime", ver)
    bin_name = json.loads(man["release"]["metadata_json"])["binary_file"]
    bare = os.path.join(vdir, "rsrs-runtime")
    triple_path = os.path.join(vdir, bin_name)
    if os.path.isfile(triple_path) and os.path.abspath(triple_path) != os.path.abspath(bare):
        os.remove(triple_path)
    if not os.path.isfile(bare):
        _sh.copyfile(newrt, bare)
    _sh.copyfile(newrt, bare)
    os.chmod(bare, 0o755)
    new_bin_sha = _sha(bare)
    assert new_bin_sha.startswith("c6a520f1"), f"新 runtime 不是 c6a520f1: {new_bin_sha[:8]}"
    meta = json.loads(man["release"]["metadata_json"])
    meta["binary_sha256"] = new_bin_sha
    core_p = os.path.join(vdir, "core-runtime.json")
    core = json.load(open(core_p, encoding="utf-8"))
    for entry in core.get("files") or []:
        if entry.get("path") in (bin_name, "rsrs-runtime"):
            entry["sha256"] = new_bin_sha
            entry["size"] = os.path.getsize(bare)
    with open(core_p, "w", encoding="utf-8") as f:
        json.dump(core, f, ensure_ascii=False, separators=(",", ":"))
    core_sha = _sha(core_p)
    for entry in meta.get("files") or []:
        if entry.get("path") == bin_name:
            entry["sha256"] = new_bin_sha
            entry["size"] = os.path.getsize(bare)
        elif entry.get("path") == "core-runtime.json":
            entry["sha256"] = core_sha
            entry["size"] = os.path.getsize(core_p)
    mj = json.dumps(meta, ensure_ascii=False, separators=(",", ":"))
    man["release"]["metadata_json"] = mj
    man["release"]["metadata_sha256"] = _h.sha256(mj.encode("utf-8")).hexdigest()
    man["sha256"] = new_bin_sha
    with open(man_p, "w", encoding="utf-8") as f:
        json.dump(man, f, ensure_ascii=False, separators=(",", ":"))
    # CLI 本体换新 + 顶层裸 rsrs-runtime 同步（部分 CLI 路径加载顶层裸）
    cli_dst = os.path.join(iso, "bin", "rsrs")
    _sh.copyfile(os.environ.get("AGIMEM_REPLACE_BIN") or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "newbin", "rsrs"), cli_dst)
    os.chmod(cli_dst, 0o755)
    bare_top = os.path.join(iso, "bin", "rsrs-runtime")
    if os.path.isfile(bare_top):
        st_top = os.stat(bare_top)
        _sh.copyfile(newrt, bare_top)
        os.chmod(bare_top, st_top.st_mode)
    return new_bin_sha

class IsolatedStore:
    """一个隔离 profile：独立目录 + 独立 RPC 端口 + 独立 super。"""

    def __init__(self, root: str, tag: str, port: int, m3: str) -> None:
        self.dir = os.path.join(root, tag)
        self.tag = tag
        self.port = port
        self.m3 = m3
        self.super = ""
        self.env: Dict[str, str] = {}
        self.reuse_tree = False  # task-40：True=跳过 rmtree/copytree（调用方已预铺+覆盖）
        self.http = _http.HttpMemory() if (_http and _http.enabled()) else None

    def open(self) -> "IsolatedStore":
        if self.http is not None:
            # HTTP mode uses the running 3.0 runtime; clear its JSONL store so a
            # prior run cannot pollute this one (demo db stays read-only).
            self.http.clear()
            return self
        if not self.reuse_tree:
            if os.path.isdir(self.dir):
                shutil.rmtree(self.dir)
            os.makedirs(self.dir, exist_ok=True)
            # 预置主库完整 bin 树（runtime.json + runtime/2.0.0-dev.31/），否则
            # read_manifest() 找不到 manifest，keygen 报 offline_keygen_handoff_unsupported
            shutil.copytree(os.path.expanduser("~/.rsrs/bin"),
                            os.path.join(self.dir, "bin"), dirs_exist_ok=True)
            # 模型资产走 copytree 真实拷贝（源=<USER> 账号完整 bge-m3，含真 ort
            # model_quantized.cpu-v1.ort sha 7ff152e9；runtime 硬禁 symlink：
            # model_asset_files.rs:297 "model paths must not follow symlinks"）
            shutil.copytree(os.path.join(os.path.expanduser("~/.rsrs/accounts"), os.environ.get("RSRS_ACCOUNT", "<USER>"), "models", "bge-m3"),
                            os.path.join(self.dir, "models", "bge-m3"), dirs_exist_ok=True)
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("RSRS_", "ONEMEMORY_", "RESPIRE_"))}
        # task-38 新二进制闸：mcp::bin_dir 优先 RSRS_BIN_DIR（paths.rs:102-110），
        # 显式指向隔离树 bin，keygen/runtime 才在隔离树内解析 manifest 与 CLI 安装位
        env["RSRS_BIN_DIR"] = os.path.join(self.dir, "bin")
        env["PATH"] = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   "newbin") + os.pathsep + env.get("PATH", "")
        env.update(RSRS_DATA_DIR=self.dir, RSRS_RPC_PORT=str(self.port),
                   RSRS_SUPER="A3-000000-000000-000000-000000-000000-000000",
                   RSRS_NO_AUTOSYNC="1", RSRS_UPDATE_CHECK="0", RSRS_ENGINE="cpu",
                   RSRS_M3_DIR=self.m3, RSRS_FEEDBACK="0", RSRS_ABLATE="hot")
        # task-48 续跑：reuse_tree=True 时树已 keygen 过（session.json/login-recovery
        # 已落）且 runtime 在跑 c6a520f1——再 keygen 会因 endpoint.json 的
        # runtime_version=dev.17 != manifest.version=dev.31 触发 verify_model_owner
        # "model owner differs"（首跑时 endpoint 不存在→health=None→跳过校验）。
        # 树已 unlocked（status unlocked=true），recall/import 不需要 super，
        # 直接复用占位 super 跳过整条 keygen→start→stop→replace→start 链，
        # 仅保留 /proc exe sha == c6a520f1 硬2判据。
        if self.reuse_tree:
            env["RSRS_SUPER"] = "A3-000000-000000-000000-000000-000000-000000"
            self.super = env["RSRS_SUPER"]
            self.env = env
            # task-48 续跑：reuse 时 runtime 可能已被上一轮收尾停掉——先 start
            # 拉起（幂等），再走下面统一的 /proc exe sha 判据。
            run(["rsrs", "runtime", "start", "--json"], env, timeout=300, check=False)
            time.sleep(1)
        else:
            # task-48 硬2：keygen 走 run()（内部已 PATH 前置 newbin 新 CLI，与 task-47
            # h6-task47 成功轮同一链；实测链：h8-newbin 旧 CLI keygen 也成功）。
            # 曾试主库 ~/.local/bin/rsrs 直连 keygen → 帧通道挂起（stage=prepared
            # 后无 host control 应答），两试无进展后弃用，回退成功链。
            p = run(["rsrs", "keygen", "--json"], env, timeout=600)
            d = parse_env(p.stdout) or {}
            self.super = (d.get("summary") or {}).get("super") or ""
            if not self.super:
                raise RuntimeError(f"{self.tag}: keygen 未返回 super：{p.stdout[-300:]} {p.stderr[-200:]}")
            env["RSRS_SUPER"] = self.super
            self.env = env
            # keygen 后 runtime 处于 Paused（offline_keygen.rs:337 Deliberately retain
            # Paused），必须 runtime start 推进 serving，否则 import 报
            # runtime maintenance is incomplete；start 后再停占位 runtime 不再适用。
            # 必须带 RSRS_RPC_PORT：probe_runtime() 探的是 rpc_port()，不带端口会探到
            # 主库 loopback 误判 "owner already exists"（net_rpc.rs:73 读 RSRS_RPC_PORT）
            run(["rsrs", "runtime", "start", "--json"], env, timeout=300, check=False)
            time.sleep(1)
            # task-48 硬2：keygen 成功后再把 dev.31 换成 c6a520f1（含修复）。
            # 必须同步 runtime.json/core-runtime.json/CLI 清单，否则下次 keygen 报
            # integrity mismatch（release file size mismatch）——与 collect_iso
            # replace_runtime 同一实测链；换完重启 runtime 让新映像生效。
            _newrt = os.environ.get("AGIMEM_NEW_RT") or os.path.join(
                os.path.dirname(os.path.abspath(__file__)), "newbin", "rsrs-runtime")
            if os.path.isfile(_newrt):
                # task-48 ETXTBSY 修复：start 后 runtime 进程在跑，copyfile
                # 打开运行中二进制写入报 Text file busy——必须先 stop 再 replace，
                # 对齐 h8 collect_iso 实测链（stop→replace→start）。
                run(["rsrs", "runtime", "stop", "--json"], env, timeout=180, check=False)
                time.sleep(1)
                _replace_runtime_manifest(self.dir, _newrt)
                run(["rsrs", "runtime", "start", "--json"], env, timeout=300, check=False)
                time.sleep(1)
        # task-48 硬2 生效判据：跑起来的 runtime 进程映像必须 = c6a520f1（/proc/pid/exe）
        import hashlib as _h
        _ok = False
        for _pid in os.listdir("/proc"):
            if not _pid.isdigit():
                continue
            try:
                _exe = os.readlink(f"/proc/{_pid}/exe")
            except OSError:
                continue
            if not _exe.endswith("rsrs-runtime"):
                continue
            try:
                _real = os.path.realpath(_exe)
            except OSError:
                continue
            if _real.startswith(os.path.realpath(self.dir) + os.sep):
                _sha = _h.sha256(open(f"/proc/{_pid}/exe", "rb").read()).hexdigest()
                print(f"[iso] runtime pid={_pid} exe_sha={_sha[:8]}", flush=True)
                if _sha.startswith("c6a520f1"):
                    _ok = True
        if not _ok:
            raise RuntimeError(
                f"隔离 runtime 非 c6a520f1（硬2 判据失败），dir={self.dir}")
        return self

    def import_items(self, items: List[Dict[str, Any]]):
        if self.http is not None:
            return self.http.import_items(items)
        path = os.path.join(self.dir, "import.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False)
        return run(["rsrs", "import", path, "--json"], self.env, timeout=3600)

    def remember(self, content: str, title: str, importance: str = "important"):
        """单条写入。--force 跳过 judge-then-store（否则会被去重/合并规则拦下）。"""
        return run(["rsrs", "remember", content, "--title", title,
                    "--importance", importance, "--force", "--json"],
                   self.env, timeout=900)

    def status(self) -> Dict[str, Any]:
        if self.http is not None:
            return self.http.status()
        p = run(["rsrs", "status", "--json"], self.env, timeout=180, check=False)
        return (parse_env(p.stdout) or {}).get("summary") or {}

    def recall(self, query: str, limit: int, allow_skip: bool = False) -> Dict[str, Any]:
        if self.http is not None:
            return self.http.recall(query, limit)
        p = run(["rsrs", "recall", query, "--limit", str(limit), "--json", "--titles"],
                self.env, timeout=600, check=False)
        d = parse_env(p.stdout) or parse_env(p.stderr)  # --json 进度可能落 stderr
        # task-48 硬1：status=fail 不得吞成空 hits（曾致假 0）。
        # status=skip 是 index 未 ready 的正常过渡态（recall 返回 0 结果），
        # 仅 wait_index 探针允许（allow_skip=True）；评测查询一律严格。
        _st = (d or {}).get("status")
        if not d or _st not in ("ok", "skip"):
            errs = (d or {}).get("errors") or [(p.stdout + p.stderr).strip()[-300:]]
            raise RuntimeError(
                f"recall failed rc={p.returncode} status={(d or {}).get('status')} "
                f"err={errs} query={query[:40]}")
        if _st == "skip" and not allow_skip:
            raise RuntimeError(
                f"recall skipped (index not ready?) rc={p.returncode} "
                f"query={query[:40]}")
        det = d.get("details") or []
        hits = []
        for h in det:
            if not isinstance(h, dict):
                continue
            hits.append({"id": h.get("id"), "title": h.get("title"), "score": h.get("score")})
        summ = d.get("summary") or {}
        return {"rc": p.returncode, "mode": summ.get("mode"),
                "embedding_model": summ.get("embedding_model"),
                "hits": hits, "error": (d.get("errors") or [None])[0]}

    def wait_index(self, expect_total: Optional[int] = None, budget: int = 600):
        """就绪判据 = 空转探针 recall 的 embedding_model 非 null 且 state=ready。

        （参考实现踩过的坑：`status.summary.retrieval_index.worker_active` 恒 true，
         是常驻 worker 存活标志，不是「索引待办数」。）
        """
        if self.http is not None:
            return self.http.wait_index(expect_total=expect_total, budget=budget)
        t0 = time.time()
        state: Dict[str, Any] = {}
        while time.time() - t0 < budget:
            s = self.status()
            ri = s.get("retrieval_index") or {}
            state = {"state": ri.get("state"), "local_total": s.get("local_total"),
                     "worker_active": ri.get("worker_active"), "error": ri.get("error")}
            pr = self.recall("预热探针", 1, allow_skip=True)
            ok_total = (expect_total is None) or (state.get("local_total") == expect_total)
            if pr["embedding_model"] and state.get("state") == "ready" and ok_total:
                return dict(state, embedding_model=pr["embedding_model"],
                            waited_s=round(time.time() - t0, 1))
            time.sleep(4)
        return dict(state, waited_s=round(time.time() - t0, 1), timeout=True)

    def close(self) -> None:
        if self.http is not None:
            return
        run(["rsrs", "--runtime-internal", "--stop"], self.env, timeout=180, check=False)


def load_json(path: str) -> Any:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def item(title: str, content: str, created_at: str,
         importance: str = "important", tags=None) -> Dict[str, Any]:
    """import 条目构造（created_at 可显式指定）。"""
    return {"title": title, "content": content, "kind": "context",
            "importance": importance, "created_at": created_at, "tags": tags or []}


def node_to_item(n: Dict[str, Any]) -> Dict[str, Any]:
    """合成节点 → import 条目。标题/正文都带 trk 条目号（标题用于解析回 id，正文防去重吞）。"""
    return {
        "title": f"{n['title']}{TITLE_SEP}{n['id']}",
        "content": f"{n['content']}\n（条目 {n['id']}；场景 {n['scenario']}；来源 {n['source']}）",
        "kind": "context",
        "importance": "important",
        "created_at": f"{n.get('ts', '2026-06-01')}T09:00:00Z",
        "tags": [n.get("scenario", ""), n.get("source", "")],
    }


def title_to_node(title: str) -> Optional[str]:
    if not title or TITLE_SEP not in title:
        return None
    cand = title.rsplit(TITLE_SEP, 1)[-1].strip()
    return cand if cand.startswith("trk") else None


def main() -> int:
    ap = argparse.ArgumentParser(description="H4 刁钻层：隔离库写入 + 采集")
    ap.add_argument("--root", default="/tmp/agimem-tricky-iso")
    ap.add_argument("--tag", default="tricky")
    ap.add_argument("--port", type=int, default=16140)
    ap.add_argument("--m3", default=M3_DEFAULT)
    ap.add_argument("--limit", type=int, default=5)
    ap.add_argument("--out", default=os.path.join(OUT_DIR, "tricky-isolated-predictions.jsonl"))
    ap.add_argument("--stats", default=os.path.join(OUT_DIR, "tricky-isolated-stats.json"))
    args = ap.parse_args()

    tree = load_json(TREE)
    nodes = tree["nodes"]
    cases = [json.loads(x) for x in open(DATASET, encoding="utf-8") if x.strip()]
    os.makedirs(OUT_DIR, exist_ok=True)

    if not os.path.isdir(args.m3):
        print(f"警告：M3 目录不存在 {args.m3}，召回会退化（记录在 stats 里）", file=sys.stderr)

    st = IsolatedStore(args.root, args.tag, args.port, args.m3).open()
    print(f"[iso] 隔离库就绪 dir={st.dir} port={st.port} super_len={len(st.super)}", flush=True)

    items = [node_to_item(n) for n in nodes]
    p = st.import_items(items)
    d = parse_env(p.stdout) or {}
    imported = d.get("summary") or {}
    print(f"[iso] import rc={p.returncode} {json.dumps(imported, ensure_ascii=False)[:300]}", flush=True)
    if p.returncode != 0:
        st.close()
        return 1

    ready = st.wait_index()
    print(f"[iso] index ready {json.dumps(ready, ensure_ascii=False)}", flush=True)

    rows, per = [], []
    n_hits = n_unmapped = n_empty = 0
    scores: List[float] = []
    modes, emb = set(), set()
    seq = 0
    for i, c in enumerate(cases, 1):
        r = st.recall(c["query"], args.limit)
        hits = []
        for h in r["hits"]:
            nid = title_to_node(h.get("title") or "")
            if nid is None:
                n_unmapped += 1
                seq += 1
                nid = f"ext{seq:04d}"
            hits.append({"id": nid, "score": h.get("score")})
            if isinstance(h.get("score"), (int, float)):
                scores.append(float(h["score"]))
        n_hits += len(hits)
        if not hits:
            n_empty += 1
        modes.add(str(r.get("mode")))
        if r.get("embedding_model"):
            emb.add(str(r["embedding_model"]))
        rows.append({"qid": c["qid"], "query": c["query"], "hits": hits})
        per.append({"qid": c["qid"], "type": c["type"], "n_hits": len(hits),
                    "top1": hits[0]["id"] if hits else None})
        if i % 22 == 0:
            print(f"  … {i}/{len(cases)}", flush=True)

    with open(args.out, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    st.close()
    stats = {
        "arm": "isolated-rsrs",
        "data_dir": st.dir,
        "port": st.port,
        "n_nodes_imported": len(items),
        "n_questions": len(cases),
        "limit": args.limit,
        "n_hits": n_hits,
        "n_unmapped_hits": n_unmapped,
        "n_empty_questions": n_empty,
        "score_min": min(scores) if scores else None,
        "score_max": max(scores) if scores else None,
        "recall_modes": sorted(modes),
        "embedding_models": sorted(emb),
        "index_ready": ready,
        "import_summary": imported,
        "notes": "隔离库（/tmp 下独立 data dir + 独立端口 + 独立 super）；未触碰 ~/.rsrs；"
                 "命中标题｜trk条目号 映射回合成 id，UUID 不落盘",
        "per_question": per,
    }
    with open(args.stats, "w", encoding="utf-8") as f:
        json.dump(stats, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print(json.dumps({k: stats[k] for k in stats if k != "per_question"}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
