#!/usr/bin/env python3
"""activity.py - 任务活跃度探针（外部只读，不侵入 IDE）。

职责（2026-08-26 张老师定规则）：
  判断 in_progress 的任务「还在干活吗」，而不是「跑了多久」。
  - diff 活跃度：baseline SHA -> git diff --stat，有产出=活跃
  - IDE 心跳：dispatcher 每完成子步骤写 .activity 时间戳
  - 卡死判定：diff 静止 + 心跳静止 >= IDLE_WARN(20min) -> active_stalled

分工：dispatcher 写心跳 / monitor 定期读 / sync_index 清理
"""
import argparse
import json
import subprocess
import time
from pathlib import Path

IDLE_WARN = int(__import__("os").environ.get("AUTODEV_IDLE_WARN", "20"))  # 无活动分钟
ROOT = Path(__file__).resolve().parent
# activity 数据跟着 autodev 运行时数据走（~/.hermes/.autodev/），跟 skills 目录无关
# skill 路径: ~/.hermes/skills/normdist/autodev/scripts/ -> 向上 4 层到 .hermes
AUTODEV_DIR = Path(__import__("os").environ.get("AUTODEV_HOME",
              str(Path.home() / ".hermes" / ".autodev")))
TASKS_DIR = AUTODEV_DIR / "tasks"
ACTIVITY_DIR = AUTODEV_DIR / "activity"


def _tasks_dir(project, task_id, baseline_sha=None):
    tasks = TASKS_DIR / project
    if not baseline_sha:
        bp = tasks / f"{task_id}.git-baseline"
        if bp.exists():
            baseline_sha = bp.read_text().strip().split("\n")[0].strip()
    return tasks, baseline_sha


def heartbeat(project, task_id, event, detail=None):
    """写一次 IDE 心跳（dispatcher 用）。"""
    path = ACTIVITY_DIR / f"{project}-{task_id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps({
        "ts": time.time(), "event": event,
        "project": project, "task_id": task_id,
        "detail": detail or "",
    }, ensure_ascii=False)
    with open(path, "a") as f:
        f.write(line + "\n")
    return path


def read_activity(project, task_id):
    """读最新心跳时间戳。返回秒数或 None。"""
    path = ACTIVITY_DIR / f"{project}-{task_id}.jsonl"
    if not path.exists():
        return None
    last = None
    for line in reversed(path.read_text(errors="replace").splitlines()):
        try:
            last = json.loads(line).get("ts")
        except Exception:
            continue
    return float(last) if last else None


def heartbeat_idle(project, task_id, warn_min=IDLE_WARN):
    """IDE 心跳多久没更新（分钟）。None=无心跳记录（不算静止）。"""
    t = read_activity(project, task_id)
    if t is None:
        return None
    return (time.time() - t) / 60


def diff_active(project, task_id, repo, baseline_sha=None):
    """repo 相对 baseline 是否有新增/修改。返回 bool。"""
    if not baseline_sha:
        return None
    tasks, _ = _tasks_dir(project, task_id)
    diff = subprocess.run(
        ["git", "diff", "--stat", f"{baseline_sha}...HEAD"],
        cwd=repo, capture_output=True, text=True, timeout=5,
    )
    out = (diff.stdout or "").strip()
    changed = any(l.endswith("(new)") or l.startswith(" ") for l in out.splitlines())
    return changed


def session_idle_min(session_id: str) -> float | None:
    """IDE 会话最近一次 part 更新距现在的分钟数（读 opencode.db，只读）。

    None = 查不到（无该 session / 无 db）。0~IDLE_WARN = 在产出。
    这是比 git diff 更强的活跃信号：reasoning/tool 调用都会新增 part，
    哪怕代码还没落盘。
    """
    import sqlite3
    db_path = Path.home() / ".local/share/opencode/opencode.db"
    if not db_path.exists() or not session_id:
        return None
    try:
        db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
        cur = db.cursor()
        cur.execute(
            "SELECT MAX(time_updated) FROM part WHERE session_id=?",
            (session_id,))
        row = cur.fetchone()
        db.close()
        if not row or not row[0]:
            return None
        # time_updated 是毫秒时间戳
        return (time.time() * 1000 - row[0]) / 60000.0
    except Exception:
        return None


def read_session_id(project: str, task_id: str) -> str | None:
    """从心跳记录里找该任务最近的 opencode session id。"""
    for hb in reversed(read_activity(project, task_id)):
        d = hb.get("detail", "")
        if isinstance(d, str) and d.startswith("ses_"):
            return d.split()[0]
    return None


def task_active(project, task_id, repo):
    """综合活跃度。返回 dict: heartbeat_idle / diff_active / active / stalled。"""
    tasks, baseline_sha = _tasks_dir(project, task_id)
    hb = heartbeat_idle(project, task_id)
    diff = diff_active(project, task_id, repo, baseline_sha)
    diff_stale = diff is False
    hb_stale = hb is not None and hb >= IDLE_WARN
    stalled = diff_stale and hb_stale
    active = not stalled
    return {
        "heartbeat_idle_min": round(hb, 1) if hb is not None else None,
        "diff_active": diff,
        "active": active,
        "stalled": stalled,
        "stalled_reason": "" if not stalled else (
            ("无产出" if diff_stale else "有产出") + "+" +
            ("心跳静止" if hb_stale else "心跳正常"),
        ),
    }


def cleanup(task_id=None):
    """清理活动记录（任务终态调用）。"""
    matched = list(ACTIVITY_DIR.glob("*.jsonl"))
    for p in matched:
        if task_id is None or task_id in p.stem:
            p.unlink()
    return matched


def _cli():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd")
    hb = sub.add_parser("hb")
    hb.add_argument("--project"); hb.add_argument("--id"); hb.add_argument("--event", default="run")
    ck = sub.add_parser("check")
    ck.add_argument("--project"); ck.add_argument("--id"); ck.add_argument("--repo")
    ii = sub.add_parser("idle")
    ii.add_argument("--project"); ii.add_argument("--id")
    cl = sub.add_parser("cleanup")
    cl.add_argument("--id")
    a = ap.parse_args()
    if a.cmd == "hb":
        heartbeat(a.project, a.id, a.event); print(json.dumps({"ok": True}))
    elif a.cmd == "check":
        print(json.dumps(task_active(a.project, a.id, a.repo), ensure_ascii=False))
    elif a.cmd == "idle":
        print(json.dumps({"idle_min": heartbeat_idle(a.project, a.id)}, ensure_ascii=False))
    elif a.cmd == "cleanup":
        print(json.dumps([str(p) for p in cleanup(a.id)], ensure_ascii=False))
    else:
        ap.print_help(); return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
