#!/usr/bin/env python3
"""deploy.py — 任务验收通过后的自动重启部署（2026-08-28 张老师要求）.

背景: .61 上的 fallback 服务是调试服务器。每个任务验收通过后必须重启,
让改动立即生效——"commit ≠ 生效"（铁律 15）在调试服务器上的制度化。

本脚本是 dispatch.py 验收通过钩子的组成部分（pipeline 步骤, 非提示词）:
    verify 通过 → deploy.py restart → 健康检查 → 新版本号回写验收日志

用法:
    deploy.py restart --project fallback [--wait 30]
    deploy.py status --project fallback

退出码: 0=重启且健康检查通过; 1=失败（任务标记 failed, 不静默吞掉）
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

# 复用 autodev 日志
sys.path.insert(0, str(Path(__file__).parent))
from log import info, warn, error  # noqa: E402

CONFIG_PATH = Path.home() / ".hermes" / ".autodev" / "config.json"

# 各项目的服务定义（调试服务器清单）
# service: 远端 uvicorn 服务名; host: 运行主机; port: 健康检查端口; health: 健康端点
SERVICES = {
    "fallback": {
        "host": "10.28.9.61",
        "user": "tony",
        "workdir": "/home/tony/projects/fallback",
        "start": "cd /home/tony/projects/fallback && "
                 "(setsid nohup python3 -m uvicorn app.main:app "
                 "--host 0.0.0.0 --port 3003 > /tmp/fallback61.log 2>&1 < /dev/null &)",
        "port": 3003,
        "health": "/api/health",
        "version_key": "version",
    },
}


def _ssh_run(host: str, user: str, cmd: str, timeout: int = 60) -> tuple[int, str]:
    """SSH 执行远程命令（已配免密 key）。"""
    full = ["ssh", "-o", "StrictHostKeyChecking=no", "-o", "ConnectTimeout=10",
            f"{user}@{host}", cmd]
    try:
        r = subprocess.run(full, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout + r.stderr).strip()
    except subprocess.TimeoutExpired:
        return 124, "SSH 超时"


def restart(project: str, wait: int = 30) -> int:
    """重启项目调试服务并做健康检查。"""
    if project not in SERVICES:
        info(project, "DEPLOY", f"项目无服务定义, 跳过重启（非 web 服务项目）")
        return 0

    svc = SERVICES[project]
    host, user = svc["host"], svc["user"]

    # 1. 杀旧进程（bracket 技巧防自杀）
    rc, out = _ssh_run(host, user, "pkill -9 -f '[u]vicorn app.main'; sleep 1; "
                                   "pgrep -f '[u]vicorn app.main' | wc -l")
    if rc != 0:
        warn(project, "DEPLOY", f"pkill 返回 {rc}（可能本就没进程在跑）: {out[:120]}")

    # 2. 启动新进程（setsid 脱离会话, 避免 SSH 断开连带死亡）
    rc, out = _ssh_run(host, user, svc["start"], timeout=30)
    if rc != 0:
        error(project, "DEPLOY", f"启动失败 rc={rc}: {out[:200]}")
        return 1
    info(project, "DEPLOY", "启动命令已下发, 等待健康检查...")

    # 3. 健康检查轮询（版本号必须能取到）
    deadline = time.time() + wait
    version = ""
    last_err = ""
    while time.time() < deadline:
        rc, out = _ssh_run(
            host, user,
            f"curl -s --max-time 5 http://localhost:{svc['port']}{svc['health']}",
            timeout=15,
        )
        if rc == 0 and out.strip().startswith("{"):
            try:
                data = json.loads(out)
                version = str(data.get(svc["version_key"], ""))
                if version:
                    break
            except json.JSONDecodeError:
                pass
        last_err = out[:120]
        time.sleep(3)

    if not version:
        error(project, "DEPLOY", f"健康检查失败（{wait}s 内未就绪）: {last_err}")
        return 1

    # 4. 比对部署版本 vs 仓库版本（About 页必须与部署一致）
    repo_path = _get_repo(project)
    repo_ver = ""
    if repo_path:
        remote_out = _ssh_run(host, user, f"cat {svc['workdir']}/VERSION 2>/dev/null")[1]
        repo_ver = remote_out.strip()

    info(project, "DEPLOY", f"✅ 服务已重启: 版本 {version}"
         + (f"（仓库 VERSION={repo_ver}{' ⚠️不一致' if repo_ver and repo_ver != version else ', 一致'}）" if repo_ver else ""))
    return 0


def status(project: str) -> int:
    """查询服务状态。"""
    if project not in SERVICES:
        print(json.dumps({"project": project, "managed": False}))
        return 0
    svc = SERVICES[project]
    rc, out = _ssh_run(host := svc["host"], svc["user"],
                       f"curl -s --max-time 5 http://localhost:{svc['port']}{svc['health']}")
    alive = rc == 0 and out.strip().startswith("{")
    print(json.dumps({
        "project": project, "host": svc["host"], "port": svc["port"],
        "alive": alive, "health": json.loads(out) if alive else out[:200],
    }, ensure_ascii=False, indent=2))
    return 0 if alive else 1


def _get_repo(project: str) -> str:
    if not CONFIG_PATH.exists():
        return ""
    try:
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-6" if False else "utf-8"))
        for p in cfg.get("projects", []):
            if isinstance(p, dict) and p.get("name") == project:
                return p.get("path", "")
    except Exception:
        pass
    return ""


def main() -> int:
    ap = argparse.ArgumentParser(description="任务验收通过后的自动重启部署")
    ap.add_argument("cmd", choices=["restart", "status"])
    ap.add_argument("--project", required=True)
    ap.add_argument("--wait", type=int, default=30, help="健康检查最长等待秒数")
    args = ap.parse_args()
    if args.cmd == "restart":
        return restart(args.project, args.wait)
    return status(args.project)


if __name__ == "__main__":
    sys.exit(main())
