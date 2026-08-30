#!/usr/bin/env python3
"""AutoDev 项目文件初始化脚本。

职责:
  1. 在 {project_path} 下 git init（幂等）
  2. 写入 .gitignore
  3. 写入初始 README.md（占位）
  4. 确保 .autodev 软链接存在（指向 {HERMES_HOME}/.autodev/projects/{name}/）
  5. 写 INIT 日志

用法:
  python3 scripts/project_init.py --project iq-test --path /home/tony/projects/iq-test [--register]

--register: 同时将项目注册到 config.json（可选，也可单独 register.py 完成）
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
from datetime import datetime
from pathlib import Path

HERMES_HOME = Path(os.environ.get("HERMES_HOME", str(Path.home())))
AUTODEV_ROOT = HERMES_HOME / ".autodev"
PROJECTS_DIR = AUTODEV_ROOT / "projects"
CONFIG_PATH = AUTODEV_ROOT / "config.json"

DEFAULT_GITIGNORE = """__pycache__/
*.pyc
*.pyo
.env
.env.*
*.db
*.sqlite3
*.sqlite
node_modules/
.venv/
venv/
.DS_Store
.idea/
.vscode/
*.log
pytest_cache/
.pytest_cache/
hatch_build/
data/*.db
data/*.sqlite3
"""

# opencode AGENTS.md 路径（IDE 编码行为准则，复制到项目根目录）
AGENTS_TEMPLATE = Path("/home/tony/.config/opencode/AGENTS.md")

DEFAULT_README = """# {name}

待开发。
"""


def load_config() -> dict:
    if CONFIG_PATH.exists():
        try:
            return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def ensure_project_dir(name: str) -> Path:
    """确保 autodev 项目数据目录存在"""
    target = PROJECTS_DIR / name
    for sub in ["requirements", "tasks", "specs", "logs", "optimizations"]:
        (target / sub).mkdir(parents=True, exist_ok=True)
    return target


def ensure_symlink(repo_path: Path, name: str) -> None:
    """确保 .autodev 软链接存在"""
    target = PROJECTS_DIR / name
    symlink = repo_path / ".autodev"
    if symlink.is_symlink() or symlink.exists():
        symlink.unlink()
    symlink.symlink_to(str(target))
    print(f"  symlink: {symlink} → {target}")


def ensure_agents_md(repo_path: Path) -> None:
    """复制 opencode AGENTS.md 到项目根目录（如模板存在且项目没有）"""
    target = repo_path / "AGENTS.md"
    if target.exists():
        print("  file: AGENTS.md already exists, skipping")
        return
    if not AGENTS_TEMPLATE.exists():
        print(f"  file: AGENTS.md template not found at {AGENTS_TEMPLATE}, skipping")
        return
    target.write_text(AGENTS_TEMPLATE.read_text(encoding="utf-8"), encoding="utf-8")
    print(f"  file: AGENTS.md copied from {AGENTS_TEMPLATE}")


def git_init(repo_path: Path) -> None:
    """git init（幂等）+ 写 .gitignore + 初始 commit"""
    if (repo_path / ".git").exists():
        print("  git: already initialized, skipping init")
    else:
        subprocess.run(["git", "init"], cwd=str(repo_path), capture_output=True, check=True)
        print("  git: initialized")

    gitignore_path = repo_path / ".gitignore"
    gitignore_path.write_text(DEFAULT_GITIGNORE, encoding="utf-8")
    print(f"  git: .gitignore ({len(DEFAULT_GITIGNORE)} bytes)")

    readme_path = repo_path / "README.md"
    if not readme_path.exists():
        readme_path.write_text(DEFAULT_README, encoding="utf-8")
        print("  file: README.md (placeholder)")

    # 复制 AGENTS.md
    ensure_agents_md(repo_path)

    # 提交（如有变更）
    subprocess.run(["git", "add", "-A"], cwd=str(repo_path), capture_output=True)
    r = subprocess.run(["git", "status", "--porcelain"], cwd=str(repo_path), capture_output=True, text=True)
    if r.stdout.strip():
        subprocess.run(
            ["git", "commit", "-m", "init: project scaffold"],
            cwd=str(repo_path), capture_output=True, check=False,
        )
        print("  git: initial commit created")
    else:
        print("  git: no changes, skipping commit")


def register_project(config: dict, name: str, path: str) -> bool:
    """将项目注册到 config.json（幂等）"""
    projects = config.get("projects", [])
    for p in projects:
        if isinstance(p, dict) and p.get("name") == name:
            p["path"] = path
            print(f"  config: {name} already registered, path updated to {path}")
            return False
    projects.append({"name": name, "path": path})
    config["projects"] = projects
    config["active_project"] = name
    CONFIG_PATH.write_text(
        json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"  config: registered {name} → {path}")
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="AutoDev 项目文件初始化")
    parser.add_argument("--project", required=True, help="项目名称")
    parser.add_argument("--path", required=True, help="项目物理路径")
    parser.add_argument("--register", action="store_true", help="注册到 config.json")
    args = parser.parse_args()

    name = args.project
    repo_path = Path(args.path)

    print(f"=== AutoDev 项目初始化: {name} ===")

    # 1. 创建项目物理目录
    repo_path.mkdir(parents=True, exist_ok=True)
    print(f"  dir: {repo_path}")

    # 2. 确保 autodev 项目数据目录 + 软链接
    ensure_project_dir(name)
    ensure_symlink(repo_path, name)

    # 3. git init + .gitignore + README
    git_init(repo_path)

    # 4. 可选注册
    if args.register:
        config = load_config()
        register_project(config, name, args.path)

    print(f"=== 初始化完成: {name} ===")


if __name__ == "__main__":
    main()