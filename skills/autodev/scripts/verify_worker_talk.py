#!/usr/bin/env python3
"""verify_worker_talk.py — worker_talk.py revert 的端到端自检。

改动 worker_talk.py / worker_control.py / dispatch_opencode.py 后必跑（铁律19 的回归门）。
流程：mktemp 临时 git 仓库 → 造基线 + 半成品 + 假 worker(sleep) → revert(purge_untracked=True)
→ 断言：进程已停 / git 已回退 / junk 被清 / .autodev/ 基线元数据保留 / 快照已写
→ 再造 delivered 场景断言"commit 前进 → 绝不回退"。
退出码：0=全过，1=有断言失败。
来源：2026-08-29 T-1070 半成品事故后的手工验证流程脚本化（含 lstrip 陷阱回归）。
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("HERMES_HOME", str(Path.home() / ".hermes"))
SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import worker_control as wc  # noqa: E402
from worker_talk import deliverable_status, revert  # noqa: E402


def sh(*args, cwd=None):
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="wt_e2e_"))
    repo = str(tmp)
    ok = True
    try:
        # 1. 基线仓库
        sh("git", "init", "-q", ".", cwd=repo)
        sh("git", "config", "user.email", "t@t", cwd=repo)
        sh("git", "config", "user.name", "t", cwd=repo)
        (tmp / "app.py").write_text("base\n")
        sh("git", "add", ".", cwd=repo)
        sh("git", "commit", "-qm", "baseline", cwd=repo)
        base = sh("git", "rev-parse", "HEAD", cwd=repo).stdout.strip()
        (tmp / ".autodev" / "tasks").mkdir(parents=True)
        (tmp / ".autodev" / "tasks" / "T-E2E.git-baseline").write_text(base + "\n")

        # 2. 半成品：改 tracked + 新增 untracked junk
        (tmp / "app.py").write_text("base\nhalf\n")
        (tmp / "junk_e2e.py").write_text("junk\n")
        st = sh("git", "status", "--porcelain", cwd=repo).stdout.splitlines()
        assert any(l.startswith(" M") for l in st), "前置失败：tracked 改动未造成"
        assert any("junk" in l for l in st), "前置失败：untracked junk 未造成"

        # 3. 假 worker（sleep，独立进程组）
        p = subprocess.Popen(["sleep", "120"], start_new_session=True)
        wc.register("opencode", "e2eproj", "T-E2E", p.pid, {"model": "e2e"})

        # 4. revert + purge
        r = revert("opencode", "e2eproj", "T-E2E", repo,
                   reason="e2e", auto_reset=True, purge_untracked=True)

        # 5. 断言（dirty-uncommitted 场景）
        checks = [
            ("进程停止", r.get("stop", {}).get("stopped") is True),
            ("判定=dirty-uncommitted", r.get("verdict") == "dirty-uncommitted"),
            ("git 回退完成", r.get("reset", {}).get("done") is True),
            ("junk 已清除", not (tmp / "junk_e2e.py").exists()),
            ("app.py 内容回退", (tmp / "app.py").read_text() == "base\n"),
            ("基线元数据保留(lstrip回归)", (tmp / ".autodev" / "tasks" / "T-E2E.git-baseline").exists()),
            ("快照已写", any(tmp.rglob("T-E2E.pre-revert.json"))),
            ("工作区仅剩 .autodev",
             set(l[3:].rstrip("/") for l in sh("git", "status", "--porcelain", cwd=repo).stdout.splitlines()) <= {".autodev"}),
        ]
        for name, passed in checks:
            print(("PASS" if passed else "FAIL"), name)
            ok &= passed

        # 6. delivered 场景：commit 前进 → 判定 delivered，绝不回退
        (tmp / "app.py").write_text("base\ndelivered\n")
        sh("git", "add", "-A", cwd=repo)
        sh("git", "commit", "-qm", "deliver", cwd=repo)
        ds = deliverable_status(repo, "T-E2E")
        passed = ds["verdict"] == "delivered"
        print(("PASS" if passed else "FAIL"), "已交付判定(commit前进→delivered)")
        ok &= passed
    finally:
        subprocess.run(["rm", "-rf", str(tmp)])
    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
