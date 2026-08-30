#!/usr/bin/env python3
"""tests/test_dispatch_enrich.py — OPT-008: 任务描述超长自动拆步测试。

测试 _enrich_steps_from_detail 的三种核心行为：
  1. 短描述（≤2000字）→ 不改 steps
  2. 长描述（>2000字）→ 自动拆成 ≤200 字的子步骤，挂在 D 步骤下
  3. 边界：空描述、恰好 2000/2001 字、无 D 步骤等
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

# 把 scripts/ 加入 path，让 dispatch 模块可导入
SCRIPTS_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS_DIR))

from dispatch import _enrich_steps_from_detail  # noqa: E402

# ── 辅助工具 ───────────────────────────────────────────────────────

def _long_text(n_chars: int) -> str:
    """生成约 n_chars 个汉字的描述（每句 ~21 字，共 ~n/21 句）。"""
    sentence = "这是一个测试句子，用于模拟超长任务描述的内容。"  # 21 字
    needed = max(n_chars // len(sentence) + 1, 1)
    return (sentence * needed)[:n_chars]


_DEFAULT_STEPS = [
    {"id": "P", "label": "规划", "enabled": True,
     "description": "读取任务卡片，理解需求"},
    {"id": "D", "label": "执行", "enabled": True,
     "description": "在仓库中完成代码开发"},
    {"id": "C", "label": "检查", "enabled": True,
     "description": "运行测试，验收产出"},
    {"id": "A", "label": "处理", "enabled": True,
     "description": "更新任务卡片，勾选 checklist"},
]


def _make_payload(detail: str = "", steps: list | None = None) -> dict:
    if steps is None:
        steps = copy.deepcopy(_DEFAULT_STEPS)
    else:
        steps = copy.deepcopy(steps)
    return {"task_detail": detail, "steps": steps}


def _substep_ids(payload: dict) -> list:
    """提取 D 步骤之后的所有 D 前缀子步骤 ID。"""
    d_idx = next(i for i, s in enumerate(payload["steps"]) if s["id"] == "D")
    return [
        s["id"] for s in payload["steps"][d_idx + 1:]
        if isinstance(s, dict) and s.get("id", "").startswith("D")
    ]


# ── 测试用例 ───────────────────────────────────────────────────────

def test_short_detail_no_enrich():
    """≤2000 字的描述不应被拆分。"""
    detail = _long_text(2000)
    payload = _make_payload(detail)
    original = list(payload["steps"])
    _enrich_steps_from_detail(payload)
    assert payload["steps"] == original


def test_exactly_2000_no_enrich():
    """恰好 2000 字：不触发拆分。"""
    detail = _long_text(2000)[:2000]
    assert len(detail) == 2000
    payload = _make_payload(detail)
    original = list(payload["steps"])
    _enrich_steps_from_detail(payload)
    assert payload["steps"] == original


def test_exactly_2001_triggers():
    """恰好 2001 字：触发拆分。"""
    detail = _long_text(2001)[:2001]
    assert len(detail) == 2001
    payload = _make_payload(detail)
    _enrich_steps_from_detail(payload)
    assert len(_substep_ids(payload)) > 0


def test_empty_detail_no_enrich():
    """空描述不应触发拆分。"""
    payload = _make_payload(detail="")
    original = list(payload["steps"])
    _enrich_steps_from_detail(payload)
    assert payload["steps"] == original


def test_no_task_detail_key():
    """没有 task_detail 键时不应报错。"""
    payload = {"steps": _make_payload()["steps"]}
    original = list(payload["steps"])
    _enrich_steps_from_detail(payload)
    assert payload["steps"] == original


def test_long_detail_produces_substeps():
    """长描述应产生子步骤，每条 ≤200 字，最多 8 条。"""
    detail = _long_text(3000)
    payload = _make_payload(detail)
    _enrich_steps_from_detail(payload)

    subids = _substep_ids(payload)
    assert len(subids) > 0, "应至少产生 1 条子步骤"
    assert len(subids) <= 8, f"子步骤最多 8 条，实际 {len(subids)} 条"

    d_idx = next(i for i, s in enumerate(payload["steps"]) if s["id"] == "D")
    for ss in payload["steps"][d_idx + 1:]:
        if not isinstance(ss, dict) or not ss.get("id", "").startswith("D"):
            continue
        desc = ss.get("description", "")
        assert len(desc) <= 210, f"子步骤描述超长({len(desc)}字): {desc[:50]}..."
        assert "id" in ss
        assert "label" in ss
        assert "description" in ss


def test_substep_tags_cycle():
    """子步骤的 tag 应按 背景/问题/实现/验收/补充 循环。"""
    detail = _long_text(5000)
    payload = _make_payload(detail)
    _enrich_steps_from_detail(payload)

    subids = _substep_ids(payload)
    expected_tags = ["背景", "问题", "实现", "验收",
                     "背景", "问题", "实现", "验收"]
    for i, sid in enumerate(subids):
        ss = next(s for s in payload["steps"] if s.get("id") == sid)
        desc = ss["description"]
        expected = expected_tags[i] if i < len(expected_tags) else "补充"
        assert desc.startswith(f"[{expected}]"), (
            f"子步骤{i+1}({sid}) tag 应为 [{expected}]，实际: {desc[:40]}"
        )


def test_substeps_have_correct_ids():
    """子步骤 ID 应为 D1, D2, ... D8。"""
    detail = _long_text(5000)
    payload = _make_payload(detail)
    _enrich_steps_from_detail(payload)

    subids = _substep_ids(payload)
    for i, sid in enumerate(subids, 1):
        assert sid == f"D{i}", f"子步骤 ID 应为 D{i}，实际: {sid}"


def test_base_steps_preserved():
    """原有 P/D/C/A 骨架应保留，不被子步骤替换。"""
    detail = _long_text(3000)
    payload = _make_payload(detail)
    _enrich_steps_from_detail(payload)

    ids = [s["id"] for s in payload["steps"]]
    assert "P" in ids
    assert "D" in ids
    assert "C" in ids
    assert "A" in ids
    # D 后面第一个应是子步骤
    d_pos = ids.index("D")
    assert ids[d_pos + 1].startswith("D"), "D 后应紧跟子步骤"


def test_no_d_step_falls_back():
    """没有 D 步骤时，子步骤追加到末尾。"""
    detail = _long_text(3000)
    steps = [
        {"id": "P", "label": "规划", "enabled": True,
         "description": "读取任务卡片，理解需求"},
        {"id": "C", "label": "检查", "enabled": True,
         "description": "运行测试，验收产出"},
    ]
    payload = _make_payload(detail, steps=steps)
    _enrich_steps_from_detail(payload)

    ids = [s["id"] for s in payload["steps"]]
    substep_ids = [i for i in ids if i.startswith("D") and i != "D"]
    assert len(substep_ids) > 0, "即使没有 D 步骤也应产生子步骤"
    # 子步骤应在末尾
    assert ids[-1].startswith("D"), "子步骤应追加到末尾"


def test_many_sentences_cap_at_8():
    """超过 8 个子步骤时应截断为 8。"""
    # 每句约 65 字，40 句 + 填充确保 >2000 字且产生 >8 个 chunk
    sentences = [f"这是第{i}个独立的句子，长度足够长以至于不会被合并到其他句子中，每句约六十五个字内容。" for i in range(40)]
    detail = "。".join(sentences) + "." * 600
    assert len(detail) > 2000, f"detail 需 >2000 字，实际 {len(detail)}"
    payload = _make_payload(detail)
    _enrich_steps_from_detail(payload)

    subids = _substep_ids(payload)
    assert len(subids) <= 8, f"子步骤应最多 8 条，实际 {len(subids)} 条"
    assert subids[-1] == "D8", f"最后一条应为 D8，实际: {subids[-1]}"


# ── 测试运行 ───────────────────────────────────────────────────────

if __name__ == "__main__":
    tests = [
        test_short_detail_no_enrich,
        test_exactly_2000_no_enrich,
        test_exactly_2001_triggers,
        test_empty_detail_no_enrich,
        test_no_task_detail_key,
        test_long_detail_produces_substeps,
        test_substep_tags_cycle,
        test_substeps_have_correct_ids,
        test_base_steps_preserved,
        test_no_d_step_falls_back,
        test_many_sentences_cap_at_8,
    ]

    passed = 0
    failed = 0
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
