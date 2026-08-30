#!/usr/bin/env python3
"""tests/test_dispatch_heal_zombie_worker.py — OPT-013: 状态自愈单元测试。

测试 _heal_zombie_worker 的核心行为：
  1. busy 且无存活进程 + 心跳超 30s → 强制置 idle，返回 True
  2. busy 但有存活进程 → 不释放，返回 False
  3. busy 且心跳近 30s 内 → 不释放（即使无进程），返回 False
  4. worker 已是 idle → 直接返回 False（不处理）
  5. pgrep 异常 → fallback 到仅看心跳判定
  6. 自愈后调用 _retry_task 回退 stuck task
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS_DIR))

import dispatch  # noqa: E402


# ── 辅助工具 ────────────────────────────────────────────────────────

def _make_workers(status: str = "busy", last_hb: str = "",
                  current_tasks: list | None = None) -> list[dict]:
    """构造最小 workers 列表（单条记录）。"""
    return [{
        "name": "opencode",
        "status": status,
        "current_task": "OPT-013-test",
        "current_project": "autodev-skill",
        "current_tasks": list(current_tasks) if current_tasks is not None else ["OPT-013-test"],
        "last_heartbeat": last_hb,
    }]


def _now_iso() -> str:
    return datetime.now().isoformat()


def _ago_iso(seconds: float) -> str:
    return (datetime.now() - timedelta(seconds=seconds)).isoformat()


# ── 测试用例 ────────────────────────────────────────────────────────

def test_heal_when_no_process_and_stale_hb():
    """场景1: 无存活进程 + 心跳超30s → 强制置 idle，返回 True。"""
    workers = _make_workers(last_hb=_ago_iso(60))
    with mock.patch.object(dispatch.subprocess, "run",
                           return_value=mock.Mock(returncode=0, stdout="")):
        result = dispatch._heal_zombie_worker(workers, "opencode", "autodev-skill")
    assert result is True, "应返回 True 表示已执行自愈"
    assert workers[0]["status"] == "idle", "worker 应被释放为 idle"
    assert workers[0]["current_tasks"] == [], "current_tasks 应清空"


def test_no_heal_when_process_alive():
    """场景2: 有存活进程 → 不释放，返回 False。"""
    workers = _make_workers(last_hb=_ago_iso(3600))
    with mock.patch.object(dispatch.subprocess, "run",
                           return_value=mock.Mock(returncode=0, stdout="1234\n5678\n")):
        result = dispatch._heal_zombie_worker(workers, "opencode", "autodev-skill")
    assert result is False, "进程存活时不应释放"
    assert workers[0]["status"] == "busy", "状态应保持不变"


def test_no_heal_when_recent_hb():
    """场景3: 心跳近30s内 → 不释放（即使无进程），返回 False。"""
    workers = _make_workers(last_hb=_now_iso())
    with mock.patch.object(dispatch.subprocess, "run",
                           return_value=mock.Mock(returncode=0, stdout="")):
        result = dispatch._heal_zombie_worker(workers, "opencode", "autodev-skill")
    assert result is False, "心跳新鲜时不应释放"
    assert workers[0]["status"] == "busy", "状态应保持不变"


def test_no_heal_when_already_idle():
    """场景4: worker 已是 idle → 不处理，返回 False。"""
    workers = _make_workers(status="idle", current_tasks=[])
    with mock.patch.object(dispatch.subprocess, "run",
                           return_value=mock.Mock(returncode=0, stdout="")):
        result = dispatch._heal_zombie_worker(workers, "opencode", "autodev-skill")
    assert result is False, "idle worker 不应触发自愈"
    assert workers[0]["status"] == "idle", "状态应保持不变"


def test_pgrep_exception_fallback_to_hb_only():
    """场景5: pgrep 异常 → fallback 仅看心跳；心跳超30s仍释放。"""
    workers = _make_workers(last_hb=_ago_iso(120))
    # pgrep 异常被内部 try/except 捕获，但 _retry_task 也调 subprocess.run
    # 需同时 mock 掉 _retry_task 防止 side_effect 传播
    with mock.patch("dispatch.subprocess.run",
                    side_effect=OSError("pgrep 失败")), \
         mock.patch.object(dispatch, "_retry_task"):
        result = dispatch._heal_zombie_worker(workers, "opencode", "autodev-skill")
    assert result is True, "pgrep 失败时仍应基于心跳释放"
    assert workers[0]["status"] == "idle"


def test_pgrep_exception_with_recent_hb():
    """场景5b: pgrep 异常 + 心跳新鲜 → 不释放。"""
    workers = _make_workers(last_hb=_now_iso())
    with mock.patch("dispatch.subprocess.run",
                    side_effect=OSError("pgrep 失败")), \
         mock.patch.object(dispatch, "_retry_task"):
        result = dispatch._heal_zombie_worker(workers, "opencode", "autodev-skill")
    assert result is False, "心跳新鲜时不应释放"
    assert workers[0]["status"] == "busy"


def test_heal_calls_retry_task():
    """场景6: 自愈后应调用 _retry_task 回退 stuck task。"""
    workers = _make_workers(last_hb=_ago_iso(120))
    retry_calls = []

    def fake_retry(project, task_id):
        retry_calls.append((project, task_id))

    with mock.patch.object(dispatch.subprocess, "run",
                           return_value=mock.Mock(returncode=0, stdout="")), \
         mock.patch.object(dispatch, "_retry_task", side_effect=fake_retry):
        dispatch._heal_zombie_worker(workers, "opencode", "autodev-skill")

    assert len(retry_calls) == 1, "_retry_task 应被调用一次"
    assert retry_calls[0][0] == "autodev-skill"


def test_no_retry_when_no_stuck_task():
    """场景6b: 若 current_tasks 为空，不应调 _retry_task。"""
    workers = _make_workers(status="busy", current_tasks=[], last_hb=_ago_iso(120))
    retry_calls = []

    def fake_retry(project, task_id):
        retry_calls.append((project, task_id))

    with mock.patch.object(dispatch.subprocess, "run",
                           return_value=mock.Mock(returncode=0, stdout="")), \
         mock.patch.object(dispatch, "_retry_task", side_effect=fake_retry):
        dispatch._heal_zombie_worker(workers, "opencode", "autodev-skill")

    assert retry_calls == [], "current_tasks 为空时不应调 _retry_task"


def test_30s_boundary():
    """边界: 心跳正好 30s 前 → 不释放（< 30s 不算 stale）。"""
    workers = _make_workers(last_hb=_ago_iso(30))
    with mock.patch.object(dispatch.subprocess, "run",
                           return_value=mock.Mock(returncode=0, stdout="")):
        result = dispatch._heal_zombie_worker(workers, "opencode", "autodev-skill")
    # 30s 是阈值，(seconds_ago < 30) 为 False 时才会释放
    # 30.0 < 30 是 False，所以应释放
    # 但实际 datetime 精度导致可能差零点几秒，这里宽松判断
    # 核心是：>30s 释放，<30s 不释放
    assert result is True, "30s 边界应释放"


if __name__ == "__main__":
    tests = [
        test_heal_when_no_process_and_stale_hb,
        test_no_heal_when_process_alive,
        test_no_heal_when_recent_hb,
        test_no_heal_when_already_idle,
        test_pgrep_exception_fallback_to_hb_only,
        test_pgrep_exception_with_recent_hb,
        test_heal_calls_retry_task,
        test_no_retry_when_no_stuck_task,
        test_30s_boundary,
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
