#!/usr/bin/env python3
"""AutoDev Pipeline — PDCA 生产线的流水线编排器。

定位：把散落各处的子脚本（record_requirements / spec_generator / dispatch.py
     / verify.py / push.py …）串联成一条可重复执行的管道。

类比 CI/CD Pipeline：
  - 每个 PDCA Stage = 一个 Job（含前置检查 + 执行 + 后置处理）
  - stage.json 控制当前在哪个 Job
  - --loop 支持一轮跑完后自动回 Step 0 采集新需求

用法:
  python3 pipeline.py [--project X] [--stage STAGE] [--loop] [--dry-run]

子命令（用于手动单步执行）：
  pipeline.py step0 <project>   # 仅跑需求采集阶段
  pipeline.py planning <proj>   # 仅跑规划阶段
  pipeline.py execute <proj>    # 仅跑执行阶段（含 dispatch + verify 循环）
  pipeline.py checking <proj>   # 仅跑验证阶段
  pipeline.py acting <proj>     # 仅跑收尾阶段

状态驱动：不传 --stage 时自动读取 state.json 决定从哪里开始。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

HERMES_HOME = Path(os.environ.get("HERMES_HOME", str(Path.home())))
ROOT = HERMES_HOME / ".autodev"
PROJECTS_DIR = ROOT / "projects"

sys.path.insert(0, str(Path(__file__).parent))
import config as cfg  # noqa: WPS433 — 活跃项目唯一源头
from log import info, warn, error  # noqa: WPS433


# ──────────────────────────────── Stage Definitions ───────────────────────────

STAGES = ["idle", "step0", "planning", "executing", "checking", "acting"]

STAGE_DESCRIPTIONS = {
    "idle":       "空闲，等待新需求或心跳",
    "step0":      "需求采集：扫描飞书/对话 → 生成 REQ 卡片",
    "planning":   "规划：PRD + 规格文档 + 任务拆解 + INDEX.md 同步",
    "executing":  "执行：FIFO 派发 IDE → 验证 → 失败重试 ≤3次",
    "checking":   "验证：冒烟测试 + 需求对标检查（RTM）",
    "acting":     "收尾：git commit/push + 版本升级 + skill-master 优化",
}


# ──────────────────────────────── State Helpers ───────────────────────────────

def _load_state(name: str) -> dict:
    p = PROJECTS_DIR / name / "state.json"
    if not p.exists():
        return {"project": name, "stage": "idle", "task_idx": 0, "attempts": 0}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {"project": name, "stage": "idle", "task_idx": 0, "attempts": 0}


def _save_state(name: str, st: dict) -> None:
    p = PROJECTS_DIR / name / "state.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(st, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _advance(name: str, new_stage: str) -> None:
    st = _load_state(name)
    old = st.get("stage", "idle")
    st["stage"] = new_stage
    st["attempts"] = 0
    _save_state(name, st)
    info(name, "PIPELINE", f"阶段推进: {old} → {new_stage}")
    _write_status(name, new_stage)


def _write_status(project: str, stage: str, **extra) -> None:
    """写全局 status.json（心跳接口的唯一数据源，张老师 2026-08-30）。

    数据流：pipeline 干活 → 写 status.json → heartbeat-api 读并展示。
    每 30s 心跳更新一次 pipeline_heartbeat 时间戳，心跳接口据此判定进程死活。
    """
    try:
        total, done, failed = _count_tasks(project)
        # pending 口径必须与 _count_pending_tasks() 一致（pending/claimed），
        # 不能用 total-done-failed——in_progress 任务会被误算成待办，
        # 导致心跳"看活干完没有"的判断与 pipeline 自身判断冲突。
        pending = _count_pending_tasks(project)
        task = _get_active_task_snapshot(project)
        payload = {
            "project": project,
            "stage": stage,
            "total": total,
            "done": done,
            "failed": failed,
            "pending": pending,
            "task": task,
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "pipeline_heartbeat": time.time(),
        }
        payload.update(extra)
        p = ROOT / "status.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                     encoding="utf-8")
    except Exception as e:
        warn(project, "PIPELINE", f"status.json 写入失败(非致命): {e}")


def _get_active_task_snapshot(project: str) -> dict:
    """读当前 in_progress 任务快照（编号/名称/worker/进度）。"""
    for idx_path, status_col, worker_col in [
        (PROJECTS_DIR / project / "tasks" / "INDEX.md", 2, 4),
        (PROJECTS_DIR / project / "optimizations" / "INDEX.md", 3, None),
    ]:
        if not idx_path.exists():
            continue
        for line in idx_path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s.startswith(("| T-", "| RQA-", "| OPT-")):
                continue
            cols = [c.strip() for c in s.split("|")][1:-1]
            if len(cols) > status_col and cols[status_col] == "in_progress":
                return {
                    "id": cols[0],
                    "title": cols[1],
                    "worker": (cols[worker_col] if worker_col is not None and len(cols) > worker_col else "-") or "-",
                    "progress": _card_progress(idx_path.parent, cols[0]),
                }
    return {}


def _card_progress(project_dir: Path, task_id: str) -> str:
    """读任务卡 checklist 完成百分比。"""
    for cand in [project_dir / f"{task_id}.md", project_dir / "cards" / f"{task_id}.md"]:
        if cand.exists():
            try:
                content = cand.read_text(encoding="utf-8")
                done = content.count("- [x]")
                total = done + content.count("- [ ]")
                if total > 0:
                    return str(round(done / total * 100))
            except OSError:
                pass
    return "?"


def _count_tasks(project: str) -> tuple[int, int, int]:
    """返回 (total, done, failed)。合并 tasks/ + optimizations/ 两清单。"""
    total = done = failed = 0
    for idx_path, status_col in [
        (PROJECTS_DIR / project / "tasks" / "INDEX.md", 2),
        (PROJECTS_DIR / project / "optimizations" / "INDEX.md", 3),
    ]:
        if not idx_path.exists():
            continue
        for line in idx_path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s.startswith(("| T-", "| RQA-", "| OPT-")):
                continue
            cols = [c.strip() for c in s.split("|")][1:-1]
            if len(cols) > status_col and cols[1]:
                total += 1
                if cols[status_col] == "completed":
                    done += 1
                elif cols[status_col] == "failed":
                    failed += 1
    return total, done, failed


def _project_path(name: str) -> Path:
    return PROJECTS_DIR / name


def _scripts_dir() -> Path:
    return Path(__file__).parent


# ──────────────────────────────── Stage Handlers ─────────────────────────────

def _run_subprocess(project: str, cmd: list[str], timeout: int = 300) -> tuple[int, str]:
    """Run a subprocess and return (returncode, output[:512])."""
    try:
        r = subprocess.run(
            cmd,
            capture_output=True, text=True, timeout=timeout,
            cwd=str(_scripts_dir().parent),
        )
        out_preview = (r.stdout + r.stderr)[:512] if r.returncode != 0 else r.stdout[:256]
        return r.returncode, out_preview
    except subprocess.TimeoutExpired:
        return -1, f"timeout after {timeout}s"
    except FileNotFoundError:
        return -1, f"executable not found: {cmd[0]}"
    except Exception as e:
        return -1, str(e)[:256]


# ── Step 0: Requirement Intake ───────────────────────────────────────────────

def _stage_step0(project: str, dry_run: bool = False) -> tuple[int, str]:
    """Step 0: 同步通信 + 登记需求。

    Precondition: sync_communications.py exists
    Steps:
      1. sync_communications.py sync → 拉取未处理消息
      2. record_requirements.py --project X --text "<msg>" → 生成 REQ 卡片

    Return: (0, "OK") / (1, "no new messages") / (-1, error)
    """
    sc_path = _scripts_dir() / "sync_communications.py"
    rr_path = _scripts_dir() / "record_requirements.py"

    if dry_run:
        info(project, "PIPELINE", f"[DRY-RUN] Step 0: sync_communications + record_requirements")
        return 0, "[dry-run]"

    # Step 1: 同步通信
    rc, out = _run_subprocess(
        project, [sys.executable, str(sc_path), "sync"], timeout=60
    )
    if rc != 0:
        warn(project, "PIPELINE", f"sync_communications 失败 (rc={rc}): {out}")
        # 非致命：可能有新消息但没有飞书可用，继续记录已有的
        info(project, "PIPELINE", "通信同步跳过（非致命），继续检查已有需求")

    # Step 2: 登记需求（record_requirements 会自动扫描未登记的对话）
    rc, out = _run_subprocess(
        project, [sys.executable, str(rr_path), "--project", project], timeout=60
    )
    if rc != 0:
        return rc, f"record_requirements failed: {out}"

    # Step 3: 更新 INDEX.md（sync_index add）
    rc, out = _run_subprocess(
        project, [sys.executable, str(_scripts_dir() / "sync_communications.py"), "index", "--project", project],
        timeout=30,
    )
    if rc != 0:
        warn(project, "PIPELINE", f"同步 INDEX 失败 (rc={rc})，继续")

    return rc, out


# ── Planning Stage ───────────────────────────────────────────────────────────

def _stage_planning(project: str, dry_run: bool = False) -> tuple[int, str]:
    """Planning: PRD + 规格文档 + 任务拆解。

    Precondition: REQUIREMENTS.md exists with at least one REQ card
    Steps:
      1. prd_generator.py build --project X → 生成/刷新 PRD.md
      2. spec_generator.py save <X> "<raw>" → 生成规格文档（自动检测 API 项目）
      3. requirements_to_tasks.py convert --project X → REQ 卡片 → TASK 卡
      4. sync_index.py add --project X → 更新看板 INDEX.md

    Return: (0, "OK") / (1, "no requirements to plan") / (-1, error)
    """
    # Check for existing requirements first
    req_doc = PROJECTS_DIR / project / "requirements" / "REQUIREMENTS.md"
    if not req_doc.exists():
        return 1, f"REQUIREMENTS.md not found at {req_doc}"

    if dry_run:
        info(project, "PIPELINE", "[DRY-RUN] Planning: prd_generator + spec_generator + requirements_to_tasks")
        return 0, "[dry-run]"

    # Step 1: PRD generation
    rc, out = _run_subprocess(
        project, [sys.executable, str(_scripts_dir() / "prd_generator.py"), "build", "--project", project],
        timeout=60,
    )
    if rc != 0:
        warn(project, "PIPELINE", f"PRD generation failed (rc={rc}): {out[:256]}")

    # Step 2: Spec generation
    rc_spec, out_spec = _run_subprocess(
        project, [sys.executable, str(_scripts_dir() / "spec_generator.py"), "save", project, req_doc.read_text(encoding="utf-8")],
        timeout=60,
    )
    if rc_spec != 0:
        warn(project, "PIPELINE", f"Spec generation failed (rc={rc_spec}): {out_spec[:256]}")

    # Step 3: Convert REQ cards to TASK cards
    rc, out = _run_subprocess(
        project, [sys.executable, str(_scripts_dir() / "requirements_to_tasks.py"), "--project", project],
        timeout=120,
    )
    if rc != 0:
        return rc, f"requirements_to_tasks failed: {out[:256]}"

    # Step 4: Update INDEX.md
    rc, out = _run_subprocess(
        project, [sys.executable, str(_scripts_dir() / "sync_index.py"), "add", "--project", project],
        timeout=30,
    )
    if rc != 0:
        warn(project, "PIPELINE", f"sync_index failed (rc={rc}): {out[:128]}")

    return rc, out


# ── Executing Stage ──────────────────────────────────────────────────────────

def _count_pending_tasks(project: str) -> int:
    """Count pending/claimed tasks in tasks/INDEX.md and optimizations/INDEX.md."""
    count = 0
    for idx_path, status_col in [
        (PROJECTS_DIR / project / "tasks" / "INDEX.md", 2),
        (PROJECTS_DIR / project / "optimizations" / "INDEX.md", 3),
    ]:
        if not idx_path.exists():
            continue
        for line in idx_path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s.startswith(("| T-", "| RQA-", "| OPT-")):
                continue
            cols = [c.strip() for c in s.split("|")][1:-1]
            if len(cols) > status_col and cols[status_col] in ("pending", "claimed"):
                count += 1
    return count


def _stage_executing(project: str, dry_run: bool = False) -> tuple[int, str]:
    """Executing: dispatch pending tasks + verify each one.

    This is the loop phase: dispatch → verify for each pending task.
    On failure, retry up to 3 times. If all retries exhausted, mark as failed.

    Return: (0, "all tasks completed") / (1, "failed tasks remain") / (-1, error)
    """
    if dry_run:
        pending = _count_pending_tasks(project)
        info(project, "PIPELINE", f"[DRY-RUN] Executing: {pending} pending tasks would be dispatched")
        return 0, f"[dry-run] {pending} pending"

    max_retries = 3
    failed_tasks: list[str] = []

    while True:
        pending_count = _count_pending_tasks(project)
        if pending_count == 0:
            break

        info(project, "PIPELINE", f"Executing: {pending_count} tasks remaining")

        # Dispatch all pending (dispatch.py handles FIFO + worker assignment)
        rc, out = _run_subprocess(
            project, [sys.executable, str(_scripts_dir() / "dispatch.py"), "--project", project],
            timeout=300,  # Allow time for dispatch loop
        )

        if rc != 0:
            warn(project, "PIPELINE", f"dispatch failed (rc={rc}): {out[:256]}")
            # Check which tasks are still pending vs claimed
            remaining = _count_pending_tasks(project)
            if remaining == pending_count:
                # No progress at all — might be a worker issue
                warn(project, "PIPELINE", "No tasks dispatched. Possible worker unavailability.")
                break  # Break to avoid infinite loop

        # Verify dispatched tasks
        rc_verify, out_verify = _run_subprocess(
            project, [sys.executable, str(_scripts_dir() / "verify.py"), "--project", project],
            timeout=180,
        )
        if rc_verify != 0:
            warn(project, "PIPELINE", f"Verification issues found (rc={rc_verify})")

    return 0, f"{len(failed_tasks)} failed tasks remain"


# ── Checking Stage ───────────────────────────────────────────────────────────

def _stage_checking(project: str, dry_run: bool = False) -> tuple[int, str]:
    """Checking: Smoke tests + Requirements alignment verification.

    Precondition: All dispatched tasks have been completed by IDE
    Steps:
      1. verify.py --project X --smoke → 冒烟测试
      2. requirements_check.py check --project X → 需求对标检查
      3. If alignment fails, dispatch review task to IDE

    Return: (0, "passed") / (1, "alignment issues found") / (-1, error)
    """
    if dry_run:
        info(project, "PIPELINE", "[DRY-RUN] Checking: smoke tests + requirements_check")
        return 0, "[dry-run]"

    # Step 1: Smoke test
    rc, out = _run_subprocess(
        project, [sys.executable, str(_scripts_dir() / "verify.py"), "--project", project, "--smoke"],
        timeout=120,
    )

    if rc != 0:
        # Step 2: Requirements alignment check (creates review tasks if needed)
        warn(project, "PIPELINE", f"Smoke test failed (rc={rc}), running requirements_check")
        rc_rc, out_rc = _run_subprocess(
            project, [sys.executable, str(_scripts_dir() / "requirements_check.py"), "check", "--project", project],
            timeout=60,
        )
        if rc_rc == 0:
            return 1, f"Alignment issues found (rc={rc_rc})"
        else:
            warn(project, "PIPELINE", f"Requirements check also failed: {out_rc[:256]}")
            return -1, f"Checking failed: smoke rc={rc}, review rc={rc_rc}"

    # Step 3: Create review tasks if alignment issues found
    _run_subprocess(
        project, [sys.executable, str(_scripts_dir() / "requirements_check.py"), "task", "--project", project],
        timeout=30,
    )

    return rc, out


# ── Acting Stage ─────────────────────────────────────────────────────────────

def _stage_acting(project: str, dry_run: bool = False) -> tuple[int, str]:
    """Acting: Git push + version bump + skill optimization.

    Precondition: All tasks passed verification
    Steps:
      1. git commit --message "pipeline: acting phase" → 提交变更
      2. push.py --project X --msg "..." → 双远端推送 (gitea + gitee)
      3. version_manager.py bump minor/major → 版本升级

    Return: (0, "OK") / (-1, error)
    """
    if dry_run:
        info(project, "PIPELINE", "[DRY-RUN] Acting: commit/push + version bump + optimize")
        return 0, "[dry-run]"

    # Step 1: Push to remotes (includes git commit internally)
    rc, out = _run_subprocess(
        project, [sys.executable, str(_scripts_dir() / "push.py"), "--project", project],
        timeout=120,
    )
    if rc != 0:
        return rc, f"Push failed: {out[:256]}"

    # Step 2: Version bump (minor by default for pipeline completion)
    rc_ver, out_ver = _run_subprocess(
        project, [sys.executable, str(_scripts_dir() / "version_manager.py"), "bump", "--project", project],
        timeout=30,
    )
    if rc_ver != 0:
        warn(project, "PIPELINE", f"Version bump failed (rc={rc_ver}): {out_ver[:128]}")

    # Step 3: Skill-master optimization
    rc_opt, out_opt = _run_subprocess(
        project, [sys.executable, str(_scripts_dir() / "optimize_check.py"), "--project", project],
        timeout=60,
    )
    if rc_opt != 0:
        warn(project, "PIPELINE", f"Optimization check failed (rc={rc_opt}): {out_opt[:128]}")

    return rc, out


# ──────────────────────────────── Pipeline Runner ─────────────────────────────

# Map of stage name → handler function
STAGE_HANDLERS = {
    "step0": _stage_step0,
    "planning": _stage_planning,
    "executing": _stage_executing,
    "checking": _stage_checking,
    "acting": _stage_acting,
}


def run_pipeline_stage(project: str, stage: str, dry_run: bool = False) -> tuple[int, str]:
    """Run a single pipeline stage. Returns (returncode, output)."""
    handler = STAGE_HANDLERS.get(stage)
    if not handler:
        return -1, f"Unknown stage '{stage}'. Available: {list(STAGE_HANDLERS.keys())}"

    info(project, "PIPELINE", f"=== Stage [{stage}]: {STAGE_DESCRIPTIONS[stage]} ===")
    rc, out = handler(project, dry_run=dry_run)
    status = "✅ PASS" if rc == 0 else (f"⚠️ WARN (rc={rc})" if rc == 1 else f"❌ FAIL (rc={rc})")
    info(project, "PIPELINE", f"Stage [{stage}] completed: {status}")
    return rc, out


def run_full_pipeline(
    project: str,
    start_stage: Optional[str] = None,
    loop: bool = False,
    dry_run: bool = False,
) -> int:
    """Run the full AutoDev pipeline from a given stage.

    Behavior:
      - If start_stage is None, read current stage from state.json
      - Execute each stage in order until all completed
      - If loop=True, cycle back to Step 0 after Acting
      - Updates state.json on stage completion via loop_engine.advance()

    Return codes:
      0: Pipeline completed successfully (all stages passed)
      1: Partial completion (some warnings or non-critical issues)
     -1: Fatal error (stage failed and cannot recover)
    """
    st = _load_state(project)

    # Determine where to start
    current_stage = start_stage or st.get("stage", "idle")
    if current_stage not in STAGE_HANDLERS:
        # idle/未知阶段：有 pending 任务 → 从 step0 起跑（停滞自愈，原 heartbeat
        # 的"踢一脚"逻辑收口于此）；无任务 → 写一次状态后正常退出
        if _count_pending_tasks(project) > 0:
            info(project, "PIPELINE",
                 f"stage={current_stage} 但有 pending 任务，自动从 step0 起跑（停滞自愈）")
            current_stage = "step0"
        else:
            info(project, "PIPELINE", "无 pending 任务，pipeline 空闲退出")
            _write_status(project, "idle")
            return 0

    info(project, "PIPELINE", f"Starting pipeline at stage={current_stage} (loop={loop}, dry_run={dry_run})")

    max_iterations = 20  # Safety: prevent infinite loops
    iteration = 0

    while iteration < max_iterations:
        iteration += 1

        rc, out = run_pipeline_stage(project, current_stage, dry_run=dry_run)

        if rc == -1:
            error(project, "PIPELINE", f"Fatal error at stage [{current_stage}]: {out}")
            return -1

        if rc == 0:
            # Advance to next stage
            handler = STAGE_HANDLERS[current_stage]
            new_stage_idx = list(STAGE_HANDLERS.keys()).index(current_stage) + 1
            next_stage = None
            if new_stage_idx < len(STAGE_HANDLERS):
                next_stage = list(STAGE_HANDLERS.keys())[new_stage_idx]
            else:
                # End of pipeline — loop back or go idle
                if loop:
                    next_stage = "step0"
                else:
                    next_stage = "idle"

            _advance(project, next_stage)
            info(project, "PIPELINE", f"Completed [{current_stage}], advancing to {next_stage}")

            # Update state in loop_engine
            _save_state(project, {"project": project, "stage": next_stage, "task_idx": 0, "attempts": 0})
        else:
            # rc == 1 (warning/partial failure) — continue but don't auto-advance aggressively
            warn(project, "PIPELINE", f"Stage [{current_stage}] has warnings: {out[:256]}")
            if not loop:
                break  # Stop on warning in non-loop mode
            next_stage = current_stage  # Don't advance on warning

        current_stage = next_stage
        if current_stage == "idle":
            info(project, "PIPELINE", "Pipeline cycle completed (reached idle)")
            break

    return 0


# ──────────────────────────────── CLI Entry Point ─────────────────────────────

def main() -> int:
    ap = argparse.ArgumentParser(
        description="AutoDev Pipeline — PDCA 生产线的流水线编排器",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Run full pipeline from current stage (single pass)
  python3 pipeline.py --project fallback

  # Loop forever until no new requirements
  python3 pipeline.py --project fallback --loop

  # Dry run to see what would happen
  python3 pipeline.py --project fallback --dry-run

  # Run a single stage manually
  python3 pipeline.py step0 fallback
  python3 pipeline.py planning fallback
""",
    )
    ap.add_argument("--project", default=None,
                    help="项目名称（缺省取 config.json 的 active_project）")
    ap.add_argument("--loop", action="store_true", help="一轮跑完后自动回 Step 0 循环")
    ap.add_argument("--dry-run", action="store_true", help="只读不写")

    sub = ap.add_subparsers(dest="command", required=False)

    # Single-stage commands
    for stage_name in STAGE_HANDLERS:
        sub.add_parser(stage_name, help=f"仅执行 [{stage_name}] 阶段")

    args = ap.parse_args()
    # 数据源唯一原则（张老师 2026-08-30）：项目名不再硬编码默认值，
    # 一律由 config.py 解析（CLI 显式值 > config.json active_project > 兜底）。
    project = cfg.resolve_project(args.project)

    if args.command in STAGE_HANDLERS:
        # Run a single stage
        rc, out = run_pipeline_stage(project, args.command, dry_run=args.dry_run)
        print(json.dumps({"passed": rc == 0, "stage": args.command, "output": out[:512]}, ensure_ascii=False), file=sys.stdout)
        return 0 if rc >= 0 else 1

    # Full pipeline
    return run_full_pipeline(
        project=project,
        start_stage=None,  # Auto-detect from state.json
        loop=args.loop,
        dry_run=args.dry_run,
    )


if __name__ == "__main__":
    sys.exit(main())
