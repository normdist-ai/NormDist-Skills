"""config.py — autodev config.json 的唯一读写入口 + 活跃项目唯一定义点（张老师 2026-08-30）。

根因（2026-08-30 22:04 张老师指出矛盾）：
  全技能 17 个脚本各自 json.loads(config.json)、25 个脚本各自解析 projects 列表；
  活跃项目默认值散落在 4 处（monitor.py p_hk/p_lockstat 默认 "autodev"、
  pipeline.py 默认 "fallback"、dispatch.py 默认 ""），活跃项目切换后这些
  硬编码默认值仍指向旧项目，产生"config.json 是 normdist-skills、监控却报
  fallback"的矛盾。

收口原则：
  1. config.json 的读写只走本模块 —— 不允许脚本直接 open/json.loads 该文件。
  2. "当前活跃项目"只在本模块定义一次 —— resolve_project() 是唯一入口。
  3. HERMES_HOME 用官方环境变量解析（张老师 2026-08-30：不同 OS/安装方式路径
     不同，不得硬编码 ~/.hermes）。

用法：
    import config as cfg
    project = cfg.resolve_project(args.project)   # CLI 值 > active_project > 兜底
    cfg.set_active_project("normdist-skills")     # 唯一写入口
    repo = cfg.project_path("normdist-skills")    # 项目仓库绝对路径
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

# ── HERMES_HOME 解析：官方环境变量 → hermes CLI 推导 → 默认 ~/.hermes ──────────
def hermes_home() -> Path:
    """官方定义（hermes-agent 文档）：HERMES_HOME 环境变量定位全部状态。

    未设置时用 hermes CLI 推导（hermes config path → {HERMES_HOME}/config.yaml）；
    CLI 也不可用时兜底 ~/.hermes。绝不把跨平台路径写死在调用方。
    """
    env = os.environ.get("HERMES_HOME")
    if env:
        return Path(env)
    try:
        import subprocess
        r = subprocess.run(["hermes", "config", "path"], capture_output=True,
                           text=True, timeout=10)
        p = r.stdout.strip()
        if p and r.returncode == 0:
            return Path(p).parent
    except (FileNotFoundError, OSError):
        pass
    return Path(os.path.expanduser("~/.hermes"))


HERMES_HOME = hermes_home()
AUTODEV_DIR = HERMES_HOME / ".autodev"
CONFIG_PATH = AUTODEV_DIR / "config.json"
PROJECTS_DIR = AUTODEV_DIR / "projects"

# active_project 未配置时的兜底名 —— 全技能唯一允许的字面量项目默认值
FALLBACK_PROJECT = "autodev"


# ── 基础读写 ─────────────────────────────────────────────────────────────────
def load() -> dict:
    """读整个 config.json；不存在/损坏返回 {}。"""
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save(cfg: dict) -> None:
    """整体写回 config.json（原子写：先写 .tmp 再 replace）。"""
    AUTODEV_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    tmp.replace(CONFIG_PATH)


def get(key: str, default: Any = None) -> Any:
    """读单个字段。"""
    return load().get(key, default)


def set_field(key: str, value: Any) -> None:
    """写单个字段（读-改-写）。"""
    cfg = load()
    cfg[key] = value
    save(cfg)


# ── 活跃项目（唯一参数定义点）────────────────────────────────────────────────
def active_project() -> str | None:
    """当前活跃项目名（config.json 的 active_project）。未配置返回 None。"""
    return get("active_project") or None


def resolve_project(cli_project: str | None = None) -> str:
    """解析项目名，优先级：CLI 显式值 > active_project > 兜底 FALLBACK_PROJECT。

    所有 CLI 脚本应使用：
        project = cfg.resolve_project(args.project)
    """
    if cli_project:
        return cli_project
    return active_project() or FALLBACK_PROJECT


def set_active_project(name: str) -> None:
    """切换活跃项目（唯一写入口；project_init 等也应走这里）。"""
    set_field("active_project", name)


def agent_name() -> str:
    """报告人员名：只读 config.json 的 agent_name，不解析 SOUL.md（零 token）。"""
    return (get("agent_name") or "").strip() or "Hermes Agent"


# ── 项目目录 / 仓库路径 ─────────────────────────────────────────────────────
def project_dirs() -> list[str]:
    """projects 列表中所有项目名。"""
    return [str(p.get("name")) for p in load().get("projects", [])
            if isinstance(p, dict) and p.get("name")]


def project_path(name: str) -> str | None:
    """项目的仓库绝对路径（config.json projects[].path）。"""
    for p in load().get("projects", []):
        if isinstance(p, dict) and p.get("name") == name:
            return p.get("path")
    return None


def meta_dir(name: str) -> Path:
    """项目的 autodev 元数据目录（~/.hermes/.autodev/projects/<name>）。"""
    return PROJECTS_DIR / name


def card_dir(name: str) -> Path:
    """项目的任务卡目录。"""
    return PROJECTS_DIR / name / "tasks"


def add_project(name: str, path: str, **extra: Any) -> bool:
    """注册新项目；已存在则更新 path，返回 True=新增 / False=已存在。"""
    cfg = load()
    projects = cfg.get("projects", [])
    for p in projects:
        if isinstance(p, dict) and p.get("name") == name:
            p["path"] = path
            p.update(extra)
            save(cfg)
            return False
    entry: dict[str, Any] = {"name": name, "path": path}
    entry.update(extra)
    projects.append(entry)
    save(cfg)
    return True


# ── CLI 自测 ─────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    print(f"HERMES_HOME   = {HERMES_HOME}")
    print(f"CONFIG_PATH   = {CONFIG_PATH}  exists={CONFIG_PATH.exists()}")
    print(f"active        = {active_project()}")
    print(f"resolve(None) = {resolve_project(None)}")
    print(f"projects      = {project_dirs()}")
    print(f"agent_name    = {agent_name()}")
    act = active_project()
    if act:
        print(f"repo path     = {project_path(act)}")
