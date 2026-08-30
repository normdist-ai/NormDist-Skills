#!/usr/bin/env python3
"""AutoDev 并行派发器 (D 阶段) — 闭环版。

闭环链路:
  Step2 派发 → Step3 自动验证 → 失败自动重试(≤3次) → Step4 纠偏 → 回到 Step0

职责:
  - 扫描 pending 任务
  - 找 idle Worker
  - 每个 Worker 认领一个任务，并行派发
  - 派发后自动调 verify.py 验证
  - 验证失败自动 retry（sync_index retry → 重新派发，≤MAX_ATTEMPTS 次）
  - 失败重试耗尽 → 记录为终态 failed

用法:
  # 扫描 pending 任务，自动分配给空闲 Worker 并行派发（含闭环）
  dispatch.py --project X --repo /path

  # 指定单个任务 + 单个 Worker
  dispatch.py --project X --repo /path --task-id T-001 --worker opencode

  # 仅健康检测，不派发
  dispatch.py --health
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

HERMES_HOME = Path(os.environ.get("HERMES_HOME", str(Path.home())))
ROOT = HERMES_HOME / ".autodev"
CONFIG_PATH = ROOT / "config.json"
WORKER_STATE_PATH = ROOT / "workers.json"

sys.path.insert(0, str(Path(__file__).parent))
from log import info, warn, error, phase_ok, phase_fail  # noqa: WPS433
from notify import notify  # noqa: WPS433

TIMEOUT_DEFAULT = 1800  # 2026-08-26 默认改为L级(大任务); 按复杂度映射见 _task_timeout()
DEFAULT_MODEL = os.environ.get("AUTODEV_DEFAULT_MODEL", "opencode/hy3-free")
MAX_ATTEMPTS = 3
# 僵尸 busy 判定阈值：worker busy 且心跳超过该秒数 → 视为泄漏，自动释放
STALE_BUSY_SECONDS = 600
# 进程存活判定阈值：30秒内无 activity 心跳且无对应进程 → 强制置 idle
HEAL_HEARTBEAT_THRESHOLD = 30
SELECT_BEST_MODEL_SCRIPT = (
    Path(__file__).parent.parent.parent / "opencode-plus" / "scripts" /
    "select_best_model.py"
)


def _select_best_opencode_model(current_model: str = "",
                                force: bool = False) -> str:
    """
    通过 select_best_model.py 获取当前最优可用模型。

    逻辑:
      1. 不强制 → 优先读缓存（30 分钟 TTL）
      2. 强制或缓存过期 → 逐一测所有 free 模型可用性 + 按公开榜单能力分排序
      3. 传入 current_model → 如果它还在可用列表中，优先保持

    返回: 最优可用模型名，无可用模型时返回传入的 current_model
    """
    if not SELECT_BEST_MODEL_SCRIPT.exists():
        return current_model

    cmd = [sys.executable, str(SELECT_BEST_MODEL_SCRIPT), "--json"]
    if current_model:
        cmd.extend(["--current", current_model])
    if force:
        cmd.append("--force")

    try:
        r = subprocess.run(
            cmd, capture_output=True, text=True, timeout=300,
        )
        if r.returncode != 0:
            info("dispatch", "DO",
                 f"select_best_model exit={r.returncode} "
                 f"stdout={r.stdout[:200]} stderr={r.stderr[:200]}")
            return current_model
        data = json.loads(r.stdout)
        best = data.get("best")
        if best and best.get("available"):
            selected = best["model"]
            info("dispatch", "DO",
                 f"select_best_model: {selected} "
                 f"(identity={best.get('identity', '?')}, "
                 f"score={best.get('ability_score', '?')}, "
                 f"total={data.get('total', '?')})")
            return selected
        info("dispatch", "DO",
             f"select_best_model best={best} data_keys={list(data.keys())}")
        return current_model
    except (subprocess.TimeoutExpired, json.JSONDecodeError, Exception) as e:
        info("dispatch", "DO", f"select_best_model 异常: {e}")
        return current_model

# 每个 Worker 的默认模型
WORKER_DEFAULT_MODELS = {
    "opencode": "opencode/hy3-free",
    "pi-agent": "agnes/agnes-2.5-flash",
}

# opencode 免费模型固定优先级（用户约定顺序）
OPENCODE_MODEL_CHAIN = [
    "opencode/hy3-free",
    "opencode/mimo-v2.5-free",
    "opencode/nemotron-3-ultra-free",
]


def _get_project_path(project: str) -> str:
    """从 config.json 读取项目路径，无 --repo 时自动解析。"""
    if not CONFIG_PATH.exists():
        return ""
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    for p in cfg.get("projects", []):
        if isinstance(p, dict) and p.get("name") == project:
            return p.get("path", "")
        elif isinstance(p, str) and p == project:
            return str(HERMES_HOME / "projects" / p)
    return ""

# Runner 工厂
_RUNNER_MAP = {
    "opencode": ("runners.opencode_runner", "OpenCodeRunner"),
    "pi-agent": ("runners.pi_runner", "PiRunner"),
}


def _import_runner(name: str):
    if name not in _RUNNER_MAP:
        return None
    module_path, class_name = _RUNNER_MAP[name]
    import importlib
    mod = importlib.import_module(module_path, package="scripts")
    return getattr(mod, class_name)


def _heal_zombie_worker(workers: list[dict], name: str, project: str) -> bool:
    """状态自愈：若 worker status=busy 但实际无对应进程且近30秒无心跳，强制置 idle。

    根因：2026-08-29 OOM 批量死亡后 workers.json 残留 busy 标记，实际进程已死。
    判据：进程存活 OR 最近一次心跳 < 30s，两者都不满足则自愈。
    返回 True 表示已执行自愈并释放 worker。
    """
    # 仅处理 busy worker；idle 直接跳过
    target = next((w for w in workers if w["name"] == name), None)
    if not target or target.get("status") != "busy":
        return False

    # 1. 检查是否有 opencode run 或 pi.*run 进程存活
    try:
        r = subprocess.run(
            ["pgrep", "-f", r"opencode run|pi.*run"],
            capture_output=True, text=True, timeout=5,
        )
        proc_alive = bool(r.stdout.strip())
    except Exception:
        proc_alive = False

    # 2. 检查最近一次心跳是否在 30s 内
    hb = ""
    for w in workers:
        if w["name"] == name:
            hb = w.get("last_heartbeat") or ""
            break
    recent_hb = False
    if hb:
        try:
            seconds_ago = (datetime.now() - datetime.fromisoformat(hb)).total_seconds()
            recent_hb = seconds_ago < HEAL_HEARTBEAT_THRESHOLD
        except ValueError:
            recent_hb = False

    # 3. 无存活进程 AND 心跳超 30s → 强制置 idle
    if not proc_alive and not recent_hb:
        # 找出 stuck task 一并释放
        stuck_task = ""
        for w in workers:
            if w["name"] == name:
                stuck_task = (w.get("current_tasks") or [""])[0]
                break
        warn(project, "DO",
             f"[状态自愈] {name} 无存活进程，busy→idle (心跳={hb or '无'})")
        _set_worker_idle(workers, name, stuck_task)
        # 把卡住的 task 也退回 pending，避免任务永在 in_progress
        if stuck_task:
            _retry_task(project, stuck_task)
        return True
    return False


def _is_task_terminal(project: str, task_id: str) -> bool:
    """检查任务是否已处于终态（completed/failed），用于僵死 worker 检测。"""
    if not project:
        return False
    idx_path = ROOT / "projects" / project / "tasks" / "INDEX.md"
    if not idx_path.exists():
        return False
    for line in idx_path.read_text(encoding="utf-8").splitlines():
        if line.startswith(f"| {task_id} |"):
            parts = line.split("|")
            if len(parts) >= 4:
                status = parts[3].strip()
                return status in ("completed", "failed")
    return False


def _load_workers() -> list[dict]:
    """从 config.json 加载 IDE 列表，合并 workers.json 运行时状态。
    capacity 从 config.json 读取（默认 1），支持每个 IDE 不同并发能力。
    """
    if not CONFIG_PATH.exists():
        return []
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    ide_list = cfg.get("ide_list", [])
    runtime: dict[str, dict] = {}
    if WORKER_STATE_PATH.exists():
        state = json.loads(WORKER_STATE_PATH.read_text(encoding="utf-8"))
        runtime = {w["name"]: w for w in state.get("workers", [])}
    workers = []
    for ide in ide_list:
        # Skip disabled IDEs
        if not ide.get("enabled", True):
            continue
        name = ide.get("name", "")
        capacity = ide.get("capacity", 1)  # config 可配，默认 1
        rt = runtime.get(name, {})
        w = {
            "name": name,
            "path": ide.get("path", ""),
            "version": ide.get("version", "unknown"),
            "capacity": capacity,
            "current_tasks": rt.get("current_tasks", []),
            "status": rt.get("status", "idle"),
            "current_task": rt.get("current_task", None),
            "current_project": rt.get("current_project", None),
            "last_heartbeat": rt.get("last_heartbeat", None),
        }
        workers.append(w)

    # ── 僵死检测：worker 显示 busy 但任务已 completed/failed，强制释放 ──
    for w in workers:
        if w["status"] != "busy":
            continue
        for tid in list(w.get("current_tasks", [])):
            if _is_task_terminal(w.get("current_project", ""), tid):
                w["current_tasks"] = [t for t in w["current_tasks"] if t != tid]
                if not w["current_tasks"]:
                    w["status"] = "idle"
                    w["current_task"] = None
                    w["current_project"] = None
                    w["last_heartbeat"] = None
                    info(w.get("current_project", ""), "DO",
                         f"僵死检测：{w['name']} 的 {tid} 已结束，强制释放")

    return workers


def _save_workers(workers: list[dict]) -> None:
    WORKER_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    data = {"workers": workers, "updated_at": datetime.now().isoformat()}
    WORKER_STATE_PATH.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )


def _worker_has_slot(w: dict) -> bool:
    """判断 Worker 是否还有可用 slot（current_tasks 数 < capacity）"""
    return len(w.get("current_tasks", [])) < w.get("capacity", 1)


def _worker_pending_count(w: dict) -> int:
    """Worker 当前占用的 slot 数"""
    return len(w.get("current_tasks", []))


def _read_pending_tasks(project: str) -> list[dict]:
    """从 INDEX.md 读 pending 任务。合并 tasks/ + optimizations/（OPT/RQA 也是可派发任务）。

    P0-2 (2026-08-29 复盘): tasks/INDEX.md 只认 T- 前缀任务卡。
    背景: PM 把 REQ-20260829-002(需求卡)/RQA-005(审查卡)写进 tasks/INDEX，
    13:34 心跳把它们当 pending 任务派发 → opencode 4s 报错退出 + ghost 死循环。
    规则: tasks/INDEX 中 REQ-/RQA- 前缀的行是文档性条目，不进派发池。
    """
    tasks = []
    for idx_path in [
        ROOT / "projects" / project / "tasks" / "INDEX.md",
        ROOT / "projects" / project / "optimizations" / "INDEX.md",
    ]:
        if not idx_path.exists():
            continue
        # optimizations/INDEX.md 列结构不同（无 worker/stage/attempts），先归一化
        is_opt = "optimizations" in str(idx_path)
        for ln in idx_path.read_text(encoding="utf-8").split("\n"):
            if not ln.startswith("| ") or ln.startswith("|---") or ln.startswith("| 任务") or ln.startswith("| OPT ID"):
                continue
            parts = [p.strip() for p in ln.strip("|").split("|")]
            if is_opt:
                # | OPT ID | 标题 | 类别 | 状态 | 优先级 | 创建时间 |
                # 状态归一化（2026-08-27）：INDEX 与 cards/ 状态可能不一致
                # （历史 bug：INDEX=in_progress，卡片=pending，无 claims 记录）。
                # 无 claims/{id}.json 的 in_progress/claimed 视为孤儿，归一化
                # 为 pending 参与派发；有 claims 的按原状态处理。
                _st = parts[3] if len(parts) > 3 else ""
                _has_claim = (ROOT / "claims" / f"{parts[0]}.json").exists()
                if _st == "in_progress" and not _has_claim:
                    _st = "pending"  # 孤儿回收：从未被真派发，重新入池
                if len(parts) >= 4 and _st == "pending":
                    tasks.append({
                        "id": parts[0], "title": parts[1], "status": "pending",
                        "worker": "-", "stage": "do", "attempts": "0",
                        "source": "optimizations",
                    })
            else:
                # P0-2: 只认 T- 前缀任务卡
                if not parts[0].startswith("T-"):
                    continue
                if len(parts) >= 7 and parts[2] == "pending":
                    tasks.append({
                        "id": parts[0], "title": parts[1], "status": parts[2],
                        "complexity": parts[3], "priority": parts[4],
                        "worker": parts[5], "stage": parts[6], "attempts": parts[7] if len(parts) > 7 else "0",
                        "source": "tasks",
                    })
    return tasks


def _read_task_attempts(project: str, task_id: str) -> int:
    """从 INDEX.md 读任务尝试次数。"""
    tasks_path = ROOT / "projects" / project / "tasks" / "INDEX.md"
    if not tasks_path.exists():
        return 0
    for ln in tasks_path.read_text(encoding="utf-8").split("\n"):
        if ln.startswith(f"| {task_id} "):
            parts = [p.strip() for p in ln.strip("|").split("|")]
            if len(parts) >= 8:
                try:
                    return int(parts[7])
                except ValueError:
                    return 0
    return 0


def _resolve_task_card_path(project: str, task_id: str) -> Path:
    """按任务 ID 前缀路由卡片路径：OPT/RQA→optimizations/cards/，T-/其他→tasks/。"""
    base = ROOT / "projects" / project
    if task_id.startswith(("OPT-", "RQA-")):
        return base / "optimizations" / "cards" / f"{task_id}.md"
    return base / "tasks" / f"{task_id}.md"


def _read_task_detail(project: str | None, task_id: str) -> str:
    """从任务卡片 .md 读详细描述。project 可能为 None（workers.json 里是 null）。"""
    if not project:
        return task_id
    fpath = _resolve_task_card_path(project, task_id)
    if not fpath.exists():
        return task_id
    return fpath.read_text(encoding="utf-8")


def _enrich_steps_from_detail(payload: dict) -> None:
    """OPT-008 治本：任务描述超长时自动拆成结构化子步骤。

    触发条件：task_detail > 2000 字符（T-1026 实测 2951 字导致 pi-agent
    两次启动即死，根因是 IDE 读指令失焦）。
    算法：用标点（。！？；;）切分句子，每句合并成 ≤200 字的子步骤，
    最多 8 条。IDE 拿到精简步骤清单，完整内容仍在 task_card 中可查。
    不引入 LLM 依赖（保持派发的确定性）。
    """
    detail = payload.get("task_detail", "")
    if len(detail) <= 2000:
        return
    # 切句
    chunks = []
    cur = ""
    for ch in detail:
        if ch in "。！？；;":
            if cur.strip():
                chunks.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        chunks.append(cur.strip())
    # 合并到 ≤200 字/步
    merged = []
    buf = ""
    for c in chunks:
        if len(buf) + len(c) > 200 and buf:
            merged.append(buf)
            buf = c
        else:
            buf = (buf + c) if buf else c
    if buf:
        merged.append(buf)
    if not merged:
        return
    # 只保留 D(执行) 步骤的子步骤，最多 8 条
    sub = []
    for i, s in enumerate(merged[:8], 1):
        tag = {1: "背景", 2: "问题", 3: "实现", 4: "验收"}.get(
            (i - 1) % 4 + 1, "补充")
        sub.append({"id": f"D{i}", "label": f"子步骤{i}",
                    "description": f"[{tag}] {s}"})
    # 保留原 P/D/C/A 骨架，D 下挂子步骤；无 D 时追加到末尾
    base_steps = payload.get("steps", [])
    enriched = []
    d_seen = False
    for step in base_steps:
        enriched.append(step)
        if step.get("id") == "D":
            enriched.extend(sub)
            d_seen = True
    if not d_seen:
        enriched.extend(sub)
    payload["steps"] = enriched
    info("dispatch", "OPT", f"任务描述{len(detail)}字,自动拆为{len(sub)}子步骤")


def _set_worker_busy(workers: list[dict], name: str, task_id: str, project: str) -> None:
    for w in workers:
        if w["name"] == name:
            w["current_task"] = task_id
            w["current_project"] = project
            w["last_heartbeat"] = datetime.now().isoformat()
            w["current_tasks"] = list(w.get("current_tasks", []))
            if task_id not in w["current_tasks"]:
                w["current_tasks"].append(task_id)
            # status 只在从 idle 变 busy 时切换
            if w.get("status") == "idle":
                w["status"] = "busy"
            break
    _save_workers(workers)


def _set_worker_idle(workers: list[dict], name: str, task_id: str = "") -> None:
    for w in workers:
        if w["name"] == name:
            w["current_task"] = None
            w["current_project"] = None
            w["last_heartbeat"] = None
            # 从 current_tasks 列表移除该任务
            if task_id:
                w["current_tasks"] = [t for t in w.get("current_tasks", []) if t != task_id]
            if not w.get("current_tasks"):
                w["status"] = "idle"
            break
    _save_workers(workers)


def _update_task_status(project: str, task_id: str, status: str,
                        worker: str = "", reason: str = "") -> bool:
    """调 sync_index 更新任务状态。

    P1-2 (2026-08-29 复盘): 返回成功与否。旧版静默吞非零返回码,
    claim 失败(状态残留 in_progress/failed)后仍拉起 IDE → 撞车空转。
    """
    cmd = [sys.executable, str(Path(__file__).parent / "sync_index.py")]
    if status == "claimed":
        cmd += ["claim", "--project", project, "--id", task_id, "--worker", worker]
    elif status == "completed":
        cmd += ["done", "--project", project, "--id", task_id]
    elif status == "failed":
        cmd += ["fail", "--project", project, "--id", task_id, "--reason", reason]
    elif status == "in_progress":
        cmd += ["start", "--project", project, "--id", task_id]
    else:
        return False
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    if r.returncode != 0:
        warn(project, "DO",
             f"状态更新失败 {task_id} → {status} (rc={r.returncode}): "
             f"{(r.stdout + r.stderr).strip()[:120]}")
        return False
    return True


def _retry_task(project: str, task_id: str) -> None:
    """调 sync_index retry 退回 pending。"""
    cmd = [
        sys.executable, str(Path(__file__).parent / "sync_index.py"),
        "retry", "--project", project, "--id", task_id,
    ]
    subprocess.run(cmd, capture_output=True, text=True, timeout=10)


def _verify_task(project: str, repo: str, task_id: str) -> bool:
    """调用 verify.py 确认任务完成状态。

    FIX(2026-08-27): verify.py 可能在 stdout 输出日志前缀（非 JSON），
    json.loads 直接抛异常被吞 → 静默返回 False，导致无限 retry 死循环。
    修复：从 stdout 提取最后一个合法 JSON object；同时 fallback 到 stderr 日志关键词。
    """
    verify_script = Path(__file__).parent / "verify.py"
    r = subprocess.run(
        [sys.executable, str(verify_script), "--project", project,
         "--repo", repo, "--task-id", task_id],
        capture_output=True, text=True, timeout=60,
    )
    # 1. 尝试解析 stdout JSON
    try:
        result = json.loads(r.stdout)
        return result.get("passed", False)
    except (json.JSONDecodeError, ValueError):
        pass
    # 2. 从混合内容中提取最后一个 { ... } JSON object
    import re
    last_json = None
    for m in re.finditer(r"\{[^{}]*\}", r.stdout):
        try:
            last_json = json.loads(m.group())
        except (json.JSONDecodeError, ValueError):
            continue
    if last_json is not None:
        return last_json.get("passed", False)
    # 3. Fallback：从 stderr 日志中找 [PASS] 关键词
    if "[PASS]" in r.stderr and "环节 CHECK 通过" in r.stderr:
        return True
    info("dispatch", "CHECK", f"verify.py 解析失败 (stdout={r.stdout[:200]}, stderr={r.stderr[:200]})")
    return False


def _deploy_after_verify(project: str) -> None:
    """验收通过后重启调试服务器（2026-08-28 张老师要求, pipeline 步骤）.

    .61 等调试服务器上 commit ≠ 生效——必须重启。失败不吞: 记 ERROR 但不
    阻断任务通过（重启失败由 monitor 简报暴露, PM 人工介入）。
    """
    try:
        r = subprocess.run(
            [sys.executable, str(Path(__file__).parent / "deploy.py"),
             "restart", "--project", project, "--wait", "45"],
            capture_output=True, text=True, timeout=120,
        )
        if r.returncode != 0:
            error(project, "DEPLOY", f"重启失败(不阻断任务): {(r.stdout + r.stderr)[-300:]}")
    except Exception as exc:
        error(project, "DEPLOY", f"deploy.py 异常(不阻断任务): {exc}")


def _task_timeout(explicit: int, complexity: str, task_card: str) -> int:
    """任务级超时：2026-08-26 张老师定规则——任务本身可以跑很久，
    超时只防 IDE 自身死锁；是否「卡死」由活跃度探针(activity.py)判定。
    显式传的 timeout >=60s 保留，否则用环境变量或默认 1800s（L级）。
    """
    if explicit and explicit >= 60:
        return explicit
    return int(__import__("os").environ.get("AUTODEV_IDLE_TIMEOUT", "1800"))


def _free_mem_mb() -> int | None:
    """读 /proc/meminfo 的 MemAvailable(MB)。读失败返回 None(不阻断派发)。"""
    try:
        with open("/proc/meminfo", encoding="utf-8") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except OSError:
        return None
    return None


def _dispatch_to_worker(
    worker: dict, task: dict, repo: str, timeout: int, model: str,
) -> dict:
    """
    单个 Worker 派发一个任务（阻塞调用）。

    架构（两层转译）:
      dispatch.py → 构建结构化 payload (JSON) → _run_dispatcher(name, payload)
      dispatcher  → 读取 payload → 转成各自 IDE 指令 → 执行

    dispatch.py 不写任何 IDE 专属指令，纯数据流转。
    """
    name = worker["name"]
    task_id = task["id"]
    notify(worker.get("current_project", ""), task_id, "",
           "", "开始", actor=name)

    # 模型选择
    resolved_model = model
    if resolved_model == DEFAULT_MODEL or not resolved_model:
        resolved_model = WORKER_DEFAULT_MODELS.get(name, model)
    # opencode 按固定模型优先级链选择
    if name == "opencode":
        if resolved_model and resolved_model in OPENCODE_MODEL_CHAIN:
            resolved_model = OPENCODE_MODEL_CHAIN[OPENCODE_MODEL_CHAIN.index(resolved_model)]
        else:
            resolved_model = OPENCODE_MODEL_CHAIN[0]
        info("dispatch", "DO", f"opencode 使用模型: {resolved_model} "
             f"(优先级链: {' > '.join(OPENCODE_MODEL_CHAIN)})")

    # 任务卡片路径（按前缀路由：OPT/RQA→optimizations/cards/，T-/其他→tasks/）
    task_card_path = str(_resolve_task_card_path(worker.get("current_project", ""), task_id))

    # ============================================================
    # 第一层：dispatch.py 只构建结构化 payload
    # ============================================================
    payload = {
        "task_id": task_id,
        "task_title": task.get("title", task_id),
        "task_description": "",
        "repo": repo,
        "task_card": task_card_path,
        "task_detail": _read_task_detail(worker.get("current_project", ""), task_id),
        "model": resolved_model,
        "project": task.get("project") or worker.get("current_project", ""),
        "timeout": _task_timeout(timeout, task.get("complexity", ""), task_card_path),
        "steps": [
            {"id": "P", "label": "规划", "enabled": True,
             "description": "读取任务卡片，理解需求"},
            {"id": "D", "label": "执行", "enabled": True,
             "description": "在仓库中完成代码开发",
             "commit": True, "test": True, "update_task_card": True},
            {"id": "C", "label": "检查", "enabled": True,
             "description": "运行测试，验收产出"},
            {"id": "A", "label": "处理", "enabled": True,
             "description": "更新任务卡片，勾选 checklist"},
        ],
        "fail_action": "mark_failed",
    }
    # ============================================================
    # OPT-008 治本：任务描述超长时自动拆步（2026-08-27）
    # T-1026(2951字/3bug)导致 pi-agent 两次启动即死，根因是任务描述
    # 过长，IDE 读指令失焦。此处把超长 description 拆成 ≤200 字的
    # 结构化子步骤（最多 8 条），IDE 读精简步骤，完整内容仍在 task_card。
    # ============================================================
    _enrich_steps_from_detail(payload)

    # ============================================================
    # 第二层：交给对应 IDE 的 dispatcher 转译 + 执行
    # ============================================================
    exit_code, output, timedout = _run_dispatcher(name, payload)

    # P2-1 (2026-08-29 复盘): exit 241 (SIGABRT) 是进程崩溃, 与任务内容无关
    # (疑似内存压力)。自动重派一次——但先查内存, 不足则不重派(避免雪崩)。
    if exit_code == 241 and not timedout:
        free_mb = _free_mem_mb()
        if free_mb is not None and free_mb < 2048:
            warn("dispatch", "DO",
                 f"[{name}] {task_id} exit 241 且可用内存 {free_mb}MB<2048MB, "
                 f"跳过重派(内存不足, 重派只会再崩)")
        else:
            warn("dispatch", "DO",
                 f"[{name}] {task_id} exit 241 (SIGABRT, 疑似崩溃), 自动重派1次")
            info("dispatch", "DO", f"[{name}] {task_id} 重派前等待10s让内存回收")
            import time as _t
            _t.sleep(10)
            exit_code, output, timedout = _run_dispatcher(name, payload)

    passed = exit_code == 0 and not timedout

    result = {
        "worker": name,
        "task_id": task_id,
        "passed": passed,
        "exit_code": exit_code,
        "timedout": timedout,
        "output_snippet": output[:500] if not passed else "",
    }
    if passed:
        info("dispatch", "DO", f"[{name}] {task_id} 派发成功")
        notify(worker.get("current_project", ""), task_id, "",
               "", "完成", actor=name)
    else:
        # 失败必须带 output 片段（可观测性铁律：rc=1 无原因是排查盲区）
        warn("dispatch", "DO", f"[{name}] {task_id} 派发失败: rc={exit_code} timeout={timedout} output={output[:300]}")
        notify(worker.get("current_project", ""), task_id, "",
               "", "异常", actor=name)
    return result


def _mark_deploy_stable(repo: str, project: str) -> None:
    """派发前打 deploy-stable tag，用于 CI 失败时自动回滚。"""
    try:
        r = subprocess.run(
            ["git", "tag", "-f", "deploy-stable"],
            capture_output=True, text=True, timeout=10, cwd=repo,
        )
        if r.returncode == 0:
            info(project, "DO", "标记 deploy-stable tag")
        else:
            warn(project, "DO", f"标记 deploy-stable 失败: {r.stderr.strip()[:200]}")
    except Exception as e:
        warn(project, "DO", f"标记 deploy-stable 异常: {e}")


def _write_git_baseline(repo: str, project: str, task_id: str) -> str | None:
    """
    首次派发时写 git baseline 快照（从贾维斯 ADP phase3_develop.py 吸收）。

    baseline 文件内容：
      第 1 行：派发前 HEAD hash（完整）
      之后：git status --porcelain 快照

    用途：派发后 verify.py 对比当前 git 状态，判断 IDE 是否真的产出了代码
    （防假执行：任务卡片标 completed 但一行代码都没改）。

    ⚠️ 幂等：文件已存在则跳过（防 retry 覆盖原 baseline）。
    返回 baseline 文件路径，失败返回 None。
    """
    try:
        baseline_dir = Path(repo) / ".autodev" / "tasks"
        baseline_dir.mkdir(parents=True, exist_ok=True)
        baseline_file = baseline_dir / f"{task_id}.git-baseline"
        # 幂等：retry 时不覆盖
        if baseline_file.exists():
            info(project, "DO", f"git baseline 已存在，跳过: {baseline_file.name}")
            return str(baseline_file)
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=10, cwd=repo,
        )
        status = subprocess.run(
            ["git", "status", "--porcelain"],
            capture_output=True, text=True, timeout=10, cwd=repo,
        )
        head_txt = head.stdout.strip() if head.returncode == 0 else ""
        content = (head_txt + "\n" if head_txt else "") + status.stdout
        baseline_file.write_text(content, encoding="utf-8")
        info(project, "DO", f"写 git baseline: {baseline_file}")
        return str(baseline_file)
    except Exception as e:
        warn(project, "DO", f"写 git baseline 失败: {e}")
        return None


def _ide_already_delivered(repo: str, project: str, task_id: str) -> bool:
    """
    T-1047 修复：清钩判定 IDE 是否已在当前会话内交付。

    原理：dispatch 派发时 _write_git_baseline 把派发前 HEAD 写入 baseline 首行。
    若 IDE 已交付（git commit），当前 HEAD 已前进、与 baseline 不一致 → 返回 True。
    此时清钩不应把任务卡回退 pending（否则会触发死循环哨兵误报、产线停摆）。

    返回 True = IDE 已交付，清钩应跳过复位；False = 未交付，可安全回退。
    """
    try:
        baseline_file = Path(repo) / ".autodev" / "tasks" / f"{task_id}.git-baseline"
        if not baseline_file.exists():
            return False
        lines = baseline_file.read_text(encoding="utf-8").splitlines()
        if not lines:
            return False
        baseline_head = lines[0].strip()
        if not baseline_head:
            return False
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=10, cwd=repo,
        )
        if head.returncode != 0:
            return False
        current_head = head.stdout.strip()
        # HEAD 已前进（存在新 commit）→ IDE 已交付
        return current_head != baseline_head
    except Exception as e:
        warn(project, "DO", f"[清理钩子] 判定交付状态失败: {e}")
        return False


def _auto_verify_and_retry(
    project: str, repo: str, task_id: str, result: dict,
    workers: list[dict], model: str, timeout: int,
) -> dict:
    """
    闭环核心：派发后自动验证 → 失败自动重试。
    返回最终结果（含所有尝试的汇总）。
    """
    attempts_info = []
    original_worker = result.get("worker")

    for attempt in range(1, MAX_ATTEMPTS + 1):
        # 验证
        info(project, "CHECK", f"验证 {task_id}（第 {attempt} 次）")
        if _verify_task(project, repo, task_id):
            info(project, "CHECK", f"✅ {task_id} 验证通过")
            attempts_info.append({"attempt": attempt, "passed": True, "type": "verify"})
            # 2026-08-28 张老师要求: 任务验收通过后必须重启调试服务器（commit≠生效）
            # pipeline 步骤（非提示词）: verify 绿 → deploy.py restart → 健康检查
            _deploy_after_verify(project)
            return {"worker": original_worker, "task_id": task_id,
                    "passed": True, "attempts": attempts_info,
                    "reason": "验证通过"}

        # 验证失败 → 如果还没到上限，retry 并重新派发
        if attempt < MAX_ATTEMPTS:
            warn(project, "CHECK", f"❌ {task_id} 验证失败，第 {attempt + 1} 次重试...")
            attempts_info.append({"attempt": attempt, "passed": False, "type": "verify"})

            _retry_task(project, task_id)

            # 优先找 idle Worker，找不到则 fallback 到原 Worker（强制释放后复用）
            idle_w = next((w for w in workers if w["status"] == "idle"), None)
            if not idle_w:
                warn(project, "DO", "无空闲 Worker，fallback 到原 Worker")
                idle_w = next((w for w in workers if w["name"] == original_worker), None)
                if idle_w:
                    _set_worker_idle(workers, idle_w["name"], task_id)
                else:
                    warn(project, "DO", "原 Worker 也不可用，跳过重试")
                    break

            _set_worker_busy(workers, idle_w["name"], task_id, project)
            # P1-2: retry 的 claim/start 失败也要中止, 防撞车
            if not _update_task_status(project, task_id, "claimed", idle_w["name"]):
                _set_worker_idle(workers, idle_w["name"], task_id)
                warn(project, "DO", f"[{idle_w['name']}] {task_id} retry claim 失败，跳过")
                break
            if not _update_task_status(project, task_id, "in_progress"):
                _set_worker_idle(workers, idle_w["name"], task_id)
                warn(project, "DO", f"[{idle_w['name']}] {task_id} retry start 失败，跳过")
                break

            task = {"id": task_id, "title": task_id, "current_project": project}
            _write_git_baseline(repo, project, task_id)
            try:
                new_result = _dispatch_to_worker(idle_w, task, repo, timeout, model)
            except Exception as exc:
                warn(project, "DO", f"[{idle_w['name']}] {task_id} 派发异常: {exc}")
                new_result = {"worker": idle_w["name"], "task_id": task_id,
                              "passed": False, "reason": f"派发异常: {exc}"}
            finally:
                _set_worker_idle(workers, idle_w["name"], task_id)

            # 记录重试结果
            attempts_info.append({
                "attempt": attempt + 1,
                "passed": new_result.get("passed", False),
                "type": "dispatch_retry",
            })

            if new_result.get("passed"):
                result = new_result
            else:
                _update_task_status(
                    project, task_id, "failed",
                    idle_w["name"], new_result.get("output_snippet", ""),
                )
        else:
            attempts_info.append({"attempt": attempt, "passed": False, "type": "verify"})
            error(project, "CHECK", f"{task_id} 已达最大重试次数 ({MAX_ATTEMPTS})")

    return {"worker": original_worker, "task_id": task_id,
            "passed": False, "attempts": attempts_info,
            "reason": f"重试耗尽 ({MAX_ATTEMPTS} 次)"}


def _run_health_check(workers: list[dict]) -> None:
    """[自决] 健康检查：扫描所有 Worker 连通性，标记 offline。"""
    for w in workers:
        runner_cls = _import_runner(v := w["name"])
        if runner_cls:
            runner = runner_cls(w["path"])
            ok, msg = runner.check_health()
            if not ok:
                w["status"] = "offline"
                warn("dispatch", "INIT", f"[自决] [{v}] 离线: {msg}")
            elif w["status"] == "offline":
                w["status"] = "idle"
    _save_workers(workers)


def _run_single_task_mode(
    project: str, repo: str, task_id: str, worker_name: str,
    workers: list[dict], model: str, timeout: int,
) -> int:
    """[自决] 单任务+单 Worker 派发模式。"""
    _mark_deploy_stable(repo, project)
    _write_git_baseline(repo, project, task_id)
    w = next((w for w in workers if w["name"] == worker_name), None)
    if not w:
        error(project, "DO", f"[自决] Worker 未找到: {worker_name}")
        return 1
    if w["status"] != "idle":
        # OPT-013 新增：进程级自愈——若 busy 但实际无对应进程且近30s无心跳，强制释放
        _heal_zombie_worker(workers, worker_name, project)
        # 重新加载（_heal_zombie_worker 可能已修改 workers）
        workers = _load_workers()
        w = next((w for w in workers if w["name"] == worker_name), None)
        if not w or w["status"] != "idle":
            # RC2 修复：busy 且心跳超时 → 僵尸泄漏，自愈（释放 worker + 任务卡 retry）后继续派发
            hb = w.get("last_heartbeat") or "" if w else ""
            stale = False
            if hb:
                try:
                    stale = (datetime.now() - datetime.fromisoformat(hb)).total_seconds() > STALE_BUSY_SECONDS
                except ValueError:
                    stale = False
            if not stale:
                error(project, "DO", f"[自决] Worker 非 idle: {worker_name} status={w['status'] if w else 'missing'}")
                return 1
            stuck_task = (w.get("current_tasks") or [""])[0] if w else ""
            warn(project, "DO",
                 f"[RC2自愈] {worker_name} busy 超 {STALE_BUSY_SECONDS}s（心跳 {hb}），"
                 f"判定僵尸泄漏，释放并复位任务 {stuck_task}")
            _set_worker_idle(workers, worker_name, stuck_task)
            if stuck_task:
                subprocess.run(
                    [sys.executable, str(Path(__file__).parent / "sync_index.py"),
                     "retry", "--project", project, "--id", stuck_task],
                    capture_output=True, timeout=10,
                )
            w = next((x for x in _load_workers() if x["name"] == worker_name), None)
            if not w or w["status"] != "idle":
                error(project, "DO", f"[自愈后仍非 idle: {worker_name}")
                return 1
    _set_worker_busy(workers, worker_name, task_id, project)
    # P1-2: claim/start 失败必须中止——状态残留说明卡不在合法流转上
    # (如 in_progress 未复位), 继续派 IDE 只会撞车空转。
    if not _update_task_status(project, task_id, "claimed", worker_name):
        _set_worker_idle(workers, worker_name, task_id)
        error(project, "DO", f"[{worker_name}] {task_id} claim 失败，中止派发")
        return 1
    if not _update_task_status(project, task_id, "in_progress"):
        _set_worker_idle(workers, worker_name, task_id)
        error(project, "DO", f"[{worker_name}] {task_id} start 失败，中止派发")
        return 1
    task = {"id": task_id, "title": task_id, "current_project": project}
    result = None

    # RC1 修复：进程被强杀（timeout/CTRL-C）时的清理钩子——释放 worker + 任务卡回 pending
    def _cleanup_on_kill(signum, frame):
        # T-1047 修复：先判定 IDE 是否已交付。若已有新 commit，回退 pending
        # 会触发死循环哨兵误报、造成产线停摆，故跳过复位（仅释放 worker）。
        if _ide_already_delivered(repo, project, task_id):
            info(project, "DO",
                 f"[清理钩子] 检测到 {task_id} 已有新 commit（IDE 已交付），"
                 f"跳过回退 pending（避免死循环哨兵误报）")
            _set_worker_idle(workers, worker_name, task_id)
            sys.exit(130)
        warn(project, "DO",
             f"[清理钩子] dispatch 被信号 {signum} 终止，释放 {worker_name} + {task_id} 回 pending")
        _set_worker_idle(workers, worker_name, task_id)
        _update_task_status(project, task_id, "failed", worker_name,
                            "dispatch 进程被终止，自动复位")
        # 复位为可重派状态
        subprocess.run(
            [sys.executable, str(Path(__file__).parent / "sync_index.py"),
             "retry", "--project", project, "--id", task_id],
            capture_output=True, timeout=10,
        )
        sys.exit(130)

    prev_term = signal.signal(signal.SIGTERM, _cleanup_on_kill)
    prev_int = signal.signal(signal.SIGINT, _cleanup_on_kill)
    try:
        result = _dispatch_to_worker(w, task, repo, timeout, model)
    except Exception as exc:
        warn(project, "DO", f"[自决] [{worker_name}] {task_id} 派发异常: {exc}")
        result = {"worker": worker_name, "task_id": task_id,
                  "passed": False, "reason": f"派发异常: {exc}"}
    finally:
        signal.signal(signal.SIGTERM, prev_term)
        signal.signal(signal.SIGINT, prev_int)
        _set_worker_idle(workers, worker_name, task_id)

    if result is None:
        return 1

    closed_result = _auto_verify_and_retry(
        project, repo, task_id, result, workers, model, timeout,
    )
    _update_task_status(
        project, task_id,
        "completed" if closed_result["passed"] else "failed",
        closed_result.get("worker", "") if not closed_result["passed"] else "",
        closed_result.get("reason", ""),
    )
    print(json.dumps([closed_result], ensure_ascii=False, indent=2))
    return 0 if closed_result["passed"] else 1


def _run_auto_mode(
    project: str, repo: str, workers: list[dict], model: str, timeout: int,
) -> int:
    """[自决] FIFO 轮询派发：
    1. 扫描 pending 任务（按 INDEX.md 顺序）
    2. 按 capacity 派发第一批（最多 N 个 idle worker 同时运行）
    3. 任一任务完成/失败后，worker 变 idle，立即从 pending 队列取下一个派发
    4. 所有任务完成或重试耗尽 → 返回
    5. 无 idle worker 时不强行派发，等当前任务结束
    """
    _mark_deploy_stable(repo, project)
    results = []
    max_rounds = 50  # 防死循环

    for _round in range(max_rounds):
        pending = _read_pending_tasks(project)
        if not pending:
            break

        idle_workers = [w for w in workers if w["status"] == "idle"]
        if not idle_workers:
            # 无空闲 worker，等待一段时间后重试
            info(project, "DO", f"[自决] 无空闲 Worker，等待 30s 后重试...")
            time.sleep(30)
            # 重新加载 workers 状态（可能有新 idle）
            workers = _load_workers()
            _run_health_check(workers)
            continue

        # 取本轮可派发的配对数（pending × idle 中较小者）
        batch = min(len(pending), len(idle_workers))
        if batch == 0:
            break

        # 从 pending 队列取前 batch 个任务（FIFO）
        batch_tasks = pending[:batch]
        batch_workers = idle_workers[:batch]

        # 标记所有配对
        for t, w in zip(batch_tasks, batch_workers):
            _set_worker_busy(workers, w["name"], t["id"], project)
            _update_task_status(project, t["id"], "claimed", w["name"])
            _update_task_status(project, t["id"], "in_progress")
            _write_git_baseline(repo, project, t["id"])
            info(project, "DO", f"[自决] 分配: {t['id']} → {w['name']}")

        # 并行派发本批
        with concurrent.futures.ThreadPoolExecutor(max_workers=batch) as executor:
            futures = {
                executor.submit(_dispatch_to_worker, w, t, repo, timeout, model):
                    (w["name"], t["id"])
                for t, w in zip(batch_tasks, batch_workers)
            }
            for future in concurrent.futures.as_completed(futures):
                wname, tid = futures[future]
                try:
                    result = future.result()
                except Exception as exc:
                    result = {"worker": wname, "task_id": tid,
                              "passed": False, "reason": f"异常: {exc}"}

                _set_worker_idle(workers, wname, tid)

                # 闭环验证 + 重试
                closed_result = _auto_verify_and_retry(
                    project, repo, tid, result, workers, model, timeout,
                )

                _update_task_status(
                    project, tid,
                    "completed" if closed_result["passed"] else "failed",
                    closed_result.get("worker", "") if not closed_result["passed"] else "",
                    closed_result.get("reason", ""),
                )
                results.append(closed_result)

    # 按任务 ID 排序
    results.sort(key=lambda r: r["task_id"])
    all_passed = all(r["passed"] for r in results) if results else True

    if results and all_passed:
        phase_ok(project, "DO")
    elif results:
        phase_fail(project, "DO", f"{sum(1 for r in results if not r['passed'])} 个任务失败")

    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0 if all_passed else 1


def run_parallel_dispatch(
    project: str, repo: str, model: str, timeout: int,
    task_id: str = "", worker_name: str = "",
) -> int:
    """[自决] 任务池路由器（张老师 2026-08-26 定位：完整的任务池管理工具）：
    四种模式：
      --task-id + --worker → 指定配对派发（原有）
      --task-id            → 池中该任务自动选有空位的 Worker（修复静默排队失误）
      --worker             → 该 Worker 从池中 FIFO 补位至 capacity
      （都缺省）           → 全自动 FIFO 轮询（原有）
    """
    workers = _load_workers()
    _run_health_check(workers)

    if task_id and worker_name:
        return _run_single_task_mode(project, repo, task_id, worker_name, workers, model, timeout)

    if task_id and not worker_name:
        # 单任务未指定 Worker：自动选有空位者（负载最低优先），无空位则饱和等待
        candidates = [w for w in workers
                      if w["status"] == "idle" and _worker_has_slot(w)]
        if not candidates:
            error(project, "DO", f"[任务池] 无空闲 Worker，{task_id} 保持 pending（饱和等待）")
            return 1
        candidates.sort(key=_worker_pending_count)
        chosen = candidates[0]["name"]
        info(project, "DO",
             f"[任务池] {task_id} 未指定 Worker → 自动选择负载最低的 {chosen}"
             f"（占用 { _worker_pending_count(candidates[0])}/{candidates[0].get('capacity', 1)}）")
        return _run_single_task_mode(project, repo, task_id, chosen, workers, model, timeout)

    if worker_name and not task_id:
        # 指定 Worker 未指定任务：按剩余空位从池中 FIFO 补位
        w = next((w for w in workers if w["name"] == worker_name), None)
        if not w:
            error(project, "DO", f"[任务池] Worker 未找到: {worker_name}")
            return 1
        slots = w.get("capacity", 1) - _worker_pending_count(w)
        pending = _read_pending_tasks(project)
        if not pending:
            info(project, "DO", "[任务池] 池中无 pending 任务")
            return 0
        if slots <= 0:
            error(project, "DO", f"[任务池] {worker_name} 无空位（capacity 满）")
            return 1
        picked = [t["id"] for t in pending[:slots]]
        info(project, "DO",
             f"[任务池] {worker_name} 补位 {len(picked)}/{len(pending)} 个任务: {', '.join(picked)}")
        rc = 0
        for tid in picked:
            rc |= _run_single_task_mode(project, repo, tid, worker_name, workers, model, timeout)
            workers = _load_workers()  # 重载：上一轮可能已更新状态
        return rc

    return _run_auto_mode(project, repo, workers, model, timeout)


def cmd_pool_status(project: str) -> int:
    """任务池视图：pending 队列 + Worker 占用一览。"""
    workers = _load_workers()
    pending = _read_pending_tasks(project)
    print("═" * 56)
    print(f" 任务池 [{project}]")
    print("═" * 56)
    print(f" pending: {len(pending)} 个")
    for t in pending[:10]:
        print(f"   • {t['id']:8} {t.get('title', '')[:36]}")
    if len(pending) > 10:
        print(f"   … 还有 {len(pending) - 10} 个")
    print("─" * 56)
    print(" Worker 占用:")
    for w in workers:
        used = len(w.get("current_tasks", []))
        cap = w.get("capacity", 1)
        mark = "🟢" if used < cap else "🔴"
        print(f"   {mark} {w['name']:<14} {used}/{cap}  {w.get('current_tasks', [])}")
    print("═" * 56)
    return 0


def cmd_health() -> int:
    workers = _load_workers()
    if not workers:
        print("无已注册 Worker")
        return 1
    all_ok = True
    for w in workers:
        runner_cls = _import_runner(w["name"])
        if not runner_cls:
            print(f"❌ {w['name']:<14} 无 Runner 适配")
            all_ok = False
            continue
        runner = runner_cls(w["path"])
        ok, msg = runner.check_health()
        w["status"] = "idle" if ok else "offline"
        w["last_check"] = datetime.now().isoformat()
        w["health_msg"] = msg
        mark = "✅" if ok else "❌"
        print(f"{mark} {w['name']:<14} {msg}")
        if not ok:
            all_ok = False
    _save_workers(workers)
    return 0 if all_ok else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="AutoDev 并行派发器（闭环版）")
    ap.add_argument("--project", default="")
    ap.add_argument("--repo", default="")
    ap.add_argument("--task-id", default="", help="指定单个任务 ID")
    ap.add_argument("--worker", default="", help="指定 Worker 名称")
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--timeout", type=int, default=TIMEOUT_DEFAULT)
    ap.add_argument("--health", action="store_true", help="仅健康检测")
    ap.add_argument("--pool", action="store_true", help="任务池视图（pending + Worker 占用）")
    ap.add_argument("--skip-dispatch", action="store_true",
                    help="PM 自己能干的活，不派 IDE，直接标 completed")
    args = ap.parse_args()

    if args.health:
        return cmd_health()

    if args.pool:
        if not args.project:
            ap.error("--pool 必须配合 --project 使用")
        return cmd_pool_status(args.project)

    if not args.project:
        ap.error("--project 必填 (除非 --health)")

    # --skip-dispatch 模式：直接标 completed，不派发 IDE
    if args.skip_dispatch:
        if not args.task_id:
            ap.error("--skip-dispatch 必须配合 --task-id 使用")
        return cmd_skip_dispatch(args.project, args.task_id)

    # 无 --repo 时从 config.json 自动解析项目路径
    if not args.repo:
        args.repo = _get_project_path(args.project)
        if not args.repo:
            ap.error(f"项目 {args.project} 未在 config.json 中找到路径，请先添加或使用 --repo 指定")

    return run_parallel_dispatch(
        args.project, args.repo, args.model, args.timeout,
        args.task_id, args.worker,
    )


def cmd_skip_dispatch(project: str, task_id: str) -> int:
    """PM 自己能干的活（如 git commit），不派 IDE，直接标 completed。"""
    base = ROOT / "projects" / project
    # OPT/RQA 任务在 optimizations/INDEX.md，其余在 tasks/INDEX.md
    if task_id.startswith(("OPT-", "RQA-")):
        idx = base / "optimizations" / "INDEX.md"
    else:
        idx = base / "tasks" / "INDEX.md"
    if not idx.exists():
        print(f"INDEX.md 不存在: {idx}")
        return 1
    lines = idx.read_text(encoding="utf-8").splitlines()
    header = lines[:3]
    changed = False
    for i, line in enumerate(lines[3:]):
        if line.startswith(f"| {task_id} |"):
            parts = line.split("|")
            if len(parts) >= 8 and parts[3].strip() != "completed":
                parts[3] = " completed "
                parts[6] = " - "
                lines[i + 3] = "|".join(parts)
                info(project, "DO", f"{task_id} 跳过派发，直接标 completed（PM 自决）")
                changed = True
    if changed:
        idx.write_text("\n".join(header + lines[3:]) + "\n", encoding="utf-8")
    else:
        info(project, "DO", f"{task_id} 已是 completed 或任务不存在")
    return 0


# ============================================================
# 第二层：IDE Dispatcher 路由
# ============================================================

DISPATCHERS_DIR = Path(__file__).parent / "dispatchers"


def _run_dispatcher(name: str, payload: dict) -> tuple[int, str, bool]:
    """
    把结构化 payload 交给对应 IDE 的 dispatcher 脚本执行。

    dispatcher 脚本约定：
      - 输入: 一个 JSON 文件路径（命令行参数）
      - 输出: 一个 JSON 到 stdout，格式:
            {"exit_code": 0, "output": "...", "timedout": false}
      - 退出码: 0 = dispatcher 正常结束，非 0 = dispatcher 本身异常

    文件: dispatchers/dispatch_{name}.py
    """
    script_path = DISPATCHERS_DIR / f"dispatch_{name}.py"
    if not script_path.exists():
        error("dispatch", "DO", f"无 dispatcher: {script_path}")
        return (-1, f"无 dispatcher 脚本: {script_path}", False)

    # 写 payload 到临时文件
    tmp = ROOT / f"dispatch_payload_{os.getpid()}.json"
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        # P0-C (2026-08-29 20:09 事故): 外层硬超时 = 内部 timeout × 3 + 60。
        # dispatcher 内部已有"工作区活跃续期"(最多续 2 次, 共 3 个窗口),
        # 外层若仍是 timeout+60 会在第一次续期就把 dispatcher 杀掉,
        # 续期白做。外层只兜底真正的死锁(3 个窗口全超)。
        r = subprocess.run(
            [sys.executable, str(script_path), str(tmp)],
            capture_output=True, text=True, timeout=payload.get("timeout", TIMEOUT_DEFAULT) * 3 + 60,
        )
        # 解析结果（无论 rc 如何都尝试解析 stdout）
        try:
            result = json.loads(r.stdout)
            return (
                result.get("exit_code", r.returncode),
                result.get("output", ""),
                result.get("timedout", False),
            )
        except json.JSONDecodeError:
            return (
                r.returncode,
                r.stderr[:500] or r.stdout[:500],
                False,
            )
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
if __name__ == "__main__":
    sys.exit(main())
