#!/usr/bin/env python3
"""worker_talk.py - 与 IDE worker 对话的统一入口（stop / send / revert / revert-status）。

背景（张老师 2026-08-29 08:10 起）：
  「任务执行到一半，不应该粗暴地停止，而是要求 IDE 退回原样。」
  2026-08-29 T-1070 被 pkill -9 硬杀，opencode 写文件瞬间被打断，
  留下 148 行未提交半成品（13 个文件）——这是要消灭的事故类型。

合并自：
  · answer.py   —— 已验证的续会话内核 `opencode run --session <id>`（detect/answer/check）
  · opencode_send.py —— 发送编码指令的能力（原脚本是 Windows opencode.cmd 版，Linux 不可用）
  本脚本只保留续会话内核 + 发送能力，answer.py 保持原状不破坏。

四条子命令：
  send    向在跑的 session 追加一条消息（不中断进程）
  revert  ★ 优雅停止 + 退回原样：SIGINT 让 IDE 退出 -> 若 IDE 未 commit，
          git 回退到派发基线（干净，像没派过这个任务）
  revert-status  只报告当前是否偏离基线，不动手
  snapshot  记录当前 git 状态到 <task>.pre-revert.json，供事后审计

回退语义（三层判定，绝不误伤已交付成果）：
  1. IDE 已 commit（HEAD 前进）  -> 交付了，不动 git，只停进程
  2. 无变更                      -> 干净，只停进程
  3. 有变更但未 commit           -> SIGINT 停 -> 若 IDE 不收尾则机械 git reset
基线来源：<repo>/.autodev/tasks/<task>.git-baseline（dispatch.py 派发时写入）
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from log import info, warn  # noqa: WPS433
from worker_control import (consume_stop_flag, read_pidfile, raise_stop_flag,
                            stop, stop_flag_pending, unregister)  # noqa: WPS433

OPENCODE_CLI = "/home/tony/.local/bin/opencode"
DEFAULT_MODEL_CHAIN = [
    "opencode/hy3-free",
    "opencode/mimo-v2.5-free",
    "opencode/nemotron-3-ultra-free",
]

# SIGINT 后等 IDE 自行收尾的时间（给 opencode 写完文件的机会）
IDE_EXIT_GRACE = 30.0
# 机械回退前的宽限：IDE 收到 SIGINT 后仍可能有残留写入
RESET_SETTLE = 2.0


# ── 基线 / git 状态 ─────────────────────────────────────────────
def baseline_file(repo: str, task_id: str) -> Path:
    return Path(repo) / ".autodev" / "tasks" / f"{task_id}.git-baseline"


def baseline_head(repo: str, task_id: str) -> str | None:
    """读派发基线（首行 = 派发前 HEAD）。无基线返回 None。"""
    p = baseline_file(repo, task_id)
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
        h = lines[0].strip() if lines else ""
        return h or None
    except OSError:
        return None


def git(repo: str, *args: str, timeout: int = 20) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=repo,
                          capture_output=True, text=True, timeout=timeout)


def git_status(repo: str) -> dict:
    """当前工作区状态：是否偏离 HEAD、已提交前进、有无未追踪文件。"""
    st = git(repo, "status", "--porcelain")
    cur = git(repo, "rev-parse", "HEAD").stdout.strip() or None
    base = baseline_head(repo, "")  # 占位，调用方传具体 task_id
    rows = st.stdout.splitlines()
    changed = [r for r in rows if not r.startswith("??")]
    untracked = [r for r in rows if r.startswith("??")]
    return {
        "head": cur,
        "changed_files": len(changed),
        "untracked_files": len(untracked),
        "changed_paths": [r[3:] for r in changed],
        "untracked_paths": [r[3:] for r in untracked],
        "clean": len(rows) == 0,
        "_unused_base": base,
    }


def deliverable_status(repo: str, task_id: str) -> dict:
    """三层判定：IDE 是否已 commit 交付。决定 stop 后 git 该不该动。"""
    base = baseline_head(repo, task_id)
    cur = git(repo, "rev-parse", "HEAD").stdout.strip() or None
    st = git(repo, "status", "--porcelain")
    rows = st.stdout.splitlines()
    changed = [r for r in rows if not r.startswith("??")]
    untracked = [r for r in rows if r.startswith("??")]

    if not base:
        return {"base": None, "committed": False, "dirty": bool(rows),
                "verdict": "no-baseline",
                "detail": "无派发基线，无法判断是否交付"}
    if cur and cur != base:
        return {"base": base, "committed": True, "dirty": bool(rows),
                "verdict": "delivered",
                "detail": f"HEAD 已从 {base[:8]} 前进到 {cur[:8]}（IDE 已 commit）"}
    return {"base": base, "committed": False, "dirty": bool(changed),
            "untracked": bool(untracked),
            "verdict": "dirty-uncommitted" if changed else "clean",
            "detail": (f"{len(changed)} 个文件有变更但未 commit" if changed
                       else "工作区干净（IDE 未动过）")}


# ── 对话通道（answer.py 的内核）────────────────────────────────
def send(session_id: str, message: str, repo: str,
         model: str = "", timeout: int = 900,
         project: str = "", task_id: str = "") -> dict:
    """向已有 session 追加消息（续会话，不新建）。同步等结果。

    session_id 为空时 opencode 会新建 session——对话脚本不应这么做，
    所以显式拒绝空 session，避免悄悄开一条平行会话。
    """
    if not session_id:
        return {"ok": False, "error": "缺少 session_id，无法续会话"}
    cmd = [OPENCODE_CLI, "run", "--session", session_id,
           "--format", "json", "--auto", message]
    if model:
        cmd += ["--model", model]
    if repo:
        cmd += ["--dir", repo]
    if project and task_id:
        info(project, task_id, f"[TALK] 发送对话到 session={session_id} "
                               f"({len(message)}字)")
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=timeout, start_new_session=True)
        output = (r.stdout or "") + (r.stderr or "")
        ok = r.returncode == 0
        if project and task_id:
            info(project, task_id,
                 f"[TALK] session={session_id} exit={r.returncode} "
                 f"elapsed={time.time() % 1e9:.0f}s")
        return {"ok": ok, "session_id": session_id,
                "exit_code": r.returncode, "output": output[:4000]}
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or b"")
        out = out.decode(errors="replace") if isinstance(out, bytes) else out
        err = (e.stderr or b"")
        err = err.decode(errors="replace") if isinstance(err, bytes) else err
        return {"ok": False, "session_id": session_id, "timedout": True,
                "output": (out + err)[:4000]}
    except FileNotFoundError:
        return {"ok": False, "error": f"opencode 不存在: {OPENCODE_CLI}"}


def _session_id_of(worker: str, project: str, task_id: str) -> str:
    """从 pidfile / 心跳里找 session_id。"""
    pf = read_pidfile(worker, project, task_id)
    sid = (pf or {}).get("session_id", "")
    if sid:
        return sid
    try:
        from activity import read_activity
        for hb in reversed(read_activity(project, task_id)):
            d = hb.get("detail", "")
            if isinstance(d, str) and d.startswith("ses_"):
                return d
    except (ImportError, Exception):
        pass
    return ""


# ── 核心：优雅停止 + 退回原样 ───────────────────────────────────
def revert(worker: str, project: str, task_id: str, repo: str,
           reason: str = "", auto_reset: bool = True,
           model: str = "",
           reset_to_baseline: bool = True,
           purge_untracked: bool = False) -> dict:
    """优雅停止并让 IDE 退回原样。

    流程：
      1. 记录快照（pre-revert.json，可审计）
      2. 写停止标志 + SIGINT 停进程（让 IDE 有机会自己收尾）
      3. 判定交付状态：
         - delivered   -> 只停进程，git 不动（成果已 commit）
         - dirty-uncommitted + auto_reset -> git reset 到基线
         - clean / no-baseline -> 只停进程
      4. 回报最终状态
    """
    t0 = time.time()
    res: dict = {"worker": worker, "project": project, "task_id": task_id,
                 "repo": repo, "reason": reason}

    # 1. 快照（回退前留证据，出事可查）
    try:
        snap = deliverable_status(repo, task_id)
        st = git_status(repo)
        snap.update(st)
        snap.pop("_unused_base", None)
        snap["stopped_at"] = time.strftime("%F %T")
        snap["stop_reason"] = reason
        snap_path = baseline_file(repo, task_id).with_suffix(".pre-revert.json")
        snap_path.write_text(json.dumps(snap, ensure_ascii=False, indent=2),
                             encoding="utf-8")
        res["snapshot"] = str(snap_path)
    except (OSError, subprocess.SubprocessError) as e:
        res["snapshot_error"] = str(e)

    # 2. 优雅停止（SIGINT -> SIGTERM -> SIGKILL 阶梯）
    raise_stop_flag(worker, project, task_id, reason or "revert")
    info(project, task_id, f"[REVERT] 优雅停止 worker={worker} "
                           f"(reason={reason or 'manual'})")
    stopped = stop(worker, project, task_id,
                   reason=reason or "revert", sigint_grace=IDE_EXIT_GRACE)
    res["stop"] = stopped
    if project and task_id:
        (warn if not stopped.get("stopped") else info)(
            project, task_id,
            f"[REVERT] 停止结果 signal={stopped.get('signal')} "
            f"stopped={stopped.get('stopped')} elapsed={stopped.get('elapsed')}s")

    # 3. 交付状态判定
    try:
        ds = deliverable_status(repo, task_id)
        res["deliverable"] = ds
    except (OSError, subprocess.SubprocessError) as e:
        res["deliverable_error"] = str(e)
        return res

    verdict = ds.get("verdict")
    res["verdict"] = verdict

    if verdict == "delivered":
        res["reset"] = {"done": False, "why": "IDE 已 commit 交付，git 不动"}
        info(project, task_id,
             f"[REVERT] 已交付（{ds.get('detail')}），保留成果不回退")
        return res
    if verdict in ("clean", "no-baseline") or not auto_reset:
        res["reset"] = {"done": False, "why": f"工作区无未提交变更（{verdict}）"
                                              if verdict != "no-baseline"
                                              else "无派发基线，跳过回退"}
        return res

    # 4. 机械回退：脏文件未 commit -> 回退到派发基线
    if reset_to_baseline:
        res["reset"] = _git_reset_to(repo, task_id, reason,
                                      purge_untracked=purge_untracked)
    else:
        res["reset"] = {"done": False, "why": "auto_reset=False，未回退"}

    res["elapsed"] = round(time.time() - t0, 1)
    if project and task_id:
        info(project, task_id,
             f"[REVERT] 完成 verdict={verdict} "
             f"reset={res['reset'].get('done')} elapsed={res['elapsed']}s")
    return res


def _git_reset_to(repo: str, task_id: str, reason: str,
                  purge_untracked: bool = False) -> dict:
    """机械回退：git reset --hard 到派发基线。

    默认不动未追踪文件（git reset --hard 管不到它们）——IDE 新建的测试文件、
    .autodev/ 元数据都不是"半成品垃圾"，误删比留着的代价大。要连未追踪一起
    清，必须显式传 purge_untracked=True。
    """
    base = baseline_head(repo, task_id)
    if not base:
        return {"done": False, "why": "无派发基线，无法确定回退目标"}
    try:
        # 先算出"基线里没有的未追踪文件"（基线内已有的 ?? 是本次任务新增的）
        base_ls = git(repo, "ls-tree", "-r", "--name-only", base).stdout.splitlines()
        untracked = [r[3:] for r in git(repo, "status", "--porcelain").stdout
                     .splitlines() if r.startswith("??")]
        new_untracked = [u for u in untracked if u.rstrip("/") not in base_ls]
        time.sleep(RESET_SETTLE)  # 等 IDE 残留写入落定

        r = git(repo, "reset", "--hard", base, timeout=60)
        if r.returncode != 0:
            return {"done": False, "why": f"git reset 失败: {r.stderr[:300]}",
                    "untracked_kept": untracked}

        if purge_untracked:
            # 显式 opt-in：删基线里没有的未追踪文件。排除 .autodev/ 元数据目录。
            def _norm(u: str) -> str:
                # "./x" -> "x"; lstrip("./") 是字符集剥离,会把 ".autodev" 错变 "autodev"
                u = u[2:] if u.startswith("./") else u
                return u.rstrip("/")
            to_clean = [u for u in new_untracked
                        if _norm(u) != ".autodev"
                        and not _norm(u).startswith(".autodev/")]
            if to_clean:
                rc = git(repo, "clean", "-fd", "--", *to_clean, timeout=60)
                return {"done": True, "base": base,
                        "why": f"已回退到基线 {base[:8]} 并清理 {len(to_clean)} 个新增未追踪文件",
                        "purged": to_clean,
                        "clean_rc": rc.returncode,
                        "remaining_changes": len(git(repo, "status", "--porcelain").stdout.splitlines()),
                        "output": (r.stdout + rc.stdout)[:500]}

        after = git(repo, "status", "--porcelain").stdout.splitlines()
        return {"done": True, "base": base,
                "why": f"已回退到派发基线 {base[:8]}（丢弃 {reason or '半成品'}）",
                "untracked_kept": untracked,
                "why_kept": "未追踪文件默认保留（git reset 管不到）；要清除传 purge_untracked",
                "new_untracked": new_untracked,
                "remaining_changes": len(after),
                "output": r.stdout[:500]}
    except subprocess.SubprocessError as e:
        return {"done": False, "why": f"git reset 异常: {e}"}


def revert_status(worker: str, project: str, task_id: str, repo: str) -> dict:
    """只报告，不动手。"""
    pf = read_pidfile(worker, project, task_id)
    ds = deliverable_status(repo, task_id)
    try:
        st = git_status(repo)
    except subprocess.SubprocessError as e:
        st = {"error": str(e)}
    return {"task_id": task_id,
            "running": bool(pf and pf.get("pid")),
            "pid": (pf or {}).get("pid"),
            "model": (pf or {}).get("model"),
            "stop_flag_pending": stop_flag_pending(worker, project, task_id),
            "deliverable": ds,
            "git": st}


# ── CLI ──────────────────────────────────────────────────────────
def main() -> int:
    ap = argparse.ArgumentParser(
        description="与 IDE worker 对话：发送消息 / 优雅停止并退回原样")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_send = sub.add_parser("send", help="向已有 session 追加消息")
    p_send.add_argument("--session", required=True, help="opencode session id (ses_...)")
    p_send.add_argument("message", help="要发送的消息")
    p_send.add_argument("--repo", default="", help="仓库目录（--dir）")
    p_send.add_argument("--model", default="", help="指定模型（默认 hy3-free 链）")
    p_send.add_argument("--timeout", type=int, default=900)
    p_send.add_argument("--project", default="")
    p_send.add_argument("--task-id", default="")

    p_rev = sub.add_parser("revert",
                           help="★ 优雅停止 + 退回原样（不粗暴 kill）")
    p_rev.add_argument("--worker", default="opencode")
    p_rev.add_argument("--project", required=True)
    p_rev.add_argument("--task-id", required=True)
    p_rev.add_argument("--repo", required=True)
    p_rev.add_argument("--reason", default="manual revert")
    p_rev.add_argument("--no-reset", action="store_true",
                       help="只停进程，不回退 git")

    p_st = sub.add_parser("revert-status", help="报告是否偏离基线（不动手）")
    p_st.add_argument("--worker", default="opencode")
    p_st.add_argument("--project", required=True)
    p_st.add_argument("--task-id", required=True)
    p_st.add_argument("--repo", required=True)

    p_sn = sub.add_parser("snapshot", help="记录当前 git 状态快照")
    p_sn.add_argument("--project", required=True)
    p_sn.add_argument("--task-id", required=True)
    p_sn.add_argument("--repo", required=True)

    a = ap.parse_args()

    if a.cmd == "send":
        r = send(a.session, a.message, a.repo, model=a.model,
                 timeout=a.timeout, project=a.project, task_id=a.task_id)
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0 if r.get("ok") else 1

    if a.cmd == "revert":
        r = revert(a.worker, a.project, a.task_id, a.repo,
                   reason=a.reason, auto_reset=not a.no_reset)
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0 if r.get("stop", {}).get("stopped") else 1

    if a.cmd == "revert-status":
        r = revert_status(a.worker, a.project, a.task_id, a.repo)
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0

    if a.cmd == "snapshot":
        ds = deliverable_status(a.repo, a.task_id)
        st = git_status(a.repo)
        st.pop("_unused_base", None)
        print(json.dumps({"deliverable": ds, "git": st},
                         ensure_ascii=False, indent=2))
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
