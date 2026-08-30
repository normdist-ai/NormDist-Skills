#!/usr/bin/env python3
"""运行日志分析器 — 从程序运行日志中挖掘改进机会（张老师 2026-08-26 意见 #3d-ii）。

日志源优先级：
  1. journalctl --user -u {service}（systemd user 服务，如 fallback.service）
  2. 项目 logs/ 目录下的 *.log（文件日志）
  3. docker logs {container}（TODO，后续按需扩展）

分析维度：
  - bug:      ERROR / Traceback / Exception 聚类（同类错误重复出现 → 高优先级）
  - perf:     慢请求（uvicorn access log 的耗时 > 阈值，或同一端点高频）
  - ops:      运维问题（服务重启 / OOM / connection refused / 超时中断）
  - warning:  WARNING 级别聚集（潜在隐患）

产出：JSON 候选清单（与 optimize_check.py 的 Candidate 同构），可直接转 OPT 任务卡。

用法:
  log_analysis.py analyze --project X [--since 24h] [--repo /p]   # 分析日志输出候选
  log_analysis.py create  --project X [--since 24h] [--n 3]       # 候选转 OPT 任务卡
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

HERMES_HOME = Path(os.environ.get("HERMES_HOME", str(Path.home())))
ROOT = HERMES_HOME / ".autodev"

sys.path.insert(0, str(Path(__file__).parent))
from log import info, warn  # noqa: WPS433

# uvicorn access log: "GET /api/health HTTP/1.1" 200 OK
ACCESS_RE = re.compile(r'"(\w+) (\S+) HTTP/[\d.]+" (\d{3})')
ERROR_RE = re.compile(r'\b(ERROR|CRITICAL|FATAL)\b')
WARN_RE = re.compile(r'\bWARNING\b')
TRACEBACK_RE = re.compile(r'Traceback \(most recent call last\)')
EXC_RE = re.compile(r'(\w+(?:Error|Exception|Timeout|Failure)):\s*(.{0,120})')
OPS_PATTERNS = {
    "connection_refused": re.compile(r'[Cc]onnection refused'),
    "oom": re.compile(r'Out of memory|OOMKilled|Cannot allocate memory'),
    "restart": re.compile(r'Started|Stopped .*service|Main process exited'),
    "timeout": re.compile(r'TimeoutError|timed? ?out|ReadTimeout'),
    "reset": re.compile(r'[Cc]onnection reset by peer'),
}
SLOW_HINT_RE = re.compile(r'\b(\d{3,})ms\b|duration[=:]\s*(\d{3,})')

SINCE_MAP = {"1h": "1 hour ago", "24h": "24 hours ago", "7d": "7 days ago", "30m": "30 minutes ago"}


# ---------- 日志源 ----------

def get_service_name(proj: str) -> str:
    """从 config.json projects[].service 读 systemd 服务名。"""
    cfg_path = ROOT / "config.json"
    if cfg_path.exists():
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        for p in cfg.get("projects", []):
            if isinstance(p, dict) and p.get("name") == proj:
                return p.get("service", "")
    return ""


def get_project_repo(proj: str) -> str:
    cfg_path = ROOT / "config.json"
    if cfg_path.exists():
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        for p in cfg.get("projects", []):
            if isinstance(p, dict) and p.get("name") == proj:
                return p.get("path", "")
    return ""


def fetch_journal(service: str, since_key: str = "24h", max_lines: int = 3000) -> list[str]:
    """journalctl 拉 systemd user 服务日志。"""
    since = SINCE_MAP.get(since_key, "24 hours ago")
    try:
        r = subprocess.run(
            ["journalctl", "--user", "-u", service, "--since", since,
             "--no-pager", "-n", str(max_lines)],
            capture_output=True, text=True, timeout=30,
        )
        if r.returncode == 0:
            return r.stdout.splitlines()
        warn("LOG", "analyze", f"journalctl 失败({service}): {r.stderr.strip()[:100]}")
    except (subprocess.TimeoutExpired, FileNotFoundError) as e:
        warn("LOG", "analyze", f"journalctl 异常: {e}")
    return []


def fetch_file_logs(repo: str, since_key: str = "24h", max_lines: int = 3000) -> list[str]:
    """项目 logs/ 目录文件日志（取最新修改的文件）。"""
    logs_dir = Path(repo) / "logs"
    if not logs_dir.exists():
        return []
    files = sorted(logs_dir.glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
    lines: list[str] = []
    for f in files:
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
            lines.extend(text.splitlines()[-max_lines:])
        except OSError:
            continue
        if len(lines) >= max_lines:
            break
    return lines[-max_lines:]


def collect_logs(proj: str, repo: str, since_key: str) -> tuple[list[str], str]:
    """聚合日志源：journalctl 优先，其次文件日志。返回 (lines, source_desc)。"""
    service = get_service_name(proj)
    if service:
        lines = fetch_journal(service, since_key)
        if lines:
            return lines, f"journalctl:{service}"
    if repo:
        lines = fetch_file_logs(repo, since_key)
        if lines:
            return lines, f"file:{repo}/logs"
    return [], "none"


# ---------- 分析规则 ----------

def analyze_errors(lines: list[str]) -> list[dict]:
    """ERROR/Exception 聚类 → bug 候选。"""
    exc_counter: Counter[str] = Counter()
    err_lines = 0
    for ln in lines:
        if ERROR_RE.search(ln):
            err_lines += 1
        m = EXC_RE.search(ln)
        if m:
            exc_counter[f"{m.group(1)}: {m.group(2).strip()}"] += 1
    # Traceback 也计入
    tb = sum(1 for ln in lines if TRACEBACK_RE.search(ln))

    out = []
    for msg, cnt in exc_counter.most_common(10):
        if cnt < 2:  # 只重复出现的才建候选
            continue
        out.append({
            "category": "bug",
            "title": f"运行错误: {msg[:80]}",
            "detail": f"日志窗口内出现 {cnt} 次。同类错误重复出现，应定位根因修复。",
            "priority": "P1" if cnt >= 10 or err_lines >= 50 else "P2",
            "evidence": f"journal/error ×{cnt}",
            "suggestion": "定位错误堆栈，补异常处理或修复根因；修复后加回归测试",
        })
    if tb >= 3 and not out:
        out.append({
            "category": "bug",
            "title": f"日志出现 {tb} 次 Traceback",
            "detail": "存在未捕获异常，需查看完整堆栈定位。",
            "priority": "P2",
            "evidence": f"traceback ×{tb}",
            "suggestion": "定位 Traceback 来源，补 try/except 或修复根因",
        })
    return out


def analyze_warnings(lines: list[str]) -> list[dict]:
    """WARNING 聚集 → 潜在隐患。"""
    warn_count = sum(1 for ln in lines if WARN_RE.search(ln))
    if warn_count < 20:
        return []
    return [{
        "category": "ops",
        "title": f"WARNING 日志聚集（{warn_count} 条）",
        "detail": f"窗口内 {warn_count} 条 WARNING，可能预示资源泄漏、重试频繁或降级运行。",
        "priority": "P3",
        "evidence": f"warning ×{warn_count}",
        "suggestion": "抽样查看 WARNING 内容，判断是否需要处理（降噪或修复）",
    }]


def analyze_access(lines: list[str]) -> list[dict]:
    """access log → 高频端点 / 错误率 / 5xx。"""
    endpoint_counter: Counter[str] = Counter()
    status_counter: Counter[str] = Counter()
    for ln in lines:
        m = ACCESS_RE.search(ln)
        if not m:
            continue
        method, path, status = m.groups()
        # 去掉路径参数
        clean = re.sub(r'/\d+', '/{id}', path.split('?')[0])
        endpoint_counter[f"{method} {clean}"] += 1
        status_counter[status] += 1

    out = []
    total_req = sum(status_counter.values())
    s5xx = sum(v for k, v in status_counter.items() if k.startswith("5"))
    s4xx = sum(v for k, v in status_counter.items() if k.startswith("4"))

    if total_req > 0 and s5xx / total_req > 0.01:
        out.append({
            "category": "bug",
            "title": f"5xx 错误率 {s5xx}/{total_req} ({s5xx/total_req*100:.1f}%)",
            "detail": f"服务端错误 {s5xx} 次（4xx {s4xx} 次）。5xx 说明服务内部异常。",
            "priority": "P1" if s5xx / total_req > 0.05 else "P2",
            "evidence": f"5xx={s5xx}, 4xx={s4xx}, total={total_req}",
            "suggestion": "定位 5xx 对应端点和堆栈，优先修复",
        })

    # 高频端点（>500 次且非轮询类）
    for ep, cnt in endpoint_counter.most_common(8):
        if cnt < 500:
            break
        if any(x in ep for x in ("/health", "/favicon", "/metrics")):
            continue
        out.append({
            "category": "perf",
            "title": f"高频端点 {ep}（{cnt} 次）",
            "detail": f"窗口内被调用 {cnt} 次，是热点路径，值得做缓存/索引优化。",
            "priority": "P3",
            "evidence": f"{ep} ×{cnt}",
            "suggestion": "评估加缓存（内存/Redis）、DB 索引、或响应精简",
        })
        break  # 只取最高的一个非轮询端点
    return out


def analyze_ops(lines: list[str]) -> list[dict]:
    """运维信号：重启/OOM/连接拒绝/超时。"""
    out = []
    for name, pat in OPS_PATTERNS.items():
        cnt = sum(1 for ln in lines if pat.search(ln))
        if cnt == 0:
            continue
        if name == "restart" and cnt <= 2:
            continue  # 正常启停不算
        if cnt < 3:
            continue
        title_map = {
            "connection_refused": ("上游连接被拒绝", "P1", "检查上游服务状态/端口/防火墙，加健康探测与重试退避"),
            "oom": ("内存不足", "P0", "排查内存泄漏；限制单请求内存；考虑加 swap 或扩容"),
            "restart": ("服务频繁重启", "P1", "查 journalctl 崩溃原因；加 systemd Restart=on-failure 策略"),
            "timeout": ("超时频发", "P2", "为外部调用加超时+重试；评估慢查询"),
            "reset": ("连接被重置", "P2", "检查 keepalive 配置和上游稳定性"),
        }
        if name not in title_map:
            continue
        title, pri, sug = title_map[name]
        out.append({
            "category": "ops",
            "title": f"{title}（{cnt} 次）",
            "detail": f"日志窗口内检测到 {cnt} 次 {name} 信号。",
            "priority": pri,
            "evidence": f"{name} ×{cnt}",
            "suggestion": sug,
        })
    return out


def analyze_slow(lines: list[str]) -> list[dict]:
    """显式慢指标（响应耗时标注）。"""
    slow_vals = []
    for ln in lines:
        m = SLOW_HINT_RE.search(ln)
        if m:
            v = int(m.group(1) or m.group(2))
            if v >= 1000:  # ≥1s
                slow_vals.append(v)
    if len(slow_vals) < 5:
        return []
    avg = sum(slow_vals) / len(slow_vals)
    return [{
        "category": "perf",
        "title": f"慢响应聚集（{len(slow_vals)} 次 ≥1s，均值 {avg:.0f}ms）",
        "detail": "日志中出现大量 ≥1s 的响应耗时标注。",
        "priority": "P2",
        "evidence": f"slow ×{len(slow_vals)}",
        "suggestion": "定位慢端点，优化查询/加缓存/异步化",
    }]


# ---------- 聚合 ----------

def analyze_all(proj: str, repo: str = "", since_key: str = "24h") -> dict:
    lines, source = collect_logs(proj, repo, since_key)
    if not lines:
        return {
            "project": proj, "source": source, "lines": 0,
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "candidates": [], "total": 0,
            "note": "无日志来源。在 config.json projects[].service 配置 systemd 服务名，或项目 logs/ 放日志文件。",
        }

    candidates: list[dict] = []
    candidates.extend(analyze_errors(lines))
    candidates.extend(analyze_ops(lines))
    candidates.extend(analyze_access(lines))
    candidates.extend(analyze_slow(lines))
    candidates.extend(analyze_warnings(lines))

    # 按优先级排序
    prio = {"P0": 0, "P1": 1, "P2": 2, "P3": 3, "P4": 4}
    candidates.sort(key=lambda c: prio.get(c.get("priority", "P4"), 9))

    report = {
        "project": proj,
        "source": source,
        "lines": len(lines),
        "since": since_key,
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "total": len(candidates),
        "by_category": dict(Counter(c["category"] for c in candidates)),
        "candidates": candidates,
    }
    return report


# ---------- 命令 ----------

def cmd_analyze(proj: str, since: str, repo: str = "") -> int:
    repo = repo or get_project_repo(proj)
    report = analyze_all(proj, repo, since)
    info(proj, "LOG-ANALYSIS",
         f"日志分析: source={report['source']} lines={report['lines']} candidates={report['total']}")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def _next_opt_seq(proj: str) -> int:
    idx = ROOT / "projects" / proj / "optimizations" / "INDEX.md"
    max_n = 0
    if idx.exists():
        for line in idx.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^\| (OPT-\d+)", line)
            if m:
                max_n = max(max_n, int(m.group(1).split("-")[1]))
    return max_n + 1


def cmd_create(proj: str, since: str, n: int, repo: str = "") -> int:
    """日志候选 → OPT 任务卡（写入 optimizations/）。"""
    repo = repo or get_project_repo(proj)
    report = analyze_all(proj, repo, since)
    candidates = report.get("candidates", [])
    if not candidates:
        info(proj, "LOG-ANALYSIS", "日志分析无候选，跳过建卡")
        print(json.dumps({"passed": True, "created": 0, "source": report.get("source")},
                         ensure_ascii=False))
        return 0

    top = candidates[:n]
    opt_dir = ROOT / "projects" / proj / "optimizations"
    opt_dir.mkdir(parents=True, exist_ok=True)
    opt_idx = opt_dir / "INDEX.md"
    cards_dir = opt_dir / "cards"
    cards_dir.mkdir(exist_ok=True)
    if not opt_idx.exists():
        opt_idx.write_text(
            "# optimizations INDEX\n\n"
            "| OPT ID | 标题 | 类别 | 状态 | 优先级 | 创建时间 |\n"
            "|------|------|------|------|--------|----------|\n",
            encoding="utf-8",
        )

    # 幂等保护：同名标题已存在且未 failed → 跳过
    existing_titles = set()
    for line in opt_idx.read_text(encoding="utf-8").splitlines():
        parts = [p.strip() for p in line.split("|")]
        if len(parts) >= 5 and parts[1].startswith("OPT-") and parts[4] not in ("failed", "cancelled"):
            existing_titles.add(parts[2])

    created = 0
    seq = _next_opt_seq(proj)
    idx_text = opt_idx.read_text(encoding="utf-8")
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    for c in top:
        if c["title"] in existing_titles:
            continue  # 同名问题已有任务卡，跳过
        tid = f"OPT-{seq:03d}"
        seq += 1
        constraint = (
            "【来源】运行日志分析（journalctl/文件日志），修复时以日志证据为准。\n\n"
            "【硬性约束】除本卡指明的修复目标外，**不得改变任何现有功能行为**。"
            "对照 requirements/REQUIREMENTS.md 验证：已完成需求行为不变。\n\n"
        )
        card = (
            f"# {tid}: {c['title']}\n\n"
            f"- **类别**: {c['category']}\n"
            f"- **优先级**: {c['priority']}\n"
            f"- **状态**: pending\n"
            f"- **创建**: {now}\n"
            f"- **日志源**: {report.get('source')}（{report.get('since')} 窗口）\n\n"
            f"{constraint}"
            f"## 问题\n\n{c['title']}\n\n{c['detail']}\n\n"
            f"## 证据\n\n`{c['evidence']}`\n\n"
            f"## 建议方案\n\n{c['suggestion']}\n\n"
            f"## 交付物\n\n- 修复代码 + CHANGELOG 修复项\n"
            f"- 验证：日志同类错误不再出现（或显著减少）\n"
        )
        (cards_dir / f"{tid}.md").write_text(card, encoding="utf-8")
        row = f"| {tid} | {c['title'][:60].replace('|', '¦')} | {c['category']} | pending | {c['priority']} | {now} |"
        if tid not in idx_text:
            idx_text = idx_text.rstrip() + "\n" + row + "\n"
            created += 1
            info(proj, "LOG-ANALYSIS", f"创建日志驱动优化任务 {tid}: {c['title']}")

    opt_idx.write_text(idx_text, encoding="utf-8")
    print(json.dumps({"passed": True, "created": created,
                      "source": report.get("source"), "total_candidates": len(candidates)},
                     ensure_ascii=False))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="运行日志分析器")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_a = sub.add_parser("analyze", help="分析日志输出候选")
    p_a.add_argument("--project", required=True)
    p_a.add_argument("--since", default="24h", choices=list(SINCE_MAP.keys()))
    p_a.add_argument("--repo", default="")
    p_c = sub.add_parser("create", help="候选转 OPT 任务卡")
    p_c.add_argument("--project", required=True)
    p_c.add_argument("--since", default="24h", choices=list(SINCE_MAP.keys()))
    p_c.add_argument("--n", type=int, default=3)
    p_c.add_argument("--repo", default="")
    args = ap.parse_args()
    if args.cmd == "analyze":
        return cmd_analyze(args.project, args.since, args.repo)
    return cmd_create(args.project, args.since, args.n, args.repo)


if __name__ == "__main__":
    sys.exit(main())