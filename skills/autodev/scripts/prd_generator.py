#!/usr/bin/env python3
"""PRD 生成器 — 从 REQUIREMENTS.md（需求登记册）生成专业产品需求文档。

三层需求体系（2026-08-26 张老师审查后确立）：
  L1 原始需求   requirements/REQ-*.md     用户原话，不可变，追溯用
  L2 需求登记册 requirements/REQUIREMENTS.md 聚合+状态+追溯矩阵（RTM）
  L3 产品文档   requirements/PRD.md       产品视角：背景/目标/用户/场景/范围/非功能

生成规则：
  - 数据节（需求总览/功能需求/非功能约束/里程碑/RTM）自动刷新，每次覆盖
  - 人工节（背景与目标/用户画像/竞品参考）首生成后保留，不覆盖人工编辑
  - PRD 内容追溯自 REQ 卡片原文，不凭空编造

用法:
  prd_generator.py build --project fallback            # 生成/刷新 PRD.md
  prd_generator.py build --project fallback --force    # 强制重建（丢弃人工节）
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

# 人工节标题（保留人工编辑，不自动覆盖）
HUMAN_SECTIONS = ["背景与目标", "用户画像", "竞品与参考系统"]

# 非功能需求识别关键词（从 REQ 描述中识别 NFR 线索）
NFR_PATTERNS = [
    (r"性能|延迟|响应时间|吞吐|并发", "性能", "指标见验收标准，需在 PRD 评审时量化"),
    (r"安全|加密|密钥|鉴权|token", "安全", "需明确数据加密与访问控制策略"),
    (r"可用性|降级|fallback|容错|重试", "可用性", "需定义降级链路与熔断阈值"),
    (r"响应式|移动端|移动|适配", "兼容性", "需列明目标设备与断点"),
    (r"日志|监控|告警|观测", "可观测性", "需定义日志格式与监控指标"),
]


def parse_requirements_md(proj: str) -> list[dict]:
    """从 REQUIREMENTS.md 解析需求条目（总览表 + 详细节）。"""
    doc = ROOT / "projects" / proj / "requirements" / "REQUIREMENTS.md"
    if not doc.exists():
        return []
    text = doc.read_text(encoding="utf-8")
    reqs: list[dict] = []
    # 总览表: | REQ ID | 摘要 | 类型 | 优先级 | 状态 | 关联任务 |
    in_table = False
    for line in text.splitlines():
        if line.startswith("| REQ-"):
            cols = [c.strip() for c in line.strip("|").split("|")]
            if len(cols) >= 6:
                reqs.append({
                    "id": cols[0], "summary": cols[1], "type": cols[2],
                    "priority": cols[3], "status": cols[4], "tasks": cols[5],
                })
            in_table = True
        elif in_table and not line.startswith("|"):
            in_table = False
    # 详细节: ### REQ-xxx — title ... **描述:** 正文
    cur_id = None
    desc_buf: list[str] = []
    for line in text.splitlines():
        m = re.match(r"^### (REQ-\S+) — (.+)$", line)
        if m:
            if cur_id:
                for r in reqs:
                    if r["id"] == cur_id:
                        r["description"] = "\n".join(desc_buf).strip()
            cur_id, desc_buf = m.group(1), []
            for r in reqs:
                if r["id"] == cur_id:
                    r["full_title"] = m.group(2)
            continue
        if cur_id:
            if line.startswith("## ") or line.startswith("### "):
                if cur_id:
                    for r in reqs:
                        if r["id"] == cur_id:
                            r["description"] = "\n".join(desc_buf).strip()
                cur_id, desc_buf = None, []
                continue
            desc_buf.append(line)
    if cur_id:
        for r in reqs:
            if r["id"] == cur_id:
                r["description"] = "\n".join(desc_buf).strip()
    return reqs


def extract_nfrs(reqs: list[dict]) -> list[tuple[str, str, str]]:
    """从需求描述中识别非功能需求线索。"""
    found: dict[str, tuple[str, str, list[str]]] = {}
    for r in reqs:
        desc = (r.get("description") or "") + " " + (r.get("summary") or "")
        for pat, cat, advice in NFR_PATTERNS:
            if re.search(pat, desc, re.IGNORECASE):
                if cat not in found:
                    found[cat] = (cat, advice, [])
                found[cat][2].append(r["id"])
    return [(c, a, ", ".join(ids)) for c, a, ids in found.values()]


def build_prd(proj: str, reqs: list[dict], prev_human: dict[str, str]) -> str:
    """组装 PRD 文档。"""
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    feat = [r for r in reqs]
    p0 = [r for r in reqs if r["priority"] == "P0"]
    done = [r for r in reqs if r["status"] == "verified"]
    nfrs = extract_nfrs(reqs)

    L: list[str] = []
    L.append(f"# {proj} 产品需求文档（PRD）")
    L.append("")
    L.append(f"> 自动生成于 {now}，数据节由 `prd_generator.py build` 刷新；追溯源：requirements/REQ-*.md → REQUIREMENTS.md。")
    L.append("> 人工节（背景与目标/用户画像/竞品与参考）由产品负责人维护，自动刷新不会覆盖。")
    L.append("")
    L.append("## 1. 背景与目标（人工维护）")
    L.append("")
    L.append(prev_human.get("背景与目标") or
             "（待产品负责人填写：为什么做这个产品/项目，解决什么问题，成功标准是什么。）")
    L.append("")
    L.append("## 2. 用户画像（人工维护）")
    L.append("")
    L.append(prev_human.get("用户画像") or
             "（待产品负责人填写：目标用户是谁，使用场景，核心痛点。）")
    L.append("")
    L.append("## 3. 竞品与参考系统（人工维护）")
    L.append("")
    L.append(prev_human.get("竞品与参考系统") or
             "（待产品负责人填写：对标产品，差异化定位。）")
    L.append("")
    L.append("## 4. 需求范围与优先级（自动）")
    L.append("")
    L.append(f"共 {len(feat)} 条需求：P0 {len([r for r in feat if r['priority']=='P0'])} 条，"
             f"P1 {len([r for r in feat if r['priority']=='P1'])} 条，"
             f"P2 {len([r for r in feat if r['priority']=='P2'])} 条；"
             f"已验证 {len(done)} 条。")
    L.append("")
    L.append("| REQ ID | 需求摘要 | 优先级 | 状态 | 关联任务 |")
    L.append("|---|---|---|---|---|")
    for r in feat:
        s = (r.get("summary") or "")[:50]
        L.append(f"| {r['id']} | {s} | {r['priority']} | {r['status']} | {r.get('tasks','-')} |")
    L.append("")
    if p0:
        L.append("**P0 关键路径**：" + "、".join(r["id"] for r in p0) + " —— 必须最先交付。")
        L.append("")
    L.append("## 5. 功能需求详述（自动）")
    L.append("")
    for r in feat:
        L.append(f"### {r['id']} — {(r.get('full_title') or r.get('summary',''))[:80]}")
        L.append("")
        L.append(f"- 优先级: {r['priority']} | 状态: {r['status']} | 关联任务: {r.get('tasks','-')}")
        desc = r.get("description", "").strip()
        if desc:
            L.append("")
            L.append(desc)
        L.append("")
    L.append("## 6. 非功能需求（自动识别，待评审量化）")
    L.append("")
    if nfrs:
        L.append("| 类别 | 约束要点 | 来源需求 |")
        L.append("|---|---|---|")
        for cat, advice, src in nfrs:
            L.append(f"| {cat} | {advice} | {src} |")
    else:
        L.append("（未从现有需求中识别到非功能约束线索——通常意味着 PRD 评审缺失，建议补充。）")
    L.append("")
    L.append("## 7. 需求追溯矩阵 RTM（自动）")
    L.append("")
    L.append("| REQ ID | 关联任务 | 任务状态 | 验证状态 |")
    L.append("|---|---|---|---|")
    for r in feat:
        tasks = r.get("tasks", "-") or "-"
        L.append(f"| {r['id']} | {tasks} | {r['status']} | "
                 f"{'✅' if r['status']=='verified' else '⏳' if 'implement' in r['status'] else '❌'} |")
    L.append("")
    L.append("## 8. 变更历史（自动）")
    L.append("")
    L.append(f"| 时间 | 动作 |")
    L.append(f"|---|---|")
    L.append(f"| {now} | PRD {'强制重建' if not prev_human else '刷新（人工节保留）'}，聚合 {len(feat)} 条需求 |")
    L.append("")
    return "\n".join(L)


def load_prev_human(prd_path: Path) -> dict[str, str]:
    """读取现有 PRD 的人工节内容（若存在）。"""
    if not prd_path.exists():
        return {}
    text = prd_path.read_text(encoding="utf-8")
    human: dict[str, str] = {}
    pat = re.compile(r"^## \d+\. (.+?)（人工维护）\s*$", re.MULTILINE)
    matches = list(pat.finditer(text))
    for i, m in enumerate(matches):
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        # 截到下一个 ## 节
        nxt = re.search(r"^## \d+\. ", text[start:], re.MULTILINE)
        if nxt:
            end = min(end, start + nxt.start())
        body = text[start:end].strip()
        # 跳过占位符
        if body and not body.startswith("（待产品负责人填写"):
            human[m.group(1)] = body
    return human


def cmd_build(proj: str, force: bool = False) -> int:
    reqs = parse_requirements_md(proj)
    if not reqs:
        warn(proj, "PLAN", "REQUIREMENTS.md 为空或不存在，先运行 requirements_doc.py update")
        return 1
    prd_path = ROOT / "projects" / proj / "requirements" / "PRD.md"
    prev_human = {} if force else load_prev_human(prd_path)
    doc = build_prd(proj, reqs, prev_human)
    prd_path.write_text(doc, encoding="utf-8")
    info(proj, "PLAN", f"PRD 生成: {prd_path}（{len(reqs)} 需求，人工节保留 {len(prev_human)}）")
    print(json.dumps({"passed": True, "prd": str(prd_path),
                      "reqs": len(reqs), "human_sections_kept": len(prev_human)},
                     ensure_ascii=False))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="PRD 生成器")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_build = sub.add_parser("build", help="生成/刷新 PRD.md")
    p_build.add_argument("--project", required=True)
    p_build.add_argument("--force", action="store_true", help="丢弃人工节强制重建")
    args = ap.parse_args()
    if args.cmd == "build":
        return cmd_build(args.project, args.force)
    return 1


if __name__ == "__main__":
    sys.exit(main())
