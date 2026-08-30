#!/usr/bin/env python3
"""双远端 git 推送脚本 (A 阶段) + CI 推前验证 + 自我优化回流。

用法:
  push.py --project myapp --repo /path/to/repo              # 普通推送
  push.py --project myapp --repo /path/to/repo --ci         # CI 推前验证
  push.py --project myapp --repo /path/to/repo --ci --task-id T-001

CI 模式流程:
  git commit → verify.py 流程验证 → 全部通过 → 推远端
                                   → 失败 → git reset --hard deploy-stable ← 自动回滚

自我优化回流:
  推远端成功 → 写 optimization context 到 {project}/optimizations/
  → 供小美心跳时读取并触发 skill-master → 优化产物回流到 Step0
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from log import info, warn, error  # noqa: WPS433
from notify import notify  # noqa: WPS433

HERMES_HOME = Path(os.environ.get("HERMES_HOME", str(Path.home())))
ROOT = HERMES_HOME / ".autodev"
CONFIG_PATH = ROOT / "config.json"


def _get_project_path(project: str) -> str:
    """从 config.json 读取项目路径。"""
    if not CONFIG_PATH.exists():
        return ""
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    for p in cfg.get("projects", []):
        if isinstance(p, dict) and p.get("name") == project:
            return p.get("path", "")
        elif isinstance(p, str) and p == project:
            return str(Path.home() / "projects" / p)
    return ""

GITEA_BASE = os.environ.get("AUTODEV_GITEA_BASE", "http://10.28.9.6:3080")
GITEA_USER = os.environ.get("AUTODEV_GITEA_USER", "normdist")
GITEE_BASE = os.environ.get("AUTODEV_GITEE_BASE", "https://gitee.com")
GITEE_USER = os.environ.get("AUTODEV_GITEE_USER", "zhangjing")


def _run(cmd: list[str], cwd: Path, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=str(cwd))


def git_init(repo: Path) -> bool:
    git_dir = repo / ".git"
    if git_dir.exists():
        return True
    info("git", "PUSH", f"非 git 仓库, 自动 git init: {repo}")
    r = _run(["git", "init"], repo)
    if r.returncode != 0:
        error("git", "PUSH", f"git init 失败: {r.stderr.strip()}")
        return False
    r = _run(["git", "add", "-A"], repo)
    if r.returncode != 0:
        error("git", "PUSH", f"git add 失败: {r.stderr.strip()}")
        return False
    r = _run(["git", "commit", "-m", "init"], repo)
    if r.returncode != 0:
        error("git", "PUSH", f"init commit 失败: {r.stderr.strip()}")
        return False
    info("git", "PUSH", "git init + 首次 commit 完成")
    return True


def git_commit(repo: Path, msg: str) -> bool:
    if not (repo / ".git").exists():
        if not git_init(repo):
            return False
    r = _run(["git", "status", "--porcelain"], repo)
    if not r.stdout.strip():
        info("git", "PUSH", "工作区干净, 跳过 commit")
        return True
    r = _run(["git", "add", "-A"], repo)
    if r.returncode != 0:
        error("git", "PUSH", f"git add 失败: {r.stderr.strip()}")
        return False
    r = _run(["git", "commit", "-m", msg], repo)
    if r.returncode != 0:
        error("git", "PUSH", f"git commit 失败: {r.stderr.strip()}")
        return False
    info("git", "PUSH", f"commit: {r.stdout.strip()[-40:]}")
    return True


def push_remote(repo: Path, remote_name: str, url: str) -> bool:
    r = _run(["git", "remote", "get-url", remote_name], repo)
    if r.returncode != 0:
        info("git", "PUSH", f"添加远端 {remote_name}={url}")
        r = _run(["git", "remote", "add", remote_name, url], repo)
        if r.returncode != 0:
            warn("git", "PUSH", f"添加远端失败: {r.stderr.strip()}")
            return False

    r = _run(["git", "push", "--set-upstream", remote_name, "HEAD"], repo, timeout=120)
    if r.returncode == 0:
        info("git", "PUSH", f"push {remote_name} 成功")
        return True
    err = r.stderr.strip()
    warn("git", "PUSH", f"push {remote_name} 失败: {err[:300]}")
    warn("git", "PUSH", "远端仓库可能尚未创建, 需手动处理或 API 建库")
    return False


def git_rollback(repo: Path, tag: str = "deploy-stable") -> bool:
    """回滚到 deploy-stable tag（如果存在）。"""
    r = _run(["git", "tag", "-l", tag], repo)
    if not r.stdout.strip():
        warn("git", "PUSH", f"回滚 tag {tag} 不存在, 尝试 git reset --hard HEAD~1")
        r = _run(["git", "reset", "--hard", "HEAD~1"], repo)
        if r.returncode != 0:
            error("git", "PUSH", f"回滚失败: {r.stderr.strip()}")
            return False
        info("git", "PUSH", "已回滚到 HEAD~1")
        return True
    r = _run(["git", "reset", "--hard", tag], repo)
    if r.returncode != 0:
        error("git", "PUSH", f"回滚到 {tag} 失败: {r.stderr.strip()}")
        return False
    info("git", "PUSH", f"已回滚到 {tag}")
    return True


def run_ci(args: argparse.Namespace, repo: Path) -> bool:
    """CI 推前验证: commit → verify（流程验证）→ 通过则继续, 失败则回滚。"""
    info(args.project, "CI", "--- CI 推前验证 ---")
    verify_script = Path(__file__).parent / "verify.py"
    verify_cmd = [
        sys.executable, str(verify_script),
        "--project", args.project,
        "--repo", args.repo,
    ]
    if args.task_id:
        verify_cmd += ["--task-id", args.task_id]
    r = subprocess.run(verify_cmd, capture_output=True, text=True, timeout=300)
    try:
        result = json.loads(r.stdout)
    except Exception:
        result = {"passed": False, "reason": "verify 输出解析失败"}

    if result.get("passed"):
        info(args.project, "CI", "✅ CI 验证通过, 继续推送")
        return True

    warn(args.project, "CI", f"❌ CI 验证失败: {result.get('reason', 'unknown')}")
    for res in result.get("results", []):
        if not res.get("passed"):
            warn(args.project, "CI", f"  ❌ {res['check']}: {res.get('msg', '')}")
    info(args.project, "CI", "⏪ 自动回滚到 deploy-stable...")
    if git_rollback(repo):
        warn(args.project, "CI", "⏪ 回滚完成, 推送阻断")
    else:
        error(args.project, "CI", "⏪ 回滚失败, 需手动处理")
    return False


def run_skill_master_optimize(project: str, repo: Path) -> None:
    """
    A 阶段自我优化：收集本轮上下文，写优化标记到 {project}/optimizations/。
    供小美心跳时读取并触发 skill-master 分析，优化产物回流到 Step0。
    """
    info(project, "OPTIMIZE", "--- 自我优化回流 ---")

    # 收集本轮日志
    log_dir = ROOT / "logs"
    today = datetime.now().strftime("%Y-%m-%d")
    log_files = list(log_dir.glob(f"*{today}.log")) if log_dir.exists() else []

    # 写优化上下文
    optimization_dir = ROOT / "projects" / project / "optimizations"
    optimization_dir.mkdir(parents=True, exist_ok=True)
    context = {
        "project": project,
        "repo": str(repo),
        "timestamp": datetime.now().isoformat(),
        "log_files": [str(f) for f in log_files[-3:]],
    }
    (optimization_dir / "last.json").write_text(
        json.dumps(context, ensure_ascii=False, indent=2) + "\n")

    # 写待优化标记（供小美心跳读取）
    (optimization_dir / "pending_optimize.flag").write_text(
        json.dumps({"project": project, "repo": str(repo),
                     "timestamp": datetime.now().isoformat()}))

    info(project, "OPTIMIZE", f"✅ 优化上下文已写入 optimizations/ (日志: {len(log_files)} 天)")


def _auto_advance_pdca(project: str) -> None:
    """推远端后自动推进 PDCA。调用 loop_engine.py auto-advance，
    让脚本自行决定下一步该走哪个阶段。"""
    loop_script = Path(__file__).parent / "loop_engine.py"
    if not loop_script.exists():
        info(project, "ACTION", f"⚠️ loop_engine.py 不存在，跳过 auto-advance")
        return
    try:
        r = subprocess.run(
            ["python3", str(loop_script), "auto-advance", project],
            capture_output=True, text=True, timeout=15,
        )
        output = r.stdout.strip()
        info(project, "ACTION", f"auto-advance: {output}")
    except Exception as e:
        info(project, "ACTION", f"⚠️ auto-advance 失败: {e}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--repo", default="", help="项目路径（不指定则从 config.json 读取）")
    ap.add_argument("--msg", default="auto-dev")
    ap.add_argument("--version", default="")
    ap.add_argument("--ci", action="store_true", help="CI 推前验证")
    ap.add_argument("--task-id", default="", help="CI 验证时指定任务 ID")
    ap.add_argument("--optimize", action="store_true", help="推送后触发自我优化（默认开）")
    args = ap.parse_args()

    if not args.repo:
        args.repo = _get_project_path(args.project)
        if not args.repo:
            error(args.project, "PUSH", f"项目 {args.project} 未在 config.json 中找到路径")
            return 1

    repo = Path(args.repo)
    if not repo.exists():
        error(args.project, "PUSH", f"仓库不存在: {repo}")
        return 1

    commit_msg = args.msg
    if args.version:
        commit_msg = f"{commit_msg} ({args.version})"

    # 1. git commit
    if not git_commit(repo, commit_msg):
        print(json.dumps({"passed": False, "reason": "commit failed"}))
        return 1

    # 2. CI 推前验证
    if args.ci:
        if not run_ci(args, repo):
            print(json.dumps({"passed": False, "reason": "CI 验证失败, 已回滚"}))
            return 1

    # 3. 推远端
    gitea_url = f"{GITEA_BASE}/{GITEA_USER}/{args.project}.git"
    gitee_url = f"{GITEE_BASE}/{GITEE_USER}/{args.project}.git"
    gitea_ok = push_remote(repo, "gitea", gitea_url)
    gitee_ok = push_remote(repo, "gitee", gitee_url)

    # 4. 自我优化（A→Step0 回流）
    if args.optimize and (gitea_ok or gitee_ok):
        run_skill_master_optimize(args.project, repo)

    # 5. 自动推进 PDCA 到下一阶段
    _auto_advance_pdca(args.project)

    passed = gitea_ok or gitee_ok
    gitea_msg = "Gitea✅" if gitea_ok else "Gitea❌"
    gitee_msg = "Gitee✅" if gitee_ok else "Gitee❌"
    if gitea_ok or gitee_ok:
        notify(args.project, "", f"推远端成功", f"{gitea_msg} {gitee_msg}", "完成")
    else:
        notify(args.project, "", f"推远端失败", f"{gitea_msg} {gitee_msg}", "异常")

    result = {
        "passed": passed,
        "gitea": gitea_ok,
        "gitee": gitee_ok,
        "commit_msg": commit_msg,
        "ci_passed": args.ci,
        "optimize": args.optimize,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())