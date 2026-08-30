#!/usr/bin/env python3
"""andon.py — 精益安灯：产线异常 → 拉灯 → 分诊 → 处置 → 复检 → 升级。

分工（2026-08-26 张老师定）:
  monitor.py = 珔发现（亮灯）
  andon.py   = 班长（处置闭环：分诊→处置→复检→升级）
  notify.py  = 升级通道（L3 飞书通知，全事件落日志账本）

灯色语义:
  🟢 green  产线正常
  🟡 yellow 异常已自愈（处置成功，记日志，不打扰用户）
  🔴 red    处置失败 / 需人工复查 → 升 L3 通知用户（带任务编号）

处置链（对 stuck 卡片）:
  monitor --remediate 已做 fail+retry；andon 补齐缺口:
  ① worker slot 释放（worker_manager release，monitor 不管这步）
  ② 复检（重新体检，确认卡片回到 pending、worker 回 idle）
  ③ 定灯色 + 写 andon.json 事件账本

用法:
  python3 andon.py check   --project X [--dry-run]
  python3 andon.py status  --project X
  python3 andon.py history --project X [-n 20]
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

sys.path.insert(0, str(SCRIPTS_DIR))
from log import info, warn, error  # noqa: E402

RC_OK, RC_YELLOW, RC_RED = 0, 1, 2

STALE_BUSY_SECONDS = 600  # worker 心跳超时阈值（与 dispatch.py RC2 自愈一致）


# ---------------------------------------------------------------- 基础工具

def _run(cmd: list[str], timeout: int = 20) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _load_workers() -> list[dict]:
    wf = AUTODEV_DIR / "workers.json"
    if not wf.exists():
        return []
    try:
        return json.loads(wf.read_text(encoding="utf-8")).get("workers", [])
    except json.JSONDecodeError:
        return []


def _heartbeat_age_sec(hb: str | None) -> float:
    """worker 心跳距今秒数；无心跳返回无穷大。"""
    if not hb:
        return float("inf")
    try:
        t = datetime.fromisoformat(hb)
        return (datetime.now() - t).total_seconds()
    except ValueError:
        return float("inf")


def _state_path(project: str) -> Path:
    return AUTODEV_DIR / "projects" / project / "andon.json"


def _save_state(project: str, state: dict) -> None:
    p = _state_path(project)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def _load_state(project: str) -> dict:
    p = _state_path(project)
    if not p.exists():
        return {"light": "green", "events": []}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"light": "green", "events": []}


# ---------------------------------------------------------------- 处置动作

def release_stale_workers(project: str, task_ids: list[str], dry: bool = False) -> list[str]:
    """释放被僵尸任务占用的 worker slot（monitor 纠偏的缺口）。

    判定：worker 占用卡在 task_ids 内，或心跳超时 STALE_BUSY_SECONDS。
    """
    actions = []
    for w in _load_workers():
        cur = w.get("current_task") or ""
        if cur not in task_ids:
            continue
        hb_age = _heartbeat_age_sec(w.get("last_heartbeat"))
        if hb_age < STALE_BUSY_SECONDS and cur not in task_ids:
            continue
        name = w.get("name", "?")
        if dry:
            actions.append(f"[dry] 释放 {name} (占用 {cur}, 心跳 {int(hb_age)}s 前)")
            continue
        r = _run([sys.executable, str(SCRIPTS_DIR / "worker_manager.py"),
                  "release", project, cur, name])
        ok = r.returncode == 0
        level = info if ok else error
        level(project, "ANDON", f"释放 worker {name}←{cur}: {'成功' if ok else r.stderr.strip()}")
        actions.append(f"{'✅' if ok else '❌'} 释放 {name}←{cur}")
    return actions


# ---------------------------------------------------------------- check 主流程

def cmd_check(args: argparse.Namespace) -> int:
    project = args.project

    # 1. 体检 + 让 monitor 做第一层纠偏（fail+retry）
    r = _run([sys.executable, str(SCRIPTS_DIR / "monitor.py"),
              "card", "--project", project, "--remediate"], timeout=30)
    try:
        report = json.loads(r.stdout)
    except json.JSONDecodeError:
        error(project, "ANDON", f"monitor 输出不可解析: {r.stdout[:200]}")
        report = {"stuck": [], "redispatch_alerts": [], "log_anomalies": []}

    stuck = report.get("stuck", [])
    alerts = report.get("redispatch_alerts", [])
    p1 = [a for a in report.get("log_anomalies", []) if a.get("priority") == "P1"]

    # 无异常 → 绿灯
    if not stuck and not alerts and not p1:
        _finish(project, "green", "产线正常", [], [])
        return RC_OK

    # 2. 处置：释放被僵尸任务占用的 worker slot（monitor fail+retry 的缺口）
    findings = [f"stuck={sorted(t.get('id', '') for t in stuck)}",
                f"死循环={sorted(a.get('id', '') for a in alerts)}",
                f"P1={sorted(a.get('type', '') for a in p1)}"]
    actions = release_stale_workers(project, [t["id"] for t in stuck if t.get("id")], dry=args.dry_run)

    # 3. 复检：处置后异常是否清零
    r2 = _run([sys.executable, str(SCRIPTS_DIR / "monitor.py"),
               "card", "--project", project], timeout=30)
    try:
        recheck = json.loads(r2.stdout)
    except json.JSONDecodeError:
        recheck = {"stuck": stuck, "redispatch_alerts": alerts, "log_anomalies": p1}
    still_stuck = recheck.get("stuck", [])
    still_alerts = recheck.get("redispatch_alerts", [])
    still_p1 = [a for a in recheck.get("log_anomalies", []) if a.get("priority") == "P1"]

    # 4. 定灯色：仍有卡死/P1/待复查 → 红（升级 L3）；否则黄（已自愈）
    if still_stuck or still_alerts or still_p1:
        problems = (f"仍卡死: {sorted(t.get('id', '') for t in still_stuck)}; "
                    f"待人工复查: {sorted(a.get('id', '') for a in still_alerts)}; "
                    f"P1: {sorted(a.get('type', '') for a in still_p1)}")
        _finish(project, "red", problems, findings, actions, notify_user=True)
        return RC_RED

    _finish(project, "yellow", f"异常已自愈（fail+retry+释放slot）: {'; '.join(f for f in findings if f.split('=')[1] != '[]')}", findings, actions)
    return RC_YELLOW


def _finish(project: str, light: str, msg: str,
            findings: list[str], actions: list[str], notify_user: bool = False) -> None:
    """写灯色账本。

    2026-08-30 起灯色状态机归 monitor.py 的 andon_write 统一管理
    （黄灯记 pulled_at 起节拍倒计时、MTTR 结算）。andon.py 只做处置闭环，
    不再直接写 andon.json，避免绕过状态机。
    """
    try:
        from monitor import andon_write
        andon_write(project, light, msg, findings=findings,
                    actions=actions, actor="andon")
    except ImportError:
        # monitor.py 不可用时退回直写（保底可用）
        state = _load_state(project)
        event = {"ts": _now(), "light": light, "msg": msg,
                 "findings": findings, "actions": actions}
        state["light"] = light
        state["last_event"] = event
        state.setdefault("events", []).append(event)
        state["events"] = state["events"][-50:]
        _save_state(project, state)

    if light == "red":
        error(project, "ANDON", f"🔴 {msg}")
    elif light == "yellow":
        warn(project, "ANDON", f"🟡 {msg}")
    else:
        info(project, "ANDON", f"🟢 {msg}")

    if notify_user:
        try:
            from notify import notify  # L3 升级：飞书通知张老师
            ids = []
            for f in findings:
                for p in f.split("=", 1)[-1].strip("[]'\" ").split(", "):
                    p = p.strip("'\" ")
                    if p:
                        ids.append(p)
            notify(project, ", ".join(ids) if ids else "",
                  "安灯升级", "", "异常", actor="andon", force=True)
        except Exception as e:  # noqa: BLE001
            error(project, "ANDON", f"升级通知失败: {e}")


# ---------------------------------------------------------------- status / history

def cmd_status(args: argparse.Namespace) -> int:
    s = _load_state(args.project)
    icon = {"green": "🟢", "yellow": "🟡", "red": "🔴"}.get(s.get("light"), "⚪")
    print(f"{icon} {s.get('light', 'unknown')} (项目 {args.project})")
    ev = s.get("last_event")
    if ev:
        print(f"  最近事件: {ev['ts']} {ev['msg']}")
        for a in ev.get("actions", []):
            print(f"    - {a}")
    return 0


def cmd_history(args: argparse.Namespace) -> int:
    s = _load_state(args.project)
    for ev in s.get("events", [])[-args.n:]:
        icon = {"green": "🟢", "yellow": "🟡", "red": "🔴"}.get(ev["light"], "⚪")
        print(f"{ev['ts']} {icon} {ev['msg']}")
    return 0


# ---------------------------------------------------------------- main

def main() -> int:
    p = argparse.ArgumentParser(description="AutoDev 安灯（精益异常处置闭环）")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("check", help="体检→处置→复检→定灯")
    c.add_argument("--project", required=True)
    c.add_argument("--dry-run", action="store_true", help="只报告不处置")

    s = sub.add_parser("status", help="当前灯色")
    s.add_argument("--project", required=True)

    h = sub.add_parser("history", help="事件历史")
    h.add_argument("--project", required=True)
    h.add_argument("-n", type=int, default=20)

    args = p.parse_args()
    return {"check": cmd_check, "status": cmd_status, "history": cmd_history}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
