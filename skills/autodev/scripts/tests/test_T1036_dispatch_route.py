#!/usr/bin/env python3
"""T-1036: 验证 dispatch.py 卡片路径路由修复"""
import sys
import os
from pathlib import Path

# 注入 autodev scripts 路径
AUTODEV_SCRIPTS = Path.home() / ".hermes" / "skills" / "normdist" / "autodev" / "scripts"
sys.path.insert(0, str(AUTODEV_SCRIPTS))

from dispatch import _resolve_task_card_path

# 预期路径基准
ROOT = Path.home() / ".hermes" / ".autodev"
PROJECT = "fallback"


def test_opt_prefix_routes_to_optimizations_cards():
    """OPT- 前缀应路由到 optimizations/cards/"""
    result = _resolve_task_card_path(PROJECT, "OPT-010")
    expected = ROOT / "projects" / PROJECT / "optimizations" / "cards" / "OPT-010.md"
    assert result == expected, f"OPT: {result} != {expected}"
    assert result.exists(), f"文件不存在: {result}"
    print(f"✅ OPT-010 → {result}")


def test_rqa_prefix_routes_to_optimizations_cards():
    """RQA- 前缀应路由到 optimizations/cards/"""
    result = _resolve_task_card_path(PROJECT, "RQA-001")
    expected = ROOT / "projects" / PROJECT / "optimizations" / "cards" / "RQA-001.md"
    assert result == expected, f"RQA: {result} != {expected}"
    print(f"✅ RQA-001 → {result}")


def test_t_prefix_routes_to_tasks():
    """T- 前缀应路由到 tasks/"""
    result = _resolve_task_card_path(PROJECT, "T-1036")
    expected = ROOT / "projects" / PROJECT / "tasks" / "T-1036.md"
    assert result == expected, f"T-: {result} != {expected}"
    print(f"✅ T-1036 → {result}")


def test_other_prefix_routes_to_tasks():
    """其他前缀默认路由到 tasks/"""
    result = _resolve_task_card_path(PROJECT, "TASK-20260801-001")
    expected = ROOT / "projects" / PROJECT / "tasks" / "TASK-20260801-001.md"
    assert result == expected, f"TASK: {result} != {expected}"
    print(f"✅ TASK-20260801-001 → {result}")


def test_opt_card_content_readable():
    """验证 OPT-010 卡片可以被实际读取"""
    path = _resolve_task_card_path(PROJECT, "OPT-010")
    content = path.read_text(encoding="utf-8")
    assert "OPT-010" in content, "卡片内容不含 OPT-010"
    assert len(content) > 100, "卡片内容过短"
    print(f"✅ OPT-010 卡片可读，{len(content)} 字符")


if __name__ == "__main__":
    test_opt_prefix_routes_to_optimizations_cards()
    test_rqa_prefix_routes_to_optimizations_cards()
    test_t_prefix_routes_to_tasks()
    test_other_prefix_routes_to_tasks()
    test_opt_card_content_readable()
    print("\n🎉 全部通过 (5/5)")
