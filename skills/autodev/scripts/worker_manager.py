#!/usr/bin/env python3
"""Worker 管理器 — Worker 注册/状态检测/任务认领/释放/心跳超时检测。

每个 IDE = 一个 Worker，同一时间只允许运行一个任务（capacity=1）。

状态流转:
  idle → busy → idle (正常)
  idle → offline (检测失败)
  busy → offline (心跳超时 > HEARTBEAT_TIMEOUT 秒)
  offline → idle (重新心跳/健康检测通过)

用法:
  worker_manager.py list                                   # 列出所有 Worker + 状态
  worker_manager.py health [name]                          # 全量/单 Worker 健康检测
  worker_manager.py heartbeat <name>                       # Worker 汇报心跳，offline→idle
  worker_manager.py reclaim [--timeout 45]                 # 扫描超时 Worker，标 offline 释放任务
  worker_manager.py claim <project> <task_id> <name>       # Worker 认领任务
  worker_manager.py release <project> <task_id> <name>     # Worker 释放任务
  worker_manager.py status <name>                          # 查看单个 Worker
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

HERMES_HOME = Path(os.environ.get("HERMES_HOME", str(Path.home())))
ROOT = HERMES_HOME / ".autodev"
CONFIG_PATH = ROOT / "config.json"
WORKER_STATE_PATH = ROOT / "workers.json"

sys.path.insert(0, str(Path(__file__).parent))
from log import info, warn, error  # noqa: WPS433

# 默认心跳超时（秒），参照 ads-agent 的 ADS_HEARTBEAT_TIMEOUT=45
HEARTBEAT_TIMEOUT = int(os.environ.get("AUTODEV_HEARTBEAT_TIMEOUT", "45"))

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


def _load_workers() -> list[dict]:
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
        name = ide.get("name", "")
        rt = runtime.get(name, {})
        w = {
            "name": name,
            "path": ide.get("path", ""),
            "version": ide.get("version", "unknown"),
            "capacity": 1,
            "status": rt.get("status", "idle"),
            "current_task": rt.get("current_task", None),
            "current_project": rt.get("current_project", None),
            "last_heartbeat": rt.get("last_heartbeat", None),
            "last_check": rt.get("last_check", None),
            "health_msg": rt.get("health_msg", ""),
        }
        workers.append(w)
    return workers


def _save_workers(workers: list[dict]) -> None:
    WORKER_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    data = {"workers": workers, "updated_at": datetime.now().isoformat()}
    WORKER_STATE_PATH.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )


def _find_worker(workers: list[dict], name: str) -> dict | None:
    for w in workers:
        if w["name"] == name:
            return w
    return None


def _parse_isotime(s: str | None) -> datetime | None:
    """安全解析 ISO 时间戳，支持 Z 和时区偏移。"""
    if not s:
        return None
    try:
        # Python 3.11+ 原生支持，3.10 需手动处理 Z
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return datetime.fromisoformat(s)
    except (ValueError, TypeError):
        return None


def _seconds_since(dt: datetime | None) -> float:
    """从 dt 到现在过去了多少秒。"""
    if dt is None:
        return float("inf")
    return (datetime.now(timezone.utc).timestamp() - dt.timestamp())


def _reclaim_stale(workers: list[dict], timeout: int) -> list[dict]:
    """扫描所有 busy Worker，心跳超时 → offline + 释放任务。
    返回被回收的 worker 列表。
    """
    reclaimed = []
    now = datetime.now(timezone.utc)
    for w in workers:
        if w["status"] != "busy":
            continue
        hb = _parse_isotime(w.get("last_heartbeat"))
        if hb is None:
            # 无心跳记录，直接回收
            pass
        elif _seconds_since(hb) <= timeout:
            continue  # 心跳正常
        # 超时！回收
        task_id = w.get("current_task", "?")
        project = w.get("current_project", "?")
        warn(w["name"], "HEARTBEAT",
             f"心跳超时 (>={timeout}s), 标 offline 释放任务 {task_id}")
        w["status"] = "offline"
        w["current_task"] = None
        w["current_project"] = None
        reclaimed.append({"name": w["name"], "task_id": task_id, "project": project})
        # 尝试将任务退回 pending 状态
        _try_return_task(project, task_id)
    return reclaimed


def _try_return_task(project: str, task_id: str) -> None:
    """尝试将超时 Worker 的任务退回 pending 状态。"""
    if not project or not task_id or task_id == "?":
        return
    sync_script = Path(__file__).parent / "sync_index.py"
    try:
        r = subprocess.run(
            [sys.executable, str(sync_script), "retry",
             "--project", project, "--id", task_id],
            capture_output=True, text=True, timeout=10,
        )
        if r.returncode == 0:
            info(project, "HEARTBEAT", f"任务 {task_id} 已退回 pending")
        else:
            warn(project, "HEARTBEAT", f"任务 {task_id} 退回失败: {r.stderr.strip()[:200]}")
    except Exception as exc:
        warn(project, "HEARTBEAT", f"任务 {task_id} 退回异常: {exc}")


def check_worker_health(name: str, exe_path: str) -> tuple[bool, str]:
    runner_cls = _import_runner(name)
    if runner_cls is None:
        return False, f"无 Runner 适配: {name}"
    runner = runner_cls(exe_path)
    return runner.check_health()


def cmd_list() -> int:
    workers = _load_workers()
    if not workers:
        print("无已注册 Worker。请先运行 init.py")
        return 1
    print(f"{'名称':<14} {'状态':<8} {'当前任务':<20} {'心跳':<20} {'版本':<16} {'路径'}")
    print("-" * 110)
    for w in workers:
        task = w["current_task"] or "-"
        hb = (w["last_heartbeat"] or "-")[:19]
        print(f"{w['name']:<14} {w['status']:<8} {task:<20} {hb:<20} {w['version'][:16]:<16} {w['path']}")
    return 0


def cmd_health(args: argparse.Namespace) -> int:
    workers = _load_workers()
    if args.name:
        workers = [w for w in workers if w["name"] == args.name]
        if not workers:
            print(f"未找到 Worker: {args.name}")
            return 1

    all_workers = _load_workers()
    for w in workers:
        ok, msg = check_worker_health(w["name"], w["path"])
        w["status"] = "idle" if ok else "offline"
        w["last_check"] = datetime.now().isoformat()
        w["health_msg"] = msg
        mark = "✅" if ok else "❌"
        print(f"{mark} {w['name']:<14} {msg}")
        if ok:
            info(w["name"], "INIT", f"健康检测通过: {msg}")
        else:
            warn(w["name"], "INIT", f"健康检测失败: {msg}")
        for aw in all_workers:
            if aw["name"] == w["name"]:
                aw.update(w)
    _save_workers(all_workers)
    all_ok = all(w["status"] != "offline" for w in workers)
    return 0 if all_ok else 1


def cmd_heartbeat(args: argparse.Namespace) -> int:
    """Worker 汇报心跳。如果 offline → 恢复 idle。"""
    workers = _load_workers()
    w = _find_worker(workers, args.name)
    if not w:
        error(args.name, "HEARTBEAT", f"Worker 未注册: {args.name}")
        return 1
    old_status = w["status"]
    w["status"] = "idle"  # 心跳即证明存活
    w["last_heartbeat"] = datetime.now().isoformat()
    w["last_check"] = w["last_heartbeat"]
    _save_workers(workers)
    if old_status == "offline":
        info(args.name, "HEARTBEAT", f"离线恢复: {old_status} → idle")
    else:
        info(args.name, "HEARTBEAT", "心跳正常")
    print(json.dumps({"passed": True, "worker": args.name, "status": "idle"}))
    return 0


def cmd_reclaim(args: argparse.Namespace) -> int:
    """扫描心跳超时的 busy Worker。"""
    workers = _load_workers()
    timeout = args.timeout
    reclaimed = _reclaim_stale(workers, timeout)
    _save_workers(workers)
    if reclaimed:
        print(f"回收 {len(reclaimed)} 个超时 Worker:")
        for r in reclaimed:
            print(f"  ❌ {r['name']} — 释放 {r['task_id']} (project={r['project']})")
        info("reclaim", "HEARTBEAT", f"回收 {len(reclaimed)} 个 Worker: {[r['name'] for r in reclaimed]}")
    else:
        print("无超时 Worker")
    return 0


def cmd_claim(args: argparse.Namespace) -> int:
    workers = _load_workers()
    # 先检查该 Worker 是否超时
    _reclaim_stale(workers, HEARTBEAT_TIMEOUT)

    w = _find_worker(workers, args.name)
    if not w:
        error(args.name, "DO", f"Worker 未注册: {args.name}")
        return 1
    if w["status"] == "busy":
        error(args.name, "DO", f"Worker 已忙: current_task={w['current_task']}")
        print(json.dumps({"passed": False, "reason": "worker busy"}))
        return 1
    if w["status"] == "offline":
        error(args.name, "DO", "Worker 离线")
        print(json.dumps({"passed": False, "reason": "worker offline"}))
        return 1

    w["status"] = "busy"
    w["current_task"] = args.task_id
    w["current_project"] = args.project
    w["last_heartbeat"] = datetime.now().isoformat()
    _save_workers(workers)
    info(args.name, "DO", f"认领任务: {args.task_id} (project={args.project})")
    print(json.dumps({"passed": True, "worker": args.name, "task": args.task_id}))
    return 0


def cmd_release(args: argparse.Namespace) -> int:
    workers = _load_workers()
    w = _find_worker(workers, args.name)
    if not w:
        error(args.name, "DO", f"Worker 未注册: {args.name}")
        return 1
    w["status"] = "idle"
    w["current_task"] = None
    w["current_project"] = None
    w["last_heartbeat"] = None
    _save_workers(workers)
    info(args.name, "DO", f"释放任务: {args.task_id}")
    print(json.dumps({"passed": True, "worker": args.name}))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    workers = _load_workers()
    w = _find_worker(workers, args.name)
    if not w:
        print(f"未找到 Worker: {args.name}")
        return 1
    print(json.dumps(w, ensure_ascii=False, indent=2))
    return 0


def cmd_ping(args: argparse.Namespace) -> int:
    """发"你好"测试 Worker 连通性。"""
    workers = _load_workers()
    if args.name:
        w = _find_worker(workers, args.name)
        if not w:
            print(f"未找到 Worker: {args.name}")
            return 1
        targets = [w]
    else:
        targets = [w for w in workers if w["status"] != "offline"]
        if not targets:
            print("无可用 Worker")
            return 1

    all_ok = True
    for w in targets:
        runner_cls = _import_runner(w["name"])
        if not runner_cls:
            print(f"❌ {w['name']:<14} 无 Runner 适配")
            all_ok = False
            continue
        runner = runner_cls(w["path"])
        ok, reply = runner.ping()
        mark = "✅" if ok else "❌"
        reply_preview = (reply[:120] + "...") if len(reply) > 120 else reply
        print(f"{mark} {w['name']:<14} {reply_preview}")
        if not ok:
            all_ok = False
    return 0 if all_ok else 1


def cmd_models(args: argparse.Namespace) -> int:
    """列出 Worker 可用模型。"""
    workers = _load_workers()
    if args.name:
        w = _find_worker(workers, args.name)
        if not w:
            print(f"未找到 Worker: {args.name}")
            return 1
        targets = [w]
    else:
        targets = workers

    for w in targets:
        runner_cls = _import_runner(w["name"])
        if not runner_cls:
            print(f"❌ {w['name']:<14} 无 Runner 适配")
            continue
        runner = runner_cls(w["path"])
        models = runner.list_models()
        print(f"\n🔧 {w['name']} ({len(models)} 个模型):")
        for m in models:
            print(f"  {m}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Worker 管理器")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list")

    p_health = sub.add_parser("health")
    p_health.add_argument("name", nargs="?", default="")

    p_hb = sub.add_parser("heartbeat")
    p_hb.add_argument("name")

    p_reclaim = sub.add_parser("reclaim")
    p_reclaim.add_argument("--timeout", type=int, default=HEARTBEAT_TIMEOUT)

    p_claim = sub.add_parser("claim")
    p_claim.add_argument("project")
    p_claim.add_argument("task_id")
    p_claim.add_argument("name")

    p_release = sub.add_parser("release")
    p_release.add_argument("project")
    p_release.add_argument("task_id")
    p_release.add_argument("name")

    p_status = sub.add_parser("status")
    p_status.add_argument("name")

    p_ping = sub.add_parser("ping")
    p_ping.add_argument("name", nargs="?", default="", help="Worker 名称，空则 ping 全部")

    p_models = sub.add_parser("models")
    p_models.add_argument("name", nargs="?", default="", help="Worker 名称，空则全部列出")

    args = ap.parse_args()
    if args.cmd == "list":
        return cmd_list()
    elif args.cmd == "health":
        return cmd_health(args)
    elif args.cmd == "heartbeat":
        return cmd_heartbeat(args)
    elif args.cmd == "reclaim":
        return cmd_reclaim(args)
    elif args.cmd == "claim":
        return cmd_claim(args)
    elif args.cmd == "release":
        return cmd_release(args)
    elif args.cmd == "status":
        return cmd_status(args)
    elif args.cmd == "ping":
        return cmd_ping(args)
    elif args.cmd == "models":
        return cmd_models(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())