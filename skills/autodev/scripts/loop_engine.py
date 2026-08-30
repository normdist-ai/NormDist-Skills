#!/usr/bin/env python3
"""AutoDev PDCA 状态机引擎。

职责:
  - 维护当前项目所在的 PDCA 阶段
  - 提供 CLI 子命令: status / advance / set / next-task
  - 阶段定义: idle → step0 → planning → executing → checking → acting

状态持久化到 {project}/state.json。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

HERMES_HOME = Path(os.environ.get("HERMES_HOME", str(Path.home())))
ROOT = HERMES_HOME / ".autodev"
CONFIG_PATH = ROOT / "config.json"

# PDCA 阶段序列, 顺序不可打乱
STAGES: list[str] = [
    "idle",
    "step0",
    "planning",
    "executing",
    "checking",
    "acting",
]

STAGE_DESCRIPTIONS: dict[str, str] = {
    "idle": "空闲, 等待新需求或心跳",
    "step0": "需求提炼 (扫描对话/issue)",
    "planning": "PRD + 任务拆解",
    "executing": "派发 IDE 执行任务",
    "checking": "语法/冒烟/MoA 三层验证",
    "acting": "git push + skill-master 优化",
}


def project_path(name: str) -> Path:
    return ROOT / "projects" / name


def state_path(name: str) -> Path:
    return project_path(name) / "state.json"


def load_state(name: str) -> dict:
    p = state_path(name)
    if not p.exists():
        return {"project": name, "stage": "idle", "task_idx": 0, "attempts": 0}
    return json.loads(p.read_text(encoding="utf-8"))


def save_state(name: str, st: dict) -> None:
    p = state_path(name)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(st, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def advance_stage(name: str) -> str:
    """推进到下一阶段, 执行完毕回到 step0。

    进入 checking 阶段时自动触发需求对标检查（张老师意见 #2a）：
      - 调 requirements_check.py check 生成对标报告
      - 若存在 needs_audit 的需求，自动派发 IDE 审查任务
    """
    from log import info, warn  # noqa: WPS433
    from notify import notify  # noqa: WPS433
    import subprocess  # noqa: WPS433

    st = load_state(name)
    cur = st.get("stage", "idle")
    idx = STAGES.index(cur) if cur in STAGES else 0
    next_idx = idx + 1
    if next_idx >= len(STAGES):
        next_idx = 1
    next_stage = STAGES[next_idx]

    # checking 阶段钩子：需求对标检查
    if next_stage == "checking":
        _run_requirements_check(name)

    st["stage"] = next_stage
    st["attempts"] = 0
    save_state(name, st)
    info(name, "HEARTBEAT", f"阶段推进: {cur} → {next_stage}")
    return next_stage


def _run_requirements_check(project: str) -> None:
    """进入 checking 阶段时触发需求对标检查（第 1 层汇总 + 第 2 层派发审查任务）。"""
    from log import info, warn  # noqa: WPS433
    import subprocess  # noqa: WPS433
    scripts = Path(__file__).parent
    check_script = scripts / "requirements_check.py"
    if not check_script.exists():
        return
    r = subprocess.run(
        [sys.executable, str(check_script), "check", "--project", project],
        capture_output=True, text=True, timeout=30,
    )
    if r.returncode != 0:
        warn(project, "CHECK", f"requirements_check 失败: {r.stderr.strip()[:200]}")
        return
    try:
        report = json.loads(r.stdout)
    except json.JSONDecodeError:
        warn(project, "CHECK", f"requirements_check 输出非 JSON: {r.stdout[:200]}")
        return

    needs_audit = report.get("unverified_implementation", [])
    summary = report.get("summary", {})
    info(project, "CHECK",
         f"需求对标: total={summary.get('total_reqs')} verified={summary.get('verified')} "
         f"needs_audit={len(needs_audit)}")

    # 有未验证的实现 → 自动派发第 2 层审查任务
    if needs_audit:
        r2 = subprocess.run(
            [sys.executable, str(check_script), "task", "--project", project],
            capture_output=True, text=True, timeout=30,
        )
        if r2.returncode == 0:
            info(project, "CHECK", f"需求对标检查完成，已创建 {len(needs_audit)} 个审查任务")
        else:
            warn(project, "CHECK", f"创建审查任务失败: {r2.stderr.strip()[:200]}")


def cmd_status(args: list[str]) -> None:
    from log import info  # noqa: WPS433

    if not args:
        print("用法: loop_engine.py status <project>")
        sys.exit(1)
    name = args[0]
    st = load_state(name)
    info(name, "HEARTBEAT", f"当前阶段: {st.get('stage')}")
    print(json.dumps(st, ensure_ascii=False, indent=2))


def cmd_advance(args: list[str]) -> None:
    if not args:
        print("用法: loop_engine.py advance <project>")
        sys.exit(1)
    name = args[0]
    st = load_state(name)
    if st.get("stage") == "idle":
        print("状态机为 idle, 跳过 advance (等待心跳/新需求)")
        return
    new = advance_stage(name)
    print(f"advanced: {new}")


def _count_pending_tasks(project: str) -> int:
    """统计项目 pending/claimed/in_progress 任务数。
    合并 tasks/ + optimizations/ 两清单（2026-08-26：OPT 任务也是活）。"""
    count = 0
    sources = [
        (ROOT / "projects" / project / "tasks", 3),      # 7列: 状态在第4列(cols[3])
        (ROOT / "projects" / project / "optimizations", 4),  # 6列: 状态在第4位(cols[4])
    ]
    for d, status_idx in sources:
        idx = d / "INDEX.md"
        if not idx.exists():
            continue
        for line in idx.read_text(encoding="utf-8").splitlines():
            if line.startswith("|") and "---" not in line:
                cols = [c.strip() for c in line.split("|")]
                if len(cols) > status_idx:
                    if cols[status_idx] in ("pending", "claimed", "in_progress"):
                        count += 1
    return count


def cmd_auto_advance(args: list[str]) -> None:
    """自动推进 PDCA：根据任务状态决定是否 advance。

    逻辑:
      - executing + 有 pending 任务 → 不推进（还有活要干）
      - executing + 无 pending 任务 → advance 到 checking
      - 其他阶段 → 直接 advance
      - step0 + 有新 pending 任务 → advance 到 planning
      - step0 + 无新任务 → 保持 step0（进入 idle）
    """
    if not args:
        print("用法: loop_engine.py auto-advance <project>")
        sys.exit(1)
    name = args[0]
    st = load_state(name)
    stage = st.get("stage")

    if stage == "idle":
        print("状态机为 idle, 跳过 auto-advance")
        return

    pending = _count_pending_tasks(name)

    if stage == "executing":
        if pending > 0:
            print(f"executing 阶段仍有 {pending} 个未完成任务，跳过推进")
            return
        # 所有任务完成，推进到 checking
        new = advance_stage(name)
        print(f"auto-advance: 全部任务完成，推进 → {new}")
        return

    if stage == "step0":
        if pending == 0:
            print("step0: 无新待处理任务，进入 idle")
            st["stage"] = "idle"
            save_state(name, st)
            return
        # 有任务要处理，推进到 planning
        new = advance_stage(name)
        print(f"auto-advance: 有 {pending} 个待处理任务，推进 → {new}")
        return

    # 其他阶段（planning/checking/acting）直接推进
    new = advance_stage(name)
    print(f"auto-advance: 推进 → {new}")


def cmd_set(args: list[str]) -> None:
    if len(args) < 2:
        print("用法: loop_engine.py set <project> <stage>")
        sys.exit(1)
    name, stage = args[0], args[1]
    if stage not in STAGES:
        print(f"未知阶段: {stage} (可选: {', '.join(STAGES)})")
        sys.exit(1)
    st = load_state(name)
    st["stage"] = stage
    save_state(name, st)
    print(f"set {name} stage={stage}")


def cmd_list_projects(_args: list[str]) -> None:
    from log import info  # noqa: WPS433

    if not ROOT.exists():
        info("autodev", "INIT", "尚未初始化, 请先运行 init.py")
        return
    cfg_path = CONFIG_PATH
    projects: list = []
    if cfg_path.exists():
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        projects = cfg.get("projects", [])
        active = cfg.get("active_project")
    else:
        active = None
    # 兼容旧格式（字符串）和新格式（对象）
    names = [p["name"] if isinstance(p, dict) else p for p in projects]
    for name in sorted(names):
        st = load_state(name)
        marker = " ← active" if name == active else ""
        print(f"  {name:<24} stage={st.get('stage', '?')}{marker}")


def cmd_set_active(args: list[str]) -> None:
    """设置活跃项目（心跳触发 PDCA 时只推进此项目）。"""
    if not args:
        print("用法: loop_engine.py set-active <project>")
        sys.exit(1)
    name = args[0]
    cfg_path = Path(os.environ.get("HERMES_HOME", str(Path.home()))) / ".autodev" / "config.json"
    if not cfg_path.exists():
        print("config.json 不存在，请先运行 init.py")
        sys.exit(1)
    cfg = json.loads(cfg_path.read_text())
    projects = cfg.get("projects", [])
    # 兼容旧格式（字符串列表）和新格式（对象列表）
    project_names = [p["name"] if isinstance(p, dict) else p for p in projects]
    if name and name not in project_names:
        print(f"项目 {name} 不在 projects 列表中，请先添加")
        sys.exit(1)
    cfg["active_project"] = name
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
    print(f"active_project = {name}")


def cmd_get_active(_args: list[str]) -> None:
    """查看当前活跃项目。"""
    cfg_path = Path(os.environ.get("HERMES_HOME", str(Path.home()))) / ".autodev" / "config.json"
    if not cfg_path.exists():
        print("config.json 不存在")
        return
    cfg = json.loads(cfg_path.read_text())
    active = cfg.get("active_project")
    projects = cfg.get("projects", [])
    print(f"active_project = {active}")
    print("projects:")
    for p in projects:
        if isinstance(p, dict):
            path_exists = "📁" if Path(p["path"]).exists() else "❌"
            print(f"  {path_exists} {p['name']:20} {p['path']}")
        else:
            print(f"  ❓ {p}")


def main() -> None:
    if len(sys.argv) < 2:
        print("用法: loop_engine.py {status|advance|set|set-active|get-active|list} [args]")
        sys.exit(1)
    cmd = sys.argv[1]
    handlers: dict[str, callable] = {
        "status": cmd_status,
        "advance": cmd_advance,
        "auto-advance": cmd_auto_advance,
        "set": cmd_set,
        "set-active": cmd_set_active,
        "get-active": cmd_get_active,
        "list": cmd_list_projects,
    }
    handler = handlers.get(cmd)
    if not handler:
        print(f"未知子命令: {cmd}")
        sys.exit(1)
    handler(sys.argv[2:])


if __name__ == "__main__":
    main()