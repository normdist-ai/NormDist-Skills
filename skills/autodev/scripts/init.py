#!/usr/bin/env python3
"""AutoDev 初始化脚本。

职责:
  1. 建立数据目录 {HERMES_HOME}/.autodev/{logs,projects,workers}/
  2. 运行时扫描本机可用的 IDE 执行器
  3. 写入 config.json
  4. 初始化 workers.json (所有 Worker → idle)
  5. 写 INIT 日志
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

HERMES_HOME = Path(os.environ.get("HERMES_HOME", str(Path.home())))
ROOT = HERMES_HOME / ".autodev"
LOG_DIR = ROOT / "logs"
PROJECTS_DIR = ROOT / "projects"
CONFIG_PATH = ROOT / "config.json"
WORKER_STATE_PATH = ROOT / "workers.json"

SKILL_DIR = Path(__file__).resolve().parent.parent
VERSION = "0.2.1"

IDE_CANDIDATES: list[tuple[str, str]] = [
    ("opencode", "opencode"),
    ("pi-agent", "pi"),
    ("claude", "claude"),
]


def ensure_dirs() -> None:
    ROOT.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)


def detect_ide(name: str, exe: str) -> dict[str, Any] | None:
    path = shutil.which(exe)
    if not path:
        return None
    version = "unknown"
    try:
        r = subprocess.run(
            [path, "--version"],
            capture_output=True, text=True, timeout=5,
        )
        out = (r.stdout or r.stderr).strip().split("\n")[0]
        if out:
            version = out[:120]
    except Exception:
        pass
    return {"name": name, "executable": exe, "path": path, "version": version}


def scan_ides() -> list[dict[str, Any]]:
    return [r for name, exe in IDE_CANDIDATES if (r := detect_ide(name, exe))]


def load_existing_config() -> dict[str, Any]:
    if CONFIG_PATH.exists():
        try:
            return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def init_workers_json(ides: list[dict[str, Any]]) -> None:
    workers = []
    for ide in ides:
        workers.append({
            "name": ide["name"],
            "status": "idle",
            "current_task": None,
            "current_project": None,
            "last_heartbeat": None,
            "last_check": None,
            "health_msg": "",
        })
    data = {"workers": workers, "updated_at": datetime.now().isoformat()}
    WORKER_STATE_PATH.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )


def main(agent_name: str = "") -> None:
    ensure_dirs()
    from log import info  # noqa: WPS433

    info("autodev", "INIT", "开始初始化")

    old = load_existing_config()
    projects = old.get("projects", [])
    # 迁移旧格式 projects: str → dict
    new_projects = []
    for p in projects:
        if isinstance(p, str):
            new_projects.append({"name": p, "path": str(Path.home() / "projects" / p)})
        elif isinstance(p, dict) and "path" not in p:
            p["path"] = str(Path.home() / "projects" / p["name"])
            new_projects.append(p)
        else:
            new_projects.append(p)
    projects = new_projects

    ides = scan_ides()
    info("autodev", "INIT", f"发现 {len(ides)} 个 IDE 执行器")
    for ide in ides:
        info("autodev", "INIT", f"  IDE: {ide['name']} @ {ide['path']} ({ide['version']})")

    config = {
        "version": VERSION,
        "ide_list": ides,
        "projects": projects,
        "active_project": old.get("active_project"),
        # 报告人员名（张老师 2026-08-30 定则）：每个执行本技能的代理在初始化时填自己的名字。
        # 运行时 monitor.py 只读此字段，不解析 SOUL.md（零 token）。
        # 优先级：--agent-name 显式传入 > 已有 config 值 > 空（需人工填写）
        "agent_name": old.get("agent_name") or "",
    }
    if agent_name:
        config["agent_name"] = agent_name
        info("autodev", "INIT", f"agent_name 已设置: {agent_name}")
    elif not config["agent_name"]:
        info("autodev", "INIT",
             f"⚠️ agent_name 未设置：请由当前执行代理填入自己的名字。"
             f"用法: {Path(__file__).name} --agent-name <你的名字>，"
             f"或直接编辑 {CONFIG_PATH}")
    CONFIG_PATH.write_text(
        json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    info("autodev", "INIT", f"config.json 已写入: {CONFIG_PATH}")

    # 为每个项目创建 .autodev 软链接
    for p in projects:
        p_name = p.get("name", "")
        p_path = p.get("path", "")
        if not p_name or not p_path:
            continue
        symlink = Path(p_path) / ".autodev"
        target = ROOT / "projects" / p_name
        target.mkdir(parents=True, exist_ok=True)
        if symlink.is_symlink() or symlink.exists():
            symlink.unlink()
        symlink.symlink_to(target)
        info("autodev", "INIT", f"  软链接: {symlink} → {target}")

    init_workers_json(ides)
    info("autodev", "INIT", f"workers.json 已初始化 ({len(ides)} workers)")

    info("autodev", "INIT", "初始化完成")


if __name__ == "__main__":
    _parser = argparse.ArgumentParser(description="AutoDev 初始化")
    _parser.add_argument("--agent-name", dest="agent_name", default="",
                         help="当前执行代理的名字（填入 config.json agent_name，供监控报告署名）")
    main(_parser.parse_args().agent_name)