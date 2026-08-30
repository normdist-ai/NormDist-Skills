#!/usr/bin/env python3
"""sync-all.py — 一键同步 NormDist-Skills 到三端远端（Gitea / GitHub / Gitee）。

用法:
    python3 sync-all.py [--push] [--skill <name>] [--src <path>]

无参数=只检查三端 HEAD 是否与本地一致；--push 推送本地到三端。
"""
import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent.parent  # 仓库根目录（sync-all.py 在 scripts/ 下）
REMOTES = ["origin", "github", "gitee"]

# 技能安装源目录：Hermes 本地技能库（自建技能在 normdist/ 下）
# 官方定义：HERMES_HOME 环境变量 → hermes CLI 推导 → 默认 ~/.hermes。绝不硬编码跨平台路径。
def resolve_hermes_home() -> Path:
    env = os.environ.get("HERMES_HOME")
    if env:
        return Path(env)
    try:
        # hermes config path 返回 {HERMES_HOME}/config.yaml，取父目录
        r = subprocess.run(["hermes", "config", "path"], capture_output=True,
                           text=True, timeout=15)
        p = r.stdout.strip()
        if p and r.returncode == 0:
            return Path(p).parent
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    return Path(os.path.expanduser("~/.hermes"))


def hermes_skills_dir() -> Path:
    return resolve_hermes_home() / "skills" / "normdist"

# 复制技能时排除的项（运行时状态 / 缓存 / 备份 / VCS）
RSYNC_EXCLUDE = [
    "__pycache__", ".git", ".pytest_cache", ".mypy_cache", ".autodev",
    "*.pyc", "*.pyo", "*.bak*", "data/", "activity/",
    ".DS_Store", "*.log", "*.tmp",
]


def git(*args: str, check: bool = True) -> str:
    """执行 git 命令，返回 stdout。"""
    r = subprocess.run(["git", *args], cwd=REPO_DIR,
                       capture_output=True, text=True)
    if check and r.returncode != 0:
        sys.exit(f"git {' '.join(args)} 失败:\n{r.stderr}")
    return r.stdout.strip()


def local_head() -> str:
    return git("rev-parse", "HEAD")


def remote_head(remote: str, branch: str = "main") -> str | None:
    """取远端 HEAD；fetch 失败返回 None（网络不可达，非硬错误）。"""
    subprocess.run(["git", "fetch", remote, branch], cwd=REPO_DIR,
                   capture_output=True, text=True)
    try:
        return git("rev-parse", f"{remote}/{branch}")
    except SystemExit:
        return None


def check() -> int:
    """检查本地与三端远端 HEAD 是否一致。"""
    lh = local_head()
    print(f"本地 HEAD: {lh[:12]}")
    all_ok = True
    for r in REMOTES:
        rh = remote_head(r)
        if rh is None:
            print(f"  {r:6s} ???? fetch 失败（网络不可达）")
        elif rh == lh:
            print(f"  {r:6s} {rh[:12]}  一致 ✓")
        else:
            print(f"  {r:6s} {rh[:12]}  不一致 ✗")
            all_ok = False
    return 0 if all_ok else 1


def push() -> int:
    """推送本地 main 到三端远端。

    注意：git push 的输出走 stderr，不能靠 stdout 判成功；以 returncode 为准。
    """
    if git("status", "--porcelain"):
        sys.exit("工作区有未提交改动，先 git commit 再 push")
    failed = []
    for r in REMOTES:
        print(f"推送 -> {r} ...", flush=True)
        p = subprocess.run(["git", "push", r, "main"], cwd=REPO_DIR,
                           capture_output=True, text=True)
        ok = p.returncode == 0
        print(f"  {'✓' if ok else '✗ ' + p.stderr.strip()[:200]}")
        if not ok:
            failed.append(r)
    if failed:
        sys.exit(f"推送失败: {', '.join(failed)}")
    print("三端同步完成 ✓")
    return 0


def add_skill(name: str, src: Path) -> int:
    """从本地技能库复制一个技能到 skills/ 目录。"""
    skill_src = src / name
    if not skill_src.is_dir():
        sys.exit(f"技能源不存在: {skill_src}")
    dest = REPO_DIR / "skills" / name
    args = ["rsync", "-a"] + [f"--exclude={e}" for e in RSYNC_EXCLUDE] + [
        f"{skill_src}/", f"{dest}/",
    ]
    subprocess.run(args, check=True)
    n = len(list(dest.rglob("*")))
    print(f"已复制 {name} -> {dest}（{n} 项）")
    print(f"提交: git add skills/{name} && git commit -m 'feat: add {name} skill'")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="NormDist-Skills 三端同步")
    ap.add_argument("--push", action="store_true", help="推送本地到三端")
    ap.add_argument("--skill", help="复制指定技能到 skills/ 目录")
    ap.add_argument("--src", default=str(hermes_skills_dir()),
                    help="技能源目录（默认从 HERMES_HOME 推导）")
    args = ap.parse_args()

    if args.skill:
        return add_skill(args.skill, Path(os.path.expanduser(args.src)))
    if args.push:
        return push()
    return check()


if __name__ == "__main__":
    sys.exit(main())
