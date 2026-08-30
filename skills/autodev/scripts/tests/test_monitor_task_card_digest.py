#!/usr/bin/env python3
"""tests/test_monitor_task_card_digest.py — T-1057: 监控报告新增任务卡片执行状态行。

测试：
  1. _task_card_summary：n=in_progress, m=未完成(pending+in_progress)，判定逻辑。
     - 有 in_progress → 正常（n>0）
     - 仅 pending（没人在干）→ 异常
     - 全部完成（m==0）→ 正常
     - 红锁激活 → 异常
  2. _send_digest：飞书简报含「任务卡片」行，且挂在「开发工具」行后。
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS_DIR))

import monitor  # noqa: E402


def _tmp_autodev(monkeypatch, cards_by_project: dict):
    """构造临时 AUTODEV_DIR/projects/<name>/，并让 read_cards 返回注入的卡片。"""
    tmp = Path(tempfile.mkdtemp())
    projects = tmp / "projects"
    for name in cards_by_project:
        (projects / name).mkdir(parents=True)
    monkeypatch.setattr(monitor, "AUTODEV_DIR", tmp)
    monkeypatch.setattr(monitor, "read_cards",
                        lambda proj: cards_by_project.get(proj, []))
    return tmp


def test_summary_in_progress_normal(monkeypatch):
    _tmp_autodev(monkeypatch, {"p1": [
        {"status": "in_progress"}, {"status": "pending"}]})
    n, m, normal = monitor._task_card_summary(None)
    assert (n, m, normal) == (1, 2, True)


def test_summary_only_pending_abnormal(monkeypatch):
    _tmp_autodev(monkeypatch, {"p1": [{"status": "pending"}]})
    n, m, normal = monitor._task_card_summary(None)
    assert (n, m, normal) == (0, 1, False)


def test_summary_all_done_normal(monkeypatch):
    _tmp_autodev(monkeypatch, {"p1": [{"status": "completed"}, {"status": "failed"}]})
    n, m, normal = monitor._task_card_summary(None)
    assert (n, m, normal) == (0, 0, True)


def test_summary_claimed_counts_as_in_progress(monkeypatch):
    _tmp_autodev(monkeypatch, {"p1": [{"status": "claimed"}]})
    n, m, normal = monitor._task_card_summary(None)
    assert (n, m, normal) == (1, 1, True)


def test_summary_red_lock_abnormal(monkeypatch):
    _tmp_autodev(monkeypatch, {"p1": [{"status": "completed"}]})
    n, m, normal = monitor._task_card_summary({"reason": "x"})
    assert (n, m, normal) == (0, 0, False)


def test_summary_multi_project(monkeypatch):
    _tmp_autodev(monkeypatch, {
        "p1": [{"status": "in_progress"}, {"status": "pending"}],
        "p2": [{"status": "pending"}, {"status": "in_progress"}],
    })
    n, m, normal = monitor._task_card_summary(None)
    assert (n, m, normal) == (2, 4, True)


def test_digest_includes_card_line_in_project_section(monkeypatch):
    # 五段式（v1.7.4+）：任务卡片行在③项目信息段，紧跟项目名称行
    _tmp_autodev(monkeypatch, {"p1": [{"status": "in_progress"}]})
    monkeypatch.setenv(monitor.DIGEST_ENV_DISABLE, "1")  # 不静默
    captured = {}
    with mock.patch("notify.send_digest",
                    side_effect=lambda proj, text, **kw: captured.update(text=text)):
        monitor._send_digest(
            "p1",
            [{"id": "CHK-HERMES-1", "pass": True, "on_fail": "yellow_remediate",
              "detail": ""}],
            True)

    text = captured["text"]
    lines = [l for l in text.splitlines() if l.strip()]
    # 任务卡片行紧跟项目名称行（③项目信息段内）
    proj_idx = next(i for i, l in enumerate(lines) if l.startswith("项目名称"))
    card_idx = next(i for i, l in enumerate(lines) if l.startswith("任务卡片"))
    assert card_idx == proj_idx + 1, f"任务卡片行未紧跟项目名称行: {lines}"
    assert "任务卡片：正常（1/1）" in lines, f"任务卡片行内容不符: {lines}"
