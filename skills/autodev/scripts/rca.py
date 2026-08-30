#!/usr/bin/env python3
"""rca.py — 重复故障根因分析器（张老师 2026-08-27 安灯处置链 3.3.2）。

定位：安灯链第二级。第一级（fail+retry 自愈）失败或同一指纹异常重复出现后，
由 monitor.py daemon 自动触发本脚本。职责（不是修代码，是修生产线的认知）：
  1. 还原时间线：从日志抽取该异常指纹的全部出现记录（跨天）
  2. 模式库比对：与已知故障模式（references/ 下 RCA 文档）匹配，命中则直接引用
  3. 产出 RCA 报告：projects/{proj}/reports/rca/{fingerprint-hash}.md
  4. 建修复任务卡：固定以 FIX-{seq} 前缀写入 tasks/（派发 IDE 修复工具链本身）
  5. 写日志 + 飞书通知 PM（张老师）——先修工具，再继续生产

PM 边界：本脚本只建卡/写报告/通知，绝不改项目源码（修复由 IDE 执行）。

用法：
    python3 rca.py --project fallback --fingerprint "CHK-LOG-03:死循环" --detail "..."
    python3 rca.py --project fallback --list          # 查看已归档 RCA
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from log import info, warn, error  # noqa: E402

HERMES_HOME = Path.home() / ".hermes"
AUTODEV_DIR = HERMES_HOME / ".autodev"
LOG_DIR = AUTODEV_DIR / "logs"

# 已知故障模式库（命中 → 报告直接引用修复方案，避免重复分析）
# 格式：关键词列表 → (模式名, 参考文档, 修复要点)
KNOWN_PATTERNS = [
    (("OPT 任务不存在", "misrouted", "数据错位"),
     ("OPT 卡片错位死循环", "references/opt-zombie-deadlock-20260827.md",
      "OPT- 卡片建到 tasks/ 而 sync_index 按前缀路由 optimizations/ 写状态必失败；"
      "迁移卡片行到 optimizations/INDEX.md，并查建卡入口为何路由错")),
    (("僵死检测", "仍为 busy", "slot 泄漏"),
     ("Worker slot 泄漏", "references/dispatch-zombie-leak-rca.md",
      "dispatch 被强杀时 finally 不执行 → worker 永久 busy；确认 SIGTERM 清理钩子是否生效")),
    (("git 无变更", "假执行", "fake_execution"),
     ("假执行（IDE 报完成无产出）", "references/pm-acceptance-blindspots.md",
      "IDE 完成≠真完成；验证器四重确认 + 回归基线兜底；检查 IDE 是否只在会话里回答没写文件")),
    (("超时", "timeout", "rc=-1"),
     ("IDE 执行超时", "references/task-card-length-hygiene.md",
      "任务卡超长或 L 级复杂度用默认 600s 不够；按复杂度映射超时（L≥900s），或拆卡")),
    (("No API key", "登录", "OAuth"),
     ("IDE 凭证失效", "references/ide-worker-test-plan.md",
      "IDE 执行器登录态过期；跑 autodev_ide_test.py 定位哪项挂了，重新登录该 IDE")),
]


def _fp_hash(fingerprint: str) -> str:
    return hashlib.md5(fingerprint.encode("utf-8")).hexdigest()[:8]


def _match_known(fingerprint: str, detail: str) -> tuple | None:
    text = f"{fingerprint} {detail}"
    for kws, hit in KNOWN_PATTERNS:
        if any(k in text for k in kws):
            return hit
    return None


def collect_timeline(fingerprint: str, detail: str, days: int = 3) -> list[str]:
    """跨天扫描日志，抽取含指纹关键词/CHK-ID 的行，还原时间线。"""
    kws = [k for k in re.split(r"[;:\s]+", fingerprint) if len(k) >= 4]
    if not kws:
        kws = [fingerprint[:20]]
    timeline: list[str] = []
    for d in range(days):
        day = (datetime.now() - timedelta(days=d)).strftime("%Y-%m-%d")
        lf = LOG_DIR / f"{day}.log"
        if not lf.exists():
            continue
        try:
            for ln in lf.read_text(encoding="utf-8", errors="ignore").splitlines():
                if any(k in ln for k in kws):
                    timeline.append(ln.strip()[:240])
        except OSError:
            continue
    return timeline


def next_fix_seq(project: str) -> int:
    idx = AUTODEV_DIR / "projects" / project / "tasks" / "INDEX.md"
    max_n = 0
    if idx.exists():
        for line in idx.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^\| (FIX-(\d+))", line)
            if m:
                max_n = max(max_n, int(m.group(2)))
    return max_n + 1


def write_rca_card(project: str, fingerprint: str, detail: str,
                   timeline: list[str], known: tuple | None) -> str:
    """写 RCA 报告 + 建修复卡（FIX-*）。返回任务 ID。"""
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    fh = _fp_hash(fingerprint)
    rca_dir = AUTODEV_DIR / "projects" / project / "reports" / "rca"
    rca_dir.mkdir(parents=True, exist_ok=True)

    # RCA 报告（增量追加，同指纹再次触发时续写）
    report = rca_dir / f"{fh}.md"
    if not report.exists():
        report.write_text(
            f"# RCA: {fingerprint[:80]}\n\n"
            f"- 指纹哈希: {fh}\n- 首次触发: {ts}\n"
            f"- 已知模式: {known[0] if known else '未命中（新故障模式）'}\n"
            f"- 参考文档: {known[1] if known else '-'}\n\n"
            f"## 触发详情\n\n```\n{detail[:1500]}\n```\n\n"
            f"## 时间线（跨 3 天日志）\n\n"
            + "\n".join(f"- {t}" for t in timeline[-60:]) + "\n"
            f"\n## 修复要点（模式库）\n\n{known[2] if known else '无命中，需人工分析时间线'}\n",
            encoding="utf-8")
    else:
        with open(report, "a", encoding="utf-8") as f:
            f.write(f"\n---\n\n## 再次触发 {ts}\n\n```\n{detail[:800]}\n```\n")

    # 建修复卡 FIX-*
    fix_id = f"FIX-{next_fix_seq(project):03d}"
    sync = Path(__file__).parent / "sync_index.py"
    import subprocess
    title = f"修复生产线工具: {fingerprint[:60]}"
    card_detail = (
        f"[RCA 自动建卡 {ts}] 触发指纹: {fingerprint[:100]}\n"
        f"RCA 报告: projects/{project}/reports/rca/{fh}.md\n"
        f"已知模式: {known[0] if known else '未命中'}; 参考: {known[1] if known else '-'}\n"
        f"修复要点: {known[2] if known else '读 RCA 报告时间线，定位根因后修复工具链脚本'}\n"
        f"验收: 该指纹异常不再复现（monitor daemon 连续 24h 无该 FAIL 记录）。"
    )
    subprocess.run(
        [sys.executable, str(sync), "add", "--project", project,
         "--id", fix_id, "--title", title, "--detail", card_detail, "--complexity", "M"],
        capture_output=True, text=True, timeout=15)
    info(project, "RCA", f"已建修复卡 {fix_id}: {title}")
    return fix_id


def cmd_run(args: argparse.Namespace) -> int:
    project = args.project
    if args.list:
        rca_dir = AUTODEV_DIR / "projects" / project / "reports" / "rca"
        if rca_dir.exists():
            for f in sorted(rca_dir.glob("*.md")):
                head = f.read_text(encoding="utf-8", errors="ignore").splitlines()[:2]
                print(f"{f.name}: {head[0][:100]}")
        return 0

    fingerprint, detail = args.fingerprint or "", args.detail or ""
    fh = _fp_hash(fingerprint)
    info(project, "RCA", f"根因分析启动: 指纹={fingerprint[:60]} hash={fh}")

    timeline = collect_timeline(fingerprint, detail)
    known = _match_known(fingerprint, detail)
    info(project, "RCA",
         f"时间线 {len(timeline)} 条; 模式库{'命中: ' + known[0] if known else '未命中'}")

    fix_id = write_rca_card(project, fingerprint, detail, timeline, known)

    # 通知 PM（飞书，复用 notify.py）
    try:
        from notify import notify
        notify(project, fix_id, f"修复生产线工具: {fingerprint[:40]}",
               f"RCA 报告 reports/rca/{fh}.md; 模式库: {known[0] if known else '未命中'}; "
               f"时间线 {len(timeline)} 条。已建卡待派发。", "创建", actor="RCA")
    except Exception:
        pass

    print(json.dumps({
        "rca": fh, "fix_task": fix_id,
        "timeline_count": len(timeline),
        "known_pattern": known[0] if known else None,
    }, ensure_ascii=False))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="AutoDev 重复故障根因分析器")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run")
    p.add_argument("--project", required=True)
    p.add_argument("--fingerprint", default="")
    p.add_argument("--detail", default="")
    p.set_defaults(func=cmd_run)
    p2 = sub.add_parser("list")
    p2.add_argument("--project", required=True)
    p2.set_defaults(func=cmd_run)
    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
