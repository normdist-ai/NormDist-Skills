#!/usr/bin/env python3
"""monitor.py — AutoDev 任务卡片监控（监控对象：任务卡片，日志只是佐证）。

职责：
  对比任务卡片的期望状态 vs 实际状态，发现偏差 → 纠偏。
  任务卡片是监控对象（真相源），日志只是反映卡片执行状态的记录。

监控维度：
  1. 卡片状态机：pending/claimed/in_progress/completed/failed 是否合法
  2. 时长：claimed_at（claims.json）→ 持续多久
  3. worker 存活：in_progress 的卡片对应 worker 进程是否还活着（僵尸检测）
  4. git 产物：执行是否真的产出了代码（防假执行）
  5. 日志佐证：扫今天日志的 WARNING/ERROR，作为卡片异常的旁证

纠偏动作（PDCA Check→Act）：
  - 僵尸卡片 → fail → retry（回到 pending，下次心跳重新派发）
  - 重试超过 3 次 → 终态 failed，标记需用户干预

生命周期契约：
  1. 监控先启动（记录 T0：卡片快照 + 日志 mtime）
  2. 后启动执行脚本（dispatch/IDE），整个执行过程都在监控范围
  3. 执行结束 → 监控再收尾：最终卡片快照 + 日志扫描 → 纠偏 → 结束

用法：
  # 监控包装：先监控后执行（PDCA 执行阶段入口）
  python3 monitor.py run --project X --remediate -- <执行命令> [args...]

  # 单次卡片体检（心跳调用）
  python3 monitor.py card --project X [--remediate]

  # 进程监控（watch/check 为进程级子命令，旧版保留）
  python3 monitor.py check --pid 12345

  # git 产物终态判定（防假执行）
  python3 monitor.py gitdiff --repo /path --task-id T-001
"""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import activity  # noqa: WPS433 — 任务活跃度探针（外部只读，不侵入 IDE）
import config as cfg  # noqa: WPS433 — config.json 唯一读写入口 + 活跃项目唯一定义点
from log import info, warn, error  # noqa: WPS433

# HERMES_HOME / AUTODEV_DIR 统一由 config.py 解析（官方 HERMES_HOME 环境变量 →
# hermes CLI 推导 → ~/.hermes 兜底）。张老师 2026-08-30：不同 OS/安装方式路径
# 不同，禁止在脚本内各自硬编码 ~/.hermes。
HERMES_HOME = cfg.HERMES_HOME
AUTODEV_DIR = cfg.AUTODEV_DIR
LOG_DIR = AUTODEV_DIR / "logs"
DEFAULT_POLL_INTERVAL = 5
DEFAULT_STALL_SECONDS = 30
DEFAULT_MAX_TIMEOUT = 600


def _resolve_repo(project: str) -> str | None:
    """从 autodev config.json 读项目仓库路径。

    收口：config.json 读写统一走 config.py（张老师 2026-08-30 定则）。
    """
    return cfg.project_path(project)


# ============================================================
# 任务卡片快照
# ============================================================

def load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def read_cards(project: str) -> list[dict]:
    """读取任务卡片 INDEX 为结构化列表（监控对象=卡片）。
    合并 tasks/（7列）+ optimizations/（6列，OPT- 任务）。"""
    cards = []
    # 先收 optimizations/INDEX.md 里的 OPT ID 集合，用于识别 tasks/ 里的错位行
    opt_ids_in_opt_index: set[str] = set()
    opt_idx_path = AUTODEV_DIR / "projects" / project / "optimizations" / "INDEX.md"
    if opt_idx_path.exists():
        for line in opt_idx_path.read_text(encoding="utf-8").splitlines():
            if line.startswith("|") and "---" not in line:
                cols = [c.strip() for c in line.split("|")][1:-1]
                if cols and cols[0].startswith("OPT-"):
                    opt_ids_in_opt_index.add(cols[0])
    sources = [
        (AUTODEV_DIR / "projects" / project / "tasks" / "INDEX.md", False),
        (AUTODEV_DIR / "projects" / project / "optimizations" / "INDEX.md", True),
    ]
    for idx, is_opt in sources:
        if not idx.exists():
            continue
        for line in idx.read_text(encoding="utf-8").splitlines():
            if line.startswith("|") and "---" not in line:
                cols = [c.strip() for c in line.split("|")][1:-1]
                if is_opt:
                    # | OPT ID | 标题 | 类别 | 状态 | 优先级 | 创建时间 |
                    if len(cols) >= 4 and cols[0].startswith("OPT-"):
                        cards.append({
                            "id": cols[0], "title": cols[1], "status": cols[3],
                            "complexity": cols[2], "worker": "-", "phase": "do",
                            "attempts": 0,
                        })
                else:
                    if len(cols) >= 3 and cols[0].startswith(("T-", "TASK-", "RQA-", "OPT-")):
                        # OPT- 行混入 tasks/INDEX（2026-08-27 OPT-008 幽灵派发根因①）：
                        # 照读，但打上落错目录标记，由体检判"数据错位"拉灯
                        misrouted = cols[0].startswith("OPT-")
                        cards.append({
                            "id": cols[0],
                            "title": cols[1],
                            "status": cols[2],
                            "complexity": cols[3] if len(cols) > 3 else "-",
                            "priority": cols[4] if len(cols) > 4 and cols[4] in ("P0", "P1", "P2", "P3") else "P2",
                            "worker": cols[5] if len(cols) > 5 else "-",
                            "phase": cols[6] if len(cols) > 6 else "-",
                            "attempts": int(cols[6]) if len(cols) > 6 and cols[6].isdigit() else 0,
                            "misrouted_opt": misrouted,
                            "_opt_in_opt_index": (cols[0] in opt_ids_in_opt_index) if misrouted else None,
                        })
    return cards


def read_claimed_at(project: str, task_id: str) -> float | None:
    """派发时间：claims.json > 任务卡上的转化时间 > 卡片 mtime。"""
    claim_file = AUTODEV_DIR / "claims" / f"{task_id}.json"
    if claim_file.exists():
        data = load_json(claim_file)
        ts_str = str(data.get("claimed_at", ""))
        if ts_str:
            try:
                return datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S").timestamp()
            except ValueError:
                pass
    card_file = AUTODEV_DIR / "projects" / project / "tasks" / f"{task_id}.md"
    if card_file.exists():
        content = card_file.read_text(encoding="utf-8", errors="ignore")
        for key in ("转化时间", "创建时间"):
            m = re.search(rf"{key}.*?(\d{{4}}-\d{{2}}-\d{{2}}\s+\d{{2}}:\d{{2}}(:?\d{{2}})?)", content)
            if m:
                ts_str = m.group(1)
                try:
                    fmt = "%Y-%m-%d %H:%M:%S" if len(ts_str) == 19 else "%Y-%m-%d %H:%M"
                    return datetime.strptime(ts_str, fmt).timestamp()
                except ValueError:
                    pass
        return card_file.stat().st_mtime
    return None


def worker_alive(worker_name: str) -> bool:
    """检查 worker 进程是否存活（排除 pgrep 自身 / shell 包装器 / 无关同名进程）。

    判定依据 = /proc/PID/exe 的可执行文件名，不是 cmdline 全文。
    2026-08-30 15:12 张老师发现"绿灯+任务卡异常"矛盾，追到此函数的两个误判：

    ① 旧实现 `len(pids) >= 2` 依赖"pgrep 会返回自身"这条偶发性质，判据本身不可靠：
       - T-1091 的 opencode run 早在停线时就被杀，但 pgrep -f opencode 匹配到
         常驻的 `opencode web` UI 服务（pid 1079）+ Hermes bash 包装器，凑够 2 个
         就判"存活" → 僵尸任务永远不报、安灯恒绿。
       - claude 无任何真实进程，却因命令行字面量里含 "claude" 的 bash 包装器
         凑够 2 个也被判"存活"。
    ② worker_name 为 "-" 或空时直接 return True——INDEX.md 的 worker 字段在
       dispatch 派发后可能没回写（真实值在 claims/{id}.json），这类卡片被当成
       存活，僵尸检测彻底绕过。改为按 unknown 处理：无 worker 名时返回 False，
       由调用方（check_cards）用 has_claim 区分"孤儿"与"僵尸"。

    精确性要求：只有可执行文件 basename 正好等于 worker 名的进程才算该 worker 的
    存活实例。这排除了 `opencode web`（argv 含 web，exe 虽同名但它是常驻服务不是
    任务执行进程，调用方应传 opencode 但必须再排除 web 模式）。
    """
    if not worker_name or worker_name == "-":
        return False
    try:
        r = subprocess.run(["pgrep", "-f", worker_name], capture_output=True,
                           text=True, timeout=5)
        real = 0
        for pid in r.stdout.split():
            pid = pid.strip()
            if not pid.isdigit():
                continue
            try:
                argv = open(f"/proc/{pid}/cmdline", "rb").read().split(b"\0")
            except OSError:
                continue
            if not argv:
                continue
            prog = os.path.basename(argv[0].decode("utf-8", "replace"))
            joined = " ".join(a.decode("utf-8", "replace") for a in argv)
            # 只认真正的 CLI 实例：exe 名匹配 且 不是 web/server 常驻模式 且 不是 shell 包装器
            if prog != worker_name:
                continue
            if any(flag in joined for flag in (" web ", "--hostname", "--serve")):
                continue
            if prog in ("bash", "sh", "zsh"):
                continue
            real += 1
        return real >= 1
    except Exception:
        pass
    return False


def scan_log(project: str, tail: int = 50) -> list[dict]:
    """扫日志最后 N 行的 WARNING/ERROR，作为卡片异常的佐证（不是监控主对象）。"""
    log_file = LOG_DIR / f"{datetime.now().strftime('%Y-%m-%d')}.log"
    if not log_file.exists():
        return []
    lines = log_file.read_text(encoding="utf-8", errors="ignore").splitlines()[-tail:]
    events = []
    for line in lines:
        m = re.match(
            r'\[([^\]]+)\]\s*\[(WARNING|ERROR)\]\s*\[([^\]]+)\]\s*\[([^\]]*)\]\s*(.*)',
            line,
        )
        if not m:
            continue
        ts_str, level, proj, phase, msg = m.groups()
        if project and proj != project:
            continue
        tid_m = re.search(r"(TASK-\d{8}-\d{3}|T-\d+)", msg)
        events.append({
            "timestamp": ts_str,
            "level": level,
            "phase": phase,
            "message": msg,
            "task_id": tid_m.group(1) if tid_m else "",
        })
    return events


# ============================================================
# 卡片体检（核心）
# ============================================================

def check_cards(project: str, remediate: bool = False) -> dict:
    """体检所有任务卡片。返回健康报告 + 执行纠偏。"""
    cards = read_cards(project)
    now = time.time()
    results = []

    for c in cards:
        entry = dict(c)
        # 数据错位体检（2026-08-27 OPT-008 事件根因①）：OPT- 行出现在
        # tasks/INDEX.md → sync_index 按前缀路由到 optimizations/ 写状态
        # 必然"任务不存在"→ claim 失败 → dispatch fail-open 照派 → 幽灵死循环。
        # 体检必须直接拉灯并阻断（fail-fast），不能只记日志。
        if c.get("misrouted_opt") and c.get("_opt_in_opt_index") is False:
            entry["issue"] = "数据错位: OPT 卡片落在 tasks/ 目录(sync_index 路由不到)"
            entry["severity"] = "P1"
            entry["stuck"] = False
            results.append(entry)
            continue
        # 状态归一化（INDEX 用中文，代码用英文）
        raw_status = str(c.get("status", ""))
        if raw_status.startswith("[进行中") or raw_status == "in_progress":
            _norm_status = "in_progress"
        elif raw_status.startswith("[完成") or raw_status.startswith("[已完成") or raw_status == "completed":
            _norm_status = "completed"
        elif raw_status.startswith("[失败") or raw_status == "failed":
            _norm_status = "failed"
        elif raw_status.startswith("[等待") or raw_status == "pending":
            _norm_status = "pending"
        elif raw_status.startswith("[认领") or raw_status == "claimed":
            _norm_status = "claimed"
        else:
            _norm_status = raw_status
        entry["_norm_status"] = _norm_status
        if _norm_status == "in_progress":
            claimed = read_claimed_at(project, c["id"])
            duration_min = int((now - claimed) / 60) if claimed else 0
            # 孤儿判定（2026-08-27 OPT-005/006/007 事件）：in_progress 但无
            # claims/{id}.json → 从未被 dispatch 真派发（状态被外部写入或状态
            # 不一致）。worker_alive("-")=True 会让此类卡片永远"存活"，
            # 僵尸检测漏检、安灯恒绿、状态机死锁 19h。判孤儿=僵尸。
            has_claim = (AUTODEV_DIR / "claims" / f"{c['id']}.json").exists()
            # 2026-08-30 15:12 张老师发现"绿灯+任务卡异常"矛盾，根因在此：
            # INDEX.md 的 worker 字段可能是 "-"（dispatch 派发后未回写），
            # 而 claims/{id}.json 里有真实 worker 名。只用 INDEX 的值判定，
            # worker_alive("-")=True 会让已死任务永远"存活"、僵尸漏检、灯恒绿。
            # 修复：INDEX worker 缺失时回退到 claim 里的 worker 名去查进程。
            eff_worker = c["worker"]
            if (not eff_worker or eff_worker == "-") and has_claim:
                try:
                    eff_worker = json.loads(
                        (AUTODEV_DIR / "claims" / f"{c['id']}.json").read_text(
                            encoding="utf-8")
                    ).get("worker") or eff_worker
                except Exception:
                    pass
            alive = worker_alive(eff_worker)
            # 宽限期：刚 claim 2 分钟内进程可能还没起来
            grace = claimed and (now - claimed) <= 120
            stuck = ((not alive) or (not has_claim)) and (not grace)
            orphan = (not has_claim) and c["worker"] == "-"
            entry["duration_min"] = duration_min
            entry["worker"] = eff_worker
            entry["worker_alive"] = alive
            entry["stuck"] = stuck
            entry["orphan"] = orphan
            entry["issue"] = ("孤儿卡片(无claim记录)" if orphan
                              else "僵尸进程" if stuck else "")

            # 活跃度检测（2026-08-26 张老师定规则）：
            # stuck=进程死了(旧逻辑)；active_stalled=进程在但无产出/无心跳(新逻辑)
            # 两种故障互斥——先过僵尸判定，再过活跃度判定
            if not stuck:
                try:
                    _repo = _resolve_repo(project)
                    if _repo:
                        a = activity.task_active(project, c["id"], _repo)
                        entry["active"] = a["active"]
                        entry["stalled"] = a["stalled"]
                        entry["heartbeat_idle_min"] = a["heartbeat_idle_min"]
                        entry["diff_active"] = a["diff_active"]
                        # 三信号之③: IDE 会话 parts 活跃度（2026-08-26 23:52 张老师提示）
                        sid = activity.read_session_id(project, c["id"])
                        if sid:
                            entry["session_id"] = sid
                            s_idle = activity.session_idle_min(sid)
                            entry["session_idle_min"] = round(s_idle, 1) if s_idle is not None else None
                            if s_idle is not None and s_idle < 20:
                                # 会话仍在产出（reasoning/tool 调用新增 part）→ 判活，豁免卡死
                                entry["stalled"] = False
                                entry["issue"] = ""
                        # IDE 在等回答 → 不是卡死，标记等待（answer.py 处置）
                        if entry.get("stalled") and sid:
                            try:
                                import answer as _ans
                                q = _ans.detect_question(sid)
                                if q.get("waiting"):
                                    entry["stalled"] = False
                                    entry["waiting_question"] = True
                                    entry["issue"] = f"等回答: {q.get('question', '')[:60]}"
                            except Exception:
                                pass
                        if entry.get("stalled"):
                            entry["issue"] = f"卡死（{a['stalled_reason']}，{a.get('diff_active')}+{a.get('heartbeat_idle_min')}min）"
                except Exception as e:
                    entry["active_error"] = str(e)[:100]

            if stuck and remediate:
                ok = remediate_zombie(project, c["id"], duration_min)
                entry["action"] = "fail+retry" if ok else "fail+retry失败"
        elif c["status"] == "claimed":
            entry["issue"] = "已认领但未开始"
        elif c["status"] == "failed":
            entry["issue"] = f"已失败(尝试{c['attempts']}次)"
        else:
            entry["issue"] = ""
            entry["duration_min"] = 0
            entry["worker_alive"] = True
            entry["stuck"] = False

        results.append(entry)

    # 日志佐证（仅提取最后 5 条，作为卡片体检的上下文）
    log_evidence = scan_log(project, tail=100)[-5:]

    stuck_tasks = [r for r in results if r.get("stuck")]
    return {
        "project": project,
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "healthy": len(stuck_tasks) == 0,
        "cards": results,
        "stuck": stuck_tasks,
        "log_evidence": log_evidence,
    }


def remediate_zombie(project: str, task_id: str, duration_min: int) -> bool:
    """僵尸纠偏：fail → retry（下次心跳重新派发）。"""
    try:
        r = subprocess.run(
            [sys.executable, str(Path(__file__).parent / "sync_index.py"),
             "fail", "--project", project, "--id", task_id,
             "--reason", f"僵尸进程({duration_min}分钟)"],
            capture_output=True, text=True, timeout=10,
        )
        if r.returncode != 0:
            warn(project, "MONITOR", f"纠偏 fail 失败: {task_id} {r.stderr.strip()}")
            return False
        r = subprocess.run(
            [sys.executable, str(Path(__file__).parent / "sync_index.py"),
             "retry", "--project", project, "--id", task_id],
            capture_output=True, text=True, timeout=10,
        )
        if r.returncode != 0:
            error(project, "MONITOR", f"纠偏 retry 失败: {task_id} {r.stderr.strip()}")
            return False
        info(project, "MONITOR", f"纠偏完成: {task_id} 已 retry")
        return True
    except subprocess.TimeoutExpired:
        error(project, "MONITOR", f"纠偏超时: {task_id}")
        return False


# ============================================================
# run 命令（监控包装：先监控后执行）
# ============================================================

def _gc_stale_claims() -> int:
    """P1-D: 僵尸 claim GC。返回删除数。

    规则（幂等，每日例行）：
    1. claim 的项目目录不存在（项目已删）→ 删
    2. claim 的任务 ID 不在该项目 tasks/INDEX.md 与 optimizations/INDEX.md → 删
    """
    import json as _json
    claims_dir = AUTODEV_DIR / "claims"
    if not claims_dir.exists():
        return 0
    removed = 0
    for f in claims_dir.glob("*.json"):
        try:
            data = _json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            f.unlink(missing_ok=True)  # 坏文件直接删
            removed += 1
            continue
        project = data.get("project", "")
        task_id = data.get("task_id", "") or f.stem
        if not project:
            continue
        proj_dir = AUTODEV_DIR / "projects" / project
        if not proj_dir.exists():
            f.unlink(missing_ok=True)
            removed += 1
            continue
        # 任务是否还在任一 INDEX 里
        found = False
        for idx in [proj_dir / "tasks" / "INDEX.md",
                    proj_dir / "optimizations" / "INDEX.md"]:
            if idx.exists():
                try:
                    if any(f"| {task_id} |" in ln for ln in
                           idx.read_text(encoding="utf-8", errors="ignore").splitlines()):
                        found = True
                        break
                except Exception:
                    pass
        if not found:
            f.unlink(missing_ok=True)
            removed += 1
    return removed


def _task_has_live_process(task_id: str) -> bool:
    """P0-B: 判断任务当前是否真有 IDE 进程在跑（pgrep 实占校验）。

    依据 worker_control 的 pidfile 台账 + pgrep 双重确认。
    pidfile 在 .autodev/pids/{worker}/{project}/{task}.json；进程不在但
    pidfile 残留时以 pgrep 结果为准（台账不可信, 实测教训）。
    """
    import subprocess as _sp
    import os as _os
    # 1) pgrep 硬证据：命令行里带 task_id 的 opencode/IDE 进程
    try:
        r = _sp.run(["pgrep", "-f", task_id], capture_output=True, text=True, timeout=5)
        if r.returncode == 0 and r.stdout.strip():
            my_pid = str(_os.getpid())
            # 排除自己和巡检 shell（pgrep -f 会匹配调用方命令行自身）
            for ln in r.stdout.strip().splitlines():
                pid = ln.strip()
                if pid == my_pid:
                    continue
                try:
                    cmd = _sp.run(["ps", "-o", "cmd=", "-p", pid],
                                  capture_output=True, text=True, timeout=5)
                    c = cmd.stdout or ""
                    # 必须是真正的 IDE 执行进程，排除 shell 包装/巡检命令
                    if c.startswith("/home/tony/.local/bin/opencode") or " dispatch" in c or " execute.py" in c:
                        return True
                except Exception:
                    continue
    except Exception:
        pass
    return False


def check_redispatch(project: str, window_min: int = 60, threshold: int = 3) -> list[dict]:
    """重复派发检测（2026-08-26 死循环事故的盲区补齐）。
    扫描今日日志中「分配: <task_id> →」行，同任务在 window 内出现 ≥threshold 次 → 告警。
    返回疑似死循环任务列表。
    注意：本函数只扫今日日志文件。日志按天归档，跨天循环会天然截断——
    长循环监控由 daemon 模式的跨天指纹累计接管。"""
    import re as _re
    import datetime as _dt
    from collections import defaultdict

    log_file = AUTODEV_DIR / "logs" / (_dt.date.today().strftime("%Y-%m-%d") + ".log")
    if not log_file.exists():
        return []

    now = _dt.datetime.now()
    # task_id -> [(timestamp, worker), ...]
    history: dict[str, list[tuple[_dt.datetime, str]]] = defaultdict(list)
    # 两种派发日志行：dispatch「[自决] 分配: T-x → worker」/ sync_index「T-x claimed by worker at ...」
    pat_assign = _re.compile(
        r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\] \[INFO\] \[" + _re.escape(project)
        + r"\] \[DO\] \[自决\] 分配: (\S+) → (\S+)$"
    )
    pat_claim = _re.compile(
        r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\] \[INFO\] \[" + _re.escape(project)
        + r"\] \[DO\] (\S+) claimed by (\S+) at "
    )
    try:
        lines = log_file.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return []
    for line in lines:
        m = pat_assign.match(line) or pat_claim.match(line)
        if not m:
            continue
        try:
            ts = _dt.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        history[m.group(2)].append((ts, m.group(3)))

    # 交叉校验：只对仍在未完成状态的任务告警（completed = 循环已结束，避免误报/误纠偏）
    live_status = {c["id"]: c["status"] for c in read_cards(project)}
    active_states = {"pending", "claimed", "in_progress"}
    alerts = []
    for tid, events in history.items():
        # 幽灵任务告警（2026-08-27 OPT-008 根因②）：派发历史里存在，
        # 但当前两个 INDEX 都查不到此 ID → 状态写回断链，死循环最凶信号，
        # 必须报警，绝不放行。旧逻辑 None → 跳过 = 最需要报警时哨兵沉默。
        # P1-1 (2026-08-29 复盘): ghost 也加时效——最后派发距今 <30min 的
        # "刚被 PM 清理/合并"条目不报(REQ/RQA 归档是正常动作, 不是死循环)。
        # 老逻辑无时效校验, PM 删卡后 ghost 告警每轮巡检都触发, 红灯锁死产线。
        # 与 P0-2 对齐: REQ-/RQA- 前缀是文档性卡片, 永不进死循环哨兵。
        if tid not in live_status:
            if not tid.startswith("T-"):
                continue
            if (now - events[-1][0]).total_seconds() < 30 * 60:
                continue
            # P0-B (2026-08-29 19:15 复盘): ghost 需进程实占交叉校验。
            # “卡没了”本身可能是 PM 正常清理(今日 T-1085 反复被误锁的根因);
            # 只有「日志说在派发 + 现在仍有 IDE 进程占着这个任务」才是真幽灵。
            # 无进程实占 = 没有东西在烧钱, 降级为 info 不锁产线。
            if not _task_has_live_process(tid):
                continue
            alerts.append({
                "id": tid,
                "count": len(events),
                "window_min": window_min,
                "last_worker": events[-1][1],
                "last_dispatch": events[-1][0].strftime("%H:%M:%S"),
                "current_status": "ghost",
            })
            continue
        if live_status.get(tid) not in active_states:
            continue
        # 时效校验（2026-08-26 安灯自伤修复）：
        # 只在「最后一次派发距今 ≥ stale_min 且仍未完成」时才判死循环。
        # 否则安灯 fail→retry 的自愈重派会被当成第 N 次循环，自愈污染自己的哨兵。
        stale_min = 10
        if (now - events[-1][0]).total_seconds() < stale_min * 60:
            continue
        # 滑动窗口计数
        # P0-F (2026-08-29 21:05 事故): 外因复位不算死循环。
        # dispatch 被信号15(gateway/cron 重启连坐)杀掉后任务自动复位 pending,
        # 这是保护动作不是循环。若失败全为「dispatch 进程被终止」, 直接放行。
        kill_markers = 0
        try:
            log_text = (AUTODEV_DIR / "logs" / (_dt.date.today().strftime("%Y-%m-%d") + ".log")) \
                .read_text(encoding="utf-8", errors="ignore")
            kill_markers = log_text.count(f"[{tid}]") and sum(
                1 for ln in log_text.splitlines()
                if tid in ln and ("信号 15 终止" in ln or "dispatch 进程被终止" in ln)
            )
        except OSError:
            kill_markers = 0
        if kill_markers and kill_markers * 2 >= len(
                [1 for i, (ts, w) in enumerate(events)
                 if (now - ts).total_seconds() < window_min * 60]):
            continue  # 窗口内过半失败是外因终止 → 大概率不是任务自身死循环
        for i, (ts, worker) in enumerate(events):
            window_start = ts - _dt.timedelta(minutes=window_min)
            in_window = [e for e in events[:i + 1] if e[0] >= window_start]
            if len(in_window) >= threshold:
                alerts.append({
                    "id": tid,
                    "count": len(in_window),
                    "window_min": window_min,
                    "last_worker": worker,
                    "last_dispatch": ts.strftime("%H:%M:%S"),
                    "current_status": live_status.get(tid),
                })
                break  # 每任务只报一次
    return alerts


def remediate_redispatch(project: str, alerts: list[dict]) -> list[str]:
    """死循环纠偏：把疑似任务标记 failed（阻断再派发），等待人工/PM 复查。"""
    actions = []
    sync = Path(__file__).parent / "sync_index.py"
    for a in alerts:
        tid = a["id"]
        r = subprocess.run(
            [sys.executable, str(sync), "fail", "--project", project,
             "--id", tid, "--reason", f"疑似死循环:{a['count']}次/{a['window_min']}min"],
            capture_output=True, text=True, timeout=10,
        )
        actions.append(f"{tid}: {'已标记failed阻断' if r.returncode == 0 else '标记失败'}")
    return actions


def scan_log_anomalies(project: str, tail: int = 200) -> list[dict]:
    """日志异常扫描（监控组的日志监控职责，2026-08-26 张老师意见）。
    从今日日志抓近期 ERROR/WARNING，聚类为异常事件：
      - 派发异常（dispatch exception）→ 派发链路坏了
      - git 无变更 → 假执行
      - 任务不存在 → 状态写回断链
      - Worker 卡 busy → 资源泄漏
    只报最近 tail 行内的，避免历史噪音。"""
    import re as _re
    import datetime as _dt
    from collections import Counter

    log_file = AUTODEV_DIR / "logs" / (_dt.date.today().strftime("%Y-%m-%d") + ".log")
    if not log_file.exists():
        return []
    try:
        lines = log_file.read_text(encoding="utf-8", errors="ignore").splitlines()[-tail:]
    except OSError:
        return []

    patterns = {
        "dispatch_exception": ("派发异常", "P1", "派发链路异常（IDE 执行器/代码缺陷），重试大概率无效"),
        "fake_execution": ("git 无变更", "P1", "假执行：任务标完成但无代码产出"),
        "state_writeback_broken": ("任务不存在", "P2", "状态写回断链：任务清单与执行不同步"),
        "worker_stuck_busy": ("仍为 busy", "P2", "Worker 占用未释放，slot 泄漏"),
        "verify_exhausted": ("已达最大重试次数", "P2", "任务重试耗尽转终态 failed"),
    }
    counts: Counter[str] = Counter()
    latest_ts: dict[str, str] = {}
    for ln in lines:
        if "[ERROR]" not in ln and "[WARNING]" not in ln:
            continue
        for key, (kw, _, _) in patterns.items():
            if kw in ln:
                counts[key] += 1
                m = _re.match(r"^\[([\d\- :]+)\]", ln)
                if m:
                    latest_ts[key] = m.group(1).strip()
                break
    now_str = _dt.datetime.now().strftime("%H:%M:%S")
    # 新鲜度过滤（2026-08-26 安灯误报修复）：
    # 异常距今超过 10 分钟 = 已是历史账（多半已被纠偏），不再拉红灯。
    fresh_window = _dt.timedelta(minutes=10)
    out = []
    for k, c in counts.items():
        ts = latest_ts.get(k)
        if ts:
            try:
                t = _dt.datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
                if _dt.datetime.now() - t > fresh_window:
                    continue  # 陈年旧账，跳过
            except ValueError:
                pass
        _, p, adv = patterns[k]
        out.append({"type": k, "count": c, "priority": p, "advice": adv, "scanned_at": now_str})
    return out


# 控制面/监控自身例行环节白名单（CHK-LOG-02 重复刷屏检测豁免）。
# 依据 2026-08-28~30 三天 fallback 日志实测环节频次（3510 行）枚举得出：
#   CHECK 1003 / DO 755   ← 产线环节，保留检测（真实刷屏要抓）
#   NOTIFY 653 / MONITOR 385 / ANDON 21 / HEARTBEAT 357
#   DEPLOY 42 / PLAN 40 / LOG-ANALYSIS 26 / ACTION 7 / STEP0 6
#   ← 监控/控制面例行环节，每周期固定几条，天然周期性重复，不算刷屏。
#   旧实现只豁免 ("CHK","DAEMON")，导致哨兵数自己写的简报日志——
#   2026-08-30 12:08 误报「黄灯超节拍升红: CHK-LOG-02:2类重复」（68+48 次 NOTIFY）。
# 新增监控类环节时必须同步维护此列表。
EXCLUDED_PHASES = frozenset({
    # 监控自身
    "CHK", "DAEMON", "NOTIFY", "MONITOR", "ANDON",
    # 心跳与 PDCA 控制面
    "HEARTBEAT", "DEPLOY", "PLAN", "STEP0", "ACTION", "LOG-ANALYSIS",
})

REPEAT_WINDOW_SEC = 900   # 重复检测时间窗（秒）：稀疏日志下行数窗会跨数小时，以时间为准
REPEAT_THRESHOLD = 20     # 窗内同一模板 ≥ 此数判刷屏


def scan_log_repetition(project: str, tail: int = 400) -> list[dict]:
    """日志重复模式检测（2026-08-27 日志风暴 15 轮无人察觉的盲区）。

    对消息正文做指纹（去时间戳/任务号/数字），同一指纹在时间窗内出现
    ≥REPEAT_THRESHOLD 次 → 判"重复刷屏"异常。
    典型案例：`[dispatch] [OPT] 任务描述N字,自动拆为N子步骤` 同组合刷 100+ 条。
    与 scan_log_anomalies（关键词聚类）互补：那个抓"单条异常"，这个抓"模式重复"。

    窗口语义（2026-08-30 修正）：tail 仅作行数上限，实际窗口由
    REPEAT_WINDOW_SEC 时间窗决定。原实现纯按行数取 tail=400，在低日志量
    时段（00:34→06:19 有 5.5h 近乎无日志）400 行横跨近 6 小时，把
    "6 小时发 6 次简报"误判成刷屏。
    """
    import re as _re
    import datetime as _dt
    from collections import Counter

    log_file = AUTODEV_DIR / "logs" / (_dt.date.today().strftime("%Y-%m-%d") + ".log")
    if not log_file.exists():
        return []
    try:
        all_lines = log_file.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return []

    def _parse_ts(ln: str):
        m = _re.match(r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]", ln)
        if not m:
            return None
        try:
            return _dt.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None

    newest = _parse_ts(all_lines[-1]) if all_lines else None
    if newest is None:
        return []
    cutoff = newest - _dt.timedelta(seconds=REPEAT_WINDOW_SEC)
    # 自末尾向前收集，受时间窗与行数上限双重约束
    window: list[str] = []
    for ln in reversed(all_lines):
        ts = _parse_ts(ln)
        if ts is not None and ts < cutoff:
            break
        window.append(ln)
        if len(window) >= tail:
            break
    window.reverse()

    fingerprints: Counter[str] = Counter()
    example: dict[str, str] = {}
    oldest = newest
    for ln in window:
        m = _re.match(r"^\[[\d\- :]+\] \[(?:INFO|WARNING|ERROR)\] \[([^\]]*)\] \[([^\]]*)\] (.*)", ln)
        if not m:
            continue
        proj, phase, msg = m.groups()
        if proj != project:
            continue
        # 监控/控制面自身的例行日志天然周期性重复，不算刷屏异常，否则哨兵报警自己
        if phase in EXCLUDED_PHASES:
            continue
        ts = _parse_ts(ln)
        if ts is not None and ts < oldest:
            oldest = ts
        # 指纹 = 环节 + 消息模板（数字/任务号/ID 全部抹平）
        tmpl = _re.sub(r"\d+", "N", msg)
        tmpl = _re.sub(r"(T-|OPT-|RQA-|TASK-)\w+", r"\1X", tmpl)
        tmpl = tmpl[:120]
        fp = f"{phase}|{tmpl}"
        fingerprints[fp] += 1
        example.setdefault(fp, msg[:100])
    span = int((newest - oldest).total_seconds())
    out = []
    for fp, c in fingerprints.most_common(10):
        if c >= REPEAT_THRESHOLD:
            phase, tmpl = fp.split("|", 1)
            out.append({
                "type": "log_repetition", "count": c, "priority": "P2",
                "phase": phase, "template": tmpl, "example": example[fp],
                "window_span_sec": span,
                "advice": f"同一日志模式 {c} 次重复于 {span}s 内（阈值{REPEAT_THRESHOLD}，"
                          f"时间窗{REPEAT_WINDOW_SEC}s）：疑似循环重算或死循环刷屏，查上游调用方",
            })
    return out


# ============================================================
# daemon 模式（张老师 2026-08-27 设计：独立异步监控进程）
# ============================================================
# 判据：autodev_active（config.json）= 1 时启动，0 时优雅退出
# 周期：30s 一轮，逐项执行 assets/checklist*.md 的 CHK 块
# 输出：每轮结果逐项写日志（[CHK] pass/fail），轮总结写 [DAEMON]
# 处置：绿=正常 / 黄=自愈+观察 / 红=停线（kill 生产线进程）+拉安灯+RCA
# 重复故障：同指纹异常连续出现→第2次起自动触发 rca.py（先修工具再生产）

DAEMON_INTERVAL = 30  # 秒
IDLE_INTERVAL = 300  # 空闲模式轮询周期（旗子=0：只巡 HERMES 层）

# ── 安灯状态机（张老师 2026-08-30 定调，TPS Andon 语义）──────────────
# 🟢→🟡 异常拉灯（自动/人工 pull），产线不停，起节拍倒计时，通知张老师
# 🟡→🟢 节拍内自愈 → daemon 自动复位（记 MTTR）
# 🟡→🔴 超节拍未愈 / P1 直接红 → 停线+互锁+通知张老师+唤醒小美
# 🔴→🟢 小美修复+测试通过后人工 pull 复位（解锁+复产+通知）
# 复位动作统一 = pull（黄灯闪烁中再拉=确认解决；红灯时拉=修复完成复产）
TAKT_TIME_SEC = 300        # 节拍：黄灯允许的自愈窗口（秒）
HERMES_BIN = "/home/tony/.local/bin/hermes"  # 唤醒小美用的 CLI（绝对路径，daemon 环境无 ~/.local/bin）
ANDON_WAKE_DIR = AUTODEV_DIR / ".andon-wake"  # 唤醒小美的防重入标记目录


def _andon_path(project: str) -> Path:
    return AUTODEV_DIR / "projects" / project / "andon.json"


def andon_read(project: str) -> dict:
    """读安灯状态（缺文件=绿）。唯一状态源是 andon.json。"""
    try:
        return json.loads(_andon_path(project).read_text(encoding="utf-8"))
    except Exception:
        return {"light": "green", "events": []}


def andon_write(project: str, light: str, msg: str,
                findings: list | None = None, actions: list | None = None,
                actor: str = "monitor") -> dict:
    """推进灯色并记账本（唯一写入口）。返回写后的完整状态。"""
    st = andon_read(project)
    now_s = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    ev = {"ts": now_s, "light": light, "msg": msg[:300],
          "findings": findings or [], "actions": actions or [], "actor": actor}
    # MTTR：升黄时记 pulled_at，复位/升红时结清
    if light == "yellow" and st.get("light") != "yellow":
        st["pulled_at"] = now_s
    if light in ("green", "red") and st.get("pulled_at"):
        p = st.pop("pulled_at")
        try:
            mttr = (datetime.now() - datetime.fromisoformat(p)).total_seconds()
            ev["mttr_sec"] = int(mttr)
        except ValueError:
            pass
    st["light"] = light
    st["last_event"] = ev
    st.setdefault("events", []).append(ev)
    st["events"] = st["events"][-50:]
    try:
        _andon_path(project).parent.mkdir(parents=True, exist_ok=True)
        _andon_path(project).write_text(
            json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as e:
        warn(project, "ANDON", f"andon.json 写入失败: {e}", dest="monitor")
    return st


def _yellow_elapsed(project: str) -> float:
    """黄灯已持续秒数（从 pulled_at 起算）。非黄灯返回 0。"""
    st = andon_read(project)
    if st.get("light") != "yellow" or not st.get("pulled_at"):
        return 0.0
    try:
        return (datetime.now() - datetime.fromisoformat(st["pulled_at"])).total_seconds()
    except ValueError:
        return 0.0


def _wake_agent(project: str, reasons: str) -> bool:
    """红灯 → 唤醒小美自主处置（hermes chat -q 一次性会话，异步 setsid）。

    防重入：ANDON_WAKE_DIR/<project>.run 标记存在且未超时 → 跳过。
    代理指令：暂停生产 → 处置 → 测试通过 → pull 复位。
    """
    import tempfile
    run_flag = ANDON_WAKE_DIR / f"{project}.run"
    try:
        if run_flag.exists():
            age = time.time() - run_flag.stat().st_mtime
            if age < WAKE_AGENT_TIMEOUT:
                info(project, "ANDON",
                     f"唤醒小美跳过（已在处置中, {int(age)}s）", dest="monitor")
                return False
            run_flag.unlink(missing_ok=True)  # 超时视为处置卡死，允许重派
        ANDON_WAKE_DIR.mkdir(parents=True, exist_ok=True)
        run_flag.write_text(f"{datetime.now().isoformat()}\n{reasons[:300]}")
    except OSError as e:
        warn(project, "ANDON", f"唤醒标记写入失败(仍继续唤醒): {e}", dest="monitor")

    prompt = (
        f"【安灯红灯·产线停线】项目 {project} 安灯已变红：{reasons[:500]}\n"
        f"你的职责（按序执行，不要反问）：\n"
        f"1. 暂停全部生产：确认 dispatch/execute 无残留进程（红灯已自动停线+互锁）\n"
        f"2. 集中处置：读 ~/.hermes/.autodev/projects/{project}/ 下 red_lock.json、"
        f"andon.json、相关任务卡，做全链路根因分析并修复\n"
        f"3. 测试通过：跑项目回归测试确认证实修复\n"
        f"4. 恢复生产：python3 ~/.hermes/skills/normdist/autodev/scripts/monitor.py "
        f"pull --project {project}（复位绿灯+解锁+复产）\n"
        f"5. 向张老师飞书汇报处置结果（复用 notify.py）\n"
        f"铁律：不得跳过测试直接复位；修复动作遵守 AutoDev PM 角色分工（改产线代码走 IDE）。"
    )
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False,
                                         prefix=f"andon-wake-{project}-") as tf:
            tf.write(prompt)
            prompt_path = tf.name
        subprocess.Popen(
            [HERMES_BIN, "chat", "-q", prompt, "--yolo",
             "--max-turns", "40"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, cwd="/home/tony")
        info(project, "ANDON", f"🚨 已唤醒小美处置红灯（异步, 指令文件 {prompt_path}）",
             dest="monitor")
        return True
    except Exception as e:  # noqa: BLE001
        warn(project, "ANDON", f"唤醒小美失败: {e}", dest="monitor")
        run_flag.unlink(missing_ok=True)
        return False


IDLE_EXIT_ROUNDS = 3  # 连续 3 轮守夜无工作 → 下班（15min 确认，防建卡间隙误退）
WAKE_AGENT_TIMEOUT = 3600  # 唤醒小美标记有效期（秒）：超时视为处置卡死，允许重派
RETENTION_DEFAULT = 30  # 监控日志留存天数（张老师 2026-08-27 暂定 30 天，config 可调）
RCA_SILENCE_SEC = 4 * 3600  # 同指纹 RCA 静默期：4h 内不重复建卡
# 监控周期简报（张老师 2026-08-27 12:40 需求：每轮监控后飞书简报，正常/异常二态）
DIGEST_INTERVAL_SEC = 60  # 简报间隔（初定 1 分钟，config monitor_digest_interval_sec 可调）
DIGEST_ENV_DISABLE = "AUTODEV_MONITOR_DIGEST"


def _digest_interval() -> int:
    """读 config.json monitor_digest_interval_sec。收口：走 config.py。"""
    return int(cfg.get("monitor_digest_interval_sec", DIGEST_INTERVAL_SEC)
               or DIGEST_INTERVAL_SEC)


def _digest_action(r: dict) -> str:
    """异常项的处置方案文案（与 daemon 处置逻辑一致）。"""
    if r.get("on_fail") in ("red", "red_if_p1"):
        return "红灯停线+互锁+触发RCA"
    if r.get("on_fail") == "yellow_remediate":
        return "黄灯自愈（已执行纠偏）"
    return "黄灯观察（累计3轮触发RCA）"


def _active_project() -> str | None:
    """当前活跃项目。收口：唯一来源是 config.json 的 active_project（config.py）。"""
    return cfg.active_project()


def _agent_name() -> str:
    """报告人员名：只读 config.json 的 agent_name 字段，不解析 SOUL.md（零 token）。
    由各代理执行 init.py 时填入自己的名字（张老师 2026-08-30 定则）；
    字段缺失/为空时返回兜底名，绝不回退去读 SOUL。"""
    return cfg.agent_name()


def _line_state(project: str) -> str:
    """产线状态圆点（=安灯状态，只有圆点不带文字；张老师 2026-08-30）。

    判定顺序：红灯互锁 > andon.json 灯色 > 默认绿。
    红灯锁存在即代表派发被拦截、产线实停，灯色必须 🔴——否则会出现
    "绿灯+任务卡异常"的矛盾（2026-08-30 15:12 张老师发现：红灯锁 12:08 激活
    持续拦截派发，灯色却因 light 字段已被处置动作改成 green 而显示绿）。
    """
    if red_locked():
        return "🔴"
    try:
        d = json.loads((AUTODEV_DIR / "projects" / project / "andon.json").read_text(encoding="utf-8"))
        light = (d.get("light") or "green").lower()
        return {"red": "🔴", "yellow": "🟡"}.get(light, "🟢")
    except Exception:
        return "🟢"


def _task_card_summary(red_lock: dict | None = None) -> tuple[int, int, bool]:
    """统计活跃项目任务卡（张老师 2026-08-30 定则：只统计当前活跃项目）：
    返回 (n, m, normal)。
    n = 当前 in_progress 卡数；m = 未完成(pending+in_progress)卡数。
    只遍历 config.json active_project 指定的项目；非活跃项目的卡片不纳入统计
    （历史/测试项目如 autodev、autodev-skill 的遗留卡不再拉高监控异常）。
    判定：红锁激活→异常；无红锁且(n>0 或 m==0)→正常；m>0 且 n==0(有活没人在干)→异常。"""
    n = m = 0
    active = _active_project()
    if active:
        projects = [active]
    else:
        # 兜底：未配置活跃项目时维持旧行为（遍历全部），避免静默漏检
        projects_dir = AUTODEV_DIR / "projects"
        projects = [p.name for p in projects_dir.iterdir() if p.is_dir()] if projects_dir.exists() else []
    for pname in projects:
        for c in read_cards(pname):
            st = (c.get("status") or "").lower()
            if st == "claimed":
                st = "in_progress"
            if st == "in_progress":
                n += 1
                m += 1
            elif st == "pending":
                m += 1
    if red_lock:
        return n, m, False
    normal = (n > 0) or (m == 0)
    return n, m, normal


def next_report_id() -> str:
    """监控报告编号：MON-YYMMDD-NNNN（张老师 2026-08-30 14:15 定稿）。

    两位年 + 月日 + 4 位日内序号，序号按天重置：例 MON-260830-0003。
    跨天时检测到 date 字段变化，序号从 1 重新起编。
    序号持久化 .autodev/.report_seq.json，fcntl.flock 排他锁包住读-改-写防并发撞号。
    失败兜底：JSON 损坏/读不到时从 1 起编，编号失败绝不阻断简报。
    历史：12:21 MONITOR-YYYYMMDD-HHMMSS → 13:47 monitor+6位序号 → 14:12 MON-YYYYMMDD-HHMMSS
    → 14:15 本格式（同日四次，教训见 CHANGELOG 1.8.3）。
    """
    import fcntl
    seq_path = AUTODEV_DIR / ".report_seq.json"
    today = datetime.now().strftime("%Y%m%d")
    nxt = 1
    try:
        seq_path.parent.mkdir(parents=True, exist_ok=True)
        with open(seq_path, "a+") as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            try:
                f.seek(0)
                raw = f.read().strip()
                obj = json.loads(raw) if raw else {}
                if obj.get("date") != today:   # 跨天/文件损坏 → 序号重置
                    nxt = 1
                else:
                    nxt = int(obj.get("seq", 0)) + 1
            except (ValueError, json.JSONDecodeError, TypeError):
                nxt = 1
            f.seek(0)
            f.truncate()
            json.dump({"date": today, "seq": nxt}, f)
            # 必须先刷盘再解锁：dump 只写 Python 缓冲区，若解锁后才随 close 刷盘，
            # 下一个进程读到旧内容会算出同一 nxt → 撞号（08-30 实测 24 进程出 19 唯一）
            f.flush()
            os.fsync(f.fileno())
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        return f"MON-{datetime.now().strftime('%y%m%d')}-{nxt:04d}"
    except Exception as e:  # noqa: BLE001 — 编号失败不阻断简报
        warn("-", "DAEMON", f"报告编号生成失败(兜底): {e}", dest="monitor")
        return f"MON-{datetime.now().strftime('%y%m%d')}-0001"


def _send_digest(project: str, results: list, active: bool, red_lock: dict | None = None,
                 night_count: int = 0) -> None:
    """每轮巡检后飞书简报 — 五段式 markdown（张老师 2026-08-30 定稿）。

    ①标题 ##  ②元信息 >  ③项目信息（正文小一号） ④报告内容  ⑤工作提示 >
    格式依据 markdown-feishu 技能实证结论：飞书 DM text 消息渲染 H1/H2 与引用块；
    不支持代码块/H3+，故全文不用反引号、不用 ### 以上标题。
    组映射: 开发工具=HERMES+IDE, 工作日志=LOG, 代码产出=CARD。
    n/m = 异常数/该组总数。全绿静默选项：AUTODEV_MONITOR_DIGEST=green_silence。
    night_count: 巡夜连续无工作轮数（0=非巡夜），非 0 时工作提示段带巡检计数。"""
    import os as _os
    if _os.getenv(DIGEST_ENV_DISABLE, "1") in ("0", "false", "False"):
        return
    try:
        from notify import send_digest
    except ImportError:
        return
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    report_id = next_report_id()  # monitor + 6位连续序号（张老师 2026-08-30 13:47 改：不再用时间日期）

    # 报告内容三组（顺序：开发工具 / 工作日志 / 代码产出）
    groups = [
        ("开发工具", ("HERMES", "IDE")),
        ("工作日志", ("LOG",)),
        ("代码产出", ("CARD",)),
    ]
    fails = [r for r in results if not r["pass"]]

    def _count(prefixes):
        grp = [r for r in results if r["id"].split("-")[1] in prefixes]
        ok = sum(1 for r in grp if r["pass"])
        return ok, len(grp)

    # ①标题 ②元信息 ③项目信息
    paras = []  # E 方案段落列表：每段一个 md 元素，段间用空行元素分隔
    paras.append("## 【AutoDev】系统监控报告")
    paras.append(f"> 报告编号：{report_id}\n> 报告时间：{ts}\n> 报告人员：{_agent_name()}")
    paras.append(f"项目名称：{project}")
    card_n, card_m, card_normal = _task_card_summary(red_lock)
    paras[-1] += f"\n任务卡片：{'正常' if card_normal else '异常'}（{card_n}/{card_m}）"

    # ④报告内容：产线状态（首行，纯圆点）+ 三组统计
    content_lines = [f"产线状态：{_line_state(project)}"]
    for name, prefs in groups:
        ok, tot = _count(prefs)
        if tot <= 0:
            continue
        state = f"异常（{tot - ok}/{tot}）" if (tot - ok) else f"正常（{tot}/{tot}）"
        content_lines.append(f"{name}：{state}")
    paras.append("\n".join(content_lines))

    # ⑤工作提示（引用块）：异常处置 / 巡夜提示 / 红灯停线，非 0 才有
    tip_lines: list[str] = []
    if red_lock:
        tip_lines.append("产线已停，等人工复位（monitor.py unlock）")
        tip_lines.append(f"停线原因：{str(red_lock.get('reason', ''))[:100]}")
    for r in fails:
        mark = "🔴" if r.get("on_fail") in ("red", "red_if_p1") else "🟡"
        tip_lines.append(f"{mark} {r['id']} {str(r.get('detail', ''))[:55]} → {_digest_action(r)}")
    if night_count > 0:
        tail = "，本轮巡检后监控将自动退出" if night_count >= IDLE_EXIT_ROUNDS else \
            f"，连续 {IDLE_EXIT_ROUNDS} 次无工作后监控自动退出"
        tip_lines.append(f"巡夜第 {night_count} 次：待办任务 {card_m} 张{tail}")
    if tip_lines:
        # 引用块多行：首行挂 "工作提示：" 前缀并带第一条，后续行仅 "> " 续行
        paras.append("> 工作提示：" + tip_lines[0] + "".join(f"\n> {t}" for t in tip_lines[1:]))
    elif not _os.getenv(DIGEST_ENV_DISABLE, "") == "green_silence":
        paras.append("> 工作提示：无")

    # text 参数保留纯文本降级口径（单换行拼接，供 notify 日志与降级用）
    text = "\n".join(paras)
    try:
        send_digest(project, text, segments=paras)
    except Exception:
        pass

# daemon 持久化状态（systemd 重启后恢复；张老师 2026-08-27 P0-2）
STATE_FILE = AUTODEV_DIR / "monitor_state.json"
# 红灯互锁锁文件（人工复位才清；P0-1：防心跳自动复活产线）
RED_LOCK = AUTODEV_DIR / "red_lock.json"
# 单实例锁
PID_FILE = AUTODEV_DIR / "monitor.pid"
# 守护进程心跳文件（每轮巡检写入；超时未更新=进程冻结，需 watchdog 兜底拉起）
HEARTBEAT_FILE = AUTODEV_DIR / "monitor.heartbeat"
# 心跳超时阈值：daemon 每轮 <=30s 写一次，5 分钟无心跳判定冻结（张老师 2026-08-28 OPT-012）
DAEMON_HEARTBEAT_TIMEOUT = 5 * 60


def _write_heartbeat() -> None:
    """写守护进程心跳时间戳（每轮巡检调用）。"""
    try:
        HEARTBEAT_FILE.write_text(
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"), encoding="utf-8")
    except Exception:
        pass


def daemon_heartbeat_age() -> float | None:
    """距上次心跳的秒数；无心跳文件返回 None。"""
    try:
        ts = datetime.strptime(HEARTBEAT_FILE.read_text().strip(), "%Y-%m-%d %H:%M:%S")
        return (datetime.now() - ts).total_seconds()
    except Exception:
        return None


def _monitor_health() -> dict:
    """评估 daemon 健康度（纯逻辑，供 execute.py preflight 与 watchdog 共用）。

    返回: {"alive", "heartbeat_age", "healthy", "reason"}
      - alive: 进程在跑（pid 文件 + 进程活性）
      - healthy: alive 且心跳未超时（alive 但心跳冻结也算不健康）
      - reason: 不健康原因（healthy 时为空）
    """
    alive = daemon_running()
    if not alive:
        return {"alive": False, "heartbeat_age": daemon_heartbeat_age(),
                "healthy": False, "reason": "daemon 进程未运行"}
    age = daemon_heartbeat_age()
    if age is None or age > DAEMON_HEARTBEAT_TIMEOUT:
        return {"alive": True, "heartbeat_age": age,
                "healthy": False,
                "reason": f"daemon 心跳冻结（{age:.0f}s 无更新，阈值 {DAEMON_HEARTBEAT_TIMEOUT}s）"}
    return {"alive": True, "heartbeat_age": age, "healthy": True, "reason": ""}


def _load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"fail_streaks": {}, "rca_fired": [], "rca_silence": {}}


def _save_state(state: dict) -> None:
    try:
        STATE_FILE.write_text(
            json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass


def _acquire_singleton() -> bool:
    """单实例锁：已有活 daemon 则 False（systemd 拉起+手动拉起并存时防双跑）。"""
    if PID_FILE.exists():
        try:
            old = int(PID_FILE.read_text().strip())
            os.kill(old, 0)  # 活着抛 ProcessLookupError
            return False
        except (ProcessLookupError, ValueError):
            pass  # 陈旧 pid 文件，接管
    PID_FILE.write_text(str(os.getpid()))
    return True


def _release_singleton() -> None:
    try:
        if PID_FILE.exists() and int(PID_FILE.read_text().strip()) == os.getpid():
            PID_FILE.unlink()
    except Exception:
        pass


def _set_red_lock(reason: str, reds: list) -> None:
    try:
        RED_LOCK.write_text(json.dumps({
            "reason": reason[:300], "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "reds": [{"id": r["id"], "detail": str(r.get("detail", ""))[:200]} for r in reds],
        }, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass


def red_locked() -> dict | None:
    """红灯锁状态：有锁返回内容，无锁 None。execute.py 启动前必须检查。"""
    try:
        return json.loads(RED_LOCK.read_text(encoding="utf-8"))
    except Exception:
        return None


# ── PM 活跃锁（2026-08-29 张老师指示：心跳只踢一脚，不打扰手动工作）───────────
# 根因：13:34 心跳看到 in_progress=0（T-1080 刚被 CHECK 误判 failed），
# 误判"系统空闲"派发 T-1081/T-1082，与 PM 手动验收/派发撞车。
# 修复：手动 execute.py（带 --task-id）期间写活跃锁；心跳派发前查锁，
# 有锁则跳过本轮派发。30 分钟超时自动失效，防死锁。
PM_ACTIVE_LOCK = AUTODEV_DIR / "pm_active_lock.json"
PM_ACTIVE_LOCK_TTL = 30 * 60  # 秒


def pm_acquire_lock(task_id: str = "", worker: str = "") -> None:
    """PM 手动派发/验收前上锁。幂等：重复调用刷新时间戳。"""
    try:
        PM_ACTIVE_LOCK.write_text(json.dumps({
            "task_id": task_id, "worker": worker,
            "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "epoch": time.time(),
        }, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass


def pm_release_lock() -> None:
    """PM 手动工作结束清锁。文件不存在时静默。"""
    try:
        PM_ACTIVE_LOCK.unlink(missing_ok=True)
    except Exception:
        pass


def pm_lock_active() -> dict | None:
    """PM 活跃锁检查：有效返回锁内容，过期/无锁返回 None（并顺手清过期锁）。"""
    try:
        data = json.loads(PM_ACTIVE_LOCK.read_text(encoding="utf-8"))
    except Exception:
        return None
    epoch = data.get("epoch") or 0
    if not epoch or (time.time() - epoch) > PM_ACTIVE_LOCK_TTL:
        pm_release_lock()  # 过期自动清，防死锁
        return None
    return data


def _has_work(project: str) -> bool:
    """自主感知产线是否在干活（张老师 2026-08-27 定：daemon 独立运作，不依赖 execute 旗子）：
    dispatch 进程在跑 or 任务池有 in_progress 卡 → active；否则 idle。"""
    try:
        r = subprocess.run(["pgrep", "-f", "dispatch.py --project"],
                           capture_output=True, text=True, timeout=5)
        if r.stdout.strip():
            return True
    except Exception:
        pass
    try:
        cards = read_cards(project)
        return any(c.get("status") in ("in_progress", "pending") for c in cards)
    except Exception:
        return False


STOP_FLAG_DIR = AUTODEV_DIR / "stop-line"  # 项目级停工旗子目录（2026-08-30 张老师：停工/开工成对）


def _ensure_production_running(project: str) -> None:
    """P0-E: daemon 守望续跑——有活但没人在干时, 拉起 execute 链。

    条件(全满足才拉)：
    1. 有 pending 卡(重派源) — in_progress 但 dispatch 死了的情况由
       CHK-CARD 的僵尸检测复位回 pending, 下一轮再拉
    2. dispatch.py 不在跑(幂等: 在跑=no-op)
    3. 无红灯锁(停线状态禁止自动续产)
    4. 距上次拉起 ≥ RESPAWN_COOLDOWN(120s, 防循环拉起)
    execute.py 内部已 setsid 脱离 + start_new_session, daemon 死了它也活着。
    """
    import time as _time
    RESPawn_marker = AUTODEV_DIR / f"respawn-{project}.ts"
    try:
        if _stop_line_active(project):
            return  # 停工旗在：daemon 允许活着（监控/巡检照常），但不续跑产线
        if RESPawn_marker.exists() and _time.time() - RESPawn_marker.stat().st_mtime < 120:
            return  # 冷却期内
        if red_locked():
            return
        cards = read_cards(project)
        if not any(c.get("status") == "pending" for c in cards):
            return
        r = subprocess.run(["pgrep", "-f", "dispatch.py --project"],
                           capture_output=True, text=True, timeout=5)
        if r.stdout.strip():
            return  # 已在产
        # 拉起 execute.py（守护整链: ensure daemon + monitor run + dispatch）
        import subprocess as _sp
        log_dir = AUTODEV_DIR / "dispatch"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / f"respawn-{project}-{datetime.now().strftime('%Y%m%d-%H%M%S')}.log"
        with open(log_file, "w") as f:
            _sp.Popen(
                [sys.executable, str(Path(__file__).resolve().parent / "execute.py"),
                 "--project", project],
                stdout=f, stderr=_sp.STDOUT,
                start_new_session=True,  # 脱离 daemon 进程组, daemon 重启不连坐
            )
        RESPawn_marker.touch()
        info(project, "DAEMON",
             f"P0-E 守望续跑: 发现 pending 但 dispatch 不在, 已拉起 execute.py "
             f"(log={log_file.name})", dest="monitor")
    except Exception as e:
        error(project, "DAEMON", f"守望续跑异常(不阻断巡检): {e}", dest="monitor")


def daemon_running() -> bool:
    """daemon 是否在跑（pid 文件 + 进程活性）。"""
    if not PID_FILE.exists():
        return False
    try:
        os.kill(int(PID_FILE.read_text().strip()), 0)
        return True
    except (ProcessLookupError, ValueError):
        return False


def _cmd_ensure(args: argparse.Namespace) -> int:
    """ensure：daemon 在跑就 no-op，没跑就后台拉起（幂等，技能任何入口可调）。

    数据源唯一原则（2026-08-31 修复）：未显式指定 --project 时，不向 daemon
    传 --project 参数——让 daemon 自己读 config.json 的 active_project。
    旧实现把 None 拼成字符串 "None" 传过去，导致 daemon 2588 行的
    `is None` 判断失效、永远用不上活跃项目。
    """
    if daemon_running():
        print(f"daemon 已在跑 (pid={PID_FILE.read_text().strip()})")
        return 0
    cmd = [sys.executable, str(Path(__file__).resolve()), "daemon"]
    if args.project:
        cmd += ["--project", args.project]
    p = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True)
    print(f"daemon 已拉起 (pid={p.pid})")
    return 0


def _cmd_watchdog(args: argparse.Namespace) -> int:
    """watchdog：daemon 健康兜底（systemd/cron 定时调用）。

    评估 daemon 健康度（进程存活 + 心跳新鲜度）；不健康则自动 ensure 拉起，
    拉起失败则告警（返回非 0）。输出 JSON 便于外部监控采集。

    OPT-012：解决「daemon 死亡全天无人拉起」——技能调用外的守护兜底。
    """
    project = args.project
    health = _monitor_health()
    if health["healthy"]:
        print(json.dumps({"status": "ok", **health}, ensure_ascii=False))
        return 0
    warn(project, "WATCHDOG",
         f"daemon 不健康({health['reason']})，尝试 ensure 兜底拉起", dest="monitor")
    rc = _cmd_ensure(args)
    if rc != 0:
        error(project, "WATCHDOG", f"ensure 拉起失败（rc={rc}）", dest="monitor")
        print(json.dumps({"status": "fail", "action": "ensure_failed", **health},
                         ensure_ascii=False))
        return 1
    # ensure 后重新评估（确保真拉起）
    health2 = _monitor_health()
    if health2["healthy"]:
        print(json.dumps({"status": "recovered", "action": "ensure", **health2},
                         ensure_ascii=False))
        return 0
    error(project, "WATCHDOG",
          f"ensure 已执行但 daemon 仍不健康（{health2['reason']}）", dest="monitor")
    print(json.dumps({"status": "fail", "action": "ensure_no_effect", **health2},
                     ensure_ascii=False))
    return 1



def _cmd_stop(args: argparse.Namespace) -> int:
    """stop：优雅停 daemon。"""
    if not daemon_running():
        print("daemon 未在跑")
        return 0
    pid = int(PID_FILE.read_text().strip())
    try:
        os.kill(pid, signal.SIGTERM)
        print(f"已向 daemon (pid={pid}) 发送 SIGTERM")
        return 0
    except ProcessLookupError:
        print("进程已不存在")
        return 0


def _stop_line_active(project: str) -> bool:
    """项目停工旗是否存在。旗在 = 产线应停（开工前必须先清旗）。"""
    return (STOP_FLAG_DIR / f"{project}.flag").exists()


def _find_pids(pattern: str) -> list[int]:
    """按 /proc 精确探测匹配 pattern 的真实进程 pid（排除 pgrep 自身与调用者链）。

    不用 `pkill -f`：记忆教训——`pkill -f` 会自匹配当前 shell 把调用者杀掉。
    这里只返回 pid 列表，由调用方决定是否杀。
    """
    try:
        r = subprocess.run(["pgrep", "-f", pattern], capture_output=True,
                           text=True, timeout=5)
        pids = []
        self_pid = os.getpid()
        ppid = os.getppid()
        for p in [x.strip() for x in r.stdout.split() if x.strip().isdigit()]:
            pid = int(p)
            if pid in (self_pid, ppid):
                continue
            # 读 /proc 确认 cmdline 真的含 pattern（过滤 pgrep 残留/误匹配）
            try:
                cl = open(f"/proc/{pid}/cmdline", "rb").read().decode("utf-8", "replace")
            except OSError:
                continue
            if pattern in cl and "worker_control" not in cl:
                pids.append(pid)
        return pids
    except Exception:
        return []


def _cmd_stop_line(args: argparse.Namespace) -> int:
    """stop-line：项目级停工（张老师 2026-08-30：停工/开工成对，替代裸杀进程）。

    语义（与 daemon 巡检的"红灯停线"区分——这里是用户主动全停）：
    1. 落停工旗（stop-line/<proj>.flag）——daemon 守望续跑见到旗不复活产线
    2. 优雅停 worker：优先 worker_control 阶梯信号（SIGINT→TERM→KILL，给 opencode
       收尾机会，避免 08-29 写文件瞬间被打断留半成品），无 pidfile 则兜底杀进程树
    3. 停 dispatch/execute 进程树（_halt_production_line）
    4. 卡片回滚：in_progress → pending（sync_index retry，不 bump attempts——
       停工不是任务失败，不消耗重试次数）
    5. 停 daemon（监控也停，张老师明确"监控脚本也应该停止"）
    6. 安灯记账 + 通知
    """
    proj = args.project
    reason = args.reason or "人工停工"
    actions = []

    # 1. 落停工旗（先落旗再杀进程，防止杀进程到停 daemon 之间的窗口被 daemon 续跑）
    STOP_FLAG_DIR.mkdir(parents=True, exist_ok=True)
    flag = STOP_FLAG_DIR / f"{proj}.flag"
    flag.write_text(f"{reason}\n{datetime.now().strftime('%F %T')}\n", encoding="utf-8")
    actions.append("落停工旗")

    # 2. 优雅停 worker（worker_control 阶梯信号）
    try:
        import worker_control
        for pf in worker_control.list_running():
            if pf.get("project") != proj or not pf.get("alive"):
                continue
            res = worker_control.stop_by_flag(
                pf.get("worker", "opencode"), proj, pf.get("task_id", ""),
                reason="stop-line", poll_timeout=args.grace)
            actions.append(f"stop worker {pf.get('task_id')} "
                           f"({res.get('signal')}, {res.get('elapsed')}s)")
    except Exception as e:
        warn(proj, "STOP-LINE", f"worker_control 停 worker 失败，走兜底: {e}")

    # 3. 兜底 + 停 dispatch/execute 进程树
    actions.extend(_halt_production_line(proj, reason))

    # 4. 卡片回滚 in_progress → pending
    rolled = 0
    try:
        cards = read_cards(proj)
        for c in cards:
            if c.get("status") == "in_progress":
                r = subprocess.run(
                    [sys.executable, str(Path(__file__).parent / "sync_index.py"),
                     "retry", "--project", proj, "--id", c["id"]],
                    capture_output=True, text=True, timeout=10)
                if r.returncode == 0:
                    rolled += 1
                    actions.append(f"回滚 {c['id']} → pending")
    except Exception as e:
        warn(proj, "STOP-LINE", f"卡片回滚异常: {e}")

    # 5. 停 daemon（监控也停）
    if daemon_running():
        try:
            os.kill(int(PID_FILE.read_text().strip()), signal.SIGTERM)
            actions.append("停 daemon")
        except (ProcessLookupError, ValueError):
            pass
        time.sleep(1.0)

    # 6. 安灯记账 + 通知
    andon_write(proj, "yellow", f"人工停工: {reason}", actor="stop-line")
    try:
        from notify import notify
        notify(proj, "-", "停工", f"产线已停工（{reason}），已回滚 {rolled} 张卡，"
               f"开工: monitor.py start-line --project {proj}",
               "异常", actor="stop-line", force=True)
    except Exception:
        pass
    info(proj, "STOP-LINE",
         f"停工完成: {reason}; actions={actions}", dest="monitor")
    print(f"🛑 产线已停工（{reason}）：回滚 {rolled} 张卡，actions={len(actions)} 步。"
          f"\n开工: monitor.py start-line --project {proj}")
    return 0


def _cmd_start_line(args: argparse.Namespace) -> int:
    """start-line：项目级开工（stop-line 的逆操作）。

    1. 清停工旗
    2. 拉起 daemon（daemon_running 幂等）
    3. daemon 守望续跑自动接活：有 pending 卡 + 无停工旗 + 无红灯锁 → 拉起 execute.py
       → dispatch 重派（重派走正常 PDCA，不绕过任务卡）
    """
    proj = args.project
    flag = STOP_FLAG_DIR / f"{proj}.flag"
    if flag.exists():
        flag.unlink(missing_ok=True)
        print(f"已清停工旗（{flag.name}）")
    else:
        print("无停工旗（产线可能本就在跑或从未停工）")
    # 红灯锁若在，开工前提示（复位需先查根因，不自动清）
    rl = red_locked()
    if rl:
        print(f"⚠️ 仍有红灯锁: {rl.get('reason','')}"
              f"\n  先查根因修复，再 monitor.py unlock --project {proj}")
        return 1
    rc = _cmd_ensure(args)
    print(f"🟢 开工指令已下达，daemon 守望续跑将自动重派 pending 卡")
    return rc


def _retention_days() -> int:
    """读 config.json monitor_log_retention_days，缺省 30。收口：走 config.py。"""
    return int(cfg.get("monitor_log_retention_days", RETENTION_DEFAULT)
               or RETENTION_DEFAULT)


def housekeeping_logs() -> int:
    """滚动清理超期日志（每日例行一次）：按文件名日期删 monitor-*.log。
    返回删除数。主日志不动（主日志是生产账本，清理策略另行决定）。"""
    days = _retention_days()
    cutoff = datetime.now() - timedelta(days=days)
    removed = 0
    for f in LOG_DIR.glob("monitor-*.log"):
        m = re.match(r"monitor-(\d{4}-\d{2}-\d{2})\.log$", f.name)
        if not m:
            continue
        try:
            fd = datetime.strptime(m.group(1), "%Y-%m-%d")
        except ValueError:
            continue
        if fd < cutoff:
            try:
                f.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def _read_active_flag() -> int:
    """autodev_active 判据：execute.py 置 1（启动派发），终态清 0。收口：走 config.py。"""
    return int(cfg.get("autodev_active", 0) or 0)


def _write_active_flag(value: int, reason: str = "") -> None:
    """写 autodev_active（3 字段需一次读-改-写事务，故用 cfg.load/save 单次落盘）。"""
    try:
        d = cfg.load()
        d["autodev_active"] = value
        if reason:
            d["autodev_active_reason"] = reason
            d["autodev_active_ts"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cfg.save(d)
    except Exception:
        pass


def load_checklists(project: str) -> dict[str, dict]:
    """解析 assets/monitor-checklist-*.md → {CHK-ID: {check, severity, on_fail, ...}}。
    命名规范（张老师 2026-08-27）：monitor-checklist-<对象>.md。
    新增监控对象 = 新增一个 checklist 文件，引擎零改动。"""
    assets = Path(__file__).parent.parent / "assets"
    checks: dict[str, dict] = {}
    if not assets.exists():
        return checks
    for f in sorted(assets.glob("monitor-checklist-*.md")):
        try:
            content = f.read_text(encoding="utf-8")
        except OSError:
            continue
        # 逐行解析 CHK 块：## CHK-ID 标题 开块，- key: value 属性行，下个 ## 或 EOF 闭块
        cur: dict | None = None
        for ln in content.splitlines():
            m = re.match(r"^## (CHK-[\w-]+)[ \t]*(.*)$", ln)
            if m:
                cur = {"id": m.group(1), "title": m.group(2).strip(),
                       "file": f.name, "params": {}}
                continue
            if cur is None:
                continue
            kv = re.match(r"^-\s+(\w+):\s*(.+)$", ln)
            if kv:
                k, v = kv.group(1), kv.group(2).strip()
                if k in ("severity", "on_fail", "check"):
                    cur[k] = v
                else:
                    cur["params"][k] = v
            elif not ln.strip() and cur.get("check"):
                # 空行且已具备 check → 提前封块（说明区不属于属性）
                checks[cur["id"]] = cur
                cur = dict(cur)  # 后续说明行不再改属性
                cur["_sealed"] = True
                continue
            if not ln.strip() and not cur.get("check"):
                continue
        if cur and cur.get("check"):
            checks[cur["id"]] = cur
    return checks


def run_check(project: str, spec: dict) -> dict:
    """执行单个 CHK 项。返回 {id, pass, detail, severity, on_fail}。"""
    name = spec.get("check", "")
    result = {
        "id": spec["id"], "pass": True, "detail": "",
        "severity": spec.get("severity", "P2"),
        "on_fail": spec.get("on_fail", "yellow"),
    }
    try:
        if name == "hermes_alive":
            # CHK-HERMES-01：Hermes 进程存活（监控自身宿主，只报不处置）
            r = subprocess.run(["pgrep", "-f", "hermes"], capture_output=True, text=True, timeout=5)
            pids = [p for p in r.stdout.split() if p.strip()]
            result["pass"] = len(pids) > 0
            result["detail"] = f"hermes_pids={len(pids)}"
        elif name == "hermes_log_fresh":
            # CHK-HERMES-02：主日志新鲜度。超时 → 黄灯（外部代理处置，代理互救）
            max_min = int(spec.get("params", {}).get("max_silent_min", "30"))
            cands = [
                HERMES_HOME / "logs",
                HERMES_HOME / ".hermes" / "logs",
            ]
            newest = 0
            for d in cands:
                if d.exists():
                    for lf in d.glob("*.log"):
                        newest = max(newest, lf.stat().st_mtime)
            if newest == 0:
                result["pass"] = True
                result["detail"] = "no-hermes-log-dir(跳过)"
            else:
                silent_min = (time.time() - newest) / 60
                result["pass"] = silent_min <= max_min
                result["detail"] = f"silent={silent_min:.0f}min/{max_min}min"
        elif name == "worker_health":
            # CHK-IDE-01：workers.json 声称状态 vs 实际进程
            from collections import Counter
            mismatches = []
            try:
                ws = json.loads((AUTODEV_DIR / "workers.json").read_text(encoding="utf-8"))
            except Exception:
                ws = {"workers": []}
            for w in ws.get("workers", []):
                nm = w.get("name", "")
                if not nm:
                    continue
                try:
                    r = subprocess.run(["pgrep", "-f", nm], capture_output=True, text=True, timeout=5)
                    alive = len([p for p in r.stdout.split() if p.strip()]) >= 2
                except Exception:
                    alive = True
                claimed = w.get("status", "idle")
                if claimed == "busy" and not alive:
                    mismatches.append(f"{nm}: busy但进程死")
                elif claimed in ("idle", "offline") and alive and w.get("current_tasks"):
                    mismatches.append(f"{nm}: {claimed}但占用{len(w['current_tasks'])}任务")
            result["pass"] = not mismatches
            result["detail"] = "; ".join(mismatches[:3]) or "一致"
            result["mismatches"] = mismatches
        elif name == "worker_heartbeat":
            # CHK-IDE-02：busy 心跳超时
            stale_sec = int(spec.get("params", {}).get("stale_sec", "600"))
            stale_workers = []
            try:
                ws = json.loads((AUTODEV_DIR / "workers.json").read_text(encoding="utf-8"))
            except Exception:
                ws = {"workers": []}
            for w in ws.get("workers", []):
                if w.get("status") != "busy":
                    continue
                hb = w.get("last_heartbeat")
                if not hb:
                    continue
                try:
                    hb_ts = datetime.fromisoformat(hb).timestamp()
                except ValueError:
                    continue
                if time.time() - hb_ts > stale_sec:
                    stale_workers.append(w.get("name", "?"))
            result["pass"] = not stale_workers
            result["detail"] = f"stale={stale_workers}" if stale_workers else "心跳正常"
            result["stale_workers"] = stale_workers
        elif name == "ide_fake_execution":
            # CHK-IDE-03：近期假执行（复用日志聚类，新鲜度10min）
            anoms = scan_log_anomalies(project, tail=100)
            fakes = [a for a in anoms if a["type"] == "fake_execution"]
            result["pass"] = not fakes
            result["detail"] = f"fake={len(fakes)}" if fakes else "无"
        elif name == "log_anomalies":
            # CHK-LOG-01：错误聚类（P1 → 红）
            anoms = scan_log_anomalies(project, tail=int(spec.get("params", {}).get("tail", "200")))
            p1 = [a for a in anoms if a["priority"] == "P1"]
            result["pass"] = not p1
            result["detail"] = f"P1={[ (a['type'], a['count']) for a in p1]}" if p1 else f"共{len(anoms)}类(无P1)"
        elif name == "log_repetition":
            # CHK-LOG-02：重复刷屏
            reps = scan_log_repetition(project, tail=int(spec.get("params", {}).get("tail", "400")))
            result["pass"] = not reps
            result["detail"] = f"{len(reps)}类重复" if reps else "无"
            result["repetitions"] = reps
        elif name == "redispatch_loop":
            # CHK-LOG-03：死循环哨兵（含 ghost）
            alerts = check_redispatch(project)
            # P0-B (2026-08-29 19:15 复盘): 红灯指纹去重——同一告警只锁一次。
            # 根因: check_redispatch 扫日志历史, 失败任务的历史派发记录永远在;
            # PM 手动 unlock 后 daemon 下轮巡检又扫到同一批历史 → 复锁死循环
            # (今日 16:08/16:25/18:26 三次红灯, 两次是同一 ghost 复锁)。
            # 修法: 红灯落盘时把告警指纹(id+detail hash)记进 red_lock.json,
            # 已锁过的指纹不再触发新红灯; 任务真有新动作(claim日志)才可能换指纹。
            if alerts and red_locked():
                _rl = red_locked() or {"reds": []}
                seen = {f"{r.get('id')}:{r.get('detail', '')}" for r in _rl.get("reds", [])}
                fresh = [a for a in alerts
                         if f"{a['id']}:{a.get('current_status')}, {a.get('count')}次" not in seen
                         and not any(r.get("id") == a["id"] for r in _rl.get("reds", []))]
                alerts = fresh  # 同 id 已锁过 → 不再重复锁
            result["pass"] = not alerts
            result["detail"] = f"loops={[(a['id'], a.get('current_status')) for a in alerts]}" if alerts else "无"
            result["alerts"] = alerts
        elif name == "card_misrouted":
            # CHK-CARD-01：OPT 卡片错位 tasks/
            cards = read_cards(project)
            bad = [c["id"] for c in cards if c.get("misrouted_opt") and c.get("_opt_in_opt_index") is False]
            result["pass"] = not bad
            result["detail"] = f"misrouted={bad}" if bad else "无"
        elif name == "card_zombie":
            # CHK-CARD-02：孤儿/僵尸（只统计，不自愈——自愈在 on_fail 处置）
            report = check_cards(project, remediate=False)
            zombies = [c["id"] for c in report.get("stuck", [])]
            result["pass"] = not zombies
            result["detail"] = f"zombie={zombies}" if zombies else "无"
        elif name == "git_artifacts":
            # CHK-IDE-04：代码产出停滞（10分钟无变化）
            stall_sec = int(spec.get("params", {}).get("stall_sec", "600"))
            stalled = []
            try:
                ws = json.loads((AUTODEV_DIR / "workers.json").read_text(encoding="utf-8"))
            except Exception:
                ws = {"workers": []}
            for w in ws.get("workers", []):
                if w.get("status") != "busy":
                    continue
                # 只检查有正在执行任务的worker
                current_tasks = w.get("current_tasks", [])
                if not current_tasks:
                    continue
                task_id = current_tasks[0]  # 一 worker 一次只干一事
                claim_path = AUTODEV_DIR / "claims" / f"{task_id}.json"
                if not claim_path.exists():
                    continue
                try:
                    claim = json.loads(claim_path.read_text())
                except Exception:
                    continue
                repo = claim.get("repo")
                if not repo:
                    continue
                repo_path = Path(repo)
                if not repo_path.exists():
                    continue
                # 查找最近10分钟内是否有任何文件被修改
                recent_cutoff = time.time() - stall_sec
                has_recent_change = False
                for root, dirs, files in os.walk(repo_path):
                    # 跳过.virtualenv, .git, __pycache__ 等
                    dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("__pycache__", "node_modules")]
                    for f in files:
                        fpath = Path(root) / f
                        try:
                            if fpath.stat().st_mtime >= recent_cutoff:
                                has_recent_change = True
                                break
                        except (OSError, PermissionError):
                            continue
                    if has_recent_change:
                        break
                if not has_recent_change:
                    stalled.append(w.get("name", "?"))
            result["pass"] = not stalled
            result["detail"] = f"stalled={stalled}" if stalled else "无停滞"
            result["stalled"] = stalled
            # CHK-CARD-03：刚 completed 的卡片抽查 git 产物（一轮内一次）
            repo = _resolve_repo(project)
            if not repo:
                result["detail"] = "repo未配置(跳过)"
            else:
                cards = read_cards(project)
                comp = [c["id"] for c in cards if c["status"] == "completed"]
                repo_path = Path(repo)
                fresh = []
                for tid in comp:
                    bf = repo_path / ".autodev" / "tasks" / f"{tid}.git-baseline"
                    if bf.exists() and time.time() - bf.stat().st_mtime < 60:
                        fresh.append(tid)
                result["detail"] = f"新完成={len(fresh)}" if fresh else "无新完成(跳过)"
        else:
            result["pass"] = True
            result["detail"] = f"未知检查: {name}(跳过)"
    except Exception as e:
        result["pass"] = True  # 检查器自身故障不能拉灯（fail-open on detector）
        result["detail"] = f"检查器异常: {str(e)[:80]}"
    return result


def _halt_production_line(project: str, reason: str) -> list[str]:
    """停线权（张老师 3.2）：终止 AutoDev 生产线所有工作。
    kill dispatch/execute 子进程 + workers 回 idle + 卡片回 pending。
    不动 Hermes 自身（代理互救原则）。"""
    actions = []
    # 1. kill dispatch.py / execute.py 进程树
    for pat in ("dispatch.py --project", "execute.py --project"):
        try:
            r = subprocess.run(["pgrep", "-f", pat], capture_output=True, text=True, timeout=5)
            for pid in [p for p in r.stdout.split() if p.strip()]:
                try:
                    os.kill(int(pid), signal.SIGTERM)
                    actions.append(f"kill {pat.split()[0]} pid={pid}")
                except (ProcessLookupError, ValueError):
                    pass
        except Exception:
            pass
    # 2. IDE 子进程随 dispatch 树终止（opencode run 等）
    for pat in ("opencode run", "pi-agent"):
        try:
            r = subprocess.run(["pgrep", "-f", pat], capture_output=True, text=True, timeout=5)
            for pid in [p for p in r.stdout.split() if p.strip()]:
                try:
                    os.kill(int(pid), signal.SIGTERM)
                    actions.append(f"kill {pat} pid={pid}")
                except (ProcessLookupError, ValueError):
                    pass
        except Exception:
            pass
    # 3. workers.json 清 busy（slot 释放）
    try:
        wp = AUTODEV_DIR / "workers.json"
        ws = json.loads(wp.read_text(encoding="utf-8"))
        for w in ws.get("workers", []):
            if w.get("status") == "busy":
                w["status"] = "idle"
                w["current_tasks"] = []
                w["current_task"] = None
                actions.append(f"release {w.get('name')}")
        wp.write_text(json.dumps(ws, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass
    info(project, "DAEMON", f"🔴 停线执行完毕: {reason}; actions={actions}", dest="monitor")
    return actions


def _fire_rca(project: str, fingerprint: str, detail: str) -> None:
    """重复故障 → 触发 RCA 脚本（张老师 3.3.2：先修工具再生产）。
    只触发一次（rca.py 自身有指纹去重），不阻塞监控循环。"""
    rca = Path(__file__).parent / "rca.py"
    if not rca.exists():
        warn(project, "DAEMON", f"rca.py 不存在，跳过 RCA 触发: {fingerprint[:60]}", dest="monitor")
        return
    try:
        subprocess.Popen(
            [sys.executable, str(rca), "--project", project,
             "--fingerprint", fingerprint, "--detail", detail[:500]],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        info(project, "DAEMON", f"🔁 已触发 RCA: {fingerprint[:60]}", dest="monitor")
    except Exception as e:
        warn(project, "DAEMON", f"RCA 触发失败: {e}", dest="monitor")


def cmd_daemon(args: argparse.Namespace) -> int:
    """daemon 主循环（独立运作，张老师 2026-08-27 12:35 定）：
    - **不依赖 execute.py / 旗子**——自主感知：dispatch 在跑 or 有 in_progress 卡 = active
    - active：30s 全量巡检；idle：300s 守夜（只巡 HERMES 层 + 日志例行）
    - 红灯：停线 + red_lock 互锁（人工复位才恢复）+ RCA + 安灯
    - 状态（fail_streaks / rca_silence）落盘，进程重启不丢（P0-2）
    - 单实例锁（monitor.pid）防多实例
    """
    project = args.project
    interval = args.interval or DAEMON_INTERVAL
    checks = load_checklists(project)
    if not checks:
        error(project, "DAEMON", f"assets/monitor-checklist-*.md 未找到任何 CHK 项，退出", dest="monitor")
        return 1

    if not _acquire_singleton():
        warn(project, "DAEMON", "已有 daemon 实例在跑（monitor.pid），本实例退出", dest="monitor")
        return 0

    # 红灯锁不清——必须人工复位（P0-1 互锁语义）
    state = _load_state()
    info(project, "DAEMON",
         f"监控守护进程启动(pid={os.getpid()}): {len(checks)} 项检查, "
         f"周期={interval}s, red_lock={'存在' if red_locked() else '无'}, "
         f"checklist={sorted(set(c['file'] for c in checks.values()))}",
         dest="monitor")
    last_housekeeping = ""  # YYYY-MM-DD，每日例行一次日志滚动清理

    def _sigterm(signum, frame):
        raise KeyboardInterrupt  # 复用统一退出路径（清 pid 锁 + 落日志）

    signal.signal(signal.SIGTERM, _sigterm)
    _write_heartbeat()  # 启动即写心跳（watchdog 可立即感知）
    idle_streak = 0  # 连续守夜轮数（产线收工确认窗口）
    digest_last_sent = 0.0  # 上次简报时间（首轮必发）
    try:
        while True:
            _write_heartbeat()  # 每轮巡检心跳（OPT-012：watchdog 兜底感知）
            active = _has_work(project)
            # 每日例行：日志滚动清理（30 天留存，config monitor_log_retention_days 可调）
            today = datetime.now().strftime("%Y-%m-%d")
            if today != last_housekeeping:
                removed = housekeeping_logs()
                info(project, "DAEMON",
                     f"例行日志清理: 留存{_retention_days()}天, 删除{removed}个超期monitor日志",
                     dest="monitor")
                # P1-D (2026-08-29 19:15 复盘): 僵尸 claim GC——每日例行。
                # 根因: 项目删除(iq-test/skills-repo)后 claims/*.json 永不清,
                # 13个僵尸文件误导派发与检测; 今日手动清了 118→105。
                # 规则: claim 对应任务不在任何项目的 INDEX 里 → 删; claim 的
                # 项目目录已不存在 → 删。幂等, 每天跑一次足够。
                gc_n = _gc_stale_claims()
                if gc_n:
                    info(project, "DAEMON",
                         f"例行僵尸claim清理: 删除{gc_n}个(任务不在INDEX或项目已删)",
                         dest="monitor")
                last_housekeeping = today

            # 红灯互锁存在：仍巡检+发简报，不锁 run_check 和 _send_digest。
            # 停线（halt）+ 互锁落盘（set_red_lock）只在新触发红灯时执行一次，
            # 避免每轮重复 kill 生产进程 + 重复写 red_lock.json。
            lock = red_locked()
            if lock:
                info(project, "DAEMON",
                     f"🔒 红灯锁已激活({lock.get('ts','')}): 巡检+简报继续，派发拒绝。"
                     f"复位: monitor.py unlock --project {project}",
                     dest="monitor")

            if active:
                round_specs = list(checks.values())
                idle_streak = 0  # 有活干，清零收工计数
                # P0-E (2026-08-29 21:05 事故): daemon 守望续跑。
                # 根因: gateway 重启杀掉 execute 链后, 重派只能等心跳 cron
                # (30min 一次) → 20:24 被杀 21:00 才重派, 36min 盲区。
                # 修复: active(pending/in_progress 存在) 且 dispatch 不在跑
                # 且无红灯锁 → daemon 直接拉起 execute.py 续产(幂等,
                # 有 dispatch 在跑时 no-op)。execute 链已 setsid 脱离,
                # daemon 死它也活着。
                _ensure_production_running(project)
            else:
                # 守夜模式：只巡 HERMES 层（宿主健康）；IDE/LOG/CARD 依赖产线状态，idle 时无意义
                round_specs = [s for s in checks.values()
                               if s.get("id", "").startswith("CHK-HERMES")]
                idle_streak += 1
                if idle_streak >= IDLE_EXIT_ROUNDS:
                    info(project, "DAEMON",
                         f"产线收工确认：连续{idle_streak}轮无工作（无dispatch/无in_progress/无pending），"
                         f"监控下班。下次技能调用时 ensure 幂等拉起。",
                         dest="monitor")
                    return 0
            round_start = time.time()
            results = [run_check(project, spec) for spec in round_specs]
            # red_if_p1：pass=False 即代表有 P1（run_check 内部语义），归红灯处置
            reds = [r for r in results if not r["pass"]
                    and (r.get("on_fail") == "red" or r.get("on_fail") == "red_if_p1")]
            yellows = [r for r in results if not r["pass"]
                       and r.get("on_fail") not in ("red", "red_if_p1")]

            # 每轮后飞书简报（间隔控制；张老师 12:40 需求：1 分钟一次，正常/异常二态）
            # 守夜模式才带巡夜计数（idle_streak）；产线运行中传 0，工作提示段不显示巡夜行
            if time.time() - digest_last_sent >= _digest_interval():
                _send_digest(project, results, active, red_locked(),
                             night_count=0 if active else idle_streak)
                digest_last_sent = time.time()

            # 逐项写日志（张老师 2026-08-27 12:20 要求：每轮检测结果进日志，方便调试）
            for r in results:
                mark = "\u2705" if r["pass"] else ("\U0001F534" if r.get("on_fail") == "red" else "\U0001F7E1")
                line = f"{mark} {r['id']} {'pass' if r['pass'] else 'FAIL'} {r['detail']}"
                if r["pass"]:
                    info(project, "CHK", line, dest="monitor")
                else:
                    warn(project, "CHK", line, dest="monitor")

            # 灯色判定 + 处置（TPS 安灯语义，2026-08-30 张老师定调）：
            # 🟢→🟡 拉灯呼叫（通知张老师，产线不停）；🟡 超节拍未愈 → 🔴 停线+唤醒小美；
            # 🟡 节拍内自愈 → 自动复位绿；🔴 → 小美修复+测试通过后 pull 复位绿。
            if reds:
                reasons = "; ".join(f"{r['id']}:{r['detail']}" for r in reds)
                # P1 级异常直接红（不经黄灯节拍）
                if red_locked():
                    warn(project, "DAEMON", f"🔴 红灯持续（锁已激活）: {reasons}", dest="monitor")
                else:
                    warn(project, "DAEMON", f"\U0001F534 红灯停线: {reasons}", dest="monitor")
                    actions = _halt_production_line(project, reasons)
                    # 互锁：落 red_lock，execute.py 启动即拒（P0-1）
                    _set_red_lock(reasons, reds)
                    _fire_rca(project, reasons[:100], str(reds)[:800])
                    andon_write(project, "red", f"红灯停线: {reasons}",
                                findings=[r["id"] for r in reds], actions=actions)
                    _notify_andon(project, "red", reasons, actions)
                    _wake_agent(project, reasons)  # 唤醒小美集中处置（异步）
                    info(project, "DAEMON", "红灯处置完成（停线+互锁+RCA+安灯+唤醒小美），守夜待复位", dest="monitor")
                    time.sleep(IDLE_INTERVAL)
                    continue
            elif yellows:
                reasons = "; ".join(f"{r['id']}:{r['detail']}" for r in yellows)
                st = andon_read(project)
                # 红灯锁激活时禁止降级灯色：红灯锁=产线实停，此时发现的是次级异常，
                # 不能把 light 从 green/yellow 改写掩盖停线事实（2026-08-30 15:12 张老师
                # 发现"绿灯+任务卡异常"矛盾，红灯锁 12:08 激活却在拦截派发）。
                if not red_locked() and st.get("light") != "yellow":
                    # 🟢→🟡 拉灯：通知张老师，产线不停，起节拍倒计时
                    andon_write(project, "yellow", f"黄灯呼叫: {reasons}",
                                findings=[r["id"] for r in yellows])
                    _notify_andon(project, "yellow", reasons, ["产线不停，节拍内自愈观察"])
                    warn(project, "DAEMON", f"\U0001F7E1 黄灯拉灯(节拍{TAKT_TIME_SEC}s内自愈): {reasons}", dest="monitor")
                elif red_locked():
                    # 红灯锁激活 + 灯色非黄：次级异常只告警，不进节拍倒计时/升红/自愈逻辑。
                    # 否则 _yellow_elapsed 读的是无关状态可能误升红，灯色也保持 green 与
                    # 巡检结果冲突（2026-08-30 15:12 张老师发现的"绿灯+任务卡异常"矛盾）。
                    warn(project, "DAEMON",
                         f"\U0001F534 停线中检测到次级异常（不降级灯色、不自愈、不计节拍）: {reasons}",
                         dest="monitor")
                    time.sleep(IDLE_INTERVAL)
                    continue
                elapsed = _yellow_elapsed(project)
                if elapsed == 0.0 and not andon_read(project).get("pulled_at"):
                    # 旧格式黄灯（无 pulled_at，如升级迁移）：补记节拍起点，从现在起算
                    st = andon_read(project)
                    st["pulled_at"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
                    try:
                        _andon_path(project).write_text(
                            json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
                    except OSError:
                        pass
                    info(project, "DAEMON", "旧格式黄灯补记 pulled_at（节拍从现在起算）", dest="monitor")
                if elapsed > TAKT_TIME_SEC:
                    # 🟡→🔴 超节拍未愈：升红停线（与 P1 直接红同路径）
                    if red_locked():
                        # 幂等：已停线就不重复停线/重发飞书/重派小美
                        # （2026-08-30 15:12 现场：红灯锁 12:08 激活，黄灯僵尸卡持续存在，
                        #  每轮都重复升红 → 重复 kill 进程 + 重复告警 + 重复唤醒小美）
                        warn(project, "DAEMON",
                             f"\U0001F534 黄灯超节拍但未复位，停线已生效（跳过重复升红）: {reasons}",
                             dest="monitor")
                        time.sleep(IDLE_INTERVAL)
                        continue
                    warn(project, "DAEMON",
                         f"\U0001F534 黄灯超节拍({int(elapsed)}s>{TAKT_TIME_SEC}s)升红停线: {reasons}",
                         dest="monitor")
                    actions = _halt_production_line(project, reasons)
                    _set_red_lock(f"[超节拍升红] {reasons}", reds or yellows)
                    _fire_rca(project, reasons[:100], str(yellows)[:800])
                    andon_write(project, "red", f"黄灯超节拍升红: {reasons}",
                                findings=[r["id"] for r in yellows], actions=actions)
                    _notify_andon(project, "red", reasons, actions)
                    _wake_agent(project, reasons)
                    info(project, "DAEMON", "超节拍升红处置完成（停线+互锁+RCA+安灯+唤醒小美）", dest="monitor")
                    time.sleep(IDLE_INTERVAL)
                    continue
                else:
                    warn(project, "DAEMON", f"\U0001F7E1 黄灯自愈观察(已{int(elapsed)}s): {reasons}", dest="monitor")
                for r in yellows:
                    if r["on_fail"] == "yellow_remediate":
                        # 红灯锁激活时禁止自动复产：红灯锁=派发拒绝、产线实停，
                        # 此时 fail+retry 会把僵尸卡重新排队，等于绕过互锁自动复产
                        # （2026-08-30 15:12 张老师停线后 daemon 仍 retry T-1091）。
                        # 红灯期间只告警不自愈，复产由人工 unlock/pull 决定。
                        if red_locked():
                            warn(project, "DAEMON",
                                 f"\U0001F534 红灯锁停线中，跳过自愈({r['id']})：等待人工 unlock/pull",
                                 dest="monitor")
                            continue
                        _remediate_yellow(project, r)
                # 重复故障指纹计数：同 CHK 项连续 3 轮 fail → RCA（状态落盘，重启不丢）
                streaks = state.setdefault("fail_streaks", {})
                silence = state.setdefault("rca_silence", {})
                now = time.time()
                for r in yellows:
                    key = f"{r['id']}|{str(r['detail'])[:60]}"
                    streaks[key] = streaks.get(key, 0) + 1
                    if streaks[key] >= 3:
                        last_fired = silence.get(key, 0)
                        if now - last_fired > RCA_SILENCE_SEC:  # 静默期：4h 内不重复建卡
                            silence[key] = now
                            _fire_rca(project, r["id"],
                                      f"连续{streaks[key]}轮: {r['detail']}")
                _prune_streaks(streaks, results)
                _save_state(state)
            else:
                state.setdefault("fail_streaks", {}).clear()
                _save_state(state)
                info(project, "DAEMON",
                     f"\U0001F7E2 全绿 ({len(results)}项, {time.time()-round_start:.1f}s"
                     f"{'' if active else ', 守夜'})", dest="monitor")
                # 🟡→🟢 节拍内自愈：daemon 自动复位（班组长到场解决→复位信号）
                st = andon_read(project)
                if st.get("light") == "yellow":
                    elapsed = _yellow_elapsed(project)
                    andon_write(project, "green",
                                f"黄灯自愈复位（耗时{int(elapsed)}s < 节拍{TAKT_TIME_SEC}s）",
                                actor="monitor-auto")
                    info(project, "DAEMON",
                         f"\U0001F7E2 黄灯自动复位绿（自愈耗时{int(elapsed)}s, MTTR已记账本）",
                         dest="monitor")

            time.sleep(max(1, (interval if active else IDLE_INTERVAL) - int(time.time() - round_start)))
    except KeyboardInterrupt:
        info(project, "DAEMON", "收到中断，守护进程退出", dest="monitor")
    finally:
        _release_singleton()
    return 0


def _prune_streaks(streaks: dict, results: list) -> None:
    """把本轮 pass 的 CHK 项从连续失败计数里清掉。"""
    passed_ids = {r["id"] for r in results if r["pass"]}
    for key in [k for k in streaks if k.split("|")[0] in passed_ids]:
        del streaks[key]


def _release_worker(project: str, name: str) -> bool:
    """释放 worker slot。worker_manager release 签名: <project> <task_id> <name>。
    task_id 从 workers.json current_tasks 里取（僵尸场景必有一个）。"""
    try:
        ws = json.loads((AUTODEV_DIR / "workers.json").read_text(encoding="utf-8"))
        tids = []
        for w in ws.get("workers", []):
            if w.get("name") == name:
                tids = w.get("current_tasks", [])
                break
        tid = tids[0] if tids else "-"
        r = subprocess.run(
            [sys.executable, str(Path(__file__).parent / "worker_manager.py"),
             "release", project, tid, name],
            capture_output=True, text=True, timeout=10)
        return r.returncode == 0
    except Exception:
        return False


def _remediate_yellow(project: str, r: dict) -> None:
    """黄灯自愈动作（按检查项分发）。"""
    try:
        if r["id"] == "CHK-IDE-01":
            # 僵尸 worker：释放 slot（卡片纠偏交给 CHK-CARD-02）
            for mm in r.get("mismatches", []):
                nm = mm.split(":")[0]
                ok = _release_worker(project, nm)
                info(project, "DAEMON", f"自愈: 释放僵尸 worker {nm} {'成功' if ok else '失败'}", dest="monitor")
        elif r["id"] == "CHK-IDE-02":
            for nm in r.get("stale_workers", []):
                ok = _release_worker(project, nm)
                info(project, "DAEMON", f"自愈: 释放心跳超时 worker {nm} {'成功' if ok else '失败'}", dest="monitor")
        elif r["id"] == "CHK-IDE-03" or r["id"] == "CHK-CARD-02":
            # 假执行/僵尸卡片：fail→retry（check_cards 自愈复用）
            check_cards(project, remediate=True)
            info(project, "DAEMON", "自愈: 僵尸卡片 fail+retry", dest="monitor")
    except Exception as e:
        warn(project, "DAEMON", f"黄灯自愈异常: {e}", dest="monitor")


def _notify_andon(project: str, light: str, reasons: str, actions: list[str]) -> None:
    """红灯/持续黄灯 → 飞书安灯通知（复用 notify.py）。

    force=True（2026-08-29 20:09 事故）：红灯通知绝不去重——产线停线必须
    一票直达，同指纹再次触发也要再发。
    """
    try:
        from notify import notify
        notify(project, "-", "安灯", f"[{light}] {reasons[:300]} 处置: {'; '.join(actions[:5])}", "安灯", force=True)
    except Exception:
        pass


def cmd_run(args: argparse.Namespace) -> int:
    project = args.project
    # T0：记录当前卡片快照 + 日志 mtime
    snapshot_before = {c["id"]: c["status"] for c in read_cards(project)}
    log_file = LOG_DIR / f"{datetime.now().strftime('%Y-%m-%d')}.log"
    log_mtime = log_file.stat().st_mtime if log_file.exists() else 0

    info(project, "MONITOR", f"监控启动(先): 卡片数={len(snapshot_before)}，子进程={args.cmd_args}")
    print(json.dumps({"action": "monitor_start", "project": project,
                      "cards_before": snapshot_before}, ensure_ascii=False), flush=True)

    # 启动执行子进程（REMAINDER 会吞下 '--' 分隔符，需过滤）
    clean_cmd = [a for a in args.cmd_args if a != "--"]
    try:
        proc = subprocess.Popen(clean_cmd, stdout=sys.stdout, stderr=sys.stderr)
    except Exception as exc:
        error(project, "MONITOR", f"子进程启动失败: {exc}")
        return 1

    # 执行期间持续监控（轮询卡片变化 + 日志异常增量）
    last_cards = snapshot_before
    last_anomaly_count = 0
    try:
        while proc.poll() is None:
            current = {c["id"]: c["status"] for c in read_cards(project)}
            if current != last_cards:
                diff = {k: v for k, v in current.items() if last_cards.get(k) != v}
                if diff:
                    info(project, "MONITOR", f"卡片状态变化: {diff}")
                    print(json.dumps({"action": "card_change", "diff": diff}, ensure_ascii=False))
                last_cards = current
            # 日志异常监控：新增 ERROR/WARNING 超阈值即实时告警（P1 类异常立即升级）
            anomalies = scan_log_anomalies(project, tail=100)
            p1_total = sum(a["count"] for a in anomalies if a["priority"] == "P1")
            if p1_total > last_anomaly_count:
                new_p1 = p1_total - last_anomaly_count
                warn(project, "MONITOR",
                     f"🔴 日志异常增量: {new_p1} 条 P1（{[(a['type'], a['count']) for a in anomalies if a['priority']=='P1']}）")
                print(json.dumps({"action": "log_anomaly", "new_p1": new_p1,
                                  "anomalies": anomalies}, ensure_ascii=False), flush=True)
            last_anomaly_count = p1_total
            time.sleep(DEFAULT_POLL_INTERVAL)
    except KeyboardInterrupt:
        warn(project, "MONITOR", "监控被中断，终止子进程")
        try:
            proc.send_signal(signal.SIGTERM)
        except Exception:
            pass
        return 130

    returncode = proc.wait()
    info(project, "MONITOR", f"子进程结束 (rc={returncode})，监控收尾")

    # 收尾：卡片体检（执行后状态）+ 纠偏
    report = check_cards(project, remediate=args.remediate)
    info(project, "MONITOR", f"收尾体检: healthy={report['healthy']}")

    output = {
        "action": "monitor_end",
        "project": project,
        "returncode": returncode,
        "healthy": report["healthy"],
        "stuck": report.get("stuck", []),
        "cards_before": snapshot_before,
        "cards_after": {c["id"]: c["status"] for c in report["cards"]},
    }
    print(json.dumps(output, ensure_ascii=False))

    # 执行失败且纠偏失败 → 非零退出
    if report["healthy"] and returncode == 0:
        return 0
    return 1


# ============================================================
# card 命令（单次体检，心跳调用）
# ============================================================

def cmd_card(args: argparse.Namespace) -> int:
    report = check_cards(args.project, remediate=args.remediate)
    # 重复派发检测（死循环防护）— 默认开启，--no-loop-guard 可关
    if not getattr(args, "no_loop_guard", False):
        alerts = check_redispatch(args.project)
        report["redispatch_alerts"] = alerts
        if alerts:
            report["healthy"] = False
            warn(args.project, "MONITOR",
                 f"🔴 疑似死循环: {[(a['id'], a['count']) for a in alerts]}")
            if args.remediate:
                report["redispatch_actions"] = remediate_redispatch(args.project, alerts)
    # 日志异常扫描（监控对象=执行记录）：P1 异常直接拉 healthy=False
    anomalies = scan_log_anomalies(args.project)
    report["log_anomalies"] = anomalies
    if any(a["priority"] == "P1" for a in anomalies):
        report["healthy"] = False
        warn(args.project, "MONITOR",
             f"🔴 日志P1异常: {[(a['type'], a['count']) for a in anomalies if a['priority']=='P1']}")
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["healthy"] else 1


# ============================================================
# watch/check/gitdiff（进程级，旧版保留）
# ============================================================

def find_pid(name: str) -> int | None:
    try:
        r = subprocess.run(["pgrep", "-f", name, "-n"], capture_output=True, text=True, timeout=5)
        if r.returncode == 0:
            return int(r.stdout.strip())
    except Exception:
        pass
    return None


def is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ProcessLookupError):
        return False


def cmd_watch(args: argparse.Namespace) -> int:
    if args.pid:
        pid = args.pid
    elif args.name:
        pid = find_pid(args.name)
        if pid is None:
            print(json.dumps({"passed": False, "reason": f"找不到进程: {args.name}"}))
            return 1
    else:
        print("必须指定 --pid 或 --name")
        return 1

    stall_timeout = args.stall or DEFAULT_STALL_SECONDS
    max_timeout = args.timeout or DEFAULT_MAX_TIMEOUT
    poll_interval = args.interval or 1
    name = args.name or f"pid-{pid}"
    start_time = time.time()
    last_output_time = time.time()

    info("monitor", "WATCH", f"开始监控 [{name}] pid={pid}")
    print(json.dumps({"action": "watch_start", "name": name, "pid": pid,
                      "stall_seconds": stall_timeout, "max_timeout": max_timeout}))

    while True:
        alive = is_alive(pid)
        now = time.time()
        if not alive:
            info("monitor", "WATCH", f"[{name}] 进程已结束 (pid={pid})")
            print(json.dumps({"action": "watch_end", "name": name, "pid": pid,
                              "status": "ended", "elapsed": round(now - start_time)}))
            return 0
        if now - start_time > max_timeout:
            warn("monitor", "WATCH", f"[{name}] 超过 {max_timeout}s 上限，终止")
            try:
                os.kill(pid, signal.SIGTERM)
            except Exception:
                pass
            print(json.dumps({"action": "watch_end", "name": name, "pid": pid,
                              "status": "timeout", "elapsed": round(now - start_time)}))
            return 1
        last_output_time = now
        time.sleep(poll_interval)


def cmd_check(args: argparse.Namespace) -> int:
    if args.pid:
        pid = args.pid
    elif args.name:
        pid = find_pid(args.name)
        if pid is None:
            print(json.dumps({"passed": False, "reason": f"找不到进程: {args.name}"}))
            return 1
    else:
        print("必须指定 --pid 或 --name")
        return 1
    alive = is_alive(pid)
    print(json.dumps({"name": args.name or f"pid-{pid}", "pid": pid, "alive": alive,
                      "status": "running" if alive else "ended"}))
    return 0


def cmd_gitdiff(args: argparse.Namespace) -> int:
    repo = Path(args.repo)
    if not repo.exists():
        print(json.dumps({"passed": False, "reason": f"repo not found: {repo}"}))
        return 1
    baseline_file = repo / ".autodev" / "tasks" / f"{args.task_id}.git-baseline"
    if not baseline_file.exists():
        print(json.dumps({"passed": False, "reason": f"no baseline: {baseline_file}"}))
        return 1
    try:
        baseline_text = baseline_file.read_text(encoding="utf-8", errors="ignore")
        baseline_lines = [l.strip() for l in baseline_text.splitlines() if l.strip()]
        baseline_head = baseline_lines[0] if baseline_lines else ""
    except Exception as exc:
        print(json.dumps({"passed": False, "reason": f"baseline read error: {exc}"}))
        return 1

    result = {"task_id": args.task_id, "passed": False, "reason": "", "detail": ""}

    # ① 新 commit
    try:
        r = subprocess.run(["git", "rev-parse", "--short=7", "HEAD"],
                           capture_output=True, text=True, timeout=10, cwd=str(repo))
        current = r.stdout.strip()
        if baseline_head and current and current != baseline_head[:7]:
            result["passed"] = True
            result["detail"] = f"new-commit: {current}"
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
    except Exception:
        pass

    # ② 工作区变更
    try:
        r1 = subprocess.run(["git", "diff", "HEAD", "--name-only"],
                            capture_output=True, text=True, timeout=10, cwd=str(repo))
        r2 = subprocess.run(["git", "ls-files", "--others", "--exclude-standard"],
                            capture_output=True, text=True, timeout=10, cwd=str(repo))
        changes = set(r1.stdout.strip().splitlines()) | set(r2.stdout.strip().splitlines())
        changes = {c for c in changes if c and not c.startswith(".autodev/")}
        if changes:
            result["passed"] = True
            result["detail"] = "workspace: " + ", ".join(sorted(changes)[:8])
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
    except Exception:
        pass

    result["reason"] = "git 无变更（假执行）"
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1


# ============================================================
# CLI
# ============================================================

def main() -> int:
    ap = argparse.ArgumentParser(description="AutoDev 任务卡片监控")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="监控包装：先监控卡片，后执行子进程")
    p_run.add_argument("--project", default=None,
                  help="项目名（缺省自动读 config.json 的 active_project）")
    p_run.add_argument("--remediate", action="store_true", help="发现僵尸自动纠偏")
    p_run.add_argument("cmd_args", nargs=argparse.REMAINDER)
    p_run.set_defaults(func=cmd_run)

    p_card = sub.add_parser("card", help="任务卡片体检")
    p_card.add_argument("--project", default=None,
                  help="项目名（缺省自动读 config.json 的 active_project）")
    p_card.add_argument("--remediate", action="store_true", help="发现僵尸自动纠偏")
    p_card.add_argument("--no-loop-guard", action="store_true", help="关闭重复派发检测")
    p_card.set_defaults(func=cmd_card)

    p_daemon = sub.add_parser("daemon", help="监控守护进程（autodev_active=1 期间 30s 巡检）")
    p_daemon.add_argument("--project", default=None,
                  help="项目名（缺省自动读 config.json 的 active_project）")
    p_daemon.add_argument("--interval", type=int, default=None, help="巡检周期秒数（默认30）")
    p_daemon.set_defaults(func=cmd_daemon)

    p_hk = sub.add_parser("housekeeping", help="手动执行日志滚动清理（30天留存，daemon 每日自动跑）")
    p_hk.set_defaults(func=lambda a: (print(f"清理完成: 删除{housekeeping_logs()}个超期日志"), 0)[1])

    p_ensure = sub.add_parser("ensure", help="确保 daemon 在跑（幂等：在跑 no-op，没跑拉起）——技能调用时的标准入口")
    p_ensure.add_argument("--project", default=None,
                  help="项目名（缺省自动读 config.json 的 active_project）")
    p_ensure.set_defaults(func=_cmd_ensure)
    p_watchdog = sub.add_parser("watchdog", help="daemon 健康兜底（systemd/cron 定时调用）：不健康则自动 ensure 拉起")
    p_watchdog.add_argument("--project", default=None,
                  help="项目名（缺省自动读 config.json 的 active_project）")
    p_watchdog.set_defaults(func=_cmd_watchdog)

    p_stop = sub.add_parser("stop", help="优雅停止 daemon")
    p_stop.set_defaults(func=_cmd_stop)

    p_stopline = sub.add_parser(
        "stop-line",
        help="项目级停工（张老师 2026-08-30）：落停工旗+优雅停worker+停dispatch/execute+卡片回滚pending+停daemon")
    p_stopline.add_argument("--project", default=None,
                  help="项目名（缺省自动读 config.json 的 active_project）")
    p_stopline.add_argument("--reason", default="", help="停工原因（记账+通知）")
    p_stopline.add_argument("--grace", type=float, default=20.0,
                            help="worker 优雅收尾等待秒数（默认20）")
    p_stopline.set_defaults(func=_cmd_stop_line)

    p_startline = sub.add_parser(
        "start-line",
        help="项目级开工（stop-line 的逆操作）：清停工旗+拉起daemon，守望续跑自动重派")
    p_startline.add_argument("--project", default=None,
                  help="项目名（缺省自动读 config.json 的 active_project）")
    p_startline.set_defaults(func=_cmd_start_line)

    p_unlock = sub.add_parser("unlock", help="红灯互锁人工复位（查根因修复后执行，恢复产线）")
    p_unlock.add_argument("--project", default=None,
                  help="项目名（缺省自动读 config.json 的 active_project）")
    def _cmd_unlock(a):
        if red_locked():
            RED_LOCK.unlink(missing_ok=True)
            print("红灯锁已复位，产线恢复（autodev_active 旗子由下次 execute.py 正常置位）")
            return 0
        print("无红灯锁")
        return 0
    p_unlock.set_defaults(func=_cmd_unlock)

    p_pull = sub.add_parser(
        "pull", help="安灯拉绳（TPS 语义）：绿/黄=呼叫拉黄灯；红=修复确认复位绿+复产")
    p_pull.add_argument("--project", default=None,
                  help="项目名（缺省自动读 config.json 的 active_project）")
    p_pull.add_argument("--reason", default="", help="拉绳原因（记账本+通知）")
    def _cmd_pull(a):
        proj = a.project
        st = andon_read(proj)
        light = st.get("light", "green")
        reason = a.reason or "人工拉绳"
        if light == "red":
            # 🔴→🟢 修复确认复位：清红灯锁 + 清唤醒标记 + 复位绿 + 拉起复产 + 通知
            if red_locked():
                RED_LOCK.unlink(missing_ok=True)
            wake_flag = ANDON_WAKE_DIR / f"{proj}.run"
            wake_flag.unlink(missing_ok=True)
            andon_write(proj, "green", f"红灯修复确认复位: {reason}", actor="pull")
            _ensure_production_running(proj)
            try:
                from notify import notify
                notify(proj, "-", "安灯复位", f"红灯已修复确认（{reason}），产线恢复",
                       "完成", actor="andon-pull", force=True)
            except Exception:
                pass
            print(f"🟢 红灯已复位（{reason}），产线恢复")
        elif light == "yellow":
            # 🟡 拉绳=确认解决（班组长到场解决后的复位信号）
            andon_write(proj, "green", f"黄灯人工确认解决: {reason}", actor="pull")
            print(f"🟢 黄灯已复位（{reason}）")
        else:
            # 🟢 拉绳=人工呼叫异常 → 拉黄灯起节拍倒计时
            andon_write(proj, "yellow", f"人工拉绳呼叫: {reason}", actor="pull")
            try:
                from notify import notify
                notify(proj, "-", "安灯呼叫", f"人工拉绳（{reason}），黄灯观察中",
                       "异常", actor="andon-pull", force=True)
            except Exception:
                pass
            print(f"🟡 已拉黄灯（{reason}），节拍{TAKT_TIME_SEC}s内处置观察")
        return 0
    p_pull.set_defaults(func=_cmd_pull)

    p_lockstat = sub.add_parser("lockstat", help="查看红灯锁状态")
    p_lockstat.set_defaults(func=lambda a: (print(json.dumps(red_locked(), ensure_ascii=False, indent=1) if red_locked() else "无锁"), 0)[1])

    p_watch = sub.add_parser("watch")
    p_watch.add_argument("--pid", type=int, default=None)
    p_watch.add_argument("--name", default="")
    p_watch.add_argument("--stall", type=int, default=None)
    p_watch.add_argument("--timeout", type=int, default=None)
    p_watch.add_argument("--interval", type=int, default=None)
    p_watch.set_defaults(func=cmd_watch)

    p_check = sub.add_parser("check")
    p_check.add_argument("--pid", type=int, default=None)
    p_check.add_argument("--name", default="")
    p_check.set_defaults(func=cmd_check)

    p_gitdiff = sub.add_parser("gitdiff", help="git 产物终态判定")
    p_gitdiff.add_argument("--repo", required=True)
    p_gitdiff.add_argument("--task-id", required=True)
    p_gitdiff.set_defaults(func=cmd_gitdiff)

    args = ap.parse_args()
    # 数据源唯一原则（张老师 2026-08-30）：monitor 是独立异步运行的脚本，
    # 不依赖调用方传项目名——未显式指定 --project 时自己读 config.json 的
    # active_project。显式传参仍优先生效（编排器可定向调度某个项目）。
    if getattr(args, "project", None) is None:
        args.project = cfg.resolve_project(None)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
