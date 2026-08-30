#!/usr/bin/env python3
"""版本管理脚本 — SemVer + CHANGELOG.md 统一管理。

用法:
  version_manager.py init <repo>                     # 初始化 VERSION + CHANGELOG.md
  version_manager.py bump <repo> patch|minor|major    # 升版本号
  version_manager.py current <repo>                   # 查看当前版本
  version_manager.py log <repo> <type> <msg>          # 追加 CHANGELOG 条目
                                                      #   type: add|fix|opt
  version_manager.py release <repo>                   # bump patch + 聚合未记录变更

规则:
  - VERSION 文件是权威版本号来源
  - 兼容性变更 → major, 功能 add/remove → minor, 修bug/优化 → patch
  - CHANGELOG.md 格式: ## [x.y.z] - YYYY-MM-DD
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from log import info, warn, error  # noqa: WPS433


def _zero_version() -> str:
    return "0.1.0"


def _parse(version: str) -> tuple[int, int, int]:
    parts = version.strip().split(".")
    if len(parts) != 3:
        return 0, 1, 0
    try:
        return int(parts[0]), int(parts[1]), int(parts[2])
    except ValueError:
        return 0, 1, 0


def _bump(version: str, level: str) -> str:
    major, minor, patch = _parse(version)
    if level == "major":
        major += 1
        minor = 0
        patch = 0
    elif level == "minor":
        minor += 1
        patch = 0
    elif level == "patch":
        patch += 1
    else:
        raise ValueError(f"未知 level: {level} (可选: patch|minor|major)")
    return f"{major}.{minor}.{patch}"


def _version_file(repo: Path) -> Path:
    return repo / "VERSION"


def _changelog_file(repo: Path) -> Path:
    return repo / "CHANGELOG.md"


def init_repo(repo: Path) -> int:
    vf = _version_file(repo)
    cf = _changelog_file(repo)
    if not vf.exists():
        vf.write_text(_zero_version() + "\n", encoding="utf-8")
        info("version", "INIT", f"VERSION 文件已创建: {vf}")
    else:
        info("version", "INIT", f"VERSION 已存在: {vf.read_text().strip()}")
    if not cf.exists():
        header = "# Changelog\n\nAll notable changes to this project will be documented in this file.\n\n"
        cf.write_text(header, encoding="utf-8")
        info("version", "INIT", f"CHANGELOG.md 已创建: {cf}")
    else:
        info("version", "INIT", f"CHANGELOG.md 已存在: {cf}")
    return 0


def current_version(repo: Path) -> str:
    vf = _version_file(repo)
    if not vf.exists():
        return _zero_version()
    return vf.read_text(encoding="utf-8").strip()


def bump_version(repo: Path, level: str) -> int:
    old = current_version(repo)
    new = _bump(old, level)
    _version_file(repo).write_text(new + "\n", encoding="utf-8")
    info("version", "INIT", f"版本号: {old} → {new} ({level})")
    print(new)
    return 0


def append_log(repo: Path, log_type: str, msg: str) -> int:
    """追加一条变更日志到 CHANGELOG.md 的 Unreleased 段。

    log_type: add → ### 新增, fix → ### 修复, opt → ### 优化
    """
    cf = _changelog_file(repo)
    type_map = {"add": "新增", "fix": "修复", "opt": "优化"}
    section = type_map.get(log_type, "优化")
    prefix = type_map.get(log_type, "优化")

    content = cf.read_text(encoding="utf-8") if cf.exists() else "# Changelog\n\n"

    # 查找或创建 ## [Unreleased] 段
    unreleased_marker = "## [Unreleased]"
    entry_line = f"- {msg}"

    if unreleased_marker not in content:
        # 在 header 后插入 Unreleased 段
        lines = content.split("\n")
        insert_at = 0
        for i, line in enumerate(lines):
            if line.startswith("## ["):
                insert_at = i
                break
            insert_at = i + 1
        unreleased_block = f"\n{unreleased_marker}\n\n### {section}\n{entry_line}\n"
        lines.insert(insert_at, unreleased_block)
        content = "\n".join(lines)
    else:
        # 在 Unreleased 段中查找或创建对应小节
        lines = content.split("\n")
        unreleased_idx = None
        section_idx = None
        next_section_idx = None

        for i, line in enumerate(lines):
            if line.strip() == unreleased_marker:
                unreleased_idx = i
            elif unreleased_idx is not None and line.strip() == f"### {prefix}":
                section_idx = i
                break
            elif unreleased_idx is not None and line.startswith("### ") and section_idx is None:
                # 遇到其他小节，记下位置
                if next_section_idx is None:
                    next_section_idx = i
            elif unreleased_idx is not None and line.startswith("## [") and not line.startswith("## [Unreleased]"):
                # 遇到下一个版本段
                if next_section_idx is None:
                    next_section_idx = i
                break

        if section_idx is not None:
            # 在已有小节末尾追加
            insert_at = section_idx + 1
            while insert_at < len(lines) and lines[insert_at].startswith("- "):
                insert_at += 1
            lines.insert(insert_at, entry_line)
        else:
            # 在 Unreleased 段下创建新小节
            insert_at = (next_section_idx or (unreleased_idx + 1)) if next_section_idx else (unreleased_idx + 1)
            if next_section_idx:
                lines.insert(insert_at, f"\n### {prefix}\n{entry_line}\n")
            else:
                lines.insert(insert_at + 1, f"\n### {prefix}\n{entry_line}\n")
        content = "\n".join(lines)

    cf.write_text(content, encoding="utf-8")
    info("version", "INIT", f"CHANGELOG 追加: [{prefix}] {msg}")
    return 0


def release(repo: Path) -> int:
    """bump patch + 将 Unreleased 段转为正式版本段。"""
    old = current_version(repo)
    new = _bump(old, "patch")
    cf = _changelog_file(repo)

    if cf.exists():
        content = cf.read_text(encoding="utf-8")
        today = datetime.now().strftime("%Y-%m-%d")
        content = content.replace("## [Unreleased]", f"## [{new}] - {today}")
        cf.write_text(content, encoding="utf-8")

    _version_file(repo).write_text(new + "\n", encoding="utf-8")
    info("version", "INIT", f"release: {old} → {new}")
    print(new)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="版本管理")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init")
    p_init.add_argument("repo", help="项目根目录")

    p_bump = sub.add_parser("bump")
    p_bump.add_argument("repo")
    p_bump.add_argument("level", choices=["patch", "minor", "major"])

    p_current = sub.add_parser("current")
    p_current.add_argument("repo")

    p_log = sub.add_parser("log")
    p_log.add_argument("repo")
    p_log.add_argument("type", choices=["add", "fix", "opt"])
    p_log.add_argument("msg")

    p_release = sub.add_parser("release")
    p_release.add_argument("repo")

    args = ap.parse_args()
    repo = Path(args.repo)

    if args.cmd == "init":
        return init_repo(repo)
    elif args.cmd == "bump":
        return bump_version(repo, args.level)
    elif args.cmd == "current":
        print(current_version(repo))
        return 0
    elif args.cmd == "log":
        return append_log(repo, args.type, args.msg)
    elif args.cmd == "release":
        return release(repo)
    return 1


if __name__ == "__main__":
    sys.exit(main())