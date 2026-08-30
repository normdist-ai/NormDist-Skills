#!/usr/bin/env python3
"""唯一权威需求文档生成器 — 聚合 requirements/ 下 REQ 卡片为 REQUIREMENTS.md。

设计原则（张老师 2026-08-26 意见 #1）：
  - REQ 卡片是原始输入（可追溯），REQUIREMENTS.md 是唯一权威需求文档
  - 需求随时间演进，以最终版为准；变更历史保留在文档内
  - REQ↔任务映射从 tasks/INDEX.md 标题自动建立（"需求转化: REQ-xxx" / "REQ-xxx"）

状态机（需求级）：
  planned → implemented（关联任务 completed）→ verified（C 阶段对标通过）
  implemented/deviation → deviation（对标发现偏差）→ verified（修正后）
  refused（明确不做）

用法:
  requirements_doc.py update --project X                 # 重新聚合生成 REQUIREMENTS.md
  requirements_doc.py mark  --project X --req REQ-xxx --status verified [--note "..."]
                                                        # 更新需求状态（同步卡片+INDEX+文档）
  requirements_doc.py diff --project X                   # 打印当前聚合差异（调试）
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

HERMES_HOME = Path(os.environ.get("HERMES_HOME", str(Path.home())))
ROOT = HERMES_HOME / ".autodev"

sys.path.insert(0, str(Path(__file__).parent))
from log import info, warn  # noqa: WPS433

REQ_FILE_RE = re.compile(r"^REQ-\d{8}-\d{3}\.md$")
REQ_ID_RE = re.compile(r"REQ-\d{8}-\d{3}")
STATUS_ORDER = {"verified": 0, "implemented": 1, "planned": 2, "deviation": 3, "refused": 4, "pending": 5}
VALID_STATUS = set(STATUS_ORDER.keys())


# ---------- 解析 ----------

def parse_req_card(path: Path) -> dict | None:
    """解析 REQ 卡片 Markdown，返回结构化 dict。"""
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    head = {}
    body: list[str] = []
    in_front = True
    desc_started = False
    acceptance: list[str] = []
    in_acceptance = False

    for ln in lines:
        if in_front:
            if ln.startswith("# "):
                head["title"] = ln[2:].strip()
                continue
            m = re.match(r"^- \*\*([^:]+)\*\*:\s*(.+)$", ln)
            if m:
                key = m.group(1).strip().lower()
                head[key] = m.group(2).strip()
                continue
            if ln.startswith("## "):
                in_front = False
                in_acceptance = "验收" in ln
                continue
            continue
        # body
        if ln.startswith("## "):
            in_acceptance = "验收" in ln
            continue
        if in_acceptance:
            m = re.match(r"^- \[([ x])\]\s*(.+)$", ln)
            if m:
                acceptance.append(m.group(2).strip())
                continue
            if ln.strip():
                in_acceptance = False
                body.append(ln)
        elif ln.strip().startswith("- [ ]") or ln.strip().startswith("- [x]"):
            m = re.match(r"^- \[([ x])\]\s*(.+)$", ln.strip())
            if m:
                acceptance.append(m.group(2).strip())
        else:
            if ln.strip():
                body.append(ln)
            else:
                body.append("")

    if not head.get("title"):
        warn("REQ", "parse", f"卡片无标题: {path.name}")
        return None

    req_id = path.stem
    title = head.get("title", "").strip()
    # 历史卡标题可能为空（# 功能需求: 后换行），回退到 body 首非空行
    if not title or title.endswith(":"):
        for ln in body:
            if ln.strip():
                title = ln.strip()
                if len(title) > 80:
                    title = title[:80] + "…"
                break
    if not title:
        warn("REQ", "parse", f"卡片无标题: {path.name}")
        return None
    head["title"] = title
    return {
        "id": req_id,
        "title": head["title"],
        "type": head.get("类型", "feat"),
        "priority": head.get("优先级", "P2"),
        "created": head.get("创建时间", ""),
        "status": head.get("状态", "planned").strip(),
        "source": head.get("来源", ""),
        "acceptance": acceptance,
        "body": "\n".join(body).strip(),
        "path": str(path.relative_to(ROOT)),
    }


def parse_tasks_index(proj: str) -> dict[str, list[dict]]:
    """解析 tasks/INDEX.md，建立 REQ ID → [任务] 映射。"""
    idx = ROOT / "projects" / proj / "tasks" / "INDEX.md"
    mapping: dict[str, list[dict]] = {}
    if not idx.exists():
        return mapping
    for line in idx.read_text(encoding="utf-8").splitlines():
        if not line.startswith("| T-"):
            continue
        cols = [c.strip() for c in line.split("|")][1:-1]
        if len(cols) < 3:
            continue
        task_id, title, status = cols[0], cols[1], cols[2]
        for m in REQ_ID_RE.findall(title):
            mapping.setdefault(m, []).append({"task_id": task_id, "title": title, "status": status})
    return mapping


def list_req_cards(proj: str) -> list[Path]:
    req_dir = ROOT / "projects" / proj / "requirements"
    if not req_dir.exists():
        return []
    return sorted(p for p in req_dir.glob("REQ-*.md") if REQ_FILE_RE.match(p.name))


# ---------- 聚合 ----------

def infer_status(parsed: dict, tasks: list[dict]) -> str:
    """按卡片状态 + 任务状态推断需求最终状态。"""
    status = parsed.get("status", "planned").strip()
    if status in ("verified", "refused", "deviation"):
        return status
    if tasks and all(t["status"] == "completed" for t in tasks):
        # 卡片还标记 planned/pending 但任务全完成 → implemented
        if status in ("pending", "planned"):
            return "implemented"
    return status


def build_document(proj: str, reqs: list[dict], task_map: dict[str, list[dict]], prev_history: list[str]) -> str:
    """聚合 REQ 卡片 → REQUIREMENTS.md 全文。"""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines = [
        f"# {proj} 需求文档（唯一权威版）",
        "",
        f"> 本文档由 `requirements_doc.py` 自动聚合 `requirements/REQ-*.md` 生成，是{proj}的唯一权威需求来源。",
        "> REQ 卡片为原始输入用于追溯；需求演进与最终状态以此文档为准。",
        f"> 最后更新: {now}",
        "",
        "## 1. 需求总览",
        "",
        "| REQ ID | 需求摘要 | 类型 | 优先级 | 状态 | 关联任务 |",
        "|---|---|---|---|---|---|",
    ]
    for r in reqs:
        tasks = task_map.get(r["id"], [])
        status = infer_status(r, tasks)
        r["_status"] = status
        task_str = ", ".join(f"{t['task_id']}({t['status']})" for t in tasks) if tasks else "-"
        summary = r["title"].replace("|", "\\|")
        if len(summary) > 60:
            summary = summary[:60] + "…"
        lines.append(f"| {r['id']} | {summary} | {r['type']} | {r['priority']} | {status} | {task_str} |")

    lines += ["", "## 2. 详细需求", ""]
    for r in reqs:
        lines += [
            f"### {r['id']} — {r['title']}",
            "",
            f"- **类型**: {r['type']} | **优先级**: {r['priority']} | **状态**: {r['_status']}",
            f"- **创建**: {r['created']}",
        ]
        tasks = task_map.get(r["id"], [])
        if tasks:
            lines.append("- **关联任务**: " + ", ".join(f"{t['task_id']}({t['status']})" for t in tasks))
        lines.append("")
        if r["acceptance"]:
            lines.append("**验收标准:**")
            lines.append("")
            for a in r["acceptance"]:
                lines.append(f"- [ ] {a}")
            lines.append("")
        if r["body"]:
            lines.append("**描述:**")
            lines.append("")
            lines.append(r["body"])
            lines.append("")

    lines += ["## 3. 变更历史", "", "| 时间 | 变更 |", "|---|---|"]
    lines.append(f"| {now} | 自动聚合 {len(reqs)} 条需求 |")
    for h in prev_history:
        if h not in lines:
            lines.append(h)
    lines.append("")
    return "\n".join(lines)


def load_prev_history(doc_path: Path) -> list[str]:
    if not doc_path.exists():
        return []
    text = doc_path.read_text(encoding="utf-8")
    out = []
    in_hist = False
    for ln in text.splitlines():
        if ln.startswith("## 3. 变更历史"):
            in_hist = True
            continue
        if in_hist and ln.startswith("| "):
            out.append(ln)
    # 去掉自动聚合行（更新时间戳变了会重复）
    return [l for l in out if "自动聚合" not in l]


def cmd_update(proj: str) -> int:
    cards = list_req_cards(proj)
    if not cards:
        warn(proj, "STEP0", "无 REQ 卡片，跳过需求文档生成")
        return 1
    reqs = [r for c in cards if (r := parse_req_card(c)) is not None]
    task_map = parse_tasks_index(proj)
    req_dir = ROOT / "projects" / proj / "requirements"
    doc_path = req_dir / "REQUIREMENTS.md"
    prev = load_prev_history(doc_path)
    text = build_document(proj, reqs, task_map, prev)
    doc_path.write_text(text, encoding="utf-8")
    info(proj, "STEP0", f"需求文档已更新: {len(reqs)} 条需求 → {doc_path.relative_to(ROOT)}")
    print(json.dumps({"passed": True, "reqs": len(reqs), "doc": str(doc_path)}, ensure_ascii=False))
    return 0


def cmd_mark(proj: str, req_id: str, status: str, note: str = "") -> int:
    """更新单个需求状态：同步 REQ 卡片头部 + requirements/INDEX.md + 重新生成文档。"""
    if status not in VALID_STATUS:
        warn(proj, "STEP0", f"非法状态: {status} (可选: {sorted(VALID_STATUS)})")
        return 1
    req_dir = ROOT / "projects" / proj / "requirements"
    card = req_dir / f"{req_id}.md"
    if not card.exists():
        warn(proj, "STEP0", f"REQ 卡片不存在: {card}")
        return 1

    # 1. 更新卡片头部状态（保留其余内容）
    text = card.read_text(encoding="utf-8")
    new_text = re.sub(
        r"(^- \*\*状态\*\*:\s*).+$",
        lambda m: f"{m.group(1)}{status}",
        text,
        count=1,
        flags=re.MULTILINE,
    )
    if new_text == text:
        warn(proj, "STEP0", f"卡片 {req_id} 未找到状态行，追加")
        new_text = text.rstrip() + f"\n- **状态**: {status}\n"
    if note:
        new_text = new_text.rstrip() + f"\n- **状态备注**: {note}\n"
    card.write_text(new_text, encoding="utf-8")

    # 2. 更新 INDEX.md 状态列
    idx = req_dir / "INDEX.md"
    if idx.exists():
        idx_text = idx.read_text(encoding="utf-8")
        idx_text = re.sub(
            rf"^(\| {re.escape(req_id)} \|[^|]*\|[^|]*\|)\s*[^|]*(\s*\|.*)$",
            lambda m: f"{m.group(1)} {status}{m.group(2)}",
            idx_text,
            count=1,
            flags=re.MULTILINE,
        )
        idx.write_text(idx_text, encoding="utf-8")

    # 3. 重新生成文档（追加变更历史行）
    cards = list_req_cards(proj)
    reqs = [r for c in cards if (r := parse_req_card(c)) is not None]
    task_map = parse_tasks_index(proj)
    doc_path = req_dir / "REQUIREMENTS.md"
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    prev = load_prev_history(doc_path)
    note_str = f": {note}" if note else ""
    prev.insert(0, f"| {now} | {req_id} → {status}{note_str} |")
    text = build_document(proj, reqs, task_map, prev)
    doc_path.write_text(text, encoding="utf-8")

    info(proj, "STEP0", f"需求状态更新: {req_id} → {status}")
    print(json.dumps({"passed": True, "req": req_id, "status": status}, ensure_ascii=False))
    return 0


def cmd_diff(proj: str) -> int:
    cards = list_req_cards(proj)
    reqs = [r for c in cards if (r := parse_req_card(c)) is not None]
    task_map = parse_tasks_index(proj)
    for r in reqs:
        tasks = task_map.get(r["id"], [])
        status = infer_status(r, tasks)
        print(f"{r['id']:<22} {status:<12} {r['priority']:<4} {r['title'][:50]}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="唯一权威需求文档生成器")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_update = sub.add_parser("update", help="重新聚合生成 REQUIREMENTS.md")
    p_update.add_argument("--project", required=True)
    p_mark = sub.add_parser("mark", help="更新需求状态")
    p_mark.add_argument("--project", required=True)
    p_mark.add_argument("--req", required=True)
    p_mark.add_argument("--status", required=True, choices=sorted(VALID_STATUS))
    p_mark.add_argument("--note", default="")
    p_diff = sub.add_parser("diff", help="打印聚合摘要")
    p_diff.add_argument("--project", required=True)
    args = ap.parse_args()

    if args.cmd == "update":
        return cmd_update(args.project)
    if args.cmd == "mark":
        return cmd_mark(args.project, args.req, args.status, args.note)
    if args.cmd == "diff":
        return cmd_diff(args.project)
    return 1


if __name__ == "__main__":
    sys.exit(main())