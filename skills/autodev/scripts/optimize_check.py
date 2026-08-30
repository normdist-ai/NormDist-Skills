#!/usr/bin/env python3
"""项目优化扫描器 — 在功能不变前提下扫描性能+UX 优化候选（张老师 2026-08-26 意见 #3）。

设计原则：
  - 前提：功能不变（对照 REQUIREMENTS.md，不能改需求行为）
  - 扫描维度：性能（后端 API 响应、数据库查询、缓存）+ UX（前端 bundle、布局、加载）
  - 产出：optimizations/INDEX.md 中的 OPT 任务卡（`OPT-*` 前缀）
  - 优先级：性能 > 错误处理 > UX 小改进 > 代码质量

用法:
  optimize_check.py scan --project X [--kind perf|ux|all]     # 扫描项目，输出 JSON 候选清单
  optimize_check.py create --project X [--n N]                 # 将候选转成 OPT 任务卡（默认取前 N）
  optimize_check.py status --project X                        # 打印优化状态摘要
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

HERMES_HOME = Path(os.environ.get("HERMES_HOME", str(Path.home())))
ROOT = HERMES_HOME / ".autodev"

sys.path.insert(0, str(Path(__file__).parent))
from log import info, warn  # noqa: WPS433

OPT_INDEX_RE = re.compile(r"^\| (OPT-\d+) \| ([^|]+) \| ([^|]+) \| ([^|]+) \|")
# 文件签名（用于快速判断项目类型）
REACT_SIGNATURES = ["src/components", "src/App", "src/pages", "src/index", "vite.config", "tsconfig"]
FASTAPI_SIGNATURES = ["main.py", "app.py", "routers", "models.py", "schemas.py", "requirements.txt"]


# ---------- 扫描引擎 ----------

def load_repo_files(repo_path: Path, depth: int = 4, max_files: int = 500) -> list[Path]:
    """按深度优先扫描仓库文件（限制量级）。"""
    files: list[Path] = []
    if not repo_path.exists():
        return files
    for root, dirs, names in os.walk(repo_path):
        rel = Path(root).relative_to(repo_path)
        if len(rel.parts) > depth:
            dirs.clear()
            continue
        # 跳过常见大目录
        dirs[:] = [d for d in dirs if d not in {".git", "node_modules", "__pycache__", "dist", "build", ".venv", "venv", "logs"}]
        for n in names:
            p = Path(root) / n
            if p.stat().st_size > 200_000:
                continue
            files.append(p)
            if len(files) >= max_files:
                return files
    return files


def guess_project_types(repo_path: Path, files: list[Path]) -> set[str]:
    """快速判断项目包含哪些技术栈。"""
    types = set()
    rel_paths = {str(p.relative_to(repo_path)) for p in files}
    joined = "\n".join(rel_paths)
    if any(s in joined for s in REACT_SIGNATURES) or "package.json" in joined:
        types.add("frontend")
    if any(s in joined for s in FASTAPI_SIGNATURES):
        types.add("backend")
    if not types:
        types.add("unknown")
    return types


def count_lines(content: str) -> int:
    return len(content.splitlines())


def _read(p: Path) -> str | None:
    try:
        return p.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return None


class Candidate:
    __slots__ = ("category", "title", "detail", "priority", "evidence", "suggestion")
    def __init__(self, category: str, title: str, detail: str, priority: str,
                 evidence: str = "", suggestion: str = ""):
        self.category = category
        self.title = title
        self.detail = detail
        self.priority = priority  # P0-P4
        self.evidence = evidence
        self.suggestion = suggestion

    def to_dict(self) -> dict:
        return {
            "category": self.category,
            "title": self.title,
            "detail": self.detail[:500],
            "priority": self.priority,
            "evidence": self.evidence[:300],
            "suggestion": self.suggestion[:300],
        }


# ---------- 扫描规则 ----------

def scan_perf_api_endpoints(repo_path: Path, files: list[Path], text_cache: dict[Path, str]) -> list[Candidate]:
    """后端：API 端点扫描（同步阻塞 / 缺少流式 / 缺少超时）。"""
    out: list[Candidate] = []
    for p in files:
        if p.suffix not in {".py", ".js", ".ts"}:
            continue
        txt = text_cache.get(p)
        if not txt:
            continue
        # FastAPI/Flask 路由（装饰器）
        routes = re.findall(r'@(?:get|post|put|delete|patch)\([^\n]+\)', txt, re.IGNORECASE)
        if not routes:
            continue
        for route in routes:
            # 1. 缺少 async
            func_match = re.search(r"^async\s+def\s+(\w+)", txt)
            has_async = bool(func_match)
            # 2. 缺少 timeout
            has_timeout = "timeout" in txt.lower()[:2000]
            if not has_async and not has_timeout:
                out.append(Candidate(
                    "perf", "API 端点同步阻塞",
                    f"{route} 所在文件疑似同步处理，未显式设置超时",
                    "P1", evidence=str(p.relative_to(repo_path)),
                    suggestion="改为 async def；外部 HTTP 调用加 timeout 参数"
                ))
    return out


def scan_db_queries(repo_path: Path, files: list[Path], text_cache: dict[Path, str]) -> list[Candidate]:
    """后端：数据库查询扫描（SELECT * / 缺少索引提示 / 同步 ORM）。"""
    out: list[Candidate] = []
    for p in files:
        if p.suffix != ".py":
            continue
        txt = text_cache.get(p)
        if not txt:
            continue
        if not re.search(r'(select|execute|raw|all\(\)|first\(\))', txt, re.IGNORECASE):
            continue
        # 简单规则：无索引/事务管理提示
        has_index = "Index(" in txt or "index=" in txt.lower()
        if not has_index and "model" in txt.lower()[:500]:
            out.append(Candidate(
                "perf", "数据库可能缺少索引",
                f"ORM 模型文件无 Index() 声明，高频查询可能慢",
                "P2", evidence=str(p.relative_to(repo_path)),
                suggestion="按查询字段添加 Index()；检查 EXPLAIN 分析慢查询"
            ))
    return out


def scan_frontend_bundle(repo_path: Path, files: list[Path], text_cache: dict[Path, str]) -> list[Candidate]:
    """前端：bundle 体积 & 加载性能。"""
    out: list[Candidate] = []
    # 找 package.json
    for p in files:
        if p.name == "package.json":
            txt = text_cache.get(p)
            if not txt:
                continue
            try:
                pkg = json.loads(txt)
            except json.JSONDecodeError:
                continue
            deps = pkg.get("dependencies", {}) or {}
            deps.update(pkg.get("devDependencies", {}) or {})
            # 大依赖提示
            heavy = {"lodash", "moment", "d3", "three", "echarts", "antd", "element-plus"}
            used = {k for k in deps if any(h in k for h in heavy)}
            if used:
                out.append(Candidate(
                    "perf", "前端大包依赖",
                    f"使用重量依赖: {', '.join(sorted(used))}",
                    "P2", evidence=str(p.relative_to(repo_path)),
                    suggestion="lodash → 按需引入或 replace 方案；moment → dayjs"
                ))
            break

    # HTML 内联脚本 / 资源加载
    for p in files:
        if p.suffix == ".html":
            txt = text_cache.get(p)
            if not txt:
                continue
            # 外部 CDN 多
            cdn_scripts = len(re.findall(r'<script[^>]*src="https?://', txt))
            cdn_links = len(re.findall(r'<link[^>]*href="https?://', txt))
            if cdn_scripts + cdn_links >= 5:
                out.append(Candidate(
                    "perf", "前端外部资源过多",
                    f"单页加载 {cdn_scripts} 个外部脚本 + {cdn_links} 个外部样式，首屏慢",
                    "P2", evidence=str(p.relative_to(repo_path)),
                    suggestion="合并资源、加 defer/async、或用 importmap"
                ))
    return out


def scan_frontend_ux(repo_path: Path, files: list[Path], text_cache: dict[Path, str]) -> list[Candidate]:
    """前端：UX 体验（loading、错误提示、键盘导航、暗色模式）。"""
    out: list[Candidate] = []
    for p in files:
        if p.suffix not in {".html", ".jsx", ".tsx", ".vue"}:
            continue
        txt = text_cache.get(p)
        if not txt:
            continue
        issues = []
        if "loading" not in txt.lower() and re.search(r'(fetch|axios|request|<form)', txt, re.IGNORECASE):
            issues.append(("ux", "缺少 Loading 状态", "异步请求无 loading 反馈", "P3"))
        if "error" not in txt.lower() and "fetch" in txt:
            issues.append(("ux", "缺少错误提示", "fetch 调用无 error 分支", "P3"))
        if "aria-" not in txt and "tabindex" not in txt:
            issues.append(("ux", "缺少无障碍属性", "交互元素无 aria-* / tabindex", "P4"))
        for cat, title, detail, pri in issues:
            out.append(Candidate(cat, title, detail, pri,
                                 evidence=str(p.relative_to(repo_path)),
                                 suggestion="增加 loading/error/无障碍处理"))
    return out


def scan_config(repo_path: Path, files: list[Path], text_cache: dict[Path, str]) -> list[Candidate]:
    """通用：配置与日志规范。"""
    out: list[Candidate] = []
    has_env_file = any(p.name in {"env.example", ".env.example", "config.example"} for p in files)
    has_dot_env = any(p.name == ".env" for p in files)
    if not has_env_file and not has_dot_env:
        out.append(Candidate(
            "config", "缺少配置模板",
            "项目无 env.example / .env，部署时参数靠硬编码",
            "P2", evidence="",
            suggestion="提供 env.example 列出所有配置项及其默认值"
        ))
    return out


def scan_all(repo_path: Path, kind: str = "all") -> list[Candidate]:
    """聚合扫描所有规则。"""
    files = load_repo_files(repo_path)
    text_cache: dict[Path, str] = {}
    for p in files:
        if p.stat().st_size < 100_000:
            txt = _read(p)
            if txt:
                text_cache[p] = txt
    types = guess_project_types(repo_path, files) if files else set()

    results: list[Candidate] = []

    if kind in ("all", "perf"):
        if "backend" in types:
            results.extend(scan_perf_api_endpoints(repo_path, files, text_cache))
            results.extend(scan_db_queries(repo_path, files, text_cache))
        results.extend(scan_frontend_bundle(repo_path, files, text_cache))
        results.extend(scan_config(repo_path, files, text_cache))

    if kind in ("all", "ux"):
        results.extend(scan_frontend_ux(repo_path, files, text_cache))

    # 按优先级排序
    prio_order = {"P0": 0, "P1": 1, "P2": 2, "P3": 3, "P4": 4}
    results.sort(key=lambda c: (prio_order.get(c.priority, 9), c.category, c.title))

    # 去重（按 title+category 哈希）
    seen: set[str] = set()
    deduped: list[Candidate] = []
    for c in results:
        key = f"{c.category}:{c.title}"
        if key not in seen:
            seen.add(key)
            deduped.append(c)
    return deduped


# ---------- 命令 ----------

def cmd_scan(proj: str, repo: str = "", kind: str = "all") -> int:
    repo_path = Path(repo or get_project_path(proj))
    if not repo_path.exists():
        warn(proj, "OPTIMIZE", f"仓库不存在: {repo_path}")
        print(json.dumps({"passed": False, "error": f"仓库不存在: {repo_path}"}, ensure_ascii=False))
        return 1
    candidates = scan_all(repo_path, kind)
    report = {
        "project": proj,
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "kind": kind,
        "total": len(candidates),
        "by_category": _group_by(candidates, "category"),
        "by_priority": _group_by(candidates, "priority"),
        "candidates": [c.to_dict() for c in candidates],
    }
    info(proj, "OPTIMIZE",
         f"优化扫描: total={len(candidates)} categories={report['by_category']}")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def _group_by(items: list[Candidate], key: str) -> dict[str, int]:
    d: dict[str, int] = {}
    for c in items:
        d[c.__getattribute__(key)] = d.get(c.__getattribute__(key), 0) + 1
    return d


def get_project_path(proj: str) -> str:
    cfg_path = ROOT.parent / ".autodev" / "config.json"
    if cfg_path.exists():
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        for p in cfg.get("projects", []):
            if isinstance(p, dict) and p.get("name") == proj:
                return p.get("path", "")
    return ""


def _next_opt_seq(proj: str) -> int:
    idx = ROOT / "projects" / proj / "optimizations" / "INDEX.md"
    max_n = 0
    if idx.exists():
        for line in idx.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^\| (OPT-\d+)", line)
            if m:
                n = int(m.group(1).split("-")[1])
                max_n = max(max_n, n)
    return max_n + 1


def cmd_create(proj: str, n: int = 3, repo: str = "") -> int:
    """将优化候选转成 OPT 任务卡，写入 optimizations/INDEX.md（与 tasks 分离）。"""
    repo_path = Path(repo or get_project_path(proj))
    candidates = scan_all(repo_path, "all")
    if not candidates:
        info(proj, "OPTIMIZE", "无优化候选，跳过")
        print(json.dumps({"passed": True, "created": 0, "note": "无候选"}, ensure_ascii=False))
        return 0

    top = candidates[:n]
    opt_dir = ROOT / "projects" / proj / "optimizations"
    opt_dir.mkdir(parents=True, exist_ok=True)
    opt_idx = opt_dir / "INDEX.md"
    opt_cards_dir = opt_dir / "cards"
    opt_cards_dir.mkdir(exist_ok=True)

    # 确保有索引表头
    if not opt_idx.exists():
        opt_idx.write_text(
            "# optimizations INDEX\n\n"
            "| OPT ID | 标题 | 类别 | 状态 | 优先级 | 创建时间 |\n"
            "|------|------|------|------|--------|----------|\n",
            encoding="utf-8",
        )

    # 幂等保护：同名候选（title 相同）已存在且未 failed → 跳过
    existing_titles = set()
    for line in opt_idx.read_text(encoding="utf-8").splitlines():
        parts = [p.strip() for p in line.split("|")]
        if len(parts) >= 5 and parts[1].startswith("OPT-") and parts[4] not in ("failed", "cancelled"):
            existing_titles.add(parts[2].replace("优化: ", "", 1))

    created = 0
    seq = _next_opt_seq(proj)
    idx_text = opt_idx.read_text(encoding="utf-8")
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    for c in top:
        if c.title in existing_titles:
            continue  # 同名候选已存在，跳过
        tid = f"OPT-{seq:03d}"
        seq += 1
        constraint = (
            "【硬性约束】本次优化**不得改变任何现有功能行为**。"
            "对照 requirements/REQUIREMENTS.md 验证：所有已完成需求的行为保持不变。\n\n"
        )
        card = (
            f"# {tid}: 优化: {c.title}\n\n"
            f"- **类别**: {c.category}\n"
            f"- **优先级**: {c.priority}\n"
            f"- **状态**: pending\n"
            f"- **创建**: {now}\n\n"
            f"{constraint}"
            f"## 优化目标\n\n{c.title}\n\n"
            f"## 详情\n\n{c.detail}\n\n"
            f"## 定位\n\n`{c.evidence or '全局'}`\n\n"
            f"## 建议方案\n\n{c.suggestion}\n\n"
            f"## 交付物\n\n- 修改后的代码 + CHANGELOG 优化项\n"
            f"- 验收：功能不变 + 性能指标有提升（如有量化指标请列出）\n"
        )
        card_path = opt_cards_dir / f"{tid}.md"
        card_path.write_text(card, encoding="utf-8")
        title_escaped = c.title.replace("|", "\\|")
        row = f"| {tid} | 优化: {title_escaped} | {c.category} | pending | {c.priority} | {now} |"
        if tid not in idx_text:
            idx_text = idx_text.rstrip() + "\n" + row + "\n"
            created += 1
            info(proj, "OPTIMIZE", f"创建优化任务 {tid}: {c.title}")
        else:
            info(proj, "OPTIMIZE", f"{tid} 已存在，跳过")

    opt_idx.write_text(idx_text, encoding="utf-8")
    print(json.dumps({"passed": True, "created": created, "total_candidates": len(candidates)},
                     ensure_ascii=False))
    return 0


def cmd_status(proj: str) -> int:
    idx = ROOT / "projects" / proj / "optimizations" / "INDEX.md"
    if not idx.exists():
        print("无优化记录")
        return 0
    print(f"{'OPT ID':<10} {'标题':<40} {'状态':<12} {'优先级'}")
    for line in idx.read_text(encoding="utf-8").splitlines():
        m = OPT_INDEX_RE.match(line)
        if m:
            print(f"{m.group(1):<10} {m.group(2)[:40]:<40} {m.group(3):<12} {m.group(4)}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="项目优化扫描器（功能不变前提下）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_scan = sub.add_parser("scan", help="扫描优化候选")
    p_scan.add_argument("--project", required=True)
    p_scan.add_argument("--repo", default="")
    p_scan.add_argument("--kind", default="all", choices=["perf", "ux", "all"])
    p_create = sub.add_parser("create", help="将候选转成 OPT 任务卡")
    p_create.add_argument("--project", required=True)
    p_create.add_argument("--n", type=int, default=3, help="取前 N 个高优先级候选")
    p_create.add_argument("--repo", default="")
    p_status = sub.add_parser("status", help="打印优化状态")
    p_status.add_argument("--project", required=True)
    args = ap.parse_args()
    if args.cmd == "scan":
        return cmd_scan(args.project, args.repo, args.kind)
    if args.cmd == "create":
        return cmd_create(args.project, args.n, args.repo)
    return cmd_status(args.project)


if __name__ == "__main__":
    sys.exit(main())