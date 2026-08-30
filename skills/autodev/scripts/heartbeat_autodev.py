#!/usr/bin/env python3
"""autodev 心跳自动派发 + 推进。

职责:
  1. 读取活跃项目
  2. 根据 PDCA 阶段决定是否派发/推进
  3. 执行完毕写日志
  4. 健康检测：僵尸进程自动 retry

确定性逻辑，LLM 不需要读长文本。

用法:
  python3 scripts/heartbeat_autodev.py
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

AUTODEV_DIR = Path("/home/tony/.hermes/.autodev")
SCRIPTS_DIR = Path("/home/tony/.hermes/skills/normdist/autodev/scripts")
CONFIG_PATH = AUTODEV_DIR / "config.json"
STATE_PATH = AUTODEV_DIR / "projects"

sys.path.insert(0, str(SCRIPTS_DIR))
from log import info, error, warn as warn_log  # noqa: WPS433


def log(msg: str) -> None:
    # 常规过程日志走 stderr——no_agent cron 模式下 stderr 不投递、不占 token，
    # 但仍留痕（脚本 stdout/stderr 都进 cron executions.db，可事后查）。
    print(f"[heartbeat-autodev] {msg}", file=sys.stderr)


def alert(msg: str) -> None:
    """stdout 告警通道：no_agent 模式下**非空 stdout 直投用户**。

    设计口径（2026-08-30 张老师确认）：报告内容由脚本产生，不耗 LLM token。
    因此常规心跳保持 stdout 全空（静默），只有需要用户介入的告警才 print
    到 stdout——这同时就是原来的 L3 上报通道。
    """
    print(msg, flush=True)


def load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def run_cmd(cmd: list, timeout: int = 15) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


# ── 红灯互锁误报自决（原 LLM prompt 规则下沉，2026-08-30 cron 去 LLM 化）──────
TASK_ID_RE = re.compile(r"^(T|OPT|REQ|RQA)-\d+")


def _card_status(task_id: str) -> str:
    """读任务卡 `| 执行状态 | xxx |` 字段；无卡/无字段返回空串。"""
    m = TASK_ID_RE.match(task_id)
    if not m:
        return ""
    p = AUTODEV_DIR / "projects" / get_active_project() / "tasks" / f"{task_id}.md"
    if not p.exists():
        return ""
    try:
        for line in p.read_text(encoding="utf-8").splitlines():
            if "执行状态" in line and line.startswith("|"):
                cols = [c.strip() for c in line.split("|")]
                if len(cols) >= 3:
                    return cols[2]
    except Exception:
        pass
    return ""


def _has_recent_git(task_id: str) -> bool:
    """近 3 条 commit 是否含该任务 ID（git 有产物 = 任务实际执行过）。"""
    repo = get_project_path(get_active_project() or "")
    if not repo or not Path(repo).exists():
        return False
    r = run_cmd(["git", "-C", repo, "log", "--oneline", "-3"], timeout=10)
    return task_id in r.stdout


def _resolve_red_lock(proj: str) -> tuple[bool, str]:
    """红灯互锁自决判定：(是否误报, 判定说明)。

    判定链路（原 cron prompt L1 规则）：
      1. 红锁 reds 里取任务卡类 ID（T-/OPT-/REQ-/RQA-）
      2. 这些任务卡的执行状态为 completed，或 git 有对应 commit → 误报
      3. 任务卡仍 pending / 无 git 产物 / 红锁里只有系统级检查失败且无完成证据 → 非误报
    """
    sys.path.insert(0, str(SCRIPTS_DIR))
    try:
        from monitor import red_locked
    except Exception as e:
        return False, f"红灯锁读取失败({e})"
    lock = red_locked()
    if not lock:
        return False, "无红灯锁"

    reason = lock.get("reason", "")
    ts = lock.get("ts", "")
    reds = lock.get("reds", []) or []
    parts = [f"{r.get('id','?')}" for r in reds]
    if parts:
        reason = reason or " | ".join(parts)

    task_ids = []
    for r in reds:
        m = TASK_ID_RE.match(str(r.get("id", "")))
        if m:
            task_ids.append(m.group(0))

    # 证据 A：任务卡执行状态
    done_ids, pending_ids = [], []
    for tid in task_ids:
        st = _card_status(tid)
        (done_ids if st == "completed" else pending_ids).append(f"{tid}({st or '无卡'})")

    # 证据 B：git commit 产物
    git_ids = [tid for tid in task_ids if _has_recent_git(tid)]

    if done_ids and not pending_ids:
        return True, (f"任务卡已完成={','.join(done_ids)} "
                      f"git有产物={','.join(git_ids) or '无'}")
    if git_ids and not pending_ids:
        return True, f"git 有产物={','.join(git_ids)}，任务卡状态未同步"
    # 有任务卡处于 pending/无卡状态 → 不能断言误报
    if pending_ids:
        return False, f"任务未确认完成: {','.join(pending_ids)}"
    # 无任务卡类 ID（纯系统级检查失败，如 DAEMON/CARD/LOG）→ 无可验证的任务证据
    return False, "红锁仅含系统级检查失败，无任务卡完成证据，需人工判定"


def self_resolve_red_lock(proj: str) -> bool:
    """红灯误报 → L1 自主解锁；非误报 → 上报用户（stdout 告警通道）。"""
    is_false_alarm, why = _resolve_red_lock(proj)
    if not is_false_alarm:
        sys.path.insert(0, str(SCRIPTS_DIR))
        try:
            from monitor import red_locked
        except Exception:
            red_locked = lambda: None
        lock = red_locked() or {}
        alert(
            "🔴 AutoDev 红灯互锁未解除，需你判定\n"
            f"锁定时间：{lock.get('ts', '?')}\n"
            f"原因：{lock.get('reason', '?')}\n"
            f"判定：{why}\n"
            "已尝试：读任务卡执行状态 + 查 git 近 3 条 commit\n"
            "处理：`python3 ~/.hermes/skills/normdist/autodev/scripts/"
            "monitor.py unlock --project " + proj + "`"
        )
        return False

    # L1 自主解锁
    log(f"🟢 红灯误报确认({why})，L1 自主解锁")
    sys.path.insert(0, str(SCRIPTS_DIR))
    try:
        from notify import notify as _notify
        r = run_cmd(["python3", str(SCRIPTS_DIR / "monitor.py"),
                     "unlock", "--project", proj], timeout=30)
        info(proj, "HEARTBEAT", f"红灯误报自决解锁: {why}")
        # 解锁后重新触发派发（execute.py 启动前会重查红锁，现在已放行）
        repo = get_project_path(proj)
        if repo and count_pending_tasks(proj) > 0:
            log(f"误报已解除，重新派发（待派任务={count_pending_tasks(proj)}）")
            dispatch_pending(proj, repo)
        alert(f"🟢 AutoDev 红灯误报已解除，派发恢复（{why}）")
        _notify(proj, "", "红灯误报自决解锁", why, "变更", actor="Hermes", force=True)
        return True
    except Exception as e:
        log(f"⚠️ 红灯自决解锁异常: {e}")
        return False


def get_active_project() -> str | None:
    cfg = load_json(CONFIG_PATH)
    return cfg.get("active_project")


def get_project_status(proj: str) -> dict:
    r = run_cmd(["python3", str(SCRIPTS_DIR / "loop_engine.py"), "status", proj])
    if r.returncode != 0:
        return {}
    return json.loads(r.stdout)


def get_project_path(proj: str) -> str:
    cfg = load_json(CONFIG_PATH)
    for p in cfg.get("projects", []):
        if isinstance(p, dict) and p.get("name") == proj:
            return p.get("path", "")
    return ""


def count_pending_requirements(proj: str) -> int:
    """统计 requirements/ 目录中状态为 pending 的需求数"""
    req_dir = AUTODEV_DIR / "projects" / proj / "requirements"
    if not req_dir.exists():
        return 0
    count = 0
    for line in (req_dir / "INDEX.md").read_text(encoding="utf-8").splitlines():
        if line.startswith("|") and "---" not in line:
            cols = [c.strip() for c in line.split("|")]
            # markdown table "| A | B |" → ['', 'A', 'B', '']
            if len(cols) >= 6:
                status = cols[4]
                if status == "pending":
                    count += 1
    return count


def list_pending_requirements(proj: str) -> list[str]:
    """列出 pending 需求的文件名"""
    req_dir = AUTODEV_DIR / "projects" / proj / "requirements"
    if not req_dir.exists():
        return []
    paths = []
    for line in (req_dir / "INDEX.md").read_text(encoding="utf-8").splitlines():
        if line.startswith("|") and "---" not in line:
            cols = [c.strip() for c in line.split("|")]
            if len(cols) >= 6 and cols[4] == "pending":
                fname = cols[1]
                if fname:
                    paths.append(str(req_dir / fname))
    return paths


def count_in_progress_tasks(proj: str) -> int:
    """统计 in_progress 卡片数（安灯全阶段巡检用，2026-08-27）。"""
    total = 0
    for idx_path in [
        AUTODEV_DIR / "projects" / proj / "tasks" / "INDEX.md",
        AUTODEV_DIR / "projects" / proj / "optimizations" / "INDEX.md",
    ]:
        if not idx_path.exists():
            continue
        is_opt = "optimizations" in str(idx_path)
        for line in idx_path.read_text(encoding="utf-8").splitlines():
            if not line.startswith("|") or "---" in line:
                continue
            cols = [c.strip() for c in line.split("|")][1:-1]
            if is_opt:
                if len(cols) >= 4 and cols[3] == "in_progress":
                    total += 1
            else:
                if len(cols) >= 4 and cols[2] == "in_progress":
                    total += 1
    return total


def count_pending_tasks(proj: str) -> int:
    """统计真正待派发的任务（只含 pending/claimed，不含 in_progress）。
    合并 tasks/ + optimizations/ 两个清单（张老师 2026-08-26：查清单判断有没有未完成任务）。"""
    total = 0
    for idx_path in [
        AUTODEV_DIR / "projects" / proj / "tasks" / "INDEX.md",
        AUTODEV_DIR / "projects" / proj / "optimizations" / "INDEX.md",
    ]:
        if not idx_path.exists():
            continue
        is_opt = "optimizations" in str(idx_path)
        for line in idx_path.read_text(encoding="utf-8").splitlines():
            if not line.startswith("|") or "---" in line:
                continue
            cols = [c.strip() for c in line.split("|")][1:-1]
            if is_opt:
                # | OPT ID | 标题 | 类别 | 状态 | 优先级 | 创建时间 |
                if len(cols) >= 4 and cols[3] in ("pending", "claimed"):
                    total += 1
            else:
                # P0-2 (2026-08-29): tasks/INDEX 只认 T- 前缀, REQ/RQA 是文档性条目不计数
                if not cols[0].startswith("T-"):
                    continue
                if len(cols) >= 4 and cols[2] in ("pending", "claimed"):
                    total += 1
    return total


def dispatch_pending(proj: str, repo: str) -> bool:
    """后台派发所有 pending 任务（不阻塞心跳）。统一走 execute.py 执行器：
    先监控（monitor.py 卡片快照+收尾体检+纠偏）后派发（dispatch.py 任务池）。
    唯一入口原则：自动心跳与手动 PM 都走 execute.py，禁止直调 dispatch.py。
    
    修复 T-1048：Popen 前快速检查红灯互锁，避免虚报"已派发"。"""
    pending = count_pending_tasks(proj)
    if pending == 0:
        log("无 pending 任务")
        return False

    # T-1048: 先快速检查红灯互锁状态，避免 Popen 后无法获知拒绝结果
    try:
        sys.path.insert(0, str(SCRIPTS_DIR))
        from monitor import red_locked
        lock = red_locked()
        if lock:
            reason = lock.get('reason', '')[:150]
            ts = lock.get('ts', '')
            log(f"🔴 红灯互锁拒绝派发({ts}): {reason}")
            info(proj, "HEARTBEAT", f"红灯互锁拒绝派发: {reason}")
            # 红灯误报自决（原 cron LLM prompt L1 规则，2026-08-30 下沉到脚本）：
            # 能判定误报 → 自主 unlock 后继续派发；不能判定 → 走 stdout 告警上报用户。
            # return 值语义：True=本轮已处理（派发或自决完成），False=需跳过。
            self_resolve_red_lock(proj)
            return False
    except Exception as e:
        log(f"⚠️ 红灯检查异常(放行): {e}")

    # 执行器编排（monitor --remediate -- dispatch 全在 execute.py 内部完成）
    execute_cmd = [
        "python3", str(SCRIPTS_DIR / "execute.py"),
        "--project", proj, "--repo", repo, "--timeout", "600",
    ]

    try:
        log_dir = AUTODEV_DIR / "dispatch"
        log_dir.mkdir(parents=True, exist_ok=True)
        ts = __import__("datetime").datetime.now().strftime("%Y%m%d-%H%M%S")
        log_file = log_dir / f"dispatch-{proj}-{ts}.log"
        with open(log_file, "w") as f:
            # P2-2 (2026-08-29 复盘): start_new_session 脱离 cron 进程组。
            # 旧版缺该参数, cron 任务结束时清理进程组 → execute/dispatch/opencode
            # 整条链被 SIGTERM, 表现为「claim 成功后静默死亡」(16:30 T-1085)。
            subprocess.Popen(execute_cmd, stdout=f, stderr=subprocess.STDOUT,
                             start_new_session=True)
        log(f"执行器已启动(监控+派发后台): {log_file}")
        info(proj, "DO", f"execute.py 启动: pending={pending}, log={log_file}")
    except Exception as e:
        log(f"派发异常: {e}")
        return False
    return True


def auto_advance(proj: str) -> None:
    cmd = ["python3", str(SCRIPTS_DIR / "loop_engine.py"), "auto-advance", proj]
    r = run_cmd(cmd)
    log(f"auto-advance: {r.stdout.strip()}")


def main() -> int:
    log("=== autodev 心跳自动推进 ===")

    # Step 0: 相互拉起（张老师 2026-08-29 指示）——每轮心跳幂等确保 monitor daemon
    # 存活。daemon"3轮守夜退出"后若无人复活，两次 execute 之间全是监控盲区。
    try:
        sys.path.insert(0, str(SCRIPTS_DIR))
        from monitor import daemon_running, DAEMON_HEARTBEAT_TIMEOUT, daemon_heartbeat_age
        hb_age = daemon_heartbeat_age()
        alive = daemon_running() and hb_age is not None and hb_age < DAEMON_HEARTBEAT_TIMEOUT
        if not alive:
            log(f"⚠️ monitor daemon 不健康(alive={daemon_running()}, hb_age={hb_age})，自动拉起")
            r = subprocess.run(
                ["python3", str(SCRIPTS_DIR / "monitor.py"), "ensure", "--project", "fallback"],
                capture_output=True, text=True, timeout=60)
            log(f"ensure 结果: {r.stdout.strip() or r.stderr.strip()}")
    except Exception as e:
        log(f"⚠️ daemon 预检异常(继续): {e}")

    # Step 1: 读取活跃项目
    proj = get_active_project()
    if not proj:
        log("无活跃项目，跳过")
        return 0

    # Step 2: 读取 PDCA 状态
    status = get_project_status(proj)
    stage = status.get("stage", "")
    if not stage:
        log("无法读取状态，跳过")
        return 1
    log(f"项目: {proj}, 阶段: {stage}")

    # Step 2.5: 停滞检测——stage=idle 但清单里还有未完成任务 → 踢一脚（重新进入 step0）
    if stage == "idle":
        pending = count_pending_tasks(proj)
        if pending > 0:
            log(f"🔴 停滞检测: stage=idle 但有 {pending} 个未完成任务，踢一脚 → step0")
            r = run_cmd(["python3", str(SCRIPTS_DIR / "loop_engine.py"), "set", proj, "step0"])
            log(f"set step0: {r.stdout.strip()}")
            info(proj, "HEARTBEAT", f"停滞纠偏: idle→step0，唤醒 {pending} 个积压任务")
            stage = "step0"
        else:
            log("stage=idle 且无未完成任务，正常空闲（等待心跳优化环节）")
            return 0

    # Step 3: 根据阶段决策
    # 「不打扰/踢一脚」原则（张老师 2026-08-26）：
    #   - executing 且有 in_progress 任务且 worker 存活 → 不打扰（AutoDev 正在干活）
    #   - 停滞（僵尸卡片 / claimed 未动 / 无 in_progress 但有 pending）→ 踢一脚
    #
    # 🔴 安灯全阶段巡检（2026-08-27 张老师发现盲区）：僵尸卡片不会等状态机
    # 爬回 executing——07:31 两任务启动即死，08:00 心跳在 planning 阶段只推进
    # 状态机不做体检，僵尸躺 35 分钟无人救。修复：无论什么阶段，只要有
    # in_progress 卡片就跑安灯体检（僵尸/孤儿检测在 monitor 内部，无异常时秒回）。
    in_progress_cnt = count_in_progress_tasks(proj)

    # Step 2.8: 红灯锁全阶段巡检。
    # 根因：原 cron prompt 的红灯自决规则靠 LLM 读懂脚本输出后触发，2026-08-30 下沉
    # 到脚本。红灯锁会阻塞派发，而派发只在 executing 阶段发生——若红灯在 planning/
    # step0 阶段触发，原先整条决策链路够不到。现在每轮先扫红灯，任何阶段都自决。
    try:
        sys.path.insert(0, str(SCRIPTS_DIR))
        from monitor import red_locked
        if red_locked():
            self_resolve_red_lock(proj)
    except Exception as e:
        log(f"⚠️ 红灯锁巡检异常(继续): {e}")

    if in_progress_cnt > 0:
        andon_r = run_cmd([
            "python3", str(SCRIPTS_DIR / "andon.py"), "check", "--project", proj,
        ], timeout=60)
        if andon_r.returncode == 2:
            log("🔴 安灯红灯: 处置后仍异常，已升级通知张老师")
            # 安灯铁律(08-29 张老师)：出错必拉安灯且**直达用户**。no_agent 模式下
            # 飞书通知可能失败，stdout 告警是兜底的强制直投通道。
            alert(f"🔴 安灯红灯升级：项目 {proj} 处置后仍异常\n"
                  f"{andon_r.stdout.strip()[:400]}\n"
                  f"处置：停线→修复→验证→复产")
            warn_log(proj, "HEARTBEAT", f"安灯红灯: {andon_r.stdout.strip()[:200]}")
        elif andon_r.returncode == 1:
            log("🟡 安灯黄灯: 异常已自愈（fail+retry+释放slot）")
        else:
            log("🟢 安灯绿灯")

    if stage == "executing":
        # 派发 pending 任务（后台，不阻塞）
        pending = count_pending_tasks(proj)
        if pending > 0:
            # PM 活跃锁（2026-08-29 张老师指示：心跳只踢一脚，不打扰手动工作）：
            # PM 手动派发/验收期间（execute.py --task-id 持锁），心跳跳过本轮派发，
            # 避免撞车。锁 30 分钟自动过期，不会死锁。
            pm_busy = False
            try:
                sys.path.insert(0, str(SCRIPTS_DIR))
                from monitor import pm_lock_active
                lock = pm_lock_active()
                if lock:
                    log(f"🔒 PM 手动工作中(task={lock.get('task_id','?')} @ {lock.get('ts','')})，"
                        f"心跳跳过本轮派发（不打扰）")
                    info(proj, "HEARTBEAT",
                         f"跳过派发: PM 手动工作中(T={lock.get('task_id','?')})")
                    pm_busy = True
            except Exception as e:
                log(f"⚠️ PM 锁检查异常(放行): {e}")

            if not pm_busy:
                log(f"executing 阶段有 {pending} 个待派任务")
                repo = get_project_path(proj)

                # T-1060: 工作状态前置判断——AutoDev 正在干活时不打扰
                in_prog = count_in_progress_tasks(proj)
                if in_prog > 0:
                    log(f"🛑 AutoDev 工作中（{in_prog} 张卡 in_progress），跳过派工")
                    info(proj, "HEARTBEAT", f"跳过派工: {in_prog} 张卡在执行中")
                else:
                    if repo:
                        r = run_cmd(["python3", str(SCRIPTS_DIR / "worker_manager.py"), "list"])
                        if "idle" in r.stdout:
                            log("有 idle worker，派发待派任务")
                            if dispatch_pending(proj, repo):
                                info(proj, "DO", f"后台派发启动，待派任务={pending}")
                        else:
                            log("无 idle worker，饱和等待（不打扰正在干活的 worker）")
                            info(proj, "HEARTBEAT", f"饱和等待: {pending} 个任务待派，worker 全忙")
                    else:
                        log("无 repo 路径，跳过派发")
        else:
            auto_advance(proj)
    elif stage == "step0":
        # 第一步：需求→任务转换（这是 P 阶段的第一环节，不能断）
        pending_req = count_pending_requirements(proj)
        if pending_req > 0:
            log(f"发现 {pending_req} 个未转化的需求，启动需求→任务转换...")
            r = run_cmd([
                "python3", str(SCRIPTS_DIR / "requirements_to_tasks.py"), proj,
            ], timeout=30)
            if r.returncode == 0:
                log(f"需求→任务完成: {r.stdout.strip()}")
            else:
                log(f"需求→任务失败: {r.stderr.strip()}")

        # 第二步：检查是否有待执行的 pending 任务
        pending = count_pending_tasks(proj)
        if pending > 0:
            auto_advance(proj)  # step0 → planning
        else:
            auto_advance(proj)  # step0 → idle（无活可干）
    else:
        auto_advance(proj)

    log("=== 完成 ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())