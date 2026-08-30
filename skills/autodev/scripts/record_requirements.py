#!/usr/bin/env python3
"""需求卡片生成器 — 将已理解的需求转成标准格式。

原理：小美（我）和用户对话时已经理解了需求，不需要再调 LLM。
本脚本只是把已理解的结构化信息转成标准卡片，供 autodev 后续使用。

用法:
  record_requirements.py --project myapp --text "xxx"                          # 快速
  record_requirements.py --project myapp --text "xxx" --kind bug --priority P1  # 带分类
  record_requirements.py --project myapp --text "xxx" --kind feat --files a.py b.py
  record_requirements.py --project myapp --text "xxx" --acceptance "能跑" "不崩"
  record_requirements.py --project myapp --text "xxx" --spec                   # 同时生成规格文档

种类: feat / bug / refactor / opt / chore
优先级: P0 / P1 / P2 / P3 / P4
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

HERMES_HOME = Path(os.environ.get("HERMES_HOME", str(Path.home())))
ROOT = HERMES_HOME / ".autodev"

sys.path.insert(0, str(Path(__file__).parent))
from log import info, warn  # noqa: WPS433
from notify import notify  # noqa: WPS433

KIND_NAMES = {
    "feat": "功能需求",
    "bug": "问题修复",
    "refactor": "重构改进",
    "opt": "性能优化",
    "chore": "工程维护",
}

PRIORITY_ORDER = {"P0": 0, "P1": 1, "P2": 2, "P3": 3, "P4": 4}


def project_requirements_dir(name: str) -> Path:
    p = ROOT / "projects" / name / "requirements"
    p.mkdir(parents=True, exist_ok=True)
    return p


def next_seq(req_dir: Path, prefix: str) -> int:
    today = datetime.now().strftime("%Y%m%d")
    existing = sorted(req_dir.glob(f"{prefix}-{today}-*.md"))
    return len(existing) + 1


def build_req_md(
    text: str, kind: str, priority: str,
    files: list[str], acceptance: list[str],
) -> str:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    kind_name = KIND_NAMES.get(kind, "需求")
    lines = [
        f"# {kind_name}: {text}",
        "",
        f"- **类型**: {kind_name} ({kind})",
        f"- **优先级**: {priority}",
        f"- **创建时间**: {ts}",
        f"- **状态**: pending",
        f"- **来源**: conversation",
        "",
        "## 描述",
        "",
        text,
        "",
    ]
    if files:
        lines.append("## 涉及文件")
        lines.append("")
        for f in files:
            lines.append(f"- `{f}`")
        lines.append("")
    if acceptance:
        lines.append("## 验收标准")
        lines.append("")
        for a in acceptance:
            lines.append(f"- [ ] {a}")
        lines.append("")
    return "\n".join(lines)


def update_requirements_index(req_dir: Path, req_file: str, kind: str, priority: str) -> None:
    idx = req_dir / "INDEX.md"
    lines = []
    if idx.exists():
        text = idx.read_text(encoding="utf-8")
        # 检查是否已有表头
        if "| 文件 | 类型 | 优先级 | 状态 |" not in text:
            # 旧格式迁移
            lines = text.rstrip().split("\n")
            # 插入新表头
            new_lines = []
            for ln in lines:
                if ln.startswith("| 文件 | 类型 | 状态 |"):
                    new_lines.append("| 文件 | 类型 | 优先级 | 状态 |")
                elif ln.startswith("|------|------|------|"):
                    new_lines.append("|------|------|--------|------|")
                else:
                    new_lines.append(ln)
            lines = new_lines
        else:
            lines = text.rstrip().split("\n")
    else:
        lines = ["# 需求索引", "", "| 文件 | 类型 | 优先级 | 状态 |", "|------|------|--------|------|"]

    if f"{req_file} |" not in "\n".join(lines):
        lines.append(f"| {req_file} | {kind} | {priority} | pending |")
        idx.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _call_spec_generator(project: str, text: str, files: list[str]) -> str | None:
    """调 spec_generator.py 生成规格文档，返回 spec 文件路径。"""
    script = Path(__file__).parent / "spec_generator.py"
    cmd = [sys.executable, str(script), "save", project, text]
    if files:
        cmd += ["--files"] + files
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        if r.returncode == 0:
            result = json.loads(r.stdout)
            return result.get("spec_path")
        warn(project, "STEP0", f"规格生成失败: {r.stderr.strip()[:200]}")
    except Exception as e:
        warn(project, "STEP0", f"规格生成异常: {e}")
    return None


def _refresh_requirements_doc(project: str) -> str | None:
    """建卡后刷新唯一权威需求文档 REQUIREMENTS.md。"""
    script = Path(__file__).parent / "requirements_doc.py"
    if not script.exists():
        warn(project, "STEP0", "requirements_doc.py 不存在，跳过需求文档刷新")
        return None
    try:
        r = subprocess.run(
            [sys.executable, str(script), "update", "--project", project],
            capture_output=True, text=True, timeout=15,
        )
        if r.returncode == 0:
            result = json.loads(r.stdout)
            return result.get("doc")
        warn(project, "STEP0", f"需求文档刷新失败: {r.stderr.strip()[:200]}")
    except Exception as e:
        warn(project, "STEP0", f"需求文档刷新异常: {e}")
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description="需求卡片生成器")
    ap.add_argument("--project", required=True)
    ap.add_argument("--text", required=True, help="需求描述文本")
    ap.add_argument("--kind", default="feat",
                    choices=["feat", "bug", "refactor", "opt", "chore"],
                    help="需求种类")
    ap.add_argument("--priority", default="P2",
                    choices=["P0", "P1", "P2", "P3", "P4"],
                    help="优先级")
    ap.add_argument("--files", nargs="*", default=[], help="涉及文件")
    ap.add_argument("--acceptance", nargs="*", default=[], help="验收条件")
    ap.add_argument("--spec", action="store_true", help="同时生成规格文档")
    ap.add_argument("--no-register", action="store_true", help="不登记到 config.json")
    args = ap.parse_args()

    req_dir = project_requirements_dir(args.project)
    seq = next_seq(req_dir, "REQ")
    ts = datetime.now().strftime("%Y%m%d")
    prefix = args.kind.upper()
    fname = f"REQ-{ts}-{seq:03d}.md"
    fpath = req_dir / fname

    fpath.write_text(
        build_req_md(args.text, args.kind, args.priority, args.files, args.acceptance),
        encoding="utf-8",
    )
    update_requirements_index(req_dir, fname, args.kind, args.priority)

    # 登记项目到 config.json
    if not args.no_register:
        config_path = ROOT / "config.json"
        if config_path.exists():
            cfg = json.loads(config_path.read_text(encoding="utf-8"))
            if args.project not in cfg.get("projects", []):
                cfg.setdefault("projects", []).append(args.project)
                config_path.write_text(
                    json.dumps(cfg, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )

    # 可选：生成规格文档
    spec_path = None
    if args.spec:
        spec_path = _call_spec_generator(args.project, args.text, args.files)

    # 建卡后刷新唯一权威需求文档（张老师意见 #1）
    doc_path = _refresh_requirements_doc(args.project)
    # PRD 数据节同步刷新（L3 产品文档，2026-08-26 三层体系）
    try:
        import subprocess as _sp
        _sp.run([sys.executable, str(Path(__file__).parent / "prd_generator.py"),
                 "build", "--project", args.project], capture_output=True, timeout=30)
    except Exception:
        pass

    info(args.project, "STEP0", f"新建 {args.kind} 需求卡: {fname} ({args.priority})")
    notify(args.project, "", f"创建{args.kind}需求", args.text[:120], "创建")
    result = {
        "passed": True,
        "req_file": fname,
        "kind": args.kind,
        "priority": args.priority,
        "spec_path": spec_path,
        "doc_path": doc_path,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())