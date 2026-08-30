#!/usr/bin/env python3
"""requirements-to-tasks.py — 需求转任务。

P 阶段第一环节：扫描 pending requirements，生成任务卡片。

流程:
  1. 读取 requirements/INDEX.md，找出状态为 pending 的需求
  2. 每个需求生成一个 T-xxx 任务卡片
  3. 更新 requirements/INDEX.md 状态为 planned
  4. 更新 tasks/INDEX.md 追加新任务

用法:
  python3 requirements-to-tasks.py <project>
"""
import json
import os
import sys
from pathlib import Path
from datetime import datetime

AUTODEV_DIR = Path(os.environ.get("HERMES_HOME", str(Path.home()))) / ".autodev"
SCRIPTS_DIR = Path(os.path.dirname(os.path.abspath(__file__)))

sys.path.insert(0, str(SCRIPTS_DIR))
from log import info, error, warn as warn_log  # noqa: WPS433


def log(msg: str) -> None:
    print(f"[req-to-tasks] {msg}")


def parse_table(path: Path) -> tuple[list[str], list[list[str]]]:
    """解析 markdown 表格，返回 (header, rows)。

    markdown "| A | B |" split 后 → ['', 'A', 'B', '']
    去除首尾空列。
    """
    if not path.exists():
        return [], []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("|") and "---" not in line:
            cols = [c.strip() for c in line.split("|")][1:-1]  # 去首尾空列
            return cols, []
    return [], []


def append_rows(path: Path) -> list[list[str]]:
    """解析表格数据行（跳过标题和分隔线），去首尾空列"""
    if not path.exists():
        return []
    rows = []
    seen_header = False
    HEADER_KEYWORDS = {"文件", "任务 ID"}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("|") and "---" not in line:
            cols = [c.strip() for c in line.split("|")][1:-1]
            # 跳过标题行（任一列含关键词）
            if any(kw in cols for kw in HEADER_KEYWORDS):
                seen_header = True
                continue
            if seen_header:
                rows.append(cols)
    return rows


def write_table(path: Path, header: list[str], rows: list[list[str]]) -> None:
    """写回 markdown 表格。确保列数一致，去首尾空列"""
    lines = [f"# {path.stem}", ""]
    lines.append("| " + " | ".join(header) + " |")
    lines.append("|" + "|".join(["---"] * len(header)) + "|")
    for row in rows:
        # 截断或补齐到 header 长度
        padded = (row + [""] * len(header))[:len(header)]
        lines.append("| " + " | ".join(padded) + " |")
    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def next_task_id(tasks_idx: Path) -> str:
    """生成下一个任务 ID (T-001, T-002, ...)"""
    rows = append_rows(tasks_idx)
    max_num = 0
    for row in rows:
        if row and row[0].startswith("T-"):
            try:
                max_num = max(max_num, int(row[0][2:]))
            except (ValueError, IndexError):
                pass
    return f"T-{max_num + 1:03d}"


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: requirements-to-tasks.py <project>")
        return 1

    proj = sys.argv[1]
    proj_dir = AUTODEV_DIR / "projects" / proj
    req_idx = proj_dir / "requirements" / "INDEX.md"
    tasks_idx = proj_dir / "tasks" / "INDEX.md"
    tasks_dir = proj_dir / "tasks"

    # 读 requirements 表头 + 数据行
    req_header, req_data_rows = parse_table(req_idx)
    req_all_rows = append_rows(req_idx)
    pending = [r for r in req_all_rows if "pending" in r]
    if not pending:
        log("无 pending requirements，跳过")
        return 0

    log(f"发现 {len(pending)} 个 pending requirements，开始转任务...")

    for req_row in pending:
        # polluted table 可能在首尾有额外空列，用位置查找：
        # 文件名 = 含 ".md" 的列; 类型 = 含 "feat"/"bug" 等; 优先级 = 含 "P1"/"P2"; 状态 = 含 "pending"
        fname = next((c for c in req_row if ".md" in c), "")
        req_type = next((c for c in req_row if c in ("feat", "bug", "fix", "refactor", "chore")), "feat")
        priority = next((c for c in req_row if c.startswith("P")), "P1")

        req_file = proj_dir / "requirements" / fname
        if not req_file.exists():
            log(f"  ⚠️ {fname} 不存在，跳过")
            continue
        req_content = req_file.read_text(encoding="utf-8")

        tid = next_task_id(tasks_idx)
        task_file = tasks_dir / f"{tid}.md"
        task_content = f"""# {tid}: 需求转化 — {fname}

## 来源
- **需求文件**: requirements/{fname}
- **类型**: {req_type}
- **优先级**: {priority}
- **转化时间**: {datetime.now().strftime('%Y-%m-%d %H:%M')}

## 需求原文

{req_content}

## 任务说明

> 此任务由 requirements/{fname} 自动转化生成。
> 执行阶段（D）需要：
> 1. 阅读上方需求原文
> 2. 拆解为具体实施步骤
> 3. 编写/修改代码
> 4. 满足验收标准

## 验收标准

（从需求原文中提取，由项目经理在执行阶段前补充具体验收项）

---

## 执行结果

| 字段 | 值 |
|------|------|
| 任务编号 | {tid} |
| 复杂度 | M |
| 执行状态 | pending |
| Worker | - |
"""
        task_file.write_text(task_content, encoding="utf-8")
        log(f"  ✅ {tid}: {fname} → {task_file}")

        # 日志：需求→任务转换
        info(proj, "STEP0", f"需求 {fname} → 任务 {tid} (时间={datetime.now().strftime('%H:%M:%S')})")

        # 更新 requirements/INDEX.md — 该需求改为 planned
        new_req_rows = []
        for r in req_all_rows:
            if fname in r:
                r[-1] = "planned"  # 状态在最后一列
            new_req_rows.append(r)
        write_table(req_idx, req_header, new_req_rows)

        # 追加到 tasks/INDEX.md
        tasks_header = ["任务 ID", "标题", "状态", "复杂度", "Worker", "阶段", "尝试"]
        tasks_rows = append_rows(tasks_idx)
        tasks_rows.append([tid, f"需求转化: {fname}", "pending", "M", "-", "do", "0"])
        write_table(tasks_idx, tasks_header, tasks_rows)

    log(f"完成: {len(pending)} 个需求已转任务")
    return 0


if __name__ == "__main__":
    sys.exit(main())