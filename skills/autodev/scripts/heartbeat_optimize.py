#!/usr/bin/env python3
"""autodev 自我优化回流。

职责:
  1. 扫描所有项目的 optimizations/pending_optimize.flag
  2. 有 flag → 执行 skill-master audit + iterate
  3. 优化完成 → push Gitea → 删除 flag

用法:
  python3 scripts/heartbeat_optimize.py
"""
import json
import sys
import subprocess
from pathlib import Path

AUTODEV_DIR = Path("/home/tony/.hermes/.autodev")
SKILL_MASTER_DIR = Path("/home/tony/.hermes/skills/normdist/skill-master")
AUTODEV_DIR_PATH = Path("/home/tony/.hermes/skills/normdist/autodev")


def log(msg: str) -> None:
    print(f"[heartbeat-optimize] {msg}")


def run_cmd(cmd: list, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def find_pending_flags() -> list[Path]:
    """扫描所有项目的 pending_optimize.flag"""
    results = []
    for project_dir in sorted(AUTODEV_DIR.glob("projects/*/optimizations")):
        flag = project_dir / "pending_optimize.flag"
        if flag.exists():
            results.append(flag)
    return results


def run_auto_check() -> bool:
    """skill-master 前置校验"""
    r = run_cmd(["python3", str(SKILL_MASTER_DIR / "scripts/auto_check.py")])
    log(f"auto_check: {r.stdout.strip()}")
    return r.returncode == 0


def run_audit_iterate() -> bool:
    """对 autodev 技能执行 audit + iterate"""
    log("执行 audit...")
    r = run_cmd(["python3", str(SKILL_MASTER_DIR / "scripts/audit.py"),
                 str(AUTODEV_DIR_PATH)])
    audit_output = r.stdout.strip()
    log(f"audit: {audit_output[:200]}")

    log("执行 iterate...")
    r2 = run_cmd(["python3", str(SKILL_MASTER_DIR / "scripts/iterate.py"),
                  str(AUTODEV_DIR_PATH)])
    log(f"iterate: {r2.stdout.strip()[:200]}")
    return r2.returncode == 0


def push_autodev() -> bool:
    """push autodev 到 Gitea"""
    log("push autodev to Gitea...")
    r = run_cmd([
        "python3", str(SKILL_MASTER_DIR / "scripts/gitea_sync.py"),
        "push", "autodev"
    ], timeout=120)
    log(f"push: {r.stdout.strip()[-200:]}")
    return r.returncode == 0


def main() -> int:
    log("=== autodev 自我优化回流 ===")

    flags = find_pending_flags()
    if not flags:
        log("无 pending optimize flag，跳过")
        return 0

    log(f"发现 {len(flags)} 个 pending flag:")
    for f in flags:
        try:
            content = json.loads(f.read_text(encoding="utf-8"))
            log(f"  {f.name} -> {json.dumps(content)}")
        except Exception:
            log(f"  {f.name}")

    # 只处理第一个
    flag_path = flags[0]
    project = flag_path.parent.parent.name  # projects/<proj>/optimizations/
    log(f"处理项目: {project}")

    # 执行 skill-master 优化
    if not run_auto_check():
        log("auto_check 失败，跳过")
        return 1

    if not run_audit_iterate():
        log("audit/iterate 失败，跳过")
        return 1

    if not push_autodev():
        log("push 失败，跳过")
        return 1

    # 删除 flag
    flag_path.unlink()
    log(f"flag 已删除: {flag_path}")

    log("=== 优化回流完成 ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())