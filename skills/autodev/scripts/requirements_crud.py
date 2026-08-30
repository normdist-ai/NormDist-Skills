#!/usr/bin/env python3
"""需求 CRUD 管理 — 需求的唯一管理入口（张老师 2026-08-26 意见：增删查改 + JSON 存储）。

需求存储双层结构：
  requirements/index.json        # 需求目录（列表+元数据，程序读写）
  requirements/REQ-<id>.json     # 需求详情（格式化 JSON，结构化字段）
  requirements/REQ-<id>.md       # 人类可读卡片（从 JSON 派生，追溯展示用）

命令:
  add     新增需求（自动生成 REQ-YYYYMMDD-NNN ID）
  list    查询需求（--status/--priority/--keyword 过滤）
  get     查看单条需求详情（JSON）
  update  修改需求字段（--set k=v ...；状态流转用 --status）
  delete  删除需求（默认软删 archived，--hard 物理删除）

状态机: planned → implemented → verified（deviation=有偏差待处理）
优先级: P0 > P1 > P2 > P3

每次变更自动:
  1. 写 index.json + 详情 JSON
  2. 同步派生 REQ-*.md 人类可读卡片
  3. 刷新 REQUIREMENTS.md（L2 登记册）
  4. 刷新 PRD.md 数据节（L3 产品文档）
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

HERMES_HOME = Path(os.environ.get("HERMES_HOME", str(Path.home())))
ROOT = HERMES_HOME / ".autodev"

sys.path.insert(0, str(Path(__file__).parent))
from log import info, warn, error  # noqa: WPS433

VALID_STATUS = ["planned", "implemented", "verified", "deviation", "archived"]
VALID_PRIORITY = ["P0", "P1", "P2", "P3"]

# 详情 JSON 的固定 schema（可扩展字段不受限，但核心字段必须有）
CORE_FIELDS = ["id", "title", "description", "type", "priority", "status",
               "created_at", "updated_at", "acceptance", "tasks", "history"]


def req_dir(proj: str) -> Path:
    d = ROOT / "projects" / proj / "requirements"
    d.mkdir(parents=True, exist_ok=True)
    return d


def load_index(proj: str) -> dict:
    """读需求目录 index.json。"""
    idx = req_dir(proj) / "index.json"
    if idx.exists():
        try:
            return json.loads(idx.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            warn(proj, "PLAN", "index.json 损坏，重建")
    return {"project": proj, "updated_at": "", "reqs": []}


def save_index(proj: str, index: dict) -> None:
    index["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    idx = req_dir(proj) / "index.json"
    idx.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")


def load_req(proj: str, req_id: str) -> dict | None:
    p = req_dir(proj) / f"{req_id}.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        error(proj, "PLAN", f"{req_id}.json 损坏")
        return None


def save_req(proj: str, req: dict) -> None:
    p = req_dir(proj) / f"{req['id']}.json"
    p.write_text(json.dumps(req, ensure_ascii=False, indent=2), encoding="utf-8")


def derive_md(proj: str, req: dict) -> None:
    """从 JSON 派生人类可读 Markdown 卡片（覆盖写）。"""
    lines = [f"# {req['title']}", "",
             f"- **类型**: {req.get('type','-')} | **优先级**: {req.get('priority','-')} | **状态**: {req.get('status','-')}",
             f"- **创建**: {req.get('created_at','-')} | **更新**: {req.get('updated_at','-')}",
             f"- **关联任务**: {', '.join(req.get('tasks', [])) or '-'}",
             ""]
    if req.get("acceptance"):
        lines.append("## 验收标准")
        lines.append("")
        for a in req["acceptance"]:
            lines.append(f"- [ ] {a}")
        lines.append("")
    lines.append("## 描述")
    lines.append("")
    lines.append(req.get("description", "") or "（无描述）")
    lines.append("")
    if req.get("history"):
        lines.append("## 变更历史")
        lines.append("")
        for h in req["history"][-10:]:
            lines.append(f"- {h}")
        lines.append("")
    (req_dir(proj) / f"{req['id']}.md").write_text("\n".join(lines), encoding="utf-8")


def _refresh_downstream(proj: str) -> None:
    """刷新 L2 登记册 + L3 PRD（失败不阻断，但记日志）。"""
    for script, args in [
        ("requirements_doc.py", ["update", "--project", proj]),
        ("prd_generator.py", ["build", "--project", proj]),
    ]:
        try:
            subprocess.run([sys.executable, str(Path(__file__).parent / script)] + args,
                           capture_output=True, timeout=60)
        except Exception as exc:
            warn(proj, "PLAN", f"刷新 {script} 失败: {exc}")


def next_id(proj: str) -> str:
    """REQ-YYYYMMDD-NNN，NNN 当日自增。"""
    today = datetime.now().strftime("%Y%m%d")
    index = load_index(proj)
    seq = 1
    for r in index["reqs"]:
        rid = r.get("id", "")
        m = re.match(rf"REQ-{today}-(\d+)$", rid)
        if m:
            seq = max(seq, int(m.group(1)) + 1)
    # 兼容旧 md-only 需求卡（无 json 的也算号）
    for p in req_dir(proj).glob(f"REQ-{today}-*.md"):
        m = re.match(rf"REQ-{today}-(\d+)", p.stem)
        if m:
            seq = max(seq, int(m.group(1)) + 1)
    return f"REQ-{today}-{seq:03d}"


def _require_json_exists(proj: str, req_id: str) -> dict | None:
    req = load_req(proj, req_id)
    if req is None:
        # 旧需求只有 md 卡：迁移
        md = req_dir(proj) / f"{req_id}.md"
        if md.exists():
            req = _migrate_md_card(proj, req_id, md)
    return req


def _migrate_md_card(proj: str, req_id: str, md: Path) -> dict | None:
    """旧 Markdown 需求卡 → JSON（一次性迁移）。"""
    sys.path.insert(0, str(Path(__file__).parent))
    from requirements_doc import parse_req_card
    parsed = parse_req_card(md)
    if not parsed:
        return None
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    req = {
        "id": req_id,
        "title": parsed.get("title", req_id),
        "description": parsed.get("description", ""),
        "type": parsed.get("type", "功能需求 (feat)"),
        "priority": parsed.get("priority", "P2"),
        "status": parsed.get("status", "planned"),
        "created_at": parsed.get("created", now),
        "updated_at": now,
        "acceptance": parsed.get("acceptance", []),
        "tasks": [],
        "history": [f"{now} 从 Markdown 卡片自动迁移为 JSON"],
    }
    save_req(proj, req)
    index = load_index(proj)
    if not any(r["id"] == req_id for r in index["reqs"]):
        index["reqs"].append({"id": req_id, "title": req["title"],
                              "priority": req["priority"], "status": req["status"]})
        save_index(proj, index)
    info(proj, "PLAN", f"旧卡片迁移: {req_id} → JSON")
    return req


# ============================================================
# 命令实现
# ============================================================

def cmd_add(args) -> int:
    proj = args.project
    rid = next_id(proj)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    req = {
        "id": rid,
        "title": args.title,
        "description": args.desc or "",
        "type": args.type,
        "priority": args.priority,
        "status": "planned",
        "created_at": now,
        "updated_at": now,
        "acceptance": [a.strip() for a in (args.accept or "").split(";") if a.strip()],
        "tasks": [],
        "history": [f"{now} 创建"],
    }
    save_req(proj, req)
    derive_md(proj, req)
    index = load_index(proj)
    index["reqs"].append({"id": rid, "title": req["title"],
                          "priority": req["priority"], "status": req["status"]})
    save_index(proj, index)
    _refresh_downstream(proj)
    info(proj, "PLAN", f"新增需求 {rid}: {args.title[:40]} ({args.priority})")
    print(json.dumps({"passed": True, "id": rid, "req": req}, ensure_ascii=False, indent=2))
    return 0


def cmd_list(args) -> int:
    proj = args.project
    # 优先 JSON 目录；若空则迁移扫描旧 md
    index = load_index(proj)
    if not index["reqs"]:
        mds = sorted(req_dir(proj).glob("REQ-*.md"))
        for md in mds:
            if not (req_dir(proj) / f"{md.stem}.json").exists():
                _migrate_md_card(proj, md.stem, md)
        index = load_index(proj)
    reqs = index["reqs"]
    if args.status:
        reqs = [r for r in reqs if r.get("status") == args.status]
    if args.priority:
        reqs = [r for r in reqs if r.get("priority") == args.priority]
    if args.keyword:
        kw = args.keyword.lower()
        reqs = [r for r in reqs if kw in r.get("title", "").lower()
                or kw in r.get("id", "").lower()]
    rows = [{"id": r["id"], "title": r.get("title", "")[:40],
             "priority": r.get("priority", "-"), "status": r.get("status", "-")}
            for r in reqs]
    print(json.dumps({"passed": True, "count": len(rows), "reqs": rows},
                     ensure_ascii=False, indent=2))
    return 0


def cmd_get(args) -> int:
    req = _require_json_exists(args.project, args.id)
    if req is None:
        print(json.dumps({"passed": False, "error": f"需求不存在: {args.id}"}))
        return 1
    print(json.dumps({"passed": True, "req": req}, ensure_ascii=False, indent=2))
    return  CRUD_GET_OK


CRUD_GET_OK = 0


def cmd_update(args) -> int:
    proj = args.project
    req = _require_json_exists(proj, args.id)
    if req is None:
        print(json.dumps({"passed": False, "error": f"需求不存在: {args.id}"}))
        return 1
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    changes = []
    # --set k=v
    for kv in args.set or []:
        k, _, v = kv.partition("=")
        k = k.strip()
        if k in ("id", "created_at"):
            continue
        old = req.get(k)
        if k == "acceptance" or k == "tasks":
            v = [x.strip() for x in v.split(";") if x.strip()]
        req[k] = v
        changes.append(f"{k}: {old} → {v}")
    # --status 状态机校验
    if args.status and args.status != req.get("status"):
        if args.status not in VALID_STATUS:
            print(json.dumps({"passed": False,
                              "error": f"非法状态 {args.status}，可选: {VALID_STATUS}"}))
            return 1
        changes.append(f"status: {req['status']} → {args.status}")
        req["status"] = args.status
    # --priority
    if args.priority and args.priority != req.get("priority"):
        if args.priority not in VALID_PRIORITY:
            print(json.dumps({"passed": False,
                              "error": f"非法优先级 {args.priority}，可选: {VALID_PRIORITY}"}))
            return 1
        changes.append(f"priority: {req['priority']} → {args.priority}")
        req["priority"] = args.priority
    if not changes:
        print(json.dumps({"passed": False, "error": "无变更"}))
        return 1
    req["updated_at"] = now
    req.setdefault("history", []).append(f"{now} " + "; ".join(changes))
    save_req(proj, req)
    derive_md(proj, req)
    # 同步目录
    index = load_index(proj)
    for r in index["reqs"]:
        if r["id"] == req["id"]:
            r.update({"title": req["title"], "priority": req["priority"],
                      "status": req["status"]})
    save_index(proj, index)
    _refresh_downstream(proj)
    info(proj, "PLAN", f"更新需求 {req['id']}: {'; '.join(changes)[:80]}")
    print(json.dumps({"passed": True, "id": req["id"], "changes": changes},
                     ensure_ascii=False, indent=2))
    return 0


def cmd_delete(args) -> int:
    proj = args.project
    req = _require_json_exists(proj, args.id)
    if req is None:
        print(json.dumps({"passed": False, "error": f"需求不存在: {args.id}"}))
        return 1
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if args.hard:
        for ext in (".json", ".md"):
            p = req_dir(proj) / f"{args.id}{ext}"
            p.unlink(missing_ok=True)
        index = load_index(proj)
        index["reqs"] = [r for r in index["reqs"] if r["id"] != args.id]
        save_index(proj, index)
        _refresh_downstream(proj)
        info(proj, "PLAN", f"物理删除需求 {args.id}")
        print(json.dumps({"passed": True, "id": args.id, "mode": "hard"}))
    else:
        req["status"] = "archived"
        req["updated_at"] = now
        req.setdefault("history", []).append(f"{now} 软删除（archived）")
        save_req(proj, req)
        derive_md(proj, req)
        index = load_index(proj)
        for r in index["reqs"]:
            if r["id"] == args.id:
                r["status"] = "archived"
        save_index(proj, index)
        _refresh_downstream(proj)
        info(proj, "PLAN", f"软删除需求 {args.id} → archived")
        print(json.dumps({"passed": True, "id": args.id, "mode": "archived"}))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="需求 CRUD 管理（JSON 存储）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("add", help="新增需求")
    p.add_argument("--project", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--desc", default="")
    p.add_argument("--type", default="功能需求 (feat)")
    p.add_argument("--priority", default="P2", choices=VALID_PRIORITY)
    p.add_argument("--accept", default="", help="验收标准，分号分隔")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("list", help="查询需求")
    p.add_argument("--project", required=True)
    p.add_argument("--status", default=None)
    p.add_argument("--priority", default=None)
    p.add_argument("--keyword", default=None)
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("get", help="需求详情（JSON）")
    p.add_argument("--project", required=True)
    p.add_argument("--id", required=True)
    p.set_defaults(func=cmd_get)

    p = sub.add_parser("update", help="修改需求")
    p.add_argument("--project", required=True)
    p.add_argument("--id", required=True)
    p.add_argument("--set", nargs="*", default=[], help="字段赋值 k=v（可多个）")
    p.add_argument("--status", default=None, choices=VALID_STATUS)
    p.add_argument("--priority", default=None, choices=VALID_PRIORITY)
    p.set_defaults(func=cmd_update)

    p = sub.add_parser("delete", help="删除需求（默认软删，--hard 物理删）")
    p.add_argument("--project", required=True)
    p.add_argument("--id", required=True)
    p.add_argument("--hard", action="store_true")
    p.set_defaults(func=cmd_delete)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
