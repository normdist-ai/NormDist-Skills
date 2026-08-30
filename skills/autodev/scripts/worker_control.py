#!/usr/bin/env python3
"""worker_control.py - IDE worker 的进程注册与优雅停止。

设计目标（张老师 2026-08-29 要求）：停止一个正在执行的任务必须像人工按
stop 按钮一样优雅 —— 先给 worker 收尾的机会，而不是直接 kill -9。

原背景：2026-08-29 T-1070 被 `pkill -9` 硬杀，opencode 在写文件瞬间被打断，
留下 148 行未提交的半成品（13 个文件）。此后停止一律走本模块的阶梯信号。

两条通用原语：
    1. register()  运行中的 worker 上报自己的进程组，外部即可定位
    2. stop()      对 pidfile 做 SIGINT -> SIGTERM -> SIGKILL 阶梯停止

约定路径（$HERMES_HOME 未设则回退 ~/.hermes）：
    pidfile    $AUTODEV_HOME/pids/{worker}-{project}-{task_id}.json
    停止标志   $AUTODEV_HOME/stop/{worker}-{project}-{task_id}
"""
from __future__ import annotations

import json
import os
import signal
import time
from pathlib import Path

HERMES_HOME = Path(os.environ.get("HERMES_HOME", str(Path.home() / ".hermes")))
AUTODEV_HOME = HERMES_HOME / ".autodev"
PID_DIR = AUTODEV_HOME / "pids"
STOP_DIR = AUTODEV_HOME / "stop"

# 信号阶梯：先 SIGINT（等价 Ctrl+C / stop 按钮，给 worker 收尾机会），
# 仍不退则 SIGTERM，最后才 SIGKILL。
SIGINT_GRACE = 15.0
SIGTERM_GRACE = 10.0
POLL_INTERVAL = 0.5


# ── 路径 ────────────────────────────────────────────────────────
def pid_path(worker: str, project: str, task_id: str) -> Path:
    return PID_DIR / f"{worker}-{project}-{task_id}.json"


def stop_flag_path(worker: str, project: str, task_id: str) -> Path:
    return STOP_DIR / f"{worker}-{project}-{task_id}"


# ── 进程探活 / 信号 ──────────────────────────────────────────────
def alive(pid: int) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except (ProcessLookupError, PermissionError, ValueError):
        return False


def killpg(pgroup: int, sig: int) -> bool:
    """对进程组发信号。进程组必须用 os.setsid/start_new_session 独立出来，
    否则信号会误伤父进程链。返回 True 表示信号已送达。"""
    try:
        os.killpg(int(pgroup), sig)
        return True
    except (ProcessLookupError, PermissionError, OverflowError, OSError, ValueError):
        return False


def _wait_gone(pid: int, seconds: float) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if not alive(pid):
            return True
        time.sleep(min(0.3, max(0.05, deadline - time.time())))
    return not alive(pid)


# ── pidfile 注册 ────────────────────────────────────────────────
def register(worker: str, project: str, task_id: str, pid: int,
             extra: dict | None = None) -> Path:
    """运行中的 worker 上报自身进程组信息。失败静默（注册是旁路，不该阻断主流程）。"""
    p = pid_path(worker, project, task_id)
    try:
        PID_DIR.mkdir(parents=True, exist_ok=True)
        payload = {
            "worker": worker, "project": project, "task_id": task_id,
            "pid": int(pid), "pgroup": int(pid),
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        if extra:
            for k, v in extra.items():
                payload[k] = v
        p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except (OSError, ValueError, TypeError):
        pass
    return p


def unregister(worker: str, project: str, task_id: str) -> None:
    try:
        pid_path(worker, project, task_id).unlink()
    except OSError:
        pass


def read_pidfile(worker: str, project: str, task_id: str) -> dict | None:
    try:
        return json.loads(pid_path(worker, project, task_id).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _pid_of(worker: str, project: str, task_id: str) -> int:
    info = read_pidfile(worker, project, task_id)
    try:
        return int((info or {}).get("pid") or -1)
    except (TypeError, ValueError):
        return -1


# ── 停止标志（协作式：worker 自己看到标志后优雅退出）────────────
def raise_stop_flag(worker: str, project: str, task_id: str,
                    reason: str = "manual stop") -> bool:
    try:
        STOP_DIR.mkdir(parents=True, exist_ok=True)
        stop_flag_path(worker, project, task_id).write_text(
            f"{reason}\n{time.strftime('%F %T')}\n", encoding="utf-8")
        return True
    except OSError:
        return False


def consume_stop_flag(worker: str, project: str, task_id: str) -> str:
    """运行中的轮询循环调用：有标志则读走并删除，返回标志内容；无则返回 ''。"""
    p = stop_flag_path(worker, project, task_id)
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
        p.unlink()
        return text.strip()
    except OSError:
        return ""


def stop_flag_pending(worker: str, project: str, task_id: str) -> bool:
    return stop_flag_path(worker, project, task_id).exists()


# ── 阶梯停止 ────────────────────────────────────────────────────
def stop(worker: str, project: str, task_id: str, reason: str = "",
         sigint_grace: float = SIGINT_GRACE,
         sigterm_grace: float = SIGTERM_GRACE) -> dict:
    """对 pidfile 记录的进程组做 SIGINT -> SIGTERM -> SIGKILL 阶梯停止。

    返回 {stopped, signal, pid, pgroup, model, elapsed, reason}
    """
    info = read_pidfile(worker, project, task_id)
    if not info:
        return {"stopped": False, "pid": None, "signal": None,
                "reason": "pidfile 不存在（worker 未在运行或从未注册）", "elapsed": 0.0}

    try:
        pid = int(info.get("pid") or 0)
        pgroup = int(info.get("pgroup") or pid)
    except (TypeError, ValueError):
        return {"stopped": False, "pid": None, "signal": None,
                "reason": f"pidfile 格式错误: {info!r}", "elapsed": 0.0}

    res: dict = {"pid": pid, "pgroup": pgroup, "model": info.get("model"),
                 "signal": None, "elapsed": 0.0, "reason": reason}
    t0 = time.time()

    if not alive(pid):
        res.update(stopped=True, signal="already-exit")
        unregister(worker, project, task_id)
        return res

    # 阶梯 1：SIGINT —— 等价人工 stop 按钮 / Ctrl+C
    res["signal"] = "SIGINT"
    if not (killpg(pgroup, signal.SIGINT) and _wait_gone(pid, sigint_grace)):
        # 阶梯 2：SIGTERM
        res["signal"] = "SIGTERM"
        if not (killpg(pgroup, signal.SIGTERM) and _wait_gone(pid, sigterm_grace)):
            # 阶梯 3：SIGKILL —— 最后手段
            res["signal"] = "SIGKILL"
            killpg(pgroup, signal.SIGKILL)
            time.sleep(1.0)

    res["stopped"] = not alive(pid)
    res["elapsed"] = round(time.time() - t0, 1)
    if res["stopped"]:
        unregister(worker, project, task_id)
    return res


def stop_by_flag(worker: str, project: str, task_id: str, reason: str = "",
                 poll_timeout: float = 60.0) -> dict:
    """优先协作式：写停止标志让 worker 自己优雅退出；超期未退再用阶梯信号兜底。"""
    t0 = time.time()
    if raise_stop_flag(worker, project, task_id, reason):
        deadline = t0 + poll_timeout
        while time.time() < deadline:
            if not alive(_pid_of(worker, project, task_id)):
                return {"stopped": True, "signal": "stop_flag",
                        "pid": _pid_of(worker, project, task_id),
                        "elapsed": round(time.time() - t0, 1), "reason": reason}
            time.sleep(1.0)
    return stop(worker, project, task_id, reason=reason or "stop_flag_timeout")


# ── 查询 ────────────────────────────────────────────────────────
def list_running() -> list[dict]:
    """列出所有 pidfile（含已死的，用 alive 字段区分），供查看/批量停止用。"""
    out: list[dict] = []
    try:
        for f in sorted(PID_DIR.glob("*.json")):
            try:
                info = json.loads(f.read_text(encoding="utf-8"))
                pid = int(info.get("pid") or -1)
                info["pidfile"] = str(f)
                info["alive"] = alive(pid)
                info["pid"] = pid
                out.append(info)
            except (OSError, json.JSONDecodeError, ValueError, TypeError):
                continue
    except OSError:
        pass
    return out
