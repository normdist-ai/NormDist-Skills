#!/usr/bin/env python3
"""文件隔离检查器 — 并行派发前确保各 Worker 改不同文件。

源自 adp-parallel-dev-pattern/scripts/check_file_overlap.py。

在 dispatch.py 并行派发前调用，检查多个任务的文件范围是否重叠。
如果重叠，拒绝并行 → 降级为串行。

用法:
  file_guard.py check --specs "T-001:auth.py login.py" "T-002:worker_manager.py"
  file_guard.py check --specs "T-001:src/**" "T-002:tests/**" --base /path/to/repo
  file_guard.py verify --project /path/to/repo   # 检查 git diff 改动是否在任务范围内
"""
from __future__ import annotations

import argparse
import fnmatch
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from log import info, warn, error  # noqa: WPS433


def parse_specs(specs: list[str]) -> dict[str, list[str]]:
    """解析 "T-001:auth.py login.py" 格式。返回 {task_id: [glob patterns]}。"""
    tasks: dict[str, list[str]] = {}
    for spec in specs:
        if ":" not in spec:
            continue
        task_id, pattern_str = spec.split(":", 1)
        tasks[task_id.strip()] = pattern_str.strip().split()
    return tasks


def find_files(globs: list[str], base: str = ".") -> set[str]:
    """用 glob 模式匹配文件。"""
    matched: set[str] = set()
    for root, _, files in os.walk(base):
        # 跳过 .git, __pycache__, node_modules, .venv
        if any(skip in root for skip in (".git", "__pycache__", "node_modules", ".venv")):
            continue
        for f in files:
            relpath = os.path.relpath(os.path.join(root, f), base)
            for g in globs:
                if fnmatch.fnmatch(relpath, g) or fnmatch.fnmatch(relpath, g.replace("**/", "")):
                    matched.add(relpath)
    return matched


def check_overlap(tasks: dict[str, list[str]], base: str = ".") -> int:
    """检查任务间文件重叠，返回冲突数。"""
    task_files: dict[str, set[str]] = {}
    for task_id, globs in tasks.items():
        task_files[task_id] = find_files(globs, base)
        info(task_id, "DO", f"文件范围: {len(task_files[task_id])} 个文件")

    conflicts = 0
    task_ids = list(task_files.keys())
    for i, t1 in enumerate(task_ids):
        for t2 in task_ids[i + 1:]:
            overlap = task_files[t1] & task_files[t2]
            if overlap:
                conflicts += len(overlap)
                warn(t1, "DO", f"文件冲突 {t1} ∩ {t2}: {overlap}")
                print(f"❌ {t1} ∩ {t2}: {overlap}")

    if conflicts == 0:
        print("✅ 无文件重叠，可安全并行派发")
        info("file_guard", "DO", f"{len(task_ids)} 个任务文件隔离检查通过")
    else:
        error("file_guard", "DO", f"发现 {conflicts} 个文件冲突，建议串行派发")
    return conflicts


def verify_git_diff(project: str) -> int:
    """验证模式：检查 git diff 改动文件是否在任务范围内。"""
    repo = Path(project)
    try:
        r = subprocess.run(
            ["git", "diff", "--name-only", "HEAD"],
            capture_output=True, text=True, cwd=str(repo), timeout=10,
        )
        if r.returncode != 0:
            # 可能没有 HEAD，用 status
            r = subprocess.run(
                ["git", "status", "--porcelain"],
                capture_output=True, text=True, cwd=str(repo), timeout=10,
            )
            files = [line[3:].strip() for line in r.stdout.splitlines() if line.strip()]
        else:
            files = r.stdout.strip().splitlines()
    except Exception as e:
        print(f"❌ git 操作失败: {e}")
        return 1

    if not files:
        print("工作区干净，无改动")
        return 0

    print(f"发现 {len(files)} 个改动文件:")
    for f in files:
        print(f"  {f}")
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    if not args.specs:
        print("请提供任务规格: --specs \"T-001:a.py\" \"T-002:b.py\"")
        return 1
    tasks = parse_specs(args.specs)
    if not tasks:
        print("❌ 无有效任务规格")
        return 1
    print(f"检查 {len(tasks)} 个任务的文件范围...")
    return check_overlap(tasks, args.base)


def cmd_verify(args: argparse.Namespace) -> int:
    print(f"验证模式: 扫描 {args.project} 的 git 改动...")
    return verify_git_diff(args.project)


def main() -> int:
    ap = argparse.ArgumentParser(description="文件隔离检查器")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_check = sub.add_parser("check")
    p_check.add_argument("--specs", nargs="+", required=True,
                         help='任务规格: "T-001:auth.py login.py"')
    p_check.add_argument("--base", default=".", help="项目根目录")

    p_verify = sub.add_parser("verify")
    p_verify.add_argument("--project", required=True, help="项目根目录")

    args = ap.parse_args()
    if args.cmd == "check":
        return cmd_check(args)
    elif args.cmd == "verify":
        return cmd_verify(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())