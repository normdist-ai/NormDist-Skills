#!/usr/bin/env python3
"""任务索引管理脚本。

任务状态流转:
  pending → claimed → in_progress → completed / failed
                                       ↑          ↓
                                       └── retry (≤3) ──┘

INDEX.md 表格新增 worker 列。

用法:
  sync_index.py add    --project X --id TASK-20260822-001 --title "..."
  sync_index.py claim  --project X --id TASK-20260822-001 --worker opencode
  sync_index.py start  --project X --id TASK-20260822-001
  sync_index.py done   --project X --id TASK-20260822-001
  sync_index.py fail   --project X --id TASK-20260822-001 --reason "..."
  sync_index.py retry  --project X --id TASK-20260822-001
  sync_index.py list   --project X [--pending]
  sync_index.py init   --project X
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

HERMES_HOME = Path(os.environ.get("HERMES_HOME", str(Path.home())))
ROOT = HERMES_HOME / ".autodev"

sys.path.insert(0, str(Path(__file__).parent))
from log import info, error  # noqa: WPS433
from notify import notify  # noqa: WPS433

# 任务状态常量
PENDING = "pending"
CLAIMED = "claimed"
IN_PROGRESS = "in_progress"
COMPLETED = "completed"
FAILED = "failed"

MAX_ATTEMPTS = 3

# 合法状态流转
VALID_TRANSITIONS: dict[str, set[str]] = {
    PENDING: {CLAIMED, FAILED},
    CLAIMED: {IN_PROGRESS, FAILED, PENDING},  # claim 后可退回 (release)
    IN_PROGRESS: {COMPLETED, FAILED},
    COMPLETED: set(),   # 终态
    FAILED: {PENDING},  # 可重试
}


def tasks_dir(name: str) -> Path:
    p = ROOT / "projects" / name / "tasks"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _route_dir(name: str, task_id: str) -> Path:
    """按任务 ID 前缀路由目录：OPT- → optimizations/，其余 → tasks/。
    修复 2026-08-26 死循环根因：sync_index 写不回 optimizations/INDEX.md，
    导致 OPT 任务永远 pending 被反复派发。"""
    if task_id.startswith("OPT-"):
        p = ROOT / "projects" / name / "optimizations"
        p.mkdir(parents=True, exist_ok=True)
        return p
    return tasks_dir(name)


def _parse_opt_row(row: str) -> list[str]:
    """optimizations 行: [OPT-ID, 标题, 类别, 状态, 优先级, 创建时间] → 归一化为 tasks 7 列。"""
    parts = [p.strip() for p in row.strip("|").split("|")]
    while len(parts) < 6:
        parts.append("")
    # 映射: id, title, status, complexity(用类别), worker(用'-'), stage, attempts
    return [parts[0], parts[1], parts[3], parts[2] or "M", "-", "do", "0"]


def _format_opt_row(parts: list[str]) -> str:
    """tasks 7 列 → optimizations 6 列格式。parts 索引同 _parse_opt_row。"""
    # [id, title, status, category, priority-ish, created]
    created = parts[5] if len(parts) > 5 else ""
    # 保留原创建时间：从现有行读，这里用 stage 位暂存不可靠，直接用当前时间兜底
    return f"| {parts[0]} | {parts[1]} | {parts[3]} | {parts[2]} | {parts[6] if len(parts) > 6 else 'P3'} | {created} |"


def _write_claim_record(project: str, task_id: str, worker: str) -> None:
    """写派发时间戳到 claims/ 目录，供 task_health.py 读取。"""
    claims_dir = ROOT / "claims"
    claims_dir.mkdir(parents=True, exist_ok=True)
    import json as _json
    record = {
        "project": project,
        "task_id": task_id,
        "worker": worker,
        "claimed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    (claims_dir / f"{task_id}.json").write_text(
        _json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def init_index(name: str) -> None:
    td = tasks_dir(name)
    idx = td / "INDEX.md"
    if idx.exists():
        # 自动迁移：旧 5 列表格 → 新 6 列（增加 Worker 列）
        _migrate_index(idx)
        return
    idx.write_text(
        "# 任务索引\n\n"
        "| 任务 ID | 标题 | 状态 | 复杂度 | Worker | 阶段 | 尝试 |\n"
        "|---------|------|------|--------|--------|------|------|\n",
        encoding="utf-8",
    )
    info(name, "PLAN", "tasks/INDEX.md 已初始化")


def _migrate_index(idx: Path) -> None:
    """自动迁移：旧 5 列→7 列（+Worker+复杂度），旧 6 列→7 列（+复杂度）。"""
    text = idx.read_text(encoding="utf-8")
    # 已经是 7 列
    if "| 任务 ID | 标题 | 状态 | 复杂度 | Worker | 阶段 | 尝试 |" in text:
        return
    # 旧 5 列（无 Worker/复杂度）
    if "| 任务 ID | 标题 | 状态 | 阶段 | 尝试次数 |" in text:
        _migrate_5_to_7(idx)
        return
    # 旧 6 列（有 Worker 无复杂度）
    if "| 任务 ID | 标题 | 状态 | Worker | 阶段 | 尝试 |" in text:
        _migrate_6_to_7(idx)
        return


def _migrate_6_to_7(idx: Path) -> None:
    """6 列 → 7 列：在状态和 Worker 之间插入复杂度列。"""
    lines = idx.read_text(encoding="utf-8").split("\n")
    new_lines = []
    in_table = False
    for ln in lines:
        if ln.startswith("| 任务 ID | 标题 | 状态 | Worker | 阶段 | 尝试 |"):
            new_lines.append("| 任务 ID | 标题 | 状态 | 复杂度 | Worker | 阶段 | 尝试 |")
            in_table = True
            continue
        if ln.startswith("|---------|------|------|--------|------|------|") and in_table:
            new_lines.append("|---------|------|------|--------|--------|------|------|")
            continue
        if in_table and ln.startswith("| ") and not ln.startswith("|---"):
            parts = [p.strip() for p in ln.strip("|").split("|")]
            if len(parts) >= 6:
                # 在状态后插入 M（默认中等）
                new_parts = [parts[0], parts[1], parts[2], "M", parts[3], parts[4], parts[5]]
                new_lines.append("| " + " | ".join(new_parts) + " |")
                continue
            new_lines.append(ln)
        elif in_table and (not ln.strip() or not ln.startswith("| ")):
            in_table = False
            new_lines.append(ln)
        else:
            new_lines.append(ln)
    idx.write_text("\n".join(new_lines), encoding="utf-8")
    info("migrate", "PLAN", f"INDEX.md 6→7 列迁移完成")


def _migrate_5_to_7(idx: Path) -> None:
    """5 列 → 7 列：插入 Worker 列 + 复杂度列。"""
    lines = idx.read_text(encoding="utf-8").split("\n")
    new_lines = []
    in_table = False
    for ln in lines:
        if ln.startswith("| 任务 ID | 标题 | 状态 | 阶段 | 尝试次数 |"):
            new_lines.append("| 任务 ID | 标题 | 状态 | 复杂度 | Worker | 阶段 | 尝试 |")
            in_table = True
            continue
        if ln.startswith("|---------|------|------|------|----------|") and in_table:
            new_lines.append("|---------|------|------|--------|--------|------|------|")
            continue
        if in_table and ln.startswith("| ") and not ln.startswith("|---"):
            parts = [p.strip() for p in ln.strip("|").split("|")]
            if len(parts) >= 5:
                # 状态后插复杂度 M，复杂度后插 Worker -
                new_parts = [parts[0], parts[1], parts[2], "M", "-", parts[3], parts[4]]
                new_lines.append("| " + " | ".join(new_parts) + " |")
                continue
            new_lines.append(ln)
        elif in_table and (not ln.strip() or not ln.startswith("| ")):
            in_table = False
            new_lines.append(ln)
        else:
            new_lines.append(ln)
    idx.write_text("\n".join(new_lines), encoding="utf-8")
    info("migrate", "PLAN", f"INDEX.md 5→7 列迁移完成")


def build_task_md(task_id: str, title: str, detail: str) -> str:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return f"""# {task_id}: {title}

- **创建时间**: {ts}
- **状态**: pending
- **Worker**: (未分配)
- **PDCA 阶段**: do
- **尝试次数**: 0

## 目标

{detail}

## 验收标准

- [ ] 
"""


def _build_task_md(task_id: str, title: str, detail: str, repo_path: str = "",
                   complexity: str = "M") -> str:
    """任务卡片模板 — 含 IDE 执行结果区域 + 链路状态 Checklist。"""
    if repo_path:
        card_path = f"{repo_path}/.autodev/tasks/{task_id}.md"
    else:
        card_path = f"${{REPO_PATH}}/.autodev/tasks/{task_id}.md"
    return (
        f"# {task_id}: {title}\n\n"
        f"## 任务描述\n{detail}\n\n"
        f"## 验收标准\n\n（待填写）\n\n"
        f"---\n\n"
        f"## 执行结果\n\n"
        f"> **IDE 执行完成后，必须更新本区域。**\n"
        f"> 把 `执行状态` 改为 `completed` 或 `failed`。\n\n"
        f"| 字段 | 值 |\n|------|------|\n"
        f"| 任务编号 | {task_id} |\n"
        f"| 复杂度 | {complexity} |\n"
        f"| 任务卡片路径 | {card_path} |\n"
        f"| 执行状态 | pending |\n"
        f"| Worker | (未分配) |\n"
        f"| 完成时间 | - |\n"
        f"| 执行摘要 | - |\n"
        f"| 产物文件 | - |\n"
        f"| 备注 | - |\n\n"
        f"---\n\n"
        f"## 测试报告\n\n"
        f"> **IDE 执行完成后，必须更新本区域。**\n"
        f"> 包含测试命令、测试输出、通过/失败数。\n\n"
        f"| 字段 | 值 |\n"
        f"|------|------|\n"
        f"| 测试命令 | - |\n"
        f"| 测试输出 | - |\n"
        f"| 通过数 | - |\n"
        f"| 失败数 | - |\n"
        f"| 测试文件 | - |\n\n"
        f"---\n\n"
        f"## 链路状态 Checklist\n\n"
        f"> 每个环节完成后，由对应角色勾选。全部勾选 = 任务真正完成。\n\n"
        f"- [ ] ① ADP（PM）：任务卡片已创建，指令已派发\n"
        f"- [ ] ② IDE（开发）：已读取卡片、完成开发、git commit\n"
        f"- [ ] ③ IDE（开发）：更新本卡片 `执行状态` 为 completed/failed\n"
        f"- [ ] ④ IDE（开发）：已写测试并运行，测试结果已写入「测试报告」区域\n"
        f"- [ ] ⑤ ADP（PM）：验证完成 + git 产物存在 + 测试报告完整\n"
    )


def write_task(name: str, task_id: str, title: str, detail: str,
               complexity: str = "M", priority: str = "P2") -> None:
    td = tasks_dir(name)
    repo_path = _get_repo_path(name)
    fpath = td / f"{task_id}.md"
    fpath.write_text(_build_task_md(task_id, title, detail, repo_path, complexity), encoding="utf-8")
    append_index_row(name, task_id, title, PENDING, "", "do", 0, complexity, priority)
    info(name, "PLAN", f"新建任务卡: {task_id} ({title}) 复杂度={complexity}")


def _get_repo_path(name: str) -> str:
    """从 config.json 读取项目路径，供任务卡片模板使用。"""
    cfg_path = ROOT / "config.json"
    if not cfg_path.exists():
        return ""
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        for p in cfg.get("projects", []):
            if isinstance(p, dict) and p.get("name") == name:
                return p.get("path", "")
            elif isinstance(p, str) and p == name:
                return str(HERMES_HOME / "projects" / p)
    except Exception:
        pass
    return ""


def migrate_index_to_8col(name: str) -> bool:
    """一次性迁移：7 列（任务ID|标题|状态|复杂度|Worker|阶段|尝试）→ 8 列
    （+优先级列，插在复杂度后）。旧卡默认 P2。幂等：已是 8 列跳过。"""
    idx = tasks_dir(name) / "INDEX.md"
    if not idx.exists():
        return False
    lines = idx.read_text(encoding="utf-8").split("\n")
    out: list[str] = []
    migrated = False
    for ln in lines:
        if ln.startswith("| 任务 ID |"):
            ncol = len(ln.strip("|").split("|"))
            if ncol == 7:  # 旧 7 列
                out.append("| 任务 ID | 标题 | 状态 | 复杂度 | 优先级 | Worker | 阶段 | 尝试 |")
                migrated = True
                continue
        elif migrated and ln.startswith("|---------"):
            out.append("|---|---|---|---|---|---|---|---|")
            continue
        elif ln.startswith("| ") and not ln.startswith("|---") and migrated is False:
            # 表头已新（8列）但行还是旧 7 列（混合态）——补 P2
            parts = [p.strip() for p in ln.strip("|").split("|")]
            if len(parts) == 7 and parts[0][:2] in ("T-", "FI", "RQ", "TA"):
                out.append(f"| {parts[0]} | {parts[1]} | {parts[2]} | {parts[3]} | P2 | {parts[4]} | {parts[5]} | {parts[6]} |")
                continue
        out.append(ln)
    if migrated or any(l.count("|") == 8 for l in out if l.startswith("| ")):
        idx.write_text("\n".join(out) + "\n", encoding="utf-8")
    return migrated


def _read_index_rows(name: str) -> tuple[list[str], list[str]]:
    idx = tasks_dir(name) / "INDEX.md"
    lines = idx.read_text(encoding="utf-8").split("\n")
    header: list[str] = []
    rows: list[str] = []
    in_table = False
    for ln in lines:
        if ln.startswith("| 任务 ID"):
            header.append(ln)
            in_table = True
        elif ln.startswith("|---------") and in_table:
            header.append(ln)
        elif ln.startswith("| ") and in_table and not ln.startswith("|---"):
            rows.append(ln)
        elif ln.startswith("|") and in_table:
            # 跨行续表（无表头重启）——行19空行后 T-998 等仍属同一张表
            rows.append(ln)
        elif in_table and not ln.strip():
            # 空行不再终止表格（2026-08-26 修复：INDEX 中部空行导致
            # 后半表全部读不到，T-1013 retry 报"任务不存在"）
            continue
        elif not ln.startswith("| "):
            header.append(ln)
    return header, rows


def _parse_row(row: str) -> list[str]:
    """解析表格行（8 列）：[id, title, status, complexity, priority, worker, stage, attempts]。"""
    parts = [p.strip() for p in row.strip("|").split("|")]
    # 旧 7 列行自动补优先级（位置4），幂等
    if len(parts) == 7:
        parts.insert(4, "P2")
    while len(parts) < 8:
        parts.append("")
    return parts


def _sanitize_table(text: str) -> str:
    """转义破坏表格的字符，并截断超长文本（防 opencode JSON 污染）。"""
    cleaned = text.replace("|", "｜").replace("\n", " ").replace("\r", " ").strip()
    if len(cleaned) > 80:
        cleaned = cleaned[:80] + "…"
    return cleaned


PRIORITY_ORDER = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}  # 数字越小越先派（张老师 2026-08-27 需求）


def _norm_priority(p: str) -> str:
    return p.upper() if p.upper() in PRIORITY_ORDER else "P2"


def append_index_row(name: str, task_id: str, title: str, status: str,
                     worker: str, stage: str, attempts: int, complexity: str = "M",
                     priority: str = "P2") -> None:
    idx = tasks_dir(name) / "INDEX.md"
    title = _sanitize_table(title)
    worker = _sanitize_table(worker or "-")
    complexity = complexity or "M"
    priority = _norm_priority(priority)
    new_row = f"| {task_id} | {title} | {status} | {complexity} | {priority} | {worker} | {stage} | {attempts} |"
    header, rows = _read_index_rows(name)
    replaced = False
    for i, r in enumerate(rows):
        if r.startswith(f"| {task_id} "):
            rows[i] = new_row
            replaced = True
            break
    if not replaced:
        # 优先级调度（张老师 2026-08-27）：新卡插到"优先级比自己低"的第一张卡前，
        # 同优先级保持先进先出（不破坏 FIFO 看板纪律）
        insert_at = len(rows)
        if priority in ("P0", "P1"):
            for i, r in enumerate(rows):
                rp = _row_priority(r)
                if rp in PRIORITY_ORDER and PRIORITY_ORDER[rp] > PRIORITY_ORDER[priority]:
                    insert_at = i
                    break
        rows.insert(insert_at, new_row)
    idx.write_text("\n".join(header + rows) + "\n", encoding="utf-8")


def _row_priority(row: str) -> str:
    """读行内优先级列（8列新格式）。旧 7 列无优先级 → P2。"""
    parts = [p.strip() for p in row.strip("|").split("|")]
    if len(parts) >= 5 and parts[4] in PRIORITY_ORDER:
        return parts[4]
    return "P2"


def update_task_row(name: str, task_id: str, status: str,
                    worker: str = "", reason: str = "") -> None:
    is_opt = task_id.startswith("OPT-")
    idx = _route_dir(name, task_id) / "INDEX.md"
    if is_opt:
        # optimizations 6 列: | ID | 标题 | 类别 | 状态 | 优先级 | 创建 | → 只改第4列状态 + worker 注入标题后?
        lines = idx.read_text(encoding="utf-8").split("\n")
        for i, r in enumerate(lines):
            if r.startswith(f"| {task_id} "):
                parts = [p.strip() for p in r.strip("|").split("|")]
                while len(parts) < 6:
                    parts.append("")
                parts[3] = status
                if reason:
                    parts[1] = _sanitize_table(parts[1] + f" [失败:{reason}]")
                lines[i] = "| " + " | ".join(parts) + " |"
                break
        idx.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return
    header, rows = _read_index_rows(name)
    for i, r in enumerate(rows):
        if r.startswith(f"| {task_id} "):
            parts = _parse_row(r)
            parts[2] = status
            if worker:
                parts[5] = _sanitize_table(worker)
            if reason:
                reason_safe = _sanitize_table(reason)
                parts[1] = parts[1] + f" [失败:{reason_safe}]"
            rows[i] = "| " + " | ".join(parts) + " |"
            break
    idx.write_text("\n".join(header + rows) + "\n", encoding="utf-8")


def _opt_claim(project: str, task_id: str, worker: str) -> int:
    """OPT 任务 claim：optimizations 6 列格式改状态位。"""
    idx = _route_dir(project, task_id) / "INDEX.md"
    lines = idx.read_text(encoding="utf-8").split("\n")
    for i, r in enumerate(lines):
        if r.startswith(f"| {task_id} "):
            parts = [p.strip() for p in r.strip("|").split("|")]
            while len(parts) < 6:
                parts.append("")
            parts[3] = "claimed"
            lines[i] = "| " + " | ".join(parts) + " |"
            idx.write_text("\n".join(lines) + "\n", encoding="utf-8")
            info(project, "DO", f"{task_id} claimed by {worker}")
            return 0
    error(project, "DO", f"OPT 任务不存在: {task_id}")
    return 1


def _opt_update_status(project: str, task_id: str, status: str,
                       reason: str = "") -> int:
    """OPT 任务状态更新（通用）。"""
    idx = _route_dir(project, task_id) / "INDEX.md"
    lines = idx.read_text(encoding="utf-8").split("\n")
    for i, r in enumerate(lines):
        if r.startswith(f"| {task_id} "):
            parts = [p.strip() for p in r.strip("|").split("|")]
            while len(parts) < 6:
                parts.append("")
            parts[3] = status
            if reason:
                parts[1] = _sanitize_table(parts[1] + f" [失败:{reason}]")
            lines[i] = "| " + " | ".join(parts) + " |"
            idx.write_text("\n".join(lines) + "\n", encoding="utf-8")
            info(project, "DO", f"{task_id} → {status}")
            return 0
    error(project, "DO", f"OPT 任务不存在: {task_id}")
    return 1


def _bump_attempts(name: str, task_id: str) -> int:
    """返回当前尝试次数。"""
    idx = tasks_dir(name) / "INDEX.md"
    header, rows = _read_index_rows(name)
    for r in rows:
        if r.startswith(f"| {task_id} "):
            parts = _parse_row(r)
            try:
                return int(parts[6])
            except ValueError:
                return 0
    return 0


def _validate_transition(old: str, new: str) -> bool:
    return new in VALID_TRANSITIONS.get(old, set())


def cmd_add(args: argparse.Namespace) -> None:
    init_index(args.project)
    write_task(args.project, args.id, args.title, args.detail or args.title,
               complexity=getattr(args, "complexity", "M"),
               priority=getattr(args, "priority", "P2"))
    # 建卡即通知：任务加入任务池（生命周期第 1 站）
    notify(args.project, args.id, "", "", "创建", actor="Hermes")


def cmd_claim(args: argparse.Namespace) -> int:
    init_index(args.project)
    idx = _route_dir(args.project, args.id) / "INDEX.md"
    if args.id.startswith("OPT-"):
        return _opt_claim(args.project, args.id, args.worker)
    header, rows = _read_index_rows(args.project)
    for i, r in enumerate(rows):
        if r.startswith(f"| {args.id} "):
            parts = _parse_row(r)
            old_status = parts[2]
            if not _validate_transition(old_status, CLAIMED):
                error(args.project, "DO", f"{args.id} 状态={old_status}, 不能 claim")
                print(f"状态冲突: {old_status} → claimed")
                return 1
            parts[2] = CLAIMED
            parts[4] = args.worker
            rows[i] = "| " + " | ".join(parts) + " |"
            idx.write_text("\n".join(header + rows) + "\n", encoding="utf-8")
            # 记录派发时间戳
            _write_claim_record(args.project, args.id, args.worker)
            ts = datetime.now().strftime("%Y-%m-%d %H:%M")
            info(args.project, "DO", f"{args.id} claimed by {args.worker} at {ts}")
            # 认领不单独发通知，由 dispatch 合并为完整报告
            return 0
    error(args.project, "DO", f"任务不存在: {args.id}")
    return 1


def cmd_start(args: argparse.Namespace) -> int:
    init_index(args.project)
    idx = _route_dir(args.project, args.id) / "INDEX.md"
    if args.id.startswith("OPT-"):
        return _opt_update_status(args.project, args.id, "in_progress")
    header, rows = _read_index_rows(args.project)
    for i, r in enumerate(rows):
        if r.startswith(f"| {args.id} "):
            parts = _parse_row(r)
            old_status = parts[2]
            if not _validate_transition(old_status, IN_PROGRESS):
                error(args.project, "DO", f"{args.id} 状态={old_status}, 不能 start")
                return 1
            parts[2] = IN_PROGRESS
            rows[i] = "| " + " | ".join(parts) + " |"
            idx.write_text("\n".join(header + rows) + "\n", encoding="utf-8")
            info(args.project, "DO", f"{args.id} → in_progress")
            actor = _read_task_worker(args.project, args.id) or "Hermes"
            # 不单独发通知，由 dispatch.py 合并报告
            return 0
    error(args.project, "DO", f"任务不存在: {args.id}")
    return 1


def _read_task_worker(name: str, task_id: str) -> str:
    """从 INDEX.md 读取任务的 worker 字段。"""
    idx = tasks_dir(name) / "INDEX.md"
    if not idx.exists():
        return ""
    for line in idx.read_text(encoding="utf-8").split("\n"):
        if line.startswith(f"| {task_id} "):
            parts = [p.strip() for p in line.strip("|").split("|")]
            # [task_id, title, status, complexity, worker, stage, attempts]
            if len(parts) >= 5:
                return parts[4]
    return ""


def cmd_done(args: argparse.Namespace) -> None:
    actor = _read_task_worker(args.project, args.id) or "Hermes"
    update_task_row(args.project, args.id, COMPLETED)
    notify(args.project, args.id, "", "", "完成", actor=actor)


def cmd_fail(args: argparse.Namespace) -> int:
    init_index(args.project)
    idx = _route_dir(args.project, args.id) / "INDEX.md"
    if args.id.startswith("OPT-"):
        return _opt_update_status(args.project, args.id, "failed")
    header, rows = _read_index_rows(args.project)
    for i, r in enumerate(rows):
        if r.startswith(f"| {args.id} "):
            parts = _parse_row(r)
            old_status = parts[2]
            if not _validate_transition(old_status, FAILED):
                error(args.project, "CHECK", f"{args.id} 状态={old_status}, 不能 fail")
                return 1
            attempts = _bump_attempts(args.project, args.id)
            parts[2] = FAILED
            parts[6] = str(attempts + 1)
            if args.reason:
                parts[1] = parts[1] + f" [失败:{_sanitize_table(args.reason)}]"
            rows[i] = "| " + " | ".join(parts) + " |"
            idx.write_text("\n".join(header + rows) + "\n", encoding="utf-8")
            info(args.project, "CHECK", f"{args.id} → failed (attempt {attempts + 1})")
            actor = _read_task_worker(args.project, args.id) or "Hermes"
            notify(args.project, args.id, "", "", "异常", actor=actor)
            return 0
    error(args.project, "CHECK", f"任务不存在: {args.id}")
    return 1


def cmd_retry(args: argparse.Namespace) -> int:
    init_index(args.project)
    idx = tasks_dir(args.project) / "INDEX.md"
    header, rows = _read_index_rows(args.project)
    for i, r in enumerate(rows):
        if r.startswith(f"| {args.id} "):
            parts = _parse_row(r)
            attempts = int(parts[6]) if parts[6].isdigit() else 0
            if attempts >= MAX_ATTEMPTS:
                error(args.project, "DO", f"{args.id} 超过最大重试次数 ({MAX_ATTEMPTS})")
                print(f"超过最大重试次数 ({MAX_ATTEMPTS})")
                return 1
            parts[2] = PENDING
            parts[4] = "-"  # 清空 worker
            rows[i] = "| " + " | ".join(parts) + " |"
            idx.write_text("\n".join(header + rows) + "\n", encoding="utf-8")
            info(args.project, "DO", f"{args.id} retry → pending (attempt {attempts})")
            actor = _read_task_worker(args.project, args.id) or "Hermes"
            notify(args.project, args.id, "", "", "变更", actor=actor)
            return 0
    error(args.project, "DO", f"任务不存在: {args.id}")
    return 1


def cmd_list(args: argparse.Namespace) -> int:
    init_index(args.project)
    idx = tasks_dir(args.project) / "INDEX.md"
    print(idx.read_text(encoding="utf-8"))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="任务索引管理")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_add = sub.add_parser("add")
    p_add.add_argument("--project", required=True)
    p_add.add_argument("--id", required=True)
    p_add.add_argument("--title", required=True)
    p_add.add_argument("--detail", default="")
    p_add.add_argument("--priority", default="P2", type=str,
                       help="优先级 P0(紧急)/P1(高)/P2(中,默认)/P3(低)。P0 插队首")
    p_add.add_argument("--complexity", default="M",
                       choices=["S", "M", "L", "XL"],
                       help="任务复杂度: S=0.5天 M=1天 L=2天 XL=3天+")
    p_add.set_defaults(func=cmd_add)

    p_claim = sub.add_parser("claim")
    p_claim.add_argument("--project", required=True)
    p_claim.add_argument("--id", required=True)
    p_claim.add_argument("--worker", required=True)
    p_claim.set_defaults(func=cmd_claim)

    p_start = sub.add_parser("start")
    p_start.add_argument("--project", required=True)
    p_start.add_argument("--id", required=True)
    p_start.set_defaults(func=cmd_start)

    p_done = sub.add_parser("done")
    p_done.add_argument("--project", required=True)
    p_done.add_argument("--id", required=True)
    p_done.set_defaults(func=lambda a: cmd_done(a))

    p_fail = sub.add_parser("fail")
    p_fail.add_argument("--project", required=True)
    p_fail.add_argument("--id", required=True)
    p_fail.add_argument("--reason", default="")
    p_fail.set_defaults(func=cmd_fail)

    p_retry = sub.add_parser("retry")
    p_retry.add_argument("--project", required=True)
    p_retry.add_argument("--id", required=True)
    p_retry.set_defaults(func=cmd_retry)

    p_list = sub.add_parser("list")
    p_list.add_argument("--project", required=True)
    p_list.add_argument("--pending", action="store_true")
    p_list.set_defaults(func=cmd_list)

    p_init = sub.add_parser("init")
    p_init.add_argument("--project", required=True)
    p_init.set_defaults(func=lambda a: init_index(a.project) or 0)

    args = ap.parse_args()
    result = args.func(args)
    return result if isinstance(result, int) else 0


if __name__ == "__main__":
    sys.exit(main())