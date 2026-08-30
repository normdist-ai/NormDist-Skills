#!/usr/bin/env python3
"""execute.py — AutoDev 统一任务执行器（唯一入口）。

张老师 2026-08-26 定规矩：无论自动（心跳）还是手动（PM），任务处理只走本执行器。
执行器固定编排：先启动监控（monitor.py，卡片快照+收尾体检+纠偏），再调派发
（dispatch.py，任务池管理）。任何直接调用 dispatch.py 的路径都是违规。

2026-08-27 12:35 定（张老师）：monitor daemon 独立运作——不由 execute 拉起、
不看 autodev_active 旗子。技能调用时由 SKILL.md 入口跑 `monitor.py ensure`
幂等拉起；daemon 自主感知（dispatch 在跑/有 in_progress 卡 = active）。
execute.py 回归纯编排：红灯互锁检查 → monitor run 体检 → dispatch 派发。

用法（参数与 dispatch.py 完全一致，透传）：
    python3 execute.py --project fallback                          # 全自动：池中所有 pending
    python3 execute.py --project fallback --task-id T-1011         # 单任务：自动选有空位 Worker
    python3 execute.py --project fallback --task-id T-1011 --worker pi-agent
    python3 execute.py --project fallback --worker opencode        # 指定 Worker FIFO 补位
    python3 execute.py --project fallback --pool                   # 任务池视图（透传）

退出码 = dispatch.py 的退出码（0 成功 / 1 失败 / 3 红灯互锁拒绝）。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).parent
MONITOR = SCRIPTS_DIR / "monitor.py"
DISPATCH = SCRIPTS_DIR / "dispatch.py"

# dispatch.py 自身参数之外的扩展参数（本执行器私有）
OWN_ARGS = {"--pool"}


def _red_lock_check(project: str) -> int | None:
    """红灯互锁检查：有锁拒绝派发（rc=3），无锁返回 None 放行。"""
    try:
        sys.path.insert(0, str(SCRIPTS_DIR))
        from monitor import red_locked
        lock = red_locked()
        if lock:
            print(f"[executor] 🔒 红灯互锁生效({lock.get('ts','')})，拒绝派发。"
                  f"原因: {lock.get('reason','')[:150]}", file=sys.stderr)
            print(f"[executor] 复位方式: 确认根因修复后执行 "
                  f"python3 monitor.py unlock --project {project}", file=sys.stderr)
            return 3
    except Exception as e:
        print(f"[executor] 互锁检查异常(放行): {e}", file=sys.stderr)
    return None


def main() -> int:
    argv = sys.argv[1:]
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        print("dispatch.py 原生参数请执行: python3 dispatch.py --help")
        return 0

    # 从透传参数里提取 --project 给 monitor，其余原样转给 dispatch.py
    project = ""
    rest = []
    it = iter(argv)
    for a in it:
        if a == "--project":
            project = next(it, "")
        elif a.startswith("--project="):
            project = a.split("=", 1)[1]
        else:
            rest.append(a)

    if not project:
        print("[executor] 错误：--project 必填（监控需要项目名）", file=sys.stderr)
        return 1

    # 红灯互锁（P0-1）：锁未复位直接拒绝，防"自愈"复活产线
    rc = _red_lock_check(project)
    if rc is not None:
        return rc

    # PM 活跃锁（2026-08-29）：手动单任务模式上锁，心跳派发看到锁即避让。
    # 全自动模式（无 --task-id）本身就是心跳路径，不上锁。
    is_manual = any(a in ("--task-id",) or a.startswith("--task-id=") for a in argv)
    pm_release = None
    if is_manual:
        task_id = ""
        for i, a in enumerate(argv):
            if a == "--task-id" and i + 1 < len(argv):
                task_id = argv[i + 1]
            elif a.startswith("--task-id="):
                task_id = a.split("=", 1)[1]
        try:
            sys.path.insert(0, str(SCRIPTS_DIR))
            from monitor import pm_acquire_lock, pm_release_lock
            pm_acquire_lock(task_id=task_id)
            pm_release = pm_release_lock
            print(f"[executor] 🔒 PM 活跃锁已上(任务 {task_id or '?'})，心跳派发将避让", file=sys.stderr)
        except Exception as e:
            print(f"[executor] ⚠️ PM 锁写入异常(继续): {e}", file=sys.stderr)

    # 编排：monitor.py run --project X [--remediate] -- dispatch.py <args...>
    # ── 相互拉起（张老师 2026-08-29 指示）────────────────────────────────────
    # 根因：daemon"3轮守夜无工作即退出"，退出后无人复活——08:36 退出后 6h 盲区，
    # T-1080~T-1083 的异常全靠临时 monitor。OPT-012 的 preflight 只在临时 run
    # 里生效，run 结束 daemon 依旧不在。
    # 修复：execute.py 每次启动前幂等 ensure daemon（在跑=no-op，死了=拉起）。
    try:
        sys.path.insert(0, str(SCRIPTS_DIR))
        from monitor import daemon_running, DAEMON_HEARTBEAT_TIMEOUT, daemon_heartbeat_age
        hb_age = daemon_heartbeat_age()
        daemon_alive = daemon_running() and hb_age is not None and hb_age < DAEMON_HEARTBEAT_TIMEOUT
        if not daemon_alive:
            print(f"[executor] ⚠️ monitor daemon 不健康(alive={daemon_running()}, "
                  f"hb_age={hb_age})，自动拉起", file=sys.stderr)
            r = subprocess.run(
                [sys.executable, str(MONITOR), "ensure", "--project", project],
                capture_output=True, text=True, timeout=60)
            print(f"[executor] ensure 结果: {r.stdout.strip() or r.stderr.strip()}",
                  file=sys.stderr)
    except Exception as e:
        print(f"[executor] ⚠️ daemon 预检异常(继续派发): {e}", file=sys.stderr)

    cmd = [sys.executable, str(MONITOR), "run", "--project", project, "--remediate", "--",
           sys.executable, str(DISPATCH)] + argv
    print(f"[executor] 先监控后派发: monitor.py run --project {project} --remediate "
          f"-- dispatch.py {' '.join(argv)}", file=sys.stderr)
    # P0-D (2026-08-29 21:05 事故): 整条执行链 setsid 脱离当前会话。
    # 根因: 手动派发时 execute.py 挂在 agent/gateway 进程组下, gateway
    # 重启 → SIGTERM 扫全组 → dispatch/opencode 全灭 → 任务被记 failed
    # (实为外因) → 心跳重派又撞死循环计数 → 红灯停线。今日 15:27/20:24
    # 两次停线同源。心跳路径已有 start_new_session(P2-2), 手动路径漏了。
    try:
        return subprocess.call(cmd, start_new_session=True)
    except KeyboardInterrupt:
        return 130
    finally:
        if pm_release is not None:
            try:
                pm_release()
                print("[executor] 🔓 PM 活跃锁已清", file=sys.stderr)
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(main())
