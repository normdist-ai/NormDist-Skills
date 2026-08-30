#!/usr/bin/env python3
"""规格文档生成器 — 从需求描述自动生成结构化规格文档。

源自 autodev-system/server/services/spec_engine.py 的确定性版本。

输出:
  - 需求概述
  - 功能需求列表
  - 涉及文件清单
  - 非功能约束
  - 验收条件
  - API 接口清单（自动检测，Web/API 项目强制生成）

用法:
  spec_generator.py generate <raw_input>             # 生成结构化规格（JSON）
  spec_generator.py generate <raw_input> --files a.py b.py  # 指定文件
  spec_generator.py save <project> <raw_input>       # 生成 + 存为 spec 文件
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

HERMES_HOME = Path(os.environ.get("HERMES_HOME", str(Path.home())))
ROOT = HERMES_HOME / ".autodev"

sys.path.insert(0, str(Path(__file__).parent))
from log import info, warn, error  # noqa: WPS433

# 默认验收条件模板
DEFAULT_ACCEPTANCE_TEMPLATES = [
    "代码可被编译/解释，无语法错误",
    "新增或变更的功能按需求描述正确工作",
    "现有功能未因本次变更而损坏",
]

# 匹配常见代码文件扩展名
_EXT_PATTERN = re.compile(
    r"\b(\S+\.(?:py|ts|js|jsx|tsx|kt|kts|java|swift|go|rs|rb|php|cs"
    r"|cpp|cc|c|hpp|h|sh|yaml|yml|toml|json|xml|html|css|vue|svelte|md))\b",
    re.IGNORECASE,
)

# 以 "File:" / "file:" 开头的行
_FILE_LABEL_RE = re.compile(r"^\s*file\s*:\s*(.+)", re.IGNORECASE)

# API 关键词检测 — 需求文本中包含这些词说明需要做接口设计
_API_KEYWORDS = [
    "api", "接口", "endpoint", "/v1/", "路由", "web", "http",
    "rest", "httpx", "requests", "fastapi", "flask", "express",
    "gateway", "网关", "代理", "转发", "路由",
]

# OpenAI 标准端点清单（用于冗余检查）
_OPENAI_STANDARDS = [
    ("GET", "/v1/models"),
    ("POST", "/v1/chat/completions"),
    ("POST", "/v1/completions"),
    ("POST", "/v1/embeddings"),
    ("GET", "/v1/files"),
    ("DELETE", "/v1/files/{id}"),
    ("GET", "/v1/images/generations"),
]


def _detect_api_project(raw_input: str) -> bool:
    """检测需求是否需要做 API 接口设计。"""
    lower = raw_input.lower()
    return any(kw in lower for kw in _API_KEYWORDS)


def _extract_files(raw_input: str, provided_files: Optional[list[str]] = None) -> list[str]:
    """从需求文本中提取文件路径，合并调用方显式给出的 files。"""
    files: list[str] = []
    seen: set[str] = set()

    def _add(path: str) -> None:
        path = path.strip().rstrip(",").strip()
        if path and path not in seen:
            seen.add(path)
            files.append(path)

    if provided_files:
        for f in provided_files:
            _add(f)

    for line in raw_input.splitlines():
        m = _FILE_LABEL_RE.match(line)
        if m:
            _add(m.group(1))
            continue
        for tok in _EXT_PATTERN.findall(line):
            _add(tok)

    if not files:
        files = ["src/main.py"]
    return files


def _extract_acceptance_criteria(raw_input: str) -> list[str]:
    """根据需求内容提炼验收条件。"""
    criteria: list[str] = []

    # 显式标记行
    explicit_lines = [
        line.strip()
        for line in raw_input.splitlines()
        if re.match(r"^\s*[-*]\s*(验收|acceptance|测试|test|验证|check)\b",
                     line, re.IGNORECASE)
        or re.match(r"^\s*(验收|acceptance)\s*:\s*", line, re.IGNORECASE)
    ]
    if explicit_lines:
        return explicit_lines

    # 功能动词标记行
    for line in raw_input.splitlines():
        line = line.strip()
        if not line:
            continue
        if re.search(r"(应当|需要|必须|应该|需要能够|支持|提供|实现|确保|保证)", line):
            criteria.append(line)

    if not criteria:
        return list(DEFAULT_ACCEPTANCE_TEMPLATES)
    return criteria


def _build_api_spec_section(raw_input: str, files: list[str], acceptance: list[str]) -> Optional[str]:
    """构建 API 接口清单设计部分。

    对 Web/API/网关类项目强制生成接口清单，作为规划阶段的前置检查。
    包含冗余自检：每个端点必须说明"为什么需要这个独立接口而非在现有接口扩展字段"。

    Returns:
        API spec section string, or None if not an API project.
    """
    if not _detect_api_project(raw_input):
        return None

    lines: list[str] = []
    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    lines.append("## 6. API 接口清单设计（强制前置）")
    lines.append("")
    lines.append(f"> 自动生成于 {now}，由 spec_generator 检测需求包含 API 关键词后触发。")
    lines.append("> **规则：先用标准接口扩展字段，冗余则禁止新建端点。**")
    lines.append("")

    # 列出 OpenAI 标准端点作为 baseline
    lines.append("### 6.1 标准接口对照表（OpenAI 兼容 baseline）")
    lines.append("")
    lines.append("| 方法 | 端点 | 说明 | 本项目 |")
    lines.append("|------|------|------|--------|")
    for method, path in _OPENAI_STANDARDS:
        # 检查需求中是否提及该端点
        mentioned = any(p.strip().lower() in raw_input.lower() for _, p in _OPENAI_STANDARDS if p == path)
        status = "📋 规划中" if mentioned else ""
        lines.append(f"| {method} | `{path}` | OpenAI 标准 | {status or '按需实现'} |")
    lines.append("")

    # 冗余自检 checklist
    lines.append("### 6.2 冗余自检（每个新建端点必须通过）")
    lines.append("")
    lines.append("新增端点前逐项回答：")
    lines.append("")
    lines.append("- [ ] 这个接口在 OpenAI 兼容 API 标准中存在吗？")
    lines.append("- [ ] 如果不存在，为什么行业里没有这个接口？")
    lines.append("- [ ] 已有的接口是否能通过加可选字段解决同样的需求？")
    lines.append("- [ ] 如果不新建端点就无法满足，理由是什么？")
    lines.append("")
    lines.append('**通过条件：** 前两个答案包含"存在"/"不知道"且第三个答案为"能" \u2192 **禁止新建端点**。')
    lines.append("")

    # 预留接口设计表格（开发者填写）
    lines.append("### 6.3 项目接口规划表（开发者填写）")
    lines.append("")
    lines.append("| # | 端点 | 方法 | 用途 | 来源(标准/项目特需) | 冗余理由 |")
    lines.append("|---|------|------|------|---------------------|----------|")
    lines.append(f'> 提示：先填第 2、3、4 列。第 5 列如果写"项目特需"，必须说明为什么扩展标准字段不够。')
    lines.append("")

    return "\n".join(lines)


def _build_spec_doc(raw_input: str, files: list[str], acceptance: list[str]) -> str:
    """生成结构化 Markdown 规格文档。"""
    lines: list[str] = []
    lines.append("# 需求规格文档")
    lines.append("")

    # 1. 需求概述
    summary = ""
    for line in raw_input.splitlines():
        stripped = line.strip()
        if stripped:
            summary = stripped
            break
    if not summary:
        summary = raw_input.strip() or "(未提供需求描述)"

    lines.append("## 1. 需求概述")
    lines.append("")
    lines.append(summary)
    lines.append("")

    # 2. 功能需求
    lines.append("## 2. 功能需求")
    lines.append("")
    func_items = [
        line.strip()
        for line in raw_input.splitlines()
        if line.strip()
        and re.search(r"(实现|增加|新增|修改|删除|优化|重构|支持|提供|添加)", line.strip())
    ]
    if func_items:
        for i, item in enumerate(func_items, 1):
            lines.append(f"{i}. {item}")
    else:
        lines.append("1. 按原始需求描述实现对应功能")
    lines.append("")

    # 3. 涉及文件
    lines.append("## 3. 涉及文件")
    lines.append("")
    for f in files:
        lines.append(f"- `{f}`")
    lines.append("")

    # 4. 非功能约束
    lines.append("## 4. 非功能约束")
    lines.append("")
    lines.append("- 保持现有代码风格与项目结构一致")
    lines.append("- 变更不可引入语法错误或编译失败")
    lines.append("- 新增逻辑应具备可测试性")
    lines.append("")

    # 5. 验收条件
    lines.append("## 5. 验收条件")
    lines.append("")
    for c in acceptance:
        lines.append(f"- [ ] {c}")
    lines.append("")

    # 6. API 接口清单（自动检测）
    api_spec = _build_api_spec_section(raw_input, files, acceptance)
    if api_spec:
        lines.append(api_spec)

    return "\n".join(lines)


def generate_spec(
    raw_input: str, files: Optional[list[str]] = None,
) -> dict:
    """生成结构化规格文档。

    Returns:
        {"spec_doc": str, "acceptance": list[str], "estimated_files": list[str]}
    """
    raw_input = raw_input.strip()
    if not raw_input:
        return {
            "spec_doc": "# 需求规格文档\n\n## 1. 需求概述\n\n(未提供需求描述)\n",
            "acceptance": list(DEFAULT_ACCEPTANCE_TEMPLATES),
            "estimated_files": ["src/main.py"],
        }
    estimated_files = _extract_files(raw_input, files)
    acceptance = _extract_acceptance_criteria(raw_input)
    spec_doc = _build_spec_doc(raw_input, estimated_files, acceptance)

    # 返回标记位：是否需要审查接口清单
    needs_api_review = _detect_api_project(raw_input)

    return {
        "spec_doc": spec_doc,
        "acceptance": acceptance,
        "estimated_files": estimated_files,
        "needs_api_review": needs_api_review,
    }


def _spec_dir(project: str) -> Path:
    return ROOT / "projects" / project / "specs"


def cmd_generate(args: argparse.Namespace) -> int:
    """输出 JSON 格式规格。"""
    result = generate_spec(args.text, args.files)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_save(args: argparse.Namespace) -> int:
    """生成规格 + 存为文件。"""
    result = generate_spec(args.text, args.files)
    sd = _spec_dir(args.project)
    sd.mkdir(parents=True, exist_ok=True)

    # 按时间戳命名
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    spec_path = sd / f"spec_{ts}.md"
    spec_path.write_text(result["spec_doc"], encoding="utf-8")

    # 同时保存 JSON 元数据
    meta_path = sd / f"spec_{ts}.json"
    meta_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    msg_parts = [f"规格文档已保存: {spec_path}"]
    if result.get("needs_api_review"):
        msg_parts.append("⚠️ 需要审查接口清单（API/网关类项目）")
    info(args.project, "PLAN", " | ".join(msg_parts))
    print(json.dumps({
        "passed": True,
        "spec_path": str(spec_path),
        "meta_path": str(meta_path),
        "file_count": len(result["estimated_files"]),
        "acceptance_count": len(result["acceptance"]),
        "needs_api_review": result.get("needs_api_review", False),
    }, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="规格文档生成器")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_gen = sub.add_parser("generate")
    p_gen.add_argument("text", help="需求描述文本")
    p_gen.add_argument("--files", nargs="*", default=None, help="涉及文件列表")

    p_save = sub.add_parser("save")
    p_save.add_argument("project")
    p_save.add_argument("text", help="需求描述文本")
    p_save.add_argument("--files", nargs="*", default=None, help="涉及文件列表")

    args = ap.parse_args()
    if args.cmd == "generate":
        return cmd_generate(args)
    elif args.cmd == "save":
        return cmd_save(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
