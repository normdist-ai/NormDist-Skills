#!/usr/bin/env python3
"""C 阶段需求对标检查器 — 两层验证（张老师 2026-08-26 意见 #2a）。

第 1 层（任务卡级）：
  对每条需求检查关联任务是否 completed；汇总 acceptance 验收项完成情况。
第 2 层（代码级上下文）：
  对「已 implemented 但未被 verified」的需求，自动派发 IDE 审查任务，
  让 IDE 对照 REQUIREMENTS.md 审查实际代码偏差，写出 deviation 报告。

用法:
  requirements_check.py check --project X [--verbose]         # 两层检查，返回 JSON 报告
  requirements_check.py task --project X [--req REQ-xxx]      # 为未验证需求生成 IDE 审查任务
  requirements_check.py status --project X                    # 打印需求状态摘要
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

REQ_ID_RE = re.compile(r"REQ-\d{8}-\d{3}")
TASK_INDEX_RE = re.compile(r"^\| (T-[^|]+) \| ([^|]+) \| ([^|]+) \|")


def project_path(proj: str) -> Path:
    return ROOT / "projects" / proj


def load_requirements_doc(proj: str) -> dict | None:
    """读取 REQ 聚合文档（若存在）。"""
    doc = project_path(proj) / "requirements" / "REQUIREMENTS.md"
    if not doc.exists():
        return None
    text = doc.read_text(encoding="utf-8")
    return {
        "path": str(doc.relative_to(ROOT)),
        "raw": text,
        "updated_at": _extract_timestamp(text),
    }


def _extract_timestamp(text: str) -> str | None:
    m = re.search(r"最后更新:\s*([^\n]+)", text)
    return m.group(1).strip() if m else None


def parse_requirements(proj: str) -> list[dict]:
    """解析 requirements/INDEX.md 返回需求列表（不含状态推断，只读表）。"""
    idx = project_path(proj) / "requirements" / "INDEX.md"
    if not idx.exists():
        return []
    out: list[dict] = []
    for line in idx.read_text(encoding="utf-8").splitlines():
        if not line.startswith("| REQ-"):
            continue
        cols = [c.strip() for c in line.split("|")][1:-1]
        if len(cols) < 4:
            continue
        # cols: 文件 | 类型 | 优先级 | 状态
        out.append({
            "file": cols[0],
            "req_id": cols[0].replace(".md", ""),
            "type": cols[1],
            "priority": cols[2],
            "status": cols[3],
        })
    return out


def parse_tasks_index(proj: str) -> tuple[dict[str, list[dict]], list[dict]]:
    """解析 tasks/INDEX.md。返回 (REQ→任务映射, 所有任务列表)。"""
    idx = project_path(proj) / "tasks" / "INDEX.md"
    if not idx.exists():
        return {}, []
    mapping: dict[str, list[dict]] = {}
    all_tasks: list[dict] = []
    for line in idx.read_text(encoding="utf-8").splitlines():
        if not line.startswith(("| T-", "| RQA-")):
            continue
        cols = [c.strip() for c in line.split("|")][1:-1]
        if len(cols) < 3:
            continue
        task = {"task_id": cols[0], "title": cols[1], "status": cols[2]}
        if len(cols) >= 7:
            task["stage"] = cols[5]
            task["attempts"] = cols[6]
        all_tasks.append(task)
        for m in REQ_ID_RE.findall(task["title"]):
            mapping.setdefault(m, []).append(task)
    return mapping, all_tasks


def load_task_card(proj: str, task_id: str) -> str | None:
    card = project_path(proj) / "tasks" / f"{task_id}.md"
    if card.exists():
        return card.read_text(encoding="utf-8")
    return None


def count_checklist(text: str) -> tuple[int, int]:
    done = text.count("- [x]") + text.count("- [X]")
    total = done + text.count("- [ ]")
    return done, total


def check_acceptance(proj: str, req_id: str, tasks: list[dict]) -> tuple[int, int, list[dict]]:
    """统计关联任务的 checklist 完成情况（验收级）。"""
    total_done = 0
    total_all = 0
    details = []
    for t in tasks:
        card = load_task_card(proj, t["task_id"])
        if not card:
            details.append({"task": t["task_id"], "done": 0, "total": 0, "note": "无任务卡"})
            continue
        d, tot = count_checklist(card)
        total_done += d
        total_all += tot
        details.append({
            "task": t["task_id"],
            "done": d,
            "total": tot,
            "pct": round(d / tot * 100, 1) if tot else None,
            "note": None,
        })
    return total_done, total_all, details


def analyze_requirement(req: dict, tasks: list[dict]) -> dict:
    """单条需求对标分析（第 1 层）。"""
    all_completed = bool(tasks) and all(t["status"] == "completed" for t in tasks)
    any_task = bool(tasks)
    deviated = req["status"] == "deviation"
    verified = req["status"] == "verified"
    refused = req["status"] == "refused"

    needs_audit = any_task and all_completed and not verified and not refused and not deviated

    return {
        "req_id": req["req_id"],
        "priority": req["priority"],
        "type": req["type"],
        "status": req["status"],
        "has_task": any_task,
        "all_tasks_completed": all_completed,
        "deviated": deviated,
        "verified": verified,
        "needs_audit": needs_audit,
        "task_count": len(tasks),
    }


def cmd_check(proj: str, verbose: bool = False) -> int:
    """两层检查，输出 JSON 报告。"""
    doc = load_requirements_doc(proj)
    reqs = parse_requirements(proj)
    task_map, all_tasks = parse_tasks_index(proj)
    if not reqs and not doc:
        print(json.dumps({"passed": True, "empty": True, "note": "无 REQ 无需求文档"}, ensure_ascii=False))
        return 0

    analyses = []
    acceptance_detail: dict[str, dict] = {}
    for r in reqs:
        tasks = task_map.get(r["req_id"], [])
        analysis = analyze_requirement(r, tasks)
        analyses.append(analysis)
        if tasks:
            d, tot, details = check_acceptance(proj, r["req_id"], tasks)
            acceptance_detail[r["req_id"]] = {
                "done": d,
                "total": tot,
                "pct": round(d / tot * 100, 1) if tot else None,
                "details": details,
            }

    needs_audit = [a["req_id"] for a in analyses if a.get("needs_audit")]
    verified = [a["req_id"] for a in analyses if a["verified"]]
    deviated = [a["req_id"] for a in analyses if a["deviated"]]
    unplanned = [r for r in reqs if r["status"] in ("pending", "planned")]

    report = {
        "project": proj,
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "doc_updated_at": doc.get("updated_at") if doc else None,
        "summary": {
            "total_reqs": len(reqs),
            "verified": len(verified),
            "deviated": len(deviated),
            "needs_audit": len(needs_audit),
            "unplanned": len(unplanned),
        },
        "requirements": analyses,
        "acceptance": acceptance_detail,
        "unverified_implementation": needs_audit,
    }

    info(proj, "CHECK",
         f"需求对标: total={len(reqs)} verified={len(verified)} deviated={len(deviated)} "
         f"needs_audit={len(needs_audit)} unplanned={len(unplanned)}")

    print(json.dumps(report, ensure_ascii=False, indent=2))
    if verbose:
        for a in analyses:
            print(f"\n[{a['req_id']}] {a['status']} | tasks={a['task_count']} "
                  f"completed={a['all_tasks_completed']} needs_audit={a['needs_audit']}")
            if a["req_id"] in acceptance_detail:
                acc = acceptance_detail[a["req_id"]]
                print(f"   验收: {acc['done']}/{acc['total']} ({acc['pct']}%)")
    return 0


def cmd_task(proj: str, req_id: str | None = None) -> int:
    """为未验证的已实现需求创建 IDE 审查任务（第 2 层代码级）。"""
    sync_script = Path(__file__).parent / "sync_index.py"
    reqs = parse_requirements(proj)
    doc = load_requirements_doc(proj)
    if not doc:
        warn(proj, "CHECK", "无 REQUIREMENTS.md，跳过审查任务创建")
        return 1

    task_map, all_tasks = parse_tasks_index(proj)
    target_ids = [req_id] if req_id else None
    # 幂等保护：已存在（未完成/未failed终态）的 RQA 审查任务的需求不再重复建卡
    existing_rqa: dict[str, str] = {}
    for t in all_tasks:
        m = re.match(r"^RQA-\d+$", t["task_id"])
        if m:
            # 从标题提取 REQ ID（标题格式: "代码审查: REQ-xxx"）
            rm = REQ_ID_RE.search(t["title"])
            if rm and t["status"] not in ("failed",):
                existing_rqa[rm.group(0)] = t["task_id"]
    created = 0
    seq = _next_task_seq(proj, 0)
    for r in reqs:
        rid = r["req_id"]
        if target_ids and rid not in target_ids:
            continue
        if r["status"] in ("verified", "refused", "deviation"):
            continue
        if rid in existing_rqa:
            continue  # 已有未完成的审查任务，跳过
        tasks = task_map.get(rid, [])
        if not (tasks and all(t["status"] == "completed" for t in tasks)):
            continue
        created += 1
        tid = f"RQA-{seq:03d}"
        seq += 1
        detail = (
            f"[IDE 审查任务] 对照 {proj} 的唯一权威需求文档 "
            f"`requirements/REQUIREMENTS.md` 审查实际代码实现，确认需求 "
            f"`{rid}` 的执行结果与需求完全一致，无遗漏无偏差。\n\n"
            f"审查目标：REQUIREMENTS.md 中 {rid} 条目\n"
            f"关联任务：{', '.join(t['task_id'] for t in tasks)}\n"
            f"产出：`reports/audit/{rid}_deviation.md`（列明：需求项、实际实现状态、"
            f"偏差（如有）、验收项逐一对照）\n\n"
            f"步骤：\n"
            f"1. 读取 requirements/REQUIREMENTS.md，定位 {rid}\n"
            f"2. 读取仓库源码，对照需求逐项验证\n"
            f"3. 若有偏差，记录到报告并标注 severity(high/med/low)\n"
            f"4. 无偏差则报告结论=pass"
        )
        cmd = [
            sys.executable, str(sync_script), "add",
            "--project", proj, "--id", tid, "--title", f"代码审查: {rid}",
            "--detail", detail, "--complexity", "M",
        ]
        import subprocess
        r2 = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        if r2.returncode == 0:
            info(proj, "CHECK", f"创建审查任务 {tid} → {rid}")
        else:
            warn(proj, "CHECK", f"创建审查任务失败 {tid}: {r2.stderr.strip()}")
    print(json.dumps({"passed": True, "created": created, "target": req_id or "all"}, ensure_ascii=False))
    return 0


def _next_task_seq(proj: str, start_from: int) -> int:
    """生成 RQA- 编号，保证递增。"""
    idx = project_path(proj) / "tasks" / "INDEX.md"
    max_n = start_from
    if idx.exists():
        for line in idx.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^\| (RQA-\d+)", line)
            if m:
                n = int(m.group(1).split("-")[1])
                max_n = max(max_n, n)
    return max_n + 1


def cmd_status(proj: str) -> int:
    reqs = parse_requirements(proj)
    if not reqs:
        print("无需求")
        return 1
    print(f"{'REQ ID':<22} {'STATUS':<12} {'PRIO':<4} {'TYPE'}")
    for r in reqs:
        print(f"{r['req_id']:<22} {r['status']:<12} {r['priority']:<4} {r['type']}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="C 阶段需求对标检查器")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_check = sub.add_parser("check", help="两层对标检查")
    p_check.add_argument("--project", required=True)
    p_check.add_argument("--verbose", "-v", action="store_true")
    p_task = sub.add_parser("task", help="为未验证需求创建 IDE 审查任务")
    p_task.add_argument("--project", required=True)
    p_task.add_argument("--req", default=None, help="指定单个 REQ，缺省全部")
    p_status = sub.add_parser("status", help="打印需求状态")
    p_status.add_argument("--project", required=True)
    args = ap.parse_args()
    if args.cmd == "check":
        return cmd_check(args.project, args.verbose)
    if args.cmd == "task":
        return cmd_task(args.project, args.req)
    return cmd_status(args.project)


if __name__ == "__main__":
    sys.exit(main())