#!/usr/bin/env python3
"""tests/test_dispatch_cleanup_kill.py — T-1047: 清钩误回退 pending 修复测试。

测试 _ide_already_delivered 的核心行为：
  1. 无 baseline 文件 → 返回 False（未交付，可安全回退）
  2. baseline 首行 HEAD == 当前 HEAD → 返回 False（未交付）
  3. baseline 首行 HEAD != 当前 HEAD（已 commit）→ 返回 True（已交付，跳过复位）
  4. baseline 文件为空 → 返回 False（保守，可回退）
  5. git rev-parse 失败 → 返回 False（保守，可回退）

并测试 _cleanup_on_kill 在已交付场景下不调用 sync_index retry（不回退 pending）。
"""

from __future__ import annotations

import signal
import subprocess
import sys
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS_DIR))

import dispatch  # noqa: E402

REPO = str(Path(__file__).resolve().parent.parent.parent)  # autodev/scripts/tests -> repo root
PROJECT = "fallback"
TASK_ID = "T-1047-test"


def _baseline_path() -> Path:
    return Path(REPO) / ".autodev" / "tasks" / f"{TASK_ID}.git-baseline"


def _write_baseline(head: str) -> None:
    p = _baseline_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(head + "\n", encoding="utf-8")


def _current_head() -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"],
        capture_output=True, text=True, cwd=REPO,
    ).stdout.strip()


def teardown():
    bp = _baseline_path()
    if bp.exists():
        bp.unlink()


# ── _ide_already_delivered 单元测试 ────────────────────────────────

def test_no_baseline_file():
    """无 baseline 文件 → False（未交付）。"""
    teardown()
    assert _ide_already_delivered_safe() is False


def test_same_head_not_delivered():
    """baseline HEAD == 当前 HEAD → False（未交付）。"""
    head = _current_head()
    _write_baseline(head)
    try:
        assert dispatch._ide_already_delivered(REPO, PROJECT, TASK_ID) is False
    finally:
        teardown()


def test_diff_head_delivered():
    """baseline HEAD != 当前 HEAD → True（IDE 已交付）。"""
    _write_baseline("0" * 40)
    try:
        assert dispatch._ide_already_delivered(REPO, PROJECT, TASK_ID) is True
    finally:
        teardown()


def test_empty_baseline():
    """baseline 为空 → False（保守）。"""
    p = _baseline_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("", encoding="utf-8")
    try:
        assert dispatch._ide_already_delivered(REPO, PROJECT, TASK_ID) is False
    finally:
        teardown()


def test_git_revparse_fail():
    """git rev-parse 失败 → False（保守）。"""
    _write_baseline("0" * 40)
    try:
        with mock.patch.object(dispatch.subprocess, "run",
                                return_value=mock.Mock(returncode=1, stdout="")):
            assert dispatch._ide_already_delivered(REPO, PROJECT, TASK_ID) is False
    finally:
        teardown()


def _ide_already_delivered_safe() -> bool:
    """包装：确保 teardown 不会发生异常干扰断言。"""
    try:
        return dispatch._ide_already_delivered(REPO, PROJECT, TASK_ID)
    finally:
        teardown()


# ── _cleanup_on_kill 集成测试（mock 掉 git/io 副作用） ──────────────

def test_cleanup_skips_reset_when_delivered():
    """已交付场景下，清钩不应调用 sync_index retry（不回退 pending）。"""
    # 准备：baseline HEAD 与当前 HEAD 不同（已交付）
    _write_baseline("0" * 40)
    try:
        workers = [{"name": "w1", "status": "busy", "current_tasks": [TASK_ID]}]
        retry_calls = []

        def fake_run(cmd, **kw):
            if "sync_index.py" in cmd and "retry" in cmd:
                retry_calls.append(cmd)
            return mock.Mock(returncode=0, stdout="")

        with mock.patch.object(dispatch.subprocess, "run", side_effect=fake_run), \
             mock.patch.object(dispatch, "_set_worker_idle") as m_idle, \
             mock.patch.object(dispatch, "_update_task_status") as m_status, \
             mock.patch.object(dispatch.sys, "exit") as m_exit:
            hook = _make_cleanup_hook(REPO, PROJECT, TASK_ID, "w1", workers)
            hook(signal.SIGTERM, None)

        # 已交付 → 不应调用 retry（不回退 pending）
        assert retry_calls == [], "已交付时不应调用 sync_index retry"
        # 应释放 worker
        m_idle.assert_called_once()
        # 不应把任务卡标 failed/回退
        m_status.assert_not_called()
        m_exit.assert_called_once_with(130)
    finally:
        teardown()


def test_cleanup_resets_when_not_delivered():
    """未交付场景下，清钩应调用 sync_index retry（回退 pending）。"""
    head = _current_head()
    _write_baseline(head)
    try:
        workers = [{"name": "w1", "status": "busy", "current_tasks": [TASK_ID]}]
        retry_calls = []

        def fake_run(cmd, **kw):
            if "sync_index.py" in cmd and "retry" in cmd:
                retry_calls.append(cmd)
            return mock.Mock(returncode=0, stdout="")

        with mock.patch.object(dispatch.subprocess, "run", side_effect=fake_run), \
             mock.patch.object(dispatch, "_set_worker_idle") as m_idle, \
             mock.patch.object(dispatch, "_update_task_status") as m_status, \
             mock.patch.object(dispatch.sys, "exit") as m_exit:
            hook = _make_cleanup_hook(REPO, PROJECT, TASK_ID, "w1", workers)
            hook(signal.SIGTERM, None)

        # 未交付 → 应调用 retry 回退 pending
        assert len(retry_calls) == 1, "未交付时应调用 sync_index retry"
        m_status.assert_called_once()
        m_exit.assert_called_once_with(130)
    finally:
        teardown()


def _make_cleanup_hook(repo, project, task_id, worker_name, workers):
    """复刻 _run_single_task_mode 内的 _cleanup_on_kill 闭包（便于单测）。"""
    def _cleanup_on_kill(signum, frame):
        if dispatch._ide_already_delivered(repo, project, task_id):
            dispatch.info(project, "DO", "跳过回退")
            dispatch._set_worker_idle(workers, worker_name, task_id)
            sys.exit(130)
        dispatch.warn(project, "DO", "回退 pending")
        dispatch._set_worker_idle(workers, worker_name, task_id)
        dispatch._update_task_status(project, task_id, "failed", worker_name,
                                     "dispatch 进程被终止，自动复位")
        dispatch.subprocess.run(
            [sys.executable, str(Path(__file__).parent.parent / "sync_index.py"),
             "retry", "--project", project, "--id", task_id],
            capture_output=True, timeout=10,
        )
        sys.exit(130)
    return _cleanup_on_kill


if __name__ == "__main__":
    tests = [
        test_no_baseline_file,
        test_same_head_not_delivered,
        test_diff_head_delivered,
        test_empty_baseline,
        test_git_revparse_fail,
        test_cleanup_skips_reset_when_delivered,
        test_cleanup_resets_when_not_delivered,
    ]
    passed = failed = 0
    failures = []
    for t in tests:
        try:
            t()
            print(f"  ✅ {t.__name__}")
            passed += 1
        except AssertionError as e:
            print(f"  ❌ {t.__name__}: {e}")
            failed += 1
            failures.append((t.__name__, str(e)))
        except Exception as e:
            print(f"  💥 {t.__name__}: {type(e).__name__}: {e}")
            failed += 1
            failures.append((t.__name__, f"{type(e).__name__}: {e}"))

    print(f"\n{'='*50}")
    print(f"结果: {passed} 通过, {failed} 失败, 共 {len(tests)} 项")
    if failures:
        print("失败详情:")
        for name, msg in failures:
            print(f"  • {name}: {msg}")
        sys.exit(1)
    else:
        print("全部通过! ✨")
        sys.exit(0)
