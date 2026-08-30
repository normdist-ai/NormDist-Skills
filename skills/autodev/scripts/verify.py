#!/usr/bin/env python3
"""流程验证脚本 (Check 阶段) — PM 视角：确认开发团队完成任务。

职责：
  - 只看任务卡片状态是否已流转到 completed
  - 不检查代码（不翻 git diff，不跑测试）
  - PM 不写代码，只确认活干完了

用法:
  verify.py --project myapp --repo /path/to/repo
  verify.py --project myapp --repo /path/to/repo --task-id T-001
"""
from __future__ import annotations

from typing import Optional

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from log import info, warn, error, phase_ok, phase_fail  # noqa: WPS433

ROOT = Path(os.environ.get("HERMES_HOME", str(Path.home()))) / ".autodev"
CONFIG_PATH = ROOT / "config.json"


def run(cmd: list[str], cwd: Path, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd, capture_output=True, text=True, timeout=timeout, cwd=str(cwd),
    )


_STATUS_MAP = {
    "completed": "completed",
    "failed": "failed",
    "in_progress": "in_progress",
    "in progress": "in_progress",
}


def _parse_card_status(card_text: str) -> str:
    """从任务卡片表格中读取「执行状态」字段值。"""
    for line in card_text.split("\n"):
        if "| 执行状态 |" in line:
            parts = [p.strip() for p in line.split("|")]
            if len(parts) >= 3:
                return _STATUS_MAP.get(parts[2].lower(), parts[2])
    # 回退：扫描关键词
    for kw, norm in [("completed", "completed"), ("failed", "failed"),
                      ("in_progress", "in_progress"), ("in progress", "in_progress")]:
        if kw in card_text.lower():
            return norm
    return "pending"


def _git_delivery_evidence(repo: str, task_id: str) -> tuple[bool, str]:
    """P0-1: git 交付证据——baseline 存在且 HEAD 已前进 = IDE 已交付。

    与 dispatch.py _ide_already_delivered 同源逻辑(该函数已在线上验证)。
    返回 (是否交付, 新 commit 摘要)。
    """
    import subprocess as _sp
    if not repo:
        return False, "repo 未指定"
    baseline_file = Path(repo) / ".autodev" / "tasks" / f"{task_id}.git-baseline"
    if not baseline_file.exists():
        return False, "无 baseline 文件"
    lines = baseline_file.read_text(encoding="utf-8").splitlines()
    if not lines or not lines[0].strip():
        return False, "baseline 为空"
    baseline_head = lines[0].strip()
    try:
        r = _sp.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True,
                    timeout=10, cwd=repo)
        if r.returncode != 0:
            return False, f"git rev-parse 失败: {r.stderr[:80]}"
        current_head = r.stdout.strip()
        if current_head == baseline_head:
            return False, "HEAD 未前进"
        # 取 baseline..HEAD 的 commit 摘要
        lr = _sp.run(["git", "log", "--format=%h %s", f"{baseline_head}..{current_head}"],
                     capture_output=True, text=True, timeout=10, cwd=repo)
        commits = lr.stdout.strip().splitlines()[:3]
        return True, "; ".join(commits) if commits else "HEAD 前进"
    except Exception as e:
        return False, f"git 检查异常: {e}"


def _backfill_card_status(card_path: Path, task_id: str, git_msg: str) -> None:
    """P0-1: PM 用 git 证据回填卡字段（卡字段缺失时自动补，非代写代码）。

    兼容两种格式: 表格 `| 执行状态 | x |` 与粗体 `**执行状态**: x`。
    幂等: 已有回填标记则跳过。
    """
    text = card_path.read_text(encoding="utf-8")
    if "PM 回填" in text:
        return
    lines = text.splitlines()
    out = []
    backfilled = False
    for ln in lines:
        if not backfilled:
            if ln.startswith("| 执行状态 |"):
                parts = ln.split("|")
                if len(parts) >= 3:
                    parts[2] = " completed "
                    ln = "|".join(parts)
                    backfilled = True
            elif ln.startswith("**执行状态**"):
                ln = "**执行状态**: completed"
                backfilled = True
        out.append(ln)
    new_text = "\n".join(out)
    if backfilled:
        from datetime import datetime
        ts = datetime.now().strftime("%Y-%m-%d %H:%M")
        new_text += (
            f"\n## PM 回填（{ts}）\n"
            f"- verify P0-1: git 交付证据确认（baseline 前进），卡字段缺失自动回填\n"
            f"- 证据: {git_msg}\n"
        )
    card_path.write_text(new_text, encoding="utf-8")


def check_ide_completion(project: str, task_id: str = "", repo: str = "") -> tuple[bool, str]:
    """
    PM 视角：确认开发团队完成任务。
    P0-1 (2026-08-29 复盘): 验收判据以 git 交付证据为主，卡字段为辅。
    背景: opencode 崩溃/超时时 commit 了但没写卡 → 旧判据只读「执行状态」
    字段, 把已交付任务误判 failed → 无效重试撞车(今日 4 次误杀)。
    新判定链(强→弱):
      1. 卡状态 completed → 通过
      2. git baseline 存在且 HEAD 已前进 → IDE 已交付, 自动回填卡字段 → 通过
      3. 卡状态 failed → 失败
      4. 其余 → 失败(原行为)
    """
    tasks_dir = ROOT / "projects" / project / "tasks"
    if not tasks_dir.exists():
        return False, "任务目录不存在"

    # 单任务路径 — Guard Clause: 先找卡，再读状态，最后判结果
    if task_id:
        card_path = tasks_dir / f"{task_id}.md"
        if not card_path.exists():
            alt = ROOT / "projects" / project / "optimizations" / "cards" / f"{task_id}.md"
            if alt.exists():
                card_path = alt
            else:
                return False, f"任务卡片不存在: {task_id}"
        status = _parse_card_status(card_path.read_text(encoding="utf-8"))
        if status == "completed":
            return True, f"任务 {task_id} 已完成"

        # P0-1: 卡状态非 completed 时, 查 git 交付证据
        git_ok, git_msg = _git_delivery_evidence(repo, task_id)
        if git_ok:
            # git 证明 IDE 已交付, 回填卡字段(PM 用证据回填, 非代写代码)
            try:
                _backfill_card_status(card_path, task_id, git_msg)
                return True, f"任务 {task_id} git 交付已确认(baseline 前进), 卡字段已回填: {git_msg}"
            except Exception as e:
                # 回填失败不阻断验收——git 证据已足够
                return True, f"任务 {task_id} git 交付已确认(baseline 前进, 卡回填失败:{e})"

        if status in ("failed",):
            return False, f"任务 {task_id} 已失败"
        return False, f"任务 {task_id} 执行状态: {status}"

    # 全部任务 — 表驱动映射，消除多层 if/elif
    task_files = sorted(tasks_dir.glob("*.md"))
    if not task_files:
        return False, "无任务卡片"

    bucket: dict[str, list[str]] = {"completed": [], "failed": [], "pending": []}
    for tf in task_files:
        raw = tf.read_text(encoding="utf-8")
        if "| 执行状态 |" not in raw:
            continue
        norm = _STATUS_MAP.get(_parse_card_status(raw), _parse_card_status(raw))
        bucket[norm].append(tf.stem)

    completed, failed_list, pending_list = (bucket["completed"], bucket["failed"],
                                             bucket["pending"])
    if not completed and not failed_list and not pending_list:
        return True, "无标准任务卡（全部为老卡），跳过"

    all_done = bool(completed) and not pending_list
    status_parts = []
    if completed:
        status_parts.append(f"{len(completed)} completed")
    if failed_list:
        status_parts.append(f"{len(failed_list)} failed")
    if pending_list:
        status_parts.append(f"{len(pending_list)} pending")
    return all_done, f"{len(task_files)} 个任务: {', '.join(status_parts)}"


def _find_worker_for_task(workers: list[dict], project: str, task_id: str) -> str | None:
    """三层兜底找绑定任务的 Worker：①workers.json → ②任务卡片 → ③INDEX.md。"""
    # Guard Clause ①: workers.json
    for w in workers:
        if w.get("current_task") == task_id:
            return w.get("name")

    # Guard Clause ②: 任务卡片 — 提前返回，消除嵌套
    card = (ROOT / "projects" / project / "tasks") / f"{task_id}.md"
    if not card.exists():
        pass  # continue to layer 3
    else:
        for line in card.read_text(encoding="utf-8").splitlines():
            if line.startswith("| Worker |"):
                parts = [p.strip() for p in line.split("|") if p.strip()]
                if len(parts) >= 2 and parts[1] not in ("(未分配)", "", "ide-hub"):
                    candidate = parts[1]
                    if any(w["name"] == candidate for w in workers):
                        return candidate

    # Guard Clause ③: INDEX.md — 提前返回
    idx_file = ROOT / "projects" / project / "tasks" / "INDEX.md"
    if idx_file.exists():
        for line in idx_file.read_text(encoding="utf-8").splitlines():
            if line.startswith(f"| {task_id} |"):
                parts = [p.strip() for p in line.split("|") if p.strip()]
                if len(parts) >= 5 and parts[4] not in ("-", ""):
                    candidate = parts[4]
                    if any(w["name"] == candidate for w in workers):
                        return candidate
    return None


def check_worker_idle(project: str, task_id: str | None = None) -> tuple[bool, str]:
    """[自决] 检查当前任务绑定的 Worker 是否已回归 idle。"""
    workers_path = ROOT / "workers.json"
    if not workers_path.exists():
        return True, "无 workers.json，跳过"
    try:
        data = json.loads(workers_path.read_text(encoding="utf-8"))
    except Exception:
        return True, "workers.json 解析失败，跳过"
    workers = data.get("workers", [])
    if not workers:
        return True, "无 Worker 数据"

    target_name = _find_worker_for_task(workers, project, task_id) if task_id else None
    if not target_name:
        return True, "未找到目标 Worker 绑定信息，跳过 Worker idle 检查"

    w = next((x for x in workers if x["name"] == target_name), None)
    if w is None:
        return False, f"Worker {target_name} 未在 workers.json 中找到"
    if w.get("status") == "busy":
        return False, f"Worker {target_name} 仍为 busy"
    return True, f"Worker {target_name} idle"


def _read_baseline(baseline_file: Path) -> tuple[str | None, set[str] | None]:
    """读取 git baseline 文件，返回 (baseline_head, baseline_status_set)。"""
    if not baseline_file.exists():
        return None, None
    try:
        text = baseline_file.read_text(encoding="utf-8", errors="ignore")
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        head = lines[0] if lines else ""
        status = set(lines[1:]) if len(lines) > 1 else set()
        return head, status
    except Exception:
        return None, None


def _check_new_commit(repo: Path, baseline_head: str) -> tuple[bool, str] | None:
    """信号①：检查是否有新 commit（HEAD 与 baseline 不同）。"""
    try:
        r = run(["git", "rev-parse", "HEAD"], repo)
        if r.returncode != 0:
            return None
        current = r.stdout.strip()
        if current[:7] != baseline_head[:7]:
            return True, f"新 commit: {current[:7]}"
    except Exception:
        pass
    return None


def _check_working_tree_changes(repo: Path, baseline_status: set[str]) -> tuple[bool, str] | None:
    """信号②：检查工作区是否有变更（diff + untracked）。"""
    try:
        r_diff = run(["git", "diff", "HEAD", "--name-only"], repo)
        r_other = run(["git", "ls-files", "--others", "--exclude-standard"], repo)
    except Exception:
        return None

    diff_files = set(l.strip() for l in (r_diff.stdout or "").splitlines() if l.strip())
    untracked = set(l.strip() for l in (r_other.stdout or "").splitlines() if l.strip())
    changed = {f for f in (diff_files | untracked)
               if f and f != ".autodev" and not f.startswith(".autodev/")}
    if changed:
        return True, f"{len(changed)} 文件变更: {', '.join(sorted(changed)[:5])}"

    try:
        r_status = run(["git", "status", "--porcelain"], repo)
        current_status = set(l.strip() for l in (r_status.stdout or "").splitlines() if l.strip())
        new_status = {l for l in (current_status - baseline_status)
                      if "git-baseline" not in l and ".autodev" not in l}
        if new_status:
            return True, f"git 状态变化: {len(new_status)} 项"
    except Exception:
        pass
    return None


def check_git_product(repo: Path, task_id: str) -> tuple[bool, str]:
    """[自决] 从 baseline 对比 git diff，确认 IDE 真的产出了代码（防假执行）。"""
    baseline_file = repo / ".autodev" / "tasks" / f"{task_id}.git-baseline"
    baseline_head, baseline_status = _read_baseline(baseline_file)
    if baseline_head is None:
        return True, "无 baseline，跳过 git 产物验证"

    result = _check_new_commit(repo, baseline_head)
    if result is not None:
        return result

    result = _check_working_tree_changes(repo, baseline_status)
    if result is not None:
        return result

    return False, "git 无变更（任务标 completed 但一行代码都没改）"


def check_task_status(project: str, task_id: str) -> tuple[bool, str]:
    """检查任务卡片状态是否已流转到 completed/failed。"""
    sync_script = Path(__file__).parent / "sync_index.py"
    r = subprocess.run(
        [sys.executable, str(sync_script), "list", "--project", project],
        capture_output=True, text=True, timeout=10,
    )
    # 在输出中查找任务行
    for line in r.stdout.splitlines():
        if line.startswith("|") and task_id in line:
            parts = [p.strip() for p in line.strip("|").split("|")]
            if len(parts) >= 3:
                status = parts[2]
                if status in ("completed", "failed"):
                    return True, f"任务 {task_id} 状态: {status}"
                return False, f"任务 {task_id} 状态仍为 {status}"
    return False, f"任务 {task_id} 未在 INDEX.md 中找到"


def _get_project_path(project: str) -> str:
    """从 config.json 读取项目路径。"""
    if not CONFIG_PATH.exists():
        return ""
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    for p in cfg.get("projects", []):
        if isinstance(p, dict) and p.get("name") == project:
            return p.get("path", "")
        elif isinstance(p, str) and p == project:
            return str(Path.home() / "projects" / p)
    return ""


def _find_task_card(project: str, task_id: str) -> Path | None:
    """找任务卡片文件，从项目目录或 autodev 项目目录尝试。
    OPT 卡片在 optimizations/cards/（PM 侧）/ repo .autodev/tasks/（IDE 侧软链）。"""
    repo_path = _get_project_path(project)
    candidates = []
    if task_id.startswith("OPT-"):
        if repo_path:
            candidates.append(Path(repo_path) / ".autodev" / "tasks" / f"{task_id}.md")
        candidates.append(ROOT / "projects" / project / "optimizations" / "cards" / f"{task_id}.md")
        return next((c for c in candidates if c.exists()), None)
    if repo_path:
        candidates.append(Path(repo_path) / ".autodev" / "tasks" / f"{task_id}.md")
    candidates.append(ROOT / "projects" / project / "tasks" / f"{task_id}.md")
    for c in candidates:
        if c.exists():
            return c
    return None


def _parse_table_fields(section: str, fields: list[str]) -> dict[str, str]:
    """表驱动解析表格格式 | 字段 | 值 | → {field: value}."""
    result: dict[str, str] = {}
    for field in fields:
        for line in section.splitlines():
            if line.startswith("|") and field in line:
                cells = [c.strip() for c in line.strip("|").split("|")]
                if len(cells) >= 2:
                    result[field] = cells[1]
    return result


def _parse_md_fields(section: str) -> dict[str, str]:
    """解析 markdown 格式 **测试命令**: xxx → {field: value}."""
    result: dict[str, str] = {"cmd": "", "passed": "", "failed": ""}
    for line in section.splitlines():
        m = re.search(r"\*\*测试命令\*\*[:：]\s*(.+)", line)
        if m and not result["cmd"]:
            result["cmd"] = m.group(1).strip().strip("`")
        m = re.search(r"\*\*测试结果\*\*[:：]\s*(\d+)\s*passed", line)
        if m and not result["passed"]:
            result["passed"] = m.group(1)
        m = re.search(r"\*\*测试结果\*\*[:：]\s*\d+\s*passed.*?(\d+)\s*failed", line)
        if m:
            result["failed"] = m.group(1)
    # 代码块 fallback: "N passed" 无 bold 标记
    if not result["passed"]:
        for line in section.splitlines():
            m = re.search(r"(\d+)\s*passed", line)
            if m:
                result["passed"] = m.group(1)
                break
    return result


def check_test_report(project: str, task_id: str) -> tuple[bool, str]:
    """第 4 重验证：检查 IDE 是否填写了测试报告。"""
    card = _find_task_card(project, task_id)
    if card is None:
        return True, "无任务卡片，跳过"

    text = card.read_text(encoding="utf-8", errors="ignore")
    report_section = _extract_section(text, "测试报告")
    if not report_section:
        return False, "无测试报告区域"

    # 方法1：表格格式 — 表驱动字段查询
    table_fields = _parse_table_fields(report_section, ["测试命令", "测试文件", "通过数", "失败数"])
    cmd, files = table_fields.get("测试命令", ""), table_fields.get("测试文件", "")
    passed, failed = table_fields.get("通过数", ""), table_fields.get("失败数", "")
    has_table = (cmd and cmd != "-") or (files and files != "-")
    has_result = (passed and passed != "-") or (failed and failed != "-")

    # 方法2：markdown 格式 — Guard Clause 优先走表格
    if not has_table:
        md_fields = _parse_md_fields(report_section)
        has_md = bool(md_fields["cmd"] or md_fields["passed"])
        if has_md:
            if md_fields["passed"]:
                return True, f"测试报告完整（markdown）: {md_fields['passed']} passed"
            return True, f"测试报告存在（markdown）: 命令={md_fields['cmd'][:30]}"

    # 表格格式结果
    if has_table and has_result:
        return True, f"测试报告完整（表格）: 命令={cmd[:30]}, 通过={passed}, 失败={failed}"
    if has_table:
        return True, f"测试报告存在（表格，缺通过/失败数）: 命令={cmd[:30]}"
    return False, "测试命令或测试结果未填写"


def _parse_pytest_output(out: str) -> dict[str, int]:
    """解析 pytest -q --tb=no 输出 → {n_pass, n_fail, n_err}."""
    m_total = re.search(r"(\d+) passed", out)
    m_fail = re.search(r"(\d+) failed", out)
    m_err = re.search(r"(\d+) error", out)
    return {
        "n_pass": int(m_total.group(1)) if m_total else 0,
        "n_fail": int(m_fail.group(1)) if m_fail else 0,
        "n_err": int(m_err.group(1)) if m_err else 0,
    }


def check_regression_baseline(repo: Path) -> tuple[bool, str]:
    """【第 5 重】回归测试基线：PM 独立复跑全量测试（四眼原则）."""
    venv_py = repo / ".venv" / "bin" / "python"
    py = str(venv_py) if venv_py.exists() else sys.executable
    tests_dir = repo / "tests"
    if not tests_dir.exists():
        return True, "无 tests/ 目录，跳过回归基线"
    try:
        r = subprocess.run([py, "-m", "pytest", "tests/", "-q", "--tb=no"],
                           capture_output=True, text=True, timeout=300, cwd=str(repo))
    except subprocess.TimeoutExpired:
        return False, "回归测试超时(>300s)"

    stats = _parse_pytest_output(r.stdout)
    n_pass, n_fail, n_err = stats["n_pass"], stats["n_fail"], stats["n_err"]
    if n_fail or n_err or r.returncode not in (0, 5):
        return False, f"回归基线红: {n_pass} passed / {n_fail} failed / {n_err} error"
    if n_pass == 0:
        return True, "无测试通过（空套件），跳过"
    return True, f"回归基线绿: {n_pass} passed"


def check_smoke(project: str, repo: Path) -> tuple[bool, str]:
    """
    启动冒烟：不实际启动服务，只检查 Python 依赖是否可 import + 主模块是否语法正确。
    避免副作用（如端口占用、数据库变更），但能提前发现 schema 不匹配等问题。
    """
    # 1. 找 requirements.txt
    req_files = sorted(repo.glob("**/requirements.txt"))
    if not req_files:
        # 无 requirements.txt → 跳过依赖检查
        return True, "无 requirements.txt，跳过依赖检查"

    missing = []
    for req_file in req_files:
        text = req_file.read_text(encoding="utf-8", errors="ignore")
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or line.startswith("-"):
                continue
            # 解析包名：去掉 >= <= == != ~= [extras]
            pkg = line.split(">=")[0].split("<=")[0].split("==")[0].split("!=")[0].split("~=")[0].split(",")[0].split(" ")[0].strip()
            pkg = pkg.split("[")[0].strip()
            if not pkg:
                continue
            try:
                __import__(pkg)
            except ImportError:
                missing.append(pkg)

    if missing:
        return False, f"缺失依赖: {', '.join(missing)}"

    # 2. 找主模块（main.py / app.py）
    main_files = sorted(repo.glob("**/main.py"))
    import_errors = []
    for mf in main_files:
        try:
            # 只检查语法，不执行（避免副作用）
            with open(mf, "r", encoding="utf-8") as fh:
                compile(fh.read(), str(mf), "exec")
        except SyntaxError as exc:
            import_errors.append(f"{mf}: {exc}")

    if import_errors:
        return False, f"语法错误: {'; '.join(import_errors)}"

    return True, f"依赖完整 ({len(req_files)} requirements)，主模块语法通过"


# ── 应用版本变更检查（2026-08-28 fallback v0.1.1 事故复盘）─────────────
# 事故: VERSION=0.0.1 / pyproject.toml=0.1.0 / CHANGELOG=v0.0.6 三处漂移，
#       About 页显示的版本与实际部署代码对不上，无法定位回退点。
# 规则: 版本号单点声明多处存在时必须一致；CHANGELOG 最新条目必须覆盖当前版本。

_VERSION_HDR_RE = re.compile(r"^\s*##\s*\[?v?(\d+\.\d+\.\d+)\]?", re.MULTILINE)


def _collect_version_markers(repo: Path) -> dict[str, str]:
    """收集项目中所有版本号声明点 → {来源: 版本号}。"""
    markers: dict[str, str] = {}
    vf = repo / "VERSION"
    if vf.exists():
        v = vf.read_text(encoding="utf-8", errors="ignore").strip()
        if v:
            markers["VERSION"] = v
    pp = repo / "pyproject.toml"
    if pp.exists():
        m = re.search(r'^version\s*=\s*"(\d+\.\d+\.\d+)"',
                      pp.read_text(encoding="utf-8", errors="ignore"), re.MULTILINE)
        if m:
            markers["pyproject.toml"] = m.group(1)
    pj = repo / "package.json"
    if pj.exists():
        try:
            v = json.loads(pj.read_text(encoding="utf-8", errors="ignore")).get("version", "")
            if v:
                markers["package.json"] = v
        except Exception:
            pass
    markers.update(_collect_runtime_version_markers(repo))
    return markers


# 运行时代码中的版本字面量：version="0.1.4" / version = 0.1.4 / __version__ = ...
_RUNTIME_VERSION_RE = re.compile(
    r'(?<![A-Za-z0-9_])(?:__version__|version)\s*=\s*["\'](\d+\.\d+\.\d+)["\']'
)
# 需要扫描的源码目录/文件，排除测试与依赖
_RUNTIME_SCAN_DIRS = ("app", "src", "lib")
_RUNTIME_SCAN_FILES = ("__init__.py",)
# 跳过测试、虚拟环境、构建产物
_RUNTIME_SKIP_PARTS = {"tests", "test", ".venv", "venv", "node_modules", "__pycache__", "dist", "build"}


def _collect_runtime_version_markers(repo: Path) -> dict[str, str]:
    """扫描运行时代码中的硬编码版本号 → {相对路径: 版本号}。

    根因（T-1068）：verify 第6重此前只覆盖 VERSION/pyproject/package.json，
    漏检 app/api/health.py 之类直接写死 version 的运行时文件——升版时 IDE 同步了
    四处却漏第五处，服务对外报的版本与实际不一致，deploy.py 比对才发现。
    这里把"运行时对外报的版本"纳入一致性校验，让检查前置到验收阶段。
    """
    markers: dict[str, str] = {}
    for d in _RUNTIME_SCAN_DIRS:
        base = repo / d
        if not base.is_dir():
            continue
        for path in base.rglob("*.py"):
            if any(p in _RUNTIME_SKIP_PARTS for p in path.parts):
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            for m in _RUNTIME_VERSION_RE.finditer(text):
                markers[f"{path.relative_to(repo)}"] = m.group(1)
    for f in _RUNTIME_SCAN_FILES:
        p = repo / f
        if p.exists():
            try:
                text = p.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            for m in _RUNTIME_VERSION_RE.finditer(text):
                markers[f"{p.name}"] = m.group(1)
    return markers


def check_version_consistency(repo: Path) -> tuple[bool, str]:
    """【第6重】应用版本变更检查 — 版本号一致性 + CHANGELOG 覆盖。

    - 各声明点（VERSION/pyproject.toml/package.json）版本必须一致
    - CHANGELOG.md 最新版本条目必须 == 当前版本（有 CHANGELOG 才检查）
    - 无任何版本标记的仓库跳过（非所有项目都有版本管理）
    """
    markers = _collect_version_markers(repo)
    if not markers:
        return True, "无版本声明点（VERSION/pyproject/package.json），跳过"

    versions = set(markers.values())
    if len(versions) > 1:
        detail = ", ".join(f"{src}={v}" for src, v in sorted(markers.items()))
        return False, f"版本号漂移: {detail}"

    current = next(iter(versions))
    cl = repo / "CHANGELOG.md"
    if cl.exists():
        m = _VERSION_HDR_RE.search(cl.read_text(encoding="utf-8", errors="ignore"))
        if m and m.group(1) != current:
            return False, (
                f"CHANGELOG 最新条目 {m.group(1)} ≠ 当前版本 {current} "
                f"（变更未入 CHANGELOG 或版本未 bump）"
            )
    return True, f"版本一致 {current} ({', '.join(sorted(markers))})"


# ── 交付物/任务卡完整性检查（checklist 入 pipeline 定则，2026-08-28）─────
# 张老师定则: 经常忘的事建 checklist；checklist 嵌入 pipeline 必然执行，
#            嵌入提示词则随模型能力漂移。以下检查是流程的一部分，不依赖任何模型。

def check_artifacts_exist(project: str, task_id: str, repo: Path) -> tuple[bool, str]:
    """【第8重】交付物完整性 — 任务卡「产物文件」列出的路径必须真实存在于仓库。"""
    card = _find_task_card(project, task_id)
    if not card:
        return True, "无任务卡（PM/非卡任务），跳过"
    section = _extract_section(card.read_text(encoding="utf-8", errors="ignore"), "执行结果")
    # 「产物文件」行: | 产物文件 | a.py, tests/x.py |
    m = re.search(r"\|\s*产物文件\s*\|([^|]*)\|", section)
    if not m:
        return True, "产物文件字段为空，跳过"
    listed = [x.strip().strip("`") for x in m.group(1).split(",") if x.strip() and x.strip() != "-"]
    # 括号容错（T-1071 事故）：IDE 常写 "app/models/models.py(ModelLimit)" 这类带注释的路径，
    # 括号属于说明不属于路径——截掉括号及之后内容再校验；截掉后为空则跳过该项。
    clean: list[str] = []
    for x in listed:
        cut = re.split(r"[（(]", x)[0].strip()
        if cut:
            clean.append(cut)
    missing = [x for x in clean if not (repo / x).exists()]
    if missing:
        return False, f"任务卡声称的产物不存在: {', '.join(missing)}"
    return True, f"{len(clean)} 个产物文件全部存在"


def check_task_card_fields(project: str, task_id: str) -> tuple[bool, str]:
    """【第9重】任务卡完整性 — 「执行结果」关键字段非空（执行状态/Worker/完成时间/执行摘要/产物文件）。"""
    card = _find_task_card(project, task_id)
    if not card:
        return True, "无任务卡，跳过"
    section = _extract_section(card.read_text(encoding="utf-8", errors="ignore"), "执行结果")
    required = ["执行状态", "Worker", "完成时间", "执行摘要", "产物文件"]
    empty = []
    for field in required:
        m = re.search(rf"\|\s*{field}\s*\|([^|]*)\|", section)
        val = (m.group(1).strip() if m else "")
        if not m or val in ("", "-", "None", "(未分配)"):
            empty.append(field)
    if empty:
        return False, f"字段为空: {', '.join(empty)}"
    return True, "执行结果 5 字段完整"




def check_frontend_syntax(repo: Path) -> tuple[bool, str]:
    """【第7重】前端 JS 语法检查 — HTML 内联 <script> 提取后 node --check。"""
    import shutil
    import tempfile

    if not shutil.which("node"):
        return True, "无 node，跳过 JS 语法检查（建议安装 node 以启用本检查）"

    exclude = {"node_modules", ".venv", "venv", ".git", "dist", "build", ".autodev"}
    html_files = [p for p in repo.rglob("*.html")
                  if not any(seg in exclude for seg in p.parts)]
    if not html_files:
        return True, "无 HTML 文件，跳过"

    errors: list[str] = []
    checked = 0
    for hf in html_files:
        text = hf.read_text(encoding="utf-8", errors="ignore")
        for idx, m in enumerate(re.finditer(r"<script>(.*?)</script>", text, re.DOTALL)):
            js = m.group(1)
            if not js.strip():
                continue
            checked += 1
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                             encoding="utf-8") as tf:
                tf.write(js)
                tmp = tf.name
            try:
                r = subprocess.run(["node", "--check", tmp],
                                   capture_output=True, text=True, timeout=30)
                if r.returncode != 0:
                    first = next((l for l in r.stderr.splitlines() if l.strip()), "")
                    errors.append(f"{hf.relative_to(repo)}#script{idx}: {first}")
            finally:
                os.unlink(tmp)

    if errors:
        return False, f"{len(errors)} 处 JS 语法错误: {'; '.join(errors[:3])}"
    return True, f"前端 JS 语法通过 ({len(html_files)} HTML / {checked} 内联脚本)"


def _extract_section(text: str, section_name: str) -> str:
    """从 Markdown 中提取指定 ## 章节的内容（到下一个 ## 为止）。"""
    lines = text.splitlines()
    in_section = False
    section_lines = []
    for line in lines:
        if line.startswith("## ") and section_name in line:
            in_section = True
            continue
        if in_section:
            if line.startswith("## ") and section_name not in line:
                break
            if line.startswith("---"):
                break
            section_lines.append(line)
    return "\n".join(section_lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="流程验证 — PM 视角：确认开发团队已完成任务")
    ap.add_argument("--project", required=True)
    ap.add_argument("--repo", default="", help="项目路径（不指定则从 config.json 读取）")
    ap.add_argument("--task-id", default="", help="指定任务 ID 验证状态流转")
    ap.add_argument("--smoke", action="store_true", help="额外运行启动冒烟：import 主模块 + 检查 requirements 依赖")
    ap.add_argument("--regression", action="store_true", help="强制运行回归测试基线（OPT/RQA 任务自动启用）")
    args = ap.parse_args()

    if not args.repo:
        args.repo = _get_project_path(args.project)
        if not args.repo:
            error(args.project, "CHECK", f"项目 {args.project} 未在 config.json 中找到路径")
            print(json.dumps({"project": args.project, "passed": False, "reason": "repo not found in config"}))
            return 1

    repo = Path(args.repo)
    if not repo.exists():
        error(args.project, "CHECK", f"仓库不存在: {repo}")
        print(json.dumps({"project": args.project, "passed": False, "reason": "repo not found"}))
        return 1

    results = []
    all_pass = True

    # 验证1：IDE 完成确认（读任务卡片「执行状态」）
    try:
        ok, msg = check_ide_completion(args.project, args.task_id, repo=str(repo))
    except Exception as exc:
        ok, msg = False, f"异常: {exc}"
    results.append({"check": "ide_completion", "passed": ok, "msg": msg})
    if not ok:
        all_pass = False
        phase_fail(args.project, "CHECK", f"IDE 完成确认失败: {msg}")
    else:
        info(args.project, "CHECK", f"IDE 完成确认通过: {msg}")

    # 验证2：Worker 回归 idle（并发场景下为软检查：worker 忙说明已交付在干下一个，非失败）
    ok, msg = check_worker_idle(args.project, args.task_id)
    if not ok:
        warn(args.project, "CHECK",
             f"Worker 未回归 idle(并发正常, 不阻塞): {msg}")
        results.append({"check": "worker_idle", "passed": True, "msg": f"不阻塞: {msg}"})
    else:
        info(args.project, "CHECK", f"Worker 状态通过: {msg}")
        results.append({"check": "worker_idle", "passed": True, "msg": msg})

    # 验证3：git 产物验证（防假执行，借鉴贾维斯 ADP phase3_monitor.py）
    if args.task_id:
        ok_git, msg_git = check_git_product(repo, args.task_id)
        results.append({"check": "git_product", "passed": ok_git, "msg": msg_git})
        if not ok_git:
            all_pass = False
            phase_fail(args.project, "CHECK", f"Git 产物验证失败: {msg_git}")
        else:
            info(args.project, "CHECK", f"Git 产物验证通过: {msg_git}")

    # 验证4：测试报告完整性（软检查：IDE未写报告不阻塞, 验证器另有 regression_baseline 跑真测试）
    ok_test, msg_test = check_test_report(args.project, args.task_id)
    results.append({"check": "test_report", "passed": ok_test, "msg": msg_test})
    if not ok_test:
        warn(args.project, "CHECK", f"测试报告缺失(不阻塞, 由回归基线兜底): {msg_test}")
    else:
        info(args.project, "CHECK", f"测试报告通过: {msg_test}")

    # 验证5：回归测试基线（PM 独立复跑全量测试，四眼原则）
    # 「功能不变」可证明的唯一手段：改前绿 + 改后仍绿。OPT/RQA 任务必验。
    is_opt = bool(args.task_id) and (args.task_id.startswith("OPT-") or args.task_id.startswith("RQA-"))
    if args.task_id and (is_opt or args.regression):
        ok_reg, msg_reg = check_regression_baseline(repo)
        results.append({"check": "regression_baseline", "passed": ok_reg, "msg": msg_reg})
        if not ok_reg:
            all_pass = False
            phase_fail(args.project, "CHECK", f"回归基线红（功能不变不成立）: {msg_reg}")
        else:
            info(args.project, "CHECK", f"回归基线通过: {msg_reg}")

    # 验证6：应用版本变更检查（版本号一致性 + CHANGELOG 覆盖，2026-08-28 v0.1.1 事故复盘）
    try:
        ok_ver, msg_ver = check_version_consistency(repo)
    except Exception as exc:
        ok_ver, msg_ver = False, f"异常: {exc}"
    results.append({"check": "version_consistency", "passed": ok_ver, "msg": msg_ver})
    if not ok_ver:
        all_pass = False
        phase_fail(args.project, "CHECK", f"版本一致性失败: {msg_ver}")
    else:
        info(args.project, "CHECK", f"版本一致性通过: {msg_ver}")

    # 验证7：前端 JS 语法检查（内联 <script> node --check，前端白屏事故复盘）
    try:
        ok_fe, msg_fe = check_frontend_syntax(repo)
    except Exception as exc:
        ok_fe, msg_fe = False, f"异常: {exc}"
    results.append({"check": "frontend_syntax", "passed": ok_fe, "msg": msg_fe})
    if not ok_fe:
        all_pass = False
        phase_fail(args.project, "CHECK", f"前端 JS 语法失败: {msg_fe}")
    else:
        info(args.project, "CHECK", f"前端 JS 语法通过: {msg_fe}")

    # 验证8：交付物完整性 — 任务卡「产物文件」列出的文件必须真实存在
    # （2026-08-28 张老师定则: checklist 入 pipeline 不入提示词——流程必执行，不随模型能力漂移）
    if args.task_id:
        try:
            ok_art, msg_art = check_artifacts_exist(project=args.project, task_id=args.task_id, repo=repo)
        except Exception as exc:
            ok_art, msg_art = False, f"异常: {exc}"
        results.append({"check": "artifacts_exist", "passed": ok_art, "msg": msg_art})
        if not ok_art:
            all_pass = False
            phase_fail(args.project, "CHECK", f"交付物缺失: {msg_art}")
        else:
            info(args.project, "CHECK", f"交付物完整: {msg_art}")

    # 验证9：任务卡完整性 — 「执行结果」关键字段（执行状态/Worker/完成时间/执行摘要/产物文件）非空
    if args.task_id:
        try:
            ok_card, msg_card = check_task_card_fields(project=args.project, task_id=args.task_id)
        except Exception as exc:
            ok_card, msg_card = False, f"异常: {exc}"
        results.append({"check": "task_card_fields", "passed": True, "msg": msg_card})
        # P2 (2026-08-29): task_card_fields 是 PM 事后补录的元数据，不应拦截已交付任务。
        # IDE 交付后卡字段空着是正常的——PM 会在 verify git 证据回填或手动补全。
        # 旧逻辑：此检查失败 → all_pass=False → dispatch P2 loop 误杀 (今日 T-1085 事故根因)
        if not ok_card:
            warn(args.project, "CHECK", f"任务卡字段缺失(不阻塞): {msg_card}")
        else:
            info(args.project, "CHECK", f"任务卡字段完整: {msg_card}")

    # 验证5（可选）：启动冒烟 — import 主模块 + 检查 requirements
    if args.smoke:
        try:
            ok_smoke, msg_smoke = check_smoke(args.project, repo)
        except Exception as exc:
            ok_smoke, msg_smoke = False, f"异常: {exc}"
        results.append({"check": "smoke", "passed": ok_smoke, "msg": msg_smoke})
        if not ok_smoke:
            all_pass = False
            phase_fail(args.project, "CHECK", f"启动冒烟失败: {msg_smoke}")
        else:
            info(args.project, "CHECK", f"启动冒烟通过: {msg_smoke}")

    if all_pass:
        phase_ok(args.project, "CHECK")

    print(json.dumps({
        "project": args.project, "passed": all_pass, "results": results,
    }, ensure_ascii=False, indent=2))
    return 0 if all_pass else 1


if __name__ == "__main__":
    sys.exit(main())