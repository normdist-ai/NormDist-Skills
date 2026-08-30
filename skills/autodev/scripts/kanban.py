#!/usr/bin/env python3
"""kanban.py — 精益看板视图（纯只读渲染，零状态写入）。

职责边界（2026-08-26 张老师批准）:
  本脚本 = 看板的「可视化」职能：四列渲染 + 停留时长(aging) + 瓶颈提示
  不做任何「管控」——状态写入归 sync_index，派发归 execute/dispatch，
  监控归 monitor，处置归 andon。单一事实源，本脚本只读。

数据源:
  tasks/INDEX.md + optimizations/INDEX.md（合并渲染）
  state.json（PDCA 阶段） / workers.json（Worker 占用）
  claims.json（领取时间戳，算 aging；无则用卡片 mtime 兜底）

用法:
  python3 kanban.py view --project X [--full]   # 默认完成列折叠，--full 全量
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

SCRIPTS_DIR = Path(__file__).parent
AUTODEV_DIR = Path("/home/tony/.hermes/.autodev")

# aging 分级阈值（分钟）：正常 → ⏰老化 → 🔴滞留
AGING_WARN, AGING_BAD = 30, 120


def _read_index(idx: Path, status_col: int) -> list[dict]:
    """解析 INDEX.md 任务行。status_col: tasks=2, optimizations=3（0-based 在 cols[1:] 内）。"""
    cards = []
    if not idx.exists():
        return cards
    for line in idx.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s.startswith(("| T-", "| RQA-", "| OPT-")):
            continue
        cols = [c.strip() for c in s.split("|")][1:-1]
        if len(cols) <= status_col or not cols[0]:
            continue
        cards.append({
            "id": cols[0],
            "title": cols[1],
            "status": cols[status_col],
            # 8 列格式: id0|title1|status2|cx3|pri4|worker5|stage6|att7（optimizations 表 6 列无 worker）
            "worker": cols[5] if len(cols) > 5 and status_col == 2 else "-",
            "attempts": cols[7] if len(cols) > 7 and status_col == 2 else "0",
        })
    return cards


def _claim_time(project: str, task_id: str) -> datetime | None:
    """从 claims.json 取领取时间；无则用卡片文件 mtime。"""
    claims = AUTODEV_DIR / "projects" / project / "claims.json"
    if claims.exists():
        try:
            d = json.loads(claims.read_text(encoding="utf-8"))
            ts = d.get(task_id, {}).get("claimed_at") if isinstance(d.get(task_id), dict) else d.get(task_id)
            if ts:
                return datetime.fromisoformat(str(ts).replace("Z", ""))
        except (json.JSONDecodeError, ValueError):
            pass
    card = AUTODEV_DIR / "projects" / project / "tasks" / f"{task_id}.md"
    if card.exists():
        return datetime.fromtimestamp(card.stat().st_mtime)
    return None


def _age_min(project: str, t: dict) -> int:
    ct = _claim_time(project, t["id"])
    if not ct:
        return 0
    return max(0, int((datetime.now() - ct).total_seconds() // 60))


def _aging_icon(m: int) -> str:
    if m >= AGING_BAD:
        return "🔴"
    if m >= AGING_WARN:
        return "⏰"
    return ""


def _stage(project: str) -> str:
    st = AUTODEV_DIR / "projects" / project / "state.json"
    if st.exists():
        try:
            return json.loads(st.read_text(encoding="utf-8")).get("stage", "?")
        except json.JSONDecodeError:
            pass
    return "?"


def _workers_line() -> str:
    try:
        r = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "worker_manager.py"), "list"],
            capture_output=True, text=True, timeout=10,
        )
        parts = []
        for ln in r.stdout.splitlines():
            for name in ("opencode", "pi-agent"):
                if ln.startswith(name):
                    busy = "🔴" if "busy" in ln else "🟢"
                    parts.append(f"{name}{busy}")
        return "  ".join(parts) if parts else "-"
    except (subprocess.TimeoutExpired, OSError):
        return "-"


def cmd_view(args: argparse.Namespace) -> int:
    project = args.project
    base = AUTODEV_DIR / "projects" / project
    cards = _read_index(base / "tasks" / "INDEX.md", 2)
    cards += _read_index(base / "optimizations" / "INDEX.md", 3)

    columns = {"pending": [], "in_progress": [], "completed": [], "failed": []}
    for c in cards:
        st = c["status"] if c["status"] in columns else ("in_progress" if c["status"] == "claimed" else "completed")
        columns[st].append(c)

    now = datetime.now().strftime("%H:%M")
    print(f"📋 {project} 看板 [{_stage(project)}] {now}  (⏰≥{AGING_WARN}m 🔴≥{AGING_BAD}m)")
    print("─" * 52)

    for st, label in (("pending", "📥 待办"), ("in_progress", "🔨 进行中"),
                      ("completed", "✅ 完成"), ("failed", "❌ 失败")):
        col = columns[st]
        if st == "completed" and not args.full:
            print(f"{label} ({len(col)}) — 折叠，--full 展开")
            continue
        print(f"{label} ({len(col)})")
        if not col:
            print("   （空）")
            continue
        show = col if (args.full or st != "completed") else col[:10]
        for t in show:
            age = _age_min(project, t) if st != "completed" else 0
            icon = _aging_icon(age) if st != "completed" else ""
            title = t["title"].split("[失败")[0][:14]
            mark = f" {icon}{age}m" if st != "completed" and age > 0 else ""
            print(f"   {t['id']} {title}{mark}")
        if st == "completed" and len(col) > 10:
            print(f"   …共 {len(col)} 条")

    print("─" * 52)
    print(f"Worker: {_workers_line()}")
    # 瓶颈判定：in_progress 里有 🔴 滞留，或 pending 最老超过 2×AGING_WARN
    bottleneck = [t["id"] for t in columns["in_progress"] if _age_min(project, t) >= AGING_BAD]
    oldest_pending = max((_age_min(project, t) for t in columns["pending"]), default=0)
    if oldest_pending >= AGING_BAD * 2:
        bottleneck.append(f"pending积压{oldest_pending}m")
    print(f"瓶颈: {'🔴 ' + ', '.join(bottleneck) if bottleneck else '无'}")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="AutoDev 精益看板（只读视图）")
    sub = p.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("view", help="渲染四列看板")
    v.add_argument("--project", required=True)
    v.add_argument("--full", action="store_true", help="完成列不折叠")
    args = p.parse_args()
    return cmd_view(args)


if __name__ == "__main__":
    sys.exit(main())
