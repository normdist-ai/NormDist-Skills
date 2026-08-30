#!/usr/bin/env python3
"""dispatch_opencode.py - OpenCode IDE 的指令分派器。

职责：读取结构化 payload (JSON)，转成 opencode CLI 能识别的指令，执行，返回结果。

输出 (JSON 到 stdout): {"exit_code": 0, "output": "...", "timedout": false}
"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parent.parent))
import activity
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from log import info, warn  # 主日志: session 生命周期可 grep
from worker_control import (consume_stop_flag, register, stop_flag_pending,
                            unregister)  # 优雅停止：pidfile + 停止标志

import re as _re

OPENCODE_CLI = "/home/tony/.local/bin/opencode"
LOG_FILE = str(Path.home() / ".local/share/opencode/log/opencode.log")

# 模型优先级链（dispatch.py 的 OPENCODE_MODEL_CHAIN 同步）
MODEL_CHAIN = [
    "opencode/hy3-free",
    "opencode/mimo-v2.5-free",
    "opencode/nemotron-3-ultra-free",
]

# 触发回退的输出特征（免费模型配额/证书/上游故障）
_FAILOVER_MARKERS = (
    "unknown certificate verification error",
    "has no provider supported",
    "rate limit",
    "quota",
    "429",
)


def build_instruction(payload: dict) -> str:
    steps = payload.get("steps", [])
    step_text = ""
    for s in steps:
        if s.get("enabled"):
            step_text += (
                f"  - [{s.get('id')}] {s.get('label', '')}：{s.get('description', '')}\n"
                f"    commit={s.get('commit', False)} test={s.get('test', False)} "
                f"update_task_card={s.get('update_task_card', False)}\n"
            )
    return (
        f"任务编号: {payload['task_id']}\n"
        f"任务名称: {payload.get('task_title', '')}\n"
        f"仓库路径: {payload['repo']}\n\n"
        f"任务卡片: {payload['task_card']}\n\n"
        f"请执行以下步骤：\n"
        f"1. 读取任务卡片：{payload['task_card']}\n"
        f"2. 参照任务描述和验收标准，在仓库目录 {payload['repo']} 下完成开发\n"
        f"3. 完成后 git add + git commit\n"
        f"4. 写测试：为变更的代码写对应单元测试，运行测试，把结果写入任务卡片「测试报告」\n"
        f"5. 更新任务卡片「执行结果」区域（执行状态=completed，填写 Worker/完成时间/摘要/产物文件）\n"
        f"6. 勾选「链路状态 Checklist」②③⑤\n"
        f"7. 如果无法完成，把 `执行状态` 改为 `failed`，在 `备注` 中说明原因\n\n"
        f"步骤详情：\n{step_text}"
    )


def get_log_mtime() -> float | None:
    if not Path(LOG_FILE).exists():
        return None
    try:
        return Path(LOG_FILE).stat().st_mtime
    except OSError:
        return None


def _decode(s) -> str:
    if s is None:
        return ""
    return s.decode(errors="replace") if isinstance(s, bytes) else s


def _should_failover(output: str) -> bool:
    low = output.lower()
    return any(m in low for m in _FAILOVER_MARKERS)


def _is_stream_interrupted(output: str) -> bool:
    """P0-A (2026-08-29 19:21 复盘): 检测 opencode JSON 事件流中断。

    今日 12 次 rc=1 失败中 9 次是这种: opencode 中途崩/断流，最后一条
    输出停在 step_start/error 事件 JSON 上，不是任务真失败。
    特征: 输出以未完成的 JSON 事件行结尾，无任何完成标记。
    """
    if not output:
        return False
    lines = [ln for ln in output.strip().splitlines() if ln.strip()]
    if not lines:
        return False
    tail = lines[-1].strip()
    # 结尾是 JSON 事件开头但不是完整消息输出 —— 流被掐断
    if tail.startswith('{"type":"step_start"'):
        return True
    if tail.startswith('{"type":"error"'):
        return True
    # rc!=0 且输出里连一个消息完成事件都没有
    if '"type":"message"' not in output and '"text"' not in output:
        return True
    return False


def run(payload: dict) -> dict:
    """执行 opencode 任务，返回结构化结果。模型链真回退 + 活跃度心跳。"""
    instruction = build_instruction(payload)
    requested = payload.get("model", "")
    timeout = payload.get("timeout", 600)
    repo = payload.get("repo", "")
    project = payload.get("project", "")
    task_id = payload.get("task_id", "")

    chain = [requested] if requested else []
    chain += [m for m in MODEL_CHAIN if m not in chain]

    if project and task_id:
        activity.heartbeat(project, task_id, "run_started",
                            f"chain={MODEL_CHAIN}")

    last = {"exit_code": -1, "output": "无模型可试", "timedout": False}
    # P0-A: 断流续跑 —— 第一轮拿到 sid 后，若断流则用 --session 续跑而非整个任务重派
    resume_sid = ""
    resume_attempts = 0
    MAX_RESUME = 2  # 最多续跑 2 次，防无限循环

    while True:
        for i, model in enumerate(chain):
            cmd = [
                OPENCODE_CLI, "run",
                "--model", model,
            ]
            if resume_sid:
                # P0-A: 续跑模式 —— 复用 session 上下文，指令只要说"继续"
                cmd += ["--session", resume_sid]
                run_instruction = "继续上次未完成的任务。上次会话在执行中途断开，请检查工作区当前进度（git status / 任务卡状态），接着完成剩余步骤并按原要求收尾（commit + 更新任务卡）。"
            else:
                run_instruction = instruction
            cmd += [
                run_instruction,
                "--format", "json",
                "--auto",
                "--dir", repo,
            ]
        env = {**os.environ, "OPENCODE_NO_TUI": "1", "NO_COLOR": "1"}
        start = time.time()
        # 记录 session_id: dispatch.py 层面能拿到，供 answer/activity 用
        if project and task_id and i == 0:
            activity.heartbeat(project, task_id, "session_probe",
                                f"model={model}")
        sid = ""
        # ── 优雅停止：启动后立刻注册 pidfile ──────────────────────────
        # Popen 才能拿到 pid（subprocess.run 拿不到）；start_new_session=True
        # 让 dispatcher 自成进程组，worker_control.stop() 用 SIGINT 只打本组，
        # 不会误伤父链（dispatch.py / monitor.py / execute.py）。
        # 2026-08-29 教训：T-1070 被 pkill -9 硬杀，opencode 写文件瞬间被打断，
        # 留下 148 行半成品（13 个文件）。此后停止一律走 SIGINT->SIGTERM->SIGKILL。
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, env=env, start_new_session=True,
        )
        if project and task_id:
            register("opencode", project, task_id, proc.pid, {"model": model})

        stopped_reason = ""
        try:
            # 2s 一次：轮询停止标志（外部 worker_control.stop_by_flag 写入）
            # ⚠️ P0-C (2026-08-29 20:09 事故): 超时不硬杀——到期时若工作区
            # 最近 WORK_STALE_SEC 内仍有文件变动(IDE 在产出), 顺延一个周期
            # 而不是 proc.kill()。T-1086 实锤: opencode 干了 31 分钟, git
            # diff 87 行全在, 但没收尾写卡就撞 1860s 被杀 → verify 误判
            # → retry 重派 → 死循环。硬超时只防 IDE 死锁(无产出+不退出),
            # 不该杀还在干活的 IDE。
            deadline = start + timeout
            stall_extensions = 0       # 已续期次数
            MAX_STALL_EXTEND = 2       # 最多续 2 次(共 3 个 timeout 窗口)
            WORK_STALE_SEC = 180       # 3 分钟内有文件变动算"在产出"

            def _repo_recent_activity() -> bool:
                """工作区最近 WORK_STALE_SEC 有无变动(git status 文件 mtime)。"""
                if not repo or not Path(repo).exists():
                    return False
                import subprocess as _sp
                try:
                    r = _sp.run(
                        ["git", "-C", repo, "status", "--porcelain", "--no-renames"],
                        capture_output=True, text=True, timeout=10,
                    )
                    now = time.time()
                    for ln in (r.stdout or "").splitlines():
                        p = ln[3:].strip().strip('"')
                        if not p:
                            continue
                        f = Path(repo) / p
                        try:
                            if f.exists() and now - f.stat().st_mtime < WORK_STALE_SEC:
                                return True
                        except OSError:
                            continue
                except Exception:
                    return False
                return False

            while proc.poll() is None:
                if stopped_reason:
                    break
                if time.time() > deadline:
                    # 到期检查: 工作区还在产出 → 续期; 死了 → 退出循环走 kill
                    if stall_extensions < MAX_STALL_EXTEND and _repo_recent_activity():
                        stall_extensions += 1
                        deadline = time.time() + timeout
                        if project and task_id:
                            info(project, task_id,
                                 f"[IDE] 超时但工作区活跃(第{stall_extensions}次续期"
                                 f"+{timeout}s, session={sid[:16]}…)" if sid else
                                 f"[IDE] 超时但工作区活跃(第{stall_extensions}次续期+{timeout}s)")
                    else:
                        break
                if project and task_id:
                    flag = consume_stop_flag("opencode", project, task_id)
                    if flag:
                        stopped_reason = f"已按停止按钮停止: {flag}"
                time.sleep(2.0)

            if stopped_reason:
                # 发 SIGINT 给本进程组（等价人工 Ctrl+C / stop 按钮），
                # 给 opencode 收尾机会，而不是直接 kill。
                try:
                    os.killpg(proc.pid, signal.SIGINT)
                except (ProcessLookupError, PermissionError, OSError):
                    pass
                try:
                    out, err = proc.communicate(timeout=30)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        out, err = proc.communicate(timeout=10)
                    except subprocess.TimeoutExpired:
                        out, err = "", ""
            elif time.time() > deadline:
                proc.kill()
                out, err = proc.communicate()
            else:
                out, err = proc.communicate()

            output = (out or "") + (err or "")
            for ln in output.splitlines():
                if '"sessionID"' in ln:
                    m = _re.search(r'"sessionID"\s*:\s*"(ses_[^"]+)"', ln)
                    if m:
                        sid = m.group(1)
                        break
            if sid and project and task_id:
                activity.heartbeat(project, task_id, "session_id", sid)
                # [张老师 2026-08-27 00:29 建议] session 写进主日志, 监控脚本 grep 即达
                info(project, task_id,
                     f"[IDE] opencode session={sid} 开始执行 (model={model})")

            if stopped_reason:
                if project and task_id:
                    warn(project, task_id,
                         f"[IDE] opencode session={sid or '未知'} {stopped_reason}")
                    activity.heartbeat(project, task_id, "run_finished", "stopped_by_user")
                result = {"exit_code": -15, "output": stopped_reason + "\n" + output[:2000],
                          "timedout": False, "stopped": True}
            elif proc.returncode is None or time.time() > deadline:
                output_full = _decode(out) + _decode(err)
                if project and task_id:
                    warn(project, task_id,
                         f"[IDE] opencode session={sid or '未知'} 超时 {time.time()-start:.0f}s")
                result = {"exit_code": -1,
                          "output": f"超时 {time.time()-start:.0f}s\n{output_full[:2000]}",
                          "timedout": True}
            else:
                result = {"exit_code": proc.returncode, "output": output, "timedout": False}
        except FileNotFoundError:
            result = {"exit_code": -1,
                      "output": f"opencode 不存在: {OPENCODE_CLI}",
                      "timedout": False}
            if project and task_id:
                activity.heartbeat(project, task_id, "run_finished",
                                    "opencode_not_found")
            unregister("opencode", project, task_id)
            return result

        if project and task_id:
            unregister("opencode", project, task_id)

        last = result
        # 成功，或失败但不是模型链路问题 -> 不换模型
        if result["exit_code"] == 0 or not _should_failover(result["output"]):
            if project and task_id:
                activity.heartbeat(project, task_id, "run_finished",
                                    f"exit_code={result.get('exit_code')}")
                info(project, task_id,
                     f"[IDE] opencode session={sid or '未知'} 完成 "
                     f"exit_code={result.get('exit_code')} elapsed={time.time()-start:.0f}s")
            # ── P0-A: 断流续跑 ──────────────────────────────────────
            # rc!=0 且输出特征=流中断（step_start 掐断等），且有 sid 可续
            if (result["exit_code"] != 0 and sid
                    and _is_stream_interrupted(result["output"])
                    and resume_attempts < MAX_RESUME):
                resume_attempts += 1
                resume_sid = sid
                if project and task_id:
                    warn(project, task_id,
                         f"[IDE] P0-A 断流检测命中(session={sid[:16]}…)，"
                         f"第 {resume_attempts}/{MAX_RESUME} 次 --session 续跑")
                continue  # 回到 while True 开头，用同 session 续跑
            return result
        # 模型链路故障且还有下一个候选 -> 换模型重试
        if i < len(chain) - 1:
            print(f"[dispatcher] 模型回退: {model} -> {chain[i+1]} "
                  f"(故障特征命中)", file=sys.stderr)
            if project and task_id:
                activity.heartbeat(project, task_id, "model_switch",
                                    f"{model}->{chain[i+1]}")
            continue

    if project and task_id:
        activity.heartbeat(project, task_id, "run_finished",
                            f"exit_code={last.get('exit_code')}")
    return last


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: dispatch_opencode.py <payload.json>", file=sys.stderr)
        return 1
    payload_path = Path(sys.argv[1])
    if not payload_path.exists():
        print(f"payload 不存在: {payload_path}", file=sys.stderr)
        return 1
    payload = json.loads(payload_path.read_text(encoding="utf-8"))
    result = run(payload)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["exit_code"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
