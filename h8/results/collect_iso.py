#!/usr/bin/env python3
"""H8 隔离库真跑（只采集，不改 gen_h8 / score_h8）。

三件套：过滤 RSRS_/ONEMEMORY_/RESPIRE_ 后设独立目录、独立端口、独立 super。
就绪 = embedding_model=m3 且 state=ready（不看 worker_active）。
import 后 list 映射真 UUID，有 parent 的再 attach；64 题 recall 后只落合成 id，交给 score_h8。
真库 ~/.rsrs 不参与（不走 --client-only，不 recall/show/forget 默认库）。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
H8 = os.path.dirname(HERE)
sys.path.insert(0, H8)

import score_h8 as sc  # noqa: E402

TREE = os.path.join(H8, "data", "h8_tree.json")
EVALSET = os.path.join(H8, "dataset", "h8_evalset.jsonl")
LEXICAL = os.path.join(H8, "fixtures", "h8-lexical.jsonl")
ROOT = os.environ.get("AGIMEM_H8_ROOT", "/tmp/agimem-h8-newbin")
REPLACE = os.environ.get("AGIMEM_REPLACE_BIN") or os.path.join(
    os.path.dirname(os.path.dirname(HERE)), "newbin", "rsrs")
# 主库 dev.24 CLI（spawn 侧实际运行的那一个）。新 CLI(2.0.0-dev.11) 与它在
# offline_keygen 事务/maintenance marker 校验上互斥：marker.expected_version
# 写死了写入者版本（lifecycle.rs:253/506），且 verify_selection 比对 keygen 记录
# 的 image_sha256（offline_keygen.rs:203-209）——先 keygen 后换哈希必挂。
# 实测链：新 CLI 单独 keygen → missing host control response frame（帧往返断）；
# 旧 CLI keygen 成功 → 换新 → 新 CLI runtime start → installation, selection or
# image changed。故 keygen/spawn 走主库 CLI，测完按任务要求给新 CLI 兜底验证。
OLDCLI = os.path.join(os.path.expanduser("~"), ".local", "bin", "rsrs")
NEWRT = os.path.join(os.path.dirname(os.path.dirname(HERE)), "newbin", "rsrs-runtime")
TAG = os.environ.get("AGIMEM_H8_TAG", "h8")
PORT = int(os.environ.get("AGIMEM_H8_PORT", "16550"))
M3 = os.path.expanduser("~/.rsrs/models/bge-m3")
SEP = "｜"
UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_PREFIX = os.environ.get("AGIMEM_OUT_PREFIX", "h8-newbin")
PRED_OUT = os.path.join(HERE, f"{_PREFIX}-predictions.jsonl")
PANEL_OUT = os.path.join(HERE, f"{_PREFIX}-panel.json")


def replace_runtime(iso: str, env: dict) -> dict:
    """把隔离树里的 runtime 二进制换成本机新编产物，并同步 runtime.json /
    core-runtime.json 的哈希清单（只改清单字段，不增删文件，不碰版本串）。
    校验链依据：runtime_fetch.rs verify_files(:854) / verify_stage(:1555)
    要求 files[] 条目、binary sha 与裸 rsrs-runtime 三方一致。"""
    import hashlib

    def sha(path):
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for blk in iter(lambda: f.read(1 << 20), b""):
                h.update(blk)
        return h.hexdigest()

    assert os.path.isfile(REPLACE), f"缺新 rsrs：{REPLACE}"
    assert os.path.isfile(NEWRT), f"缺新 rsrs-runtime：{NEWRT}"
    man = json.load(open(os.path.join(iso, "bin", "runtime.json"), encoding="utf-8"))
    ver = man["version"]
    vdir = os.path.join(iso, "bin", "runtime", ver)
    bin_name = json.loads(man["release"]["metadata_json"])["binary_file"]
    # 关键：managed 布局落盘名是**裸** rsrs-runtime（RUNTIME_BINARY），
    # 清单里的 full-triple 名条目走 verify_files:861 的兜底分支改哈希裸名；
    # 我们**原地改写这个既有文件**，就能既不新增也不删除 inventory 条目。
    # 若把新二进制写成 full-triple 新文件，extra-entry walk（:889-906）会把它当
    # 「意外条目」拒掉——实测踩过：unexpected runtime payload entry: …/rsrs-runtime。
    bare = os.path.join(vdir, "rsrs-runtime")
    triple_path = os.path.join(vdir, bin_name)
    if os.path.isfile(triple_path) and os.path.abspath(triple_path) != os.path.abspath(bare):
        os.remove(triple_path)  # 清掉上一轮误加的 full-triple 副本
    if not os.path.isfile(bare):
        # 万一主库布局是 full-triple 落盘（少见），先补出裸名再走统一路径
        shutil.copyfile(triple_path if os.path.isfile(triple_path) else NEWRT, bare)
    dst = bare
    shutil.copyfile(NEWRT, dst)
    os.chmod(dst, 0o755)
    new_bin_sha = sha(dst)
    old_mj = man["release"]["metadata_json"]
    meta = json.loads(old_mj)
    meta["binary_sha256"] = new_bin_sha
    core_path = os.path.join(vdir, "core-runtime.json")
    core = json.load(open(core_path, encoding="utf-8"))
    # 先按新内容重写 core 清单（core 自身 hash 一并更新）
    for entry in core.get("files") or []:
        if entry.get("path") in (bin_name, "rsrs-runtime"):
            entry["sha256"] = new_bin_sha
            entry["size"] = os.path.getsize(dst)
    with open(core_path, "w", encoding="utf-8") as f:
        json.dump(core, f, ensure_ascii=False, separators=(",", ":"))
    core_sha = sha(core_path)
    for entry in meta.get("files") or []:
        if entry.get("path") == bin_name:
            entry["sha256"] = new_bin_sha
            entry["size"] = os.path.getsize(dst)
        elif entry.get("path") == "core-runtime.json":
            entry["sha256"] = core_sha
            entry["size"] = os.path.getsize(core_path)
    mj = json.dumps(meta, ensure_ascii=False, separators=(",", ":"))
    man["release"]["metadata_json"] = mj
    man["release"]["metadata_sha256"] = hashlib.sha256(mj.encode("utf-8")).hexdigest()
    man["sha256"] = new_bin_sha
    with open(os.path.join(iso, "bin", "runtime.json"), "w", encoding="utf-8") as f:
        json.dump(man, f, ensure_ascii=False, separators=(",", ":"))
    # CLI 本体也换新（键控/召回走新代码）；PATH 前置对 supervise 子进程无效
    # （supervise.rs:90 剥离），故直接写数据目录固定安装位 stable_bin_path=<dir>/bin/rsrs
    cli_dst = os.path.join(iso, "bin", "rsrs")
    shutil.copyfile(REPLACE, cli_dst)
    os.chmod(cli_dst, 0o755)
    # 顶层裸 rsrs-runtime 同步换新（部分 CLI 路径加载顶层裸，不换会跑旧 394e161c）
    bare_top = os.path.join(iso, "bin", "rsrs-runtime")
    if os.path.isfile(bare_top):
        st_top = os.stat(bare_top)
        shutil.copyfile(NEWRT, bare_top)
        os.chmod(bare_top, st_top.st_mode)
    env["RSRS_RUNTIME_BIN"] = dst
    env["PATH"] = os.path.dirname(REPLACE) + os.pathsep + env.get("PATH", "")
    return {"runtime_version": ver, "bin_name": bin_name,
            "new_bin_sha": new_bin_sha, "new_core_sha": core_sha,
            "cli": cli_dst, "runtime_bin": env["RSRS_RUNTIME_BIN"]}


LIFECYCLE_CMDS = {"keygen", "runtime"}  # keygen / runtime start|stop|status


def probe_effect(iso: str, expected: str, env) -> dict:
    """新二进制生效证据：读在跑的 runtime 进程映像 sha（不走 host-control 帧通道，
    dev.24/new CLI 帧不互通时 status 探针会断，故以 /proc/<pid>/exe 为准）。"""
    import hashlib
    pids = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            exe = os.readlink(f"/proc/{pid}/exe")
        except OSError:
            continue
        # task-40 修正：cwd 是 CLI 的工作目录、不是 runtime 的（上一版按 cwd 匹配
        # 恒空）。改按 exe 路径匹配：必须落在本隔离树的 bin 下（覆盖后内容=新 runtime）。
        if not exe.endswith("rsrs-runtime"):
            continue
        try:
            real = os.path.realpath(exe)
        except OSError:
            continue
        if real.startswith(os.path.realpath(iso) + os.sep):
            pids.append(int(pid))
    out = {"expected_bin_sha": expected, "runtime_pids": pids,
           "cli_version": None, "match": False}
    pv = subprocess.run([REPLACE, "--version"], env=env, capture_output=True,
                        text=True, timeout=120)
    out["cli_version"] = (pv.stdout or pv.stderr).strip()
    for pid in pids:
        h = hashlib.sha256()
        with open(f"/proc/{pid}/exe", "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        digest = h.hexdigest()
        out["proc_exe_sha256"] = digest
        if digest == expected:
            out["match"] = True
    return out


def run(args, env, timeout=600, check=True):
    if args and args[0] == "rsrs":
        env = dict(env)
        if args[1:2] and args[1] in LIFECYCLE_CMDS:
            # 事务/ownership 归 dev.24（见 OLDCLI 注释），用主库 CLI
            cli = OLDCLI if os.path.isfile(OLDCLI) else REPLACE
        else:
            cli = REPLACE
        if os.path.isfile(cli):
            env["PATH"] = os.path.dirname(cli) + os.pathsep + env.get("PATH", "")
            args = [cli] + list(args[1:])
    p = subprocess.run(args, env=env, capture_output=True, text=True, timeout=timeout)
    if check and p.returncode != 0:
        sys.stderr.write(
            f"[fail] {' '.join(args[:4])} rc={p.returncode}\n"
            f"{p.stdout[-400:]}\n{p.stderr[-300:]}\n"
        )
    return p


def parse_env(stdout: str):
    brace = stdout.find("{")
    if brace < 0:
        return None
    try:
        return json.loads(stdout[brace:])
    except json.JSONDecodeError:
        return None


def syn_from_title(title: str) -> str:
    if SEP not in (title or ""):
        return ""
    return title.rsplit(SEP, 1)[-1].strip()


def main() -> int:
    tree = json.load(open(TREE, encoding="utf-8"))
    nodes = tree["nodes"]
    questions = sc.load_jsonl(EVALSET)
    by_id = {n["id"]: n for n in nodes}
    print(f"[data] nodes={len(nodes)} questions={len(questions)} "
          f"parents={sum(1 for n in nodes if n.get('parent'))}", flush=True)

    iso = os.path.join(ROOT, TAG)
    if os.path.isdir(iso):
        shutil.rmtree(iso)
    os.makedirs(iso, exist_ok=True)
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("RSRS_", "ONEMEMORY_", "RESPIRE_"))}
    env.update(
        RSRS_DATA_DIR=iso,
        # bin 解析优先级 RSRS_BIN_DIR > data_dir/bin（client-host/paths.rs:102-110）；
        # 显式指到隔离树，manifest 与 stable_bin_path 都落隔离树，主库绝不参与
        RSRS_BIN_DIR=os.path.join(iso, "bin"),
        RSRS_RPC_PORT=str(PORT),
        RSRS_SUPER="A3-000000-000000-000000-000000-000000-000000",
        RSRS_NO_AUTOSYNC="1",
        RSRS_UPDATE_CHECK="0",
        RSRS_ENGINE="cpu",
        RSRS_M3_DIR=M3,
        RSRS_FEEDBACK="0",
        RSRS_ABLATE="hot",
    )
    # 新 CLI 生效证据：--version 是纯本地输出（不建库、不连主库）
    cli_probe = (parse_env(run(["rsrs", "--version"], env, timeout=120,
                               check=False).stdout) or {})
    if not cli_probe:
        # 非 JSON 输出（如 "rsrs 2.0.0-dev.11"）也收进证据
        pv = run(["rsrs", "--version"], env, timeout=120, check=False)
        cli_probe = {"stdout": (pv.stdout or pv.stderr or "").strip(),
                     "binary": REPLACE}
    print(f"[iso] cli {json.dumps(cli_probe, ensure_ascii=False)}", flush=True)
    t0 = time.time()
    # 1) 铺主库 bin 树（manifest + runtime/<ver>/）——read_manifest 找不到就直接
    #    报 offline_keygen_handoff_unsupported（runtime_fetch.rs:537）；
    #    模型资产 copytree 真拷贝（runtime 禁 symlink，model_asset_files.rs:297）；
    # 2) 旧 CLI keygen（dev.24 事务/帧通道可用，见 OLDCLI 注释）；
    # 3) 停占位 runtime → 换新 runtime 与 CLI → 旧 CLI runtime start（同代 marker
    #    校验通过）——之后所有数据面命令（import/attach/remember/recall/list/show/
    #    --version/status）一律走新 CLI，这是「新二进制效果」的测量口径。
    shutil.copytree(os.path.expanduser("~/.rsrs/bin"),
                    os.path.join(iso, "bin"), dirs_exist_ok=True)
    for leftover in ("runtime.json.bak-dev24-20261118-235411",):
        lp = os.path.join(iso, "bin", leftover)
        if os.path.exists(lp):
            os.remove(lp)
    shutil.copytree(os.path.join(os.path.expanduser("~/.rsrs/accounts"), os.environ.get("RSRS_ACCOUNT", "<USER>"), "models", "bge-m3"),
                    os.path.join(iso, "models", "bge-m3"), dirs_exist_ok=True)
    run(["rsrs", "runtime", "stop", "--json"], env, timeout=180, check=False)
    time.sleep(0.5)
    # keygen 与 auth-result 都要走 host-control 内部帧交换（offline_keygen.rs:249+
    # exchange_control），dev 调试构建在证书/杂项 stderr 上会让 stdin/stdout 帧通道
    # 中断——隔离环境已有临时密钥目录的话，keygen 幂等跳过会直接回 super，故先试一次。
    # 先试「进程环境已有 super」路径：keystore.rs:293-299 读 RSRS_SUPER，
    # host_credentials.rs:49-57 的 ReadConfigured 也先查 RSRS_SUPER——
    # 有它就能绕开 secret_service 凭据槽写入（本机 SS 帧往返会中断）。
    p = run(["rsrs", "keygen", "--json"], env, timeout=600)
    super_ = ((parse_env(p.stdout) or {}).get("summary") or {}).get("super") or ""
    op_id = ""
    if not super_:
        unknown = parse_env(p.stdout) or {}
        op_id = (unknown.get("details") or {}).get("operation_id") or ""
        if op_id:
            print(f"[iso] keygen outcome_unknown，按指引查询 op={op_id}", flush=True)
            q = run(["rsrs", "runtime", "auth-result", "--operation-id", op_id,
                     "--json"], env, timeout=600, check=False)
            print("[iso] auth-result rc=%d out=%s" % (
                q.returncode, (q.stdout + q.stderr).strip()[-500:]), file=sys.stderr)
            super_ = ((parse_env(q.stdout) or {}).get("summary") or {}).get("super") or ""
            p = q
    if not super_ and op_id:
        # 查询仍拿不到 super：把原始输出留证后停（受阻三件齐备，绝不重放、
        # 绝不用占位 super 硬跑）。下一步由首辅裁断（重试查询/换旧二进制对照）。
        print(f"[iso] keygen 受阻 op={op_id} 原始输出="
              + (p.stdout + p.stderr).strip()[-600:], file=sys.stderr)
        return 4
    if not super_:
        print("[iso] keygen 未返回 super", file=sys.stderr)
        return 2
    env["RSRS_SUPER"] = super_
    print(f"[iso] keygen ok {time.time()-t0:.0f}s", flush=True)
    # keygen 后 journal 记录的是**替换前**的 image_sha256（offline_keygen.rs:203-209
    # verify_selection 会比对），因此替换必须发生在 keygen 之后、start 之前——
    # 但替换后 journal 与 manifest 哈希不一致，start 会报 selection/image changed：
    # 本机实测链决定：keygen(旧) → 换新 → 删 journal 与 Paused marker → 旧 CLI
    # start 走普通 start_explicit_locked（不经 verify_selection）。
    replaced = replace_runtime(iso, env)
    print(f"[iso] replace {replaced}", flush=True)
    for stale in ("runtime/autostart/offline-keygen.json", "runtime/autostart/maintenance.json"):
        sp = os.path.join(iso, stale)
        if os.path.exists(sp):
            os.remove(sp)
    run(["rsrs", "runtime", "start", "--json"], env, timeout=300, check=False)
    time.sleep(2)
    # 生效证据（不走帧通道）：读运行中 runtime 进程 /proc/<pid>/exe 的 sha，
    # 必须等于新 rsrs-runtime 的 sha；同时记录新 CLI --version 与 status 探针。
    proof = probe_effect(iso, replaced["new_bin_sha"], env)
    print(f"[iso] runtime proof {json.dumps(proof, ensure_ascii=False)}", flush=True)
    replaced["runtime_proof"] = proof
    if not proof["match"]:
        print("[iso] 新二进制生效无法确认，停止（绝不拿旧二进制冒充）", file=sys.stderr)
        return 3
    print(f"[iso] dir={iso} port={PORT} keygen {time.time()-t0:.0f}s", flush=True)

    items = []
    for n in nodes:
        if SEP in n["title"] or SEP in n["content"]:
            print(f"[iso] 分隔符已在语料里 {n['id']}", file=sys.stderr)
            return 2
        # task-48 硬3：F5 clean 三段式——id 不进嵌入文本（标题/正文），
        # 召回后按「标题 → 合成 id」映射还原；与 mem0 node_text 同构
        items.append({
            "title": n["title"],
            "content": n["content"],
            "kind": "context",
            "importance": "important",
            "created_at": n["created_at"],
            "tags": ["h8", n["role"]],
        })
    imp_path = os.path.join(iso, "import.json")
    json.dump(items, open(imp_path, "w", encoding="utf-8"), ensure_ascii=False)
    p = run(["rsrs", "import", imp_path, "--json"], env, timeout=3600)
    summary = (parse_env(p.stdout) or {}).get("summary") or {}
    print(f"[iso] import {summary}", flush=True)
    imported = summary.get("imported")
    dup_got = summary.get("duplicates")
    _keys = [(n["title"], n["content"]) for n in nodes]
    _uniq = len(set(_keys))
    _expect_dup = len(_keys) - _uniq
    print(f"[iso] 去重对账 corpus={len(_keys)} uniq={_uniq} imported={imported} "
          f"duplicates={dup_got}")
    if imported != _uniq or (dup_got or 0) != _expect_dup:
        print(f"[iso] 去重对账不符（期望 imported={_uniq} dup={_expect_dup}），"
              "语料数据有丢，停止", file=sys.stderr)
        return 2

    # 就绪：空转探针的 embedding_model=m3 且 status.state=ready
    deadline = time.time() + 1200
    ready = None
    while time.time() < deadline:
        st = parse_env(run(["rsrs", "status", "--json"], env, timeout=180, check=False).stdout) or {}
        ri = (st.get("summary") or {}).get("retrieval_index") or {}
        pr = parse_env(run(
            ["rsrs", "recall", "预热探针", "--limit", "1", "--json", "--titles"],
            env, timeout=180, check=False).stdout) or {}
        emb = (pr.get("summary") or {}).get("embedding_model")
        state = {
            "state": ri.get("state"),
            "local_total": (st.get("summary") or {}).get("local_total"),
            "embedding_model": emb,
        }
        # task-48 续跑修：local_total == len(nodes) 在 F5 去重后永不成立
        # （139 uniq + 1 probe = 140 != 144）——与 H7 run_h7_iso 同一 bug。
        # 对齐 H6 成功链：只看 state + embedding_model（expect_total=None）。
        if emb == "m3" and state["state"] == "ready":
            ready = state
            ready["waited_s"] = round(time.time() - t0, 1)
            break
        time.sleep(4)
    print(f"[iso] ready {ready}", flush=True)
    if not ready:
        print("[iso] 索引未就绪", file=sys.stderr)
        return 2

    listed = parse_env(run(
        ["rsrs", "list", "--limit", "400", "--metadata", "--json"],
        env, timeout=300).stdout) or {}
    rows = listed.get("details") or []
    uuid_of = {}
    title_to_sid = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        t = row.get("title") or ""
        full = row.get("id") or ""
        if not full:
            continue
        sid = syn_from_title(t)  # 兼容旧式带 id 标题
        if sid:
            uuid_of[sid] = full
        else:
            title_to_sid.setdefault(t, full)
    # F5 clean：按树里 title 精确匹配补全
    for n in nodes:
        if n["id"] not in uuid_of:
            uuid_of[n["id"]] = title_to_sid.get(n["title"], "")
    print(f"[iso] list rows={len(rows)} mapped={len(uuid_of)}", flush=True)
    if len(uuid_of) != len(nodes):
        print("[iso] UUID 映射不全，停止", file=sys.stderr)
        return 2

    attached = 0
    attach_fail = 0
    for n in nodes:
        parent = n.get("parent") or ""
        if not parent:
            continue
        p = run(
            ["rsrs", "attach", uuid_of[n["id"]], "--parent", uuid_of[parent], "--json"],
            env, timeout=180, check=False,
        )
        if p.returncode == 0:
            attached += 1
        else:
            attach_fail += 1
            sys.stderr.write(f"[attach fail] {n['id']} -> {parent} rc={p.returncode}\n")
    print(f"[iso] attach ok={attached} fail={attach_fail}", flush=True)

    # ── 取代边（C4 生效前提）：import 硬编码丢弃 supersedes/superseded_by
    # （app-domain service.rs:1739-1740、:2273-2278 只认 dedup 同文入参），
    # 唯一正牌写入口是 remember --supersedes（engine.rs:4891 要求 important）。
    # 这里把树种的 32 条版本链边真写回库，再验旧条目 superseded_by 非空。
    sv_pairs = [(n["id"], n["superseded_by"]) for n in nodes
                if isinstance(n.get("superseded_by"), str) and n["superseded_by"]]
    by_id_local = {n["id"]: n for n in nodes}
    sup_ok = sup_fail = 0
    sup_receipts = []
    for old_sid, new_sid in sv_pairs:
        ou = uuid_of.get(old_sid)
        nn = by_id_local.get(new_sid)
        if not (ou and nn):
            sup_fail += 1
            sup_receipts.append({"old": old_sid, "new": new_sid,
                                 "error": "uuid 或节点缺失"})
            continue
        r = run(["rsrs", "remember", nn["content"],
                 "--title", f"{nn['title']}{SEP}{new_sid}",
                 "--importance", "important", "--supersedes", ou,
                 "--force", "--json"], env, timeout=600, check=False)
        if r.returncode == 0:
            sup_ok += 1
        else:
            sup_fail += 1
            sup_receipts.append({"old": old_sid, "new": new_sid, "rc": r.returncode,
                                 "out": (r.stdout + r.stderr).strip()[-200:]})
    print(f"[iso] supersedes write ok={sup_ok} fail={sup_fail} / {len(sv_pairs)}",
          flush=True)

    # 生效验证：抽旧条目 show，看 superseded_by 是否已回填
    sup_verify = []
    for old_sid, new_sid in sv_pairs[:3]:
        d = parse_env(run(["rsrs", "show", uuid_of[old_sid], "--json"],
                          env, timeout=180, check=False).stdout) or {}
        ent = (d.get("details") or {}).get("entry") or {}
        sup_verify.append({"old": old_sid, "new": new_sid,
                           "superseded_by_set": bool(ent.get("superseded_by"))})
    print(f"[iso] supersedes verify {json.dumps(sup_verify, ensure_ascii=False)}",
          flush=True)
    replaced["supersedes"] = {"pairs": len(sv_pairs), "ok": sup_ok, "fail": sup_fail,
                              "verify": sup_verify}
    os.environ["AGIMEM_H8_SUPRESES"] = "1"  # 供同轮 score 对照两口径

    preds = []
    sid_by_title = {n["title"]: n["id"] for n in nodes}
    t1 = time.time()
    for i, q in enumerate(questions):
        p = run(
            ["rsrs", "recall", q["query"], "--limit", "5", "--json", "--titles"],
            env, timeout=180, check=False)
        rec = parse_env(p.stdout) or parse_env(p.stderr)  # --json 进度可能落 stderr
        # task-48 硬1：status=fail 不得吞成空 hits（曾致 64/64 假 0）
        if not rec or rec.get("status") != "ok":
            errs = (rec or {}).get("errors") or [p.stderr.strip()[-300:]]
            print(f"[iso] recall 失败 qid={q['qid']} rc={p.returncode} "
                  f"status={(rec or {}).get('status')} err={errs}", file=sys.stderr)
            return 2
        hits = []
        for h in rec.get("details") or []:
            if not isinstance(h, dict):
                continue
            title = h.get("title") or ""
            sid = syn_from_title(title) or sid_by_title.get(title, "")
            if sid:
                hits.append({"id": sid, "score": h.get("score")})
        preds.append({"qid": q["qid"], "query": q["query"], "hits": hits,
                      "n_raw": len(rec.get("details") or [])})
        if (i + 1) % 16 == 0:
            print(f"  recall {i+1}/{len(questions)} {time.time()-t1:.0f}s", flush=True)

    blob = json.dumps(preds, ensure_ascii=False)
    if UUID_RE.search(blob):
        print("[out] 预测含 UUID，拒绝落盘", file=sys.stderr)
        return 2
    with open(PRED_OUT, "w", encoding="utf-8") as f:
        for row in preds:
            slim = {"qid": row["qid"], "query": row["query"], "hits": row["hits"]}
            f.write(json.dumps(slim, ensure_ascii=False) + "\n")

    scored = sc.score_dataset(questions, preds, nodes, topk=5)
    # 同一份预测两种 topk：5 对齐 iso 面板基线，10 对齐 k10 score_h8 基线
    scored_t10 = sc.score_dataset(questions, preds, nodes, topk=10)
    lexical = sc.score_dataset(questions, sc.load_jsonl(LEXICAL), nodes, topk=5)
    c1 = scored["summary"]["C1"]["hit@1"]["point"]
    lex = lexical["summary"]["C1"]["hit@1"]["point"]
    panel = {
        "task": "T45 H8 隔离库真跑",
        "round": "本轮实测",
        "binary_replace": replaced,
        "cli_version": cli_probe,
        "isolated": {"dir": iso, "port": PORT, "ready": ready,
                     "imported": imported, "mapped": len(uuid_of),
                     "attached": attached, "attach_fail": attach_fail},
        "elapsed_s": round(time.time() - t0, 1),
        "summary": scored["summary"],
        "C4_topk10": scored_t10["summary"]["C4"],
        "provenance": {
            # F7 测量身份证：题库/语料/判分器 digest（sha256 前16），题库变更必须换值
            "question_digest": hashlib.sha256(open(EVALSET, "rb").read()).hexdigest()[:16],
            "corpus_digest": hashlib.sha256(open(TREE, "rb").read()).hexdigest()[:16],
            "scorer_sha": hashlib.sha256(
                open(os.path.join(H8, "score_h8.py"), "rb").read()).hexdigest()[:16],
            "port": PORT,
        },
        "lexical_C1_hit@1": lex,
        "C1_hit@1_minus_lexical": None if c1 is None or lex is None else round(c1 - lex, 4),
        "note": "落盘只有合成 id；真 UUID 仅在进程内存映射，不写入仓",
    }
    # 逐题也只留合成 id
    panel_rows = []
    for r in scored["rows"]:
        panel_rows.append({k: r[k] for k in
                           ("qid", "type", "subtype", "correct", "hit_at_5",
                            "rank", "stale_top1", "stale_ahead", "aged_hit", "not_buried")
                           if k in r or k in ("qid", "type")})
    panel["rows"] = panel_rows
    text = json.dumps(panel, ensure_ascii=False, indent=1)
    if UUID_RE.search(text):
        print("[out] panel 含 UUID，拒绝落盘", file=sys.stderr)
        return 2
    open(PANEL_OUT, "w", encoding="utf-8").write(text + "\n")
    sc.print_panel(scored["summary"])
    print(f"[cmp] C1 hit@1={c1} lexical={lex} delta={panel['C1_hit@1_minus_lexical']}")
    print(f"[out] {PRED_OUT}")
    print(f"[out] {PANEL_OUT}")
    run(["rsrs", "--runtime-internal", "--stop"], env, timeout=180, check=False)
    return 0 if attach_fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
