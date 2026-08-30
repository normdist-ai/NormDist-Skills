#!/usr/bin/env python3
"""AutoDev 心跳接口脚本。

心跳任务只需调用此脚本。autodev 自己决定做什么：

  1. 有活跃项目且未完成 → 推进开发（PDCA auto-advance）
  2. 活跃项目已完成开发 → 寻找改进机会并实施
  3. 连续 3 次找不到改进机会 → 报告用户

不做 LLM 判断，纯脚本逻辑。改进机会由 skill-master audit 驱动。
"""
import json
import os
import subprocess
import sys
from pathlib import Path

HERMES_HOME = Path("/home/tony/.hermes")
AUTODEV_DIR = HERMES_HOME / ".autodev"
SKILL_DIR = HERMES_HOME / "skills/normdist/autodev"
SCRIPTS = SKILL_DIR / "scripts"
STATE_DIR = HERMES_HOME / ".autodev/state"
IDLE_FLAG = STATE_DIR / "idle_counter.json"

LOG_TAG = "[autodev-heartbeat]"


def log(msg: str) -> None:
    print(f"{LOG_TAG} {msg}")


def run(cmd: list, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def get_active_project() -> str | None:
    cfg = json.loads((AUTODEV_DIR / "config.json").read_text(encoding="utf-8"))
    return cfg.get("active_project")


def get_project_stage(proj: str) -> str:
    r = run(["python3", str(SCRIPTS / "loop_engine.py"), "status", proj])
    if r.returncode != 0:
        return "unknown"
    try:
        return json.loads(r.stdout).get("stage", "unknown")
    except (json.JSONDecodeError, ValueError):
        return "unknown"


def _get_active_task(proj: str) -> dict | None:
    """从 tasks/INDEX.md 读取当前 in_progress 的任务。

    2026-08-27 修复：OPT 任务（optimizations/INDEX.md）此前完全不在扫描
    范围，导致 OPT in_progress 时心跳卡片显示"等待派发"，与实际状态矛盾。
    现合并两个清单，OPT 6 列结构无 worker 列，worker 显示 '-'。
    """
    sources = [
        (AUTODEV_DIR / "projects" / proj / "tasks" / "INDEX.md", False),
        (AUTODEV_DIR / "projects" / proj / "optimizations" / "INDEX.md", True),
    ]
    for tasks_idx, is_opt in sources:
        if not tasks_idx.exists():
            continue
        for line in tasks_idx.read_text(encoding="utf-8").splitlines():
            if line.startswith("|") and "---" not in line:
                cols = [c.strip() for c in line.split("|")][1:-1]
                # OPT 6 列: | OPT ID | 标题 | 类别 | 状态 | 优先级 | 创建 |
                # tasks 7 列: | ID | 标题 | 状态 | 复杂度 | Worker | 阶段 | 尝试 |
                if is_opt:
                    if len(cols) >= 4 and cols[0].startswith("OPT-") and cols[3] == "in_progress":
                        task_id = cols[0]
                        task_file = tasks_idx.parent / "cards" / f"{task_id}.md"
                        progress = "?"
                        if task_file.exists():
                            content = task_file.read_text(encoding="utf-8")
                            done = content.count("- [x]")
                            total = content.count("- [x]") + content.count("- [ ]")
                            if total > 0:
                                progress = round(done / total * 100)
                        return {"id": task_id, "title": cols[1], "worker": "-", "progress": str(progress)}
                else:
                    if len(cols) >= 6 and cols[2] == "in_progress":
                        # 从任务文件读完成进度
                        task_id = cols[0]
                        task_file = tasks_idx.parent / f"{task_id}.md"
                        progress = "?"
                        if task_file.exists():
                            content = task_file.read_text(encoding="utf-8")
                            # 找 checklist 完成比例
                            done = content.count("- [x]")
                            total = content.count("- [x]") + content.count("- [ ]")
                            if total > 0:
                                progress = round(done / total * 100)
                        return {"id": task_id, "title": cols[1], "worker": cols[4] or "-", "progress": str(progress)}
    return None


def _get_task_health(proj: str) -> dict:
    """调用 monitor.py card 获取任务卡片健康信息（含派发时长）。"""
    SCRIPTS_DIR = AUTODEV_DIR.parent / "skills" / "normdist" / "autodev" / "scripts"
    if not SCRIPTS_DIR.exists():
        return {"healthy": True, "tasks": []}
    try:
        r = subprocess.run(
            ["python3", str(SCRIPTS_DIR / "monitor.py"), "card", "--project", proj],
            capture_output=True, text=True, timeout=10,
        )
        # 注意：monitor card 体检不健康时 rc=1 但 stdout 仍是合法 JSON。
        # 只认 rc=0 会把安灯信号丢掉（2026-08-26 修复），故按 stdout 解析。
        if r.stdout.strip():
            try:
                return json.loads(r.stdout)
            except json.JSONDecodeError:
                pass
    except (json.JSONDecodeError, subprocess.TimeoutExpired):
        pass
    return {"healthy": True, "tasks": []}


def count_tasks(proj: str) -> tuple[int, int]:
    """返回 (pending, total)。合并 tasks/（T-/RQA-）+ optimizations/（OPT-）清单"""
    pending = total = 0
    for idx in [
        AUTODEV_DIR / "projects" / proj / "tasks" / "INDEX.md",
        AUTODEV_DIR / "projects" / proj / "optimizations" / "INDEX.md",
    ]:
        if not idx.exists():
            continue
        is_opt = "optimizations" in str(idx)
        for line in idx.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped.startswith(("| T-", "| RQA-", "| OPT-")):
                continue  # 跳过表头、分隔线、非任务行
            cols = [c.strip() for c in stripped.split("|")]
            status_idx = 4 if is_opt else 3
            if len(cols) > status_idx and cols[1]:
                total += 1
                if cols[status_idx] in ("pending", "claimed", "in_progress"):
                    pending += 1
    return pending, total


def advance_project(proj: str, repo: str) -> None:
    """推进活跃项目开发"""
    pending, total = count_tasks(proj)
    stage = get_project_stage(proj)
    log(f"项目 {proj} 阶段={stage} pending={pending}/{total}")

    if stage == "idle" and pending == 0:
        log("项目空闲且无 pending，进入改进模式")
        return

    # 执行 auto-advance（内部会触发派发/推进）
    r = run(["python3", str(SCRIPTS / "loop_engine.py"), "auto-advance", proj])
    log(f"auto-advance: {r.stdout.strip()}")


def get_project_path(proj: str) -> str:
    cfg = json.loads((AUTODEV_DIR / "config.json").read_text(encoding="utf-8"))
    for p in cfg.get("projects", []):
        if isinstance(p, dict) and p.get("name") == proj:
            return p.get("path", "")
    return ""


def try_optimize(proj: str) -> tuple[bool, str]:
    """尝试自我改进（张老师 2026-08-26 指定顺序）：
    (1) 日志分析：运行日志挖掘 bug/perf/ops 候选 → OPT 任务卡（最重要输入源）
    (2) 静态扫描：optimize_check 扫 perf/ux/config 候选 → OPT 任务卡
    (3) skill-master audit → iterate → push（ADP 技能自优化回流）
    返回 (有真实变更, 结果描述)
    """
    log(f"尝试改进项目 {proj}")

    parts: list[str] = []
    changed_any = False

    # ── (1) 日志分析（功能不变前提下的 bug/性能/运维优化） ──
    changed_log, log_result = _try_log_optimize(proj)
    if changed_log:
        changed_any = True
        parts.append(log_result)

    # ── (2) 静态扫描（功能不变 perf/ux） ──
    changed_scan, scan_result = _try_project_optimize(proj)
    if changed_scan:
        changed_any = True
        parts.append(scan_result)

    # ── (3) ADP 技能自优化回流 ──
    skill_changed = _try_skill_master_optimize()
    if skill_changed:
        changed_any = True
        parts.append("技能自优化完成")

    result = "; ".join(parts) if parts else "无变更"
    return changed_any, result


def _try_log_optimize(proj: str) -> tuple[bool, str]:
    """运行日志分析 → OPT 任务卡（张老师意见 #3d-ii：日志暴露逻辑+性能问题）。"""
    log_script = SCRIPTS / "log_analysis.py"
    if not log_script.exists():
        log("log_analysis.py 不存在，跳过日志分析")
        return False, ""
    r = run(["python3", str(log_script), "create", "--project", proj, "--n", "3"])
    if r.returncode != 0:
        log(f"日志分析失败: {r.stderr.strip()[:200]}")
        return False, ""
    try:
        result = json.loads(r.stdout)
        created = result.get("created", 0)
        if created > 0:
            log(f"日志分析: 创建 {created} 个 OPT 任务（源: {result.get('source')}）")
            return True, f"日志分析创建 {created} 个任务"
        log(f"日志分析: 无候选（源: {result.get('source')}）")
    except (json.JSONDecodeError, ValueError):
        log(f"日志分析: JSON 解析失败: {r.stdout[:200]}")
    return False, ""


def _try_skill_master_optimize() -> bool:
    """skill-master audit → iterate → push。返回是否有真实变更。"""
    skill_master = HERMES_HOME / "skills/normdist/skill-master"
    if not skill_master.exists():
        log("skill-master 不存在，跳过 skill-master 改进")
        return False

    r = run(["python3", str(skill_master / "scripts/auto_check.py")])
    if r.returncode != 0:
        log(f"auto_check 失败: {r.stderr.strip()}")
        return False

    r = run(["python3", str(skill_master / "scripts/audit.py"), str(SKILL_DIR)],
            timeout=120)
    log(f"audit: {r.stdout.strip()[:200]}")

    r = run(["python3", str(skill_master / "scripts/iterate.py"), str(SKILL_DIR)],
            timeout=120)
    if r.returncode != 0:
        log(f"iterate 失败: {r.stderr.strip()[:200]}")
        return False

    log(f"iterate: {r.stdout.strip()[:200]}")

    r = run(["python3", str(skill_master / "scripts/gitea_sync.py"),
             "push", "autodev"], timeout=120)
    log(f"push: {r.stdout.strip()[-200:]}")
    push_out = r.stdout.strip()

    if "无变更" in push_out or ("✅" in push_out and "commit" not in push_out.lower()):
        return False
    return r.returncode == 0


def _try_project_optimize(proj: str) -> tuple[bool, str]:
    """扫描项目代码，在功能不变前提下创建 OPT 任务卡。"""
    opt_script = SCRIPTS / "optimize_check.py"
    if not opt_script.exists():
        log("optimize_check.py 不存在，跳过项目优化扫描")
        return False, ""
    r = run(["python3", str(opt_script), "create", "--project", proj, "--n", "3"])
    if r.returncode != 0:
        log(f"项目优化扫描失败: {r.stderr.strip()[:200]}")
        return False, ""
    try:
        result = json.loads(r.stdout)
        created = result.get("created", 0)
        if created > 0:
            log(f"项目优化扫描: 创建 {created} 个 OPT 任务")
            return True, f"创建 {created} 个 OPT 任务"
        log("项目优化扫描: 无候选")
    except (json.JSONDecodeError, ValueError):
        log(f"项目优化扫描: JSON 解析失败: {r.stdout[:200]}")
    return False, ""


def get_idle_count() -> int:
    if IDLE_FLAG.exists():
        try:
            return json.loads(IDLE_FLAG.read_text(encoding="utf-8")).get("count", 0)
        except (json.JSONDecodeError, ValueError):
            return 0
    return 0


def set_idle_count(n: int) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    IDLE_FLAG.write_text(json.dumps({"count": n}), encoding="utf-8")


# ── 飞书简报卡片发送 ──────────────────────────────────
def _load_env(path: Path) -> tuple[str, str]:
    """从 .env 读 FEISHU_APP_ID 和 FEISHU_APP_SECRET"""
    creds = {}
    if not path.exists():
        raise RuntimeError(f".env 不存在: {path}")
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k in ("FEISHU_APP_ID", "FEISHU_APP_SECRET"):
            creds[k] = v
    if "FEISHU_APP_ID" not in creds or "FEISHU_APP_SECRET" not in creds:
        raise RuntimeError(".env 缺少 FEISHU 凭证")
    return creds["FEISHU_APP_ID"], creds["FEISHU_APP_SECRET"]


def send_brief(title: str, items: list[str]) -> None:
    """发送飞书 Interactive Card 简报"""
    from pathlib import Path
    from urllib.request import Request, urlopen

    import urllib.request

    env_path = HERMES_HOME / ".env"
    try:
        app_id, app_secret = _load_env(env_path)
    except RuntimeError:
        log("飞书凭证缺失，跳过简报卡片发送")
        return

    try:
        # 读 chat_id（优先环境变量，再 config.yaml）
        chat_id = os.environ.get("FEISHU_HEARTBEAT_CHAT_ID", "")
        if not chat_id:
            import re

            cfg_path = HERMES_HOME / ".agent-heartbeat" / "config.yaml"
            if cfg_path.exists():
                m = re.search(
                    r'^feishu_chat_id:\s*["\']?([^"\'\n#]+)',
                    cfg_path.read_text(encoding="utf-8"),
                    re.MULTILINE,
                )
                if m:
                    chat_id = m.group(1).strip()
        if not chat_id:
            log("feishu_chat_id 为空，跳过简报")
            return

        # 获取 token
        token_url = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"
        data = json.dumps({"app_id": app_id, "app_secret": app_secret}).encode()
        req = Request(token_url, data=data, headers={"Content-Type": "application/json"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=10) as resp:
            result = json.loads(resp.read())
        if result.get("code") != 0:
            log(f"获取 token 失败: {result}")
            return
        token = result["tenant_access_token"]

        # 构建卡片
        if items:
            md_lines = [f"- {item}" for item in items]
            content_md = f"**{title}**\n\n" + "\n".join(md_lines)
        else:
            content_md = f"**{title}**"
        card = {
            "schema": "2.0",
            "config": {"wide_screen_mode": True},
            "body": {"elements": [{"tag": "markdown", "content": content_md}]},
        }
        payload = {
            "receive_id": chat_id,
            "msg_type": "interactive",
            "content": json.dumps(card, ensure_ascii=False),
        }
        send_url = "https://open.feishu.cn/open-apis/im/v1/messages?receive_id_type=chat_id"
        body = json.dumps(payload, ensure_ascii=False).encode()
        req = Request(
            send_url,
            data=body,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
        )
        with opener.open(req, timeout=15) as resp:
            result = json.loads(resp.read())
        if result.get("code") != 0:
            log(f"发送简报失败: {result}")
        else:
            log(f"简报已发送: {result['data']['message_id']}")

    except Exception as e:
        log(f"简报发送异常: {e}")


def main() -> int:
    from datetime import datetime

    log(f"{'='*40}")
    log("AutoDev 心跳触发")

    proj = get_active_project()
    if not proj:
        log("无活跃项目，退出")
        return 0

    stage = get_project_stage(proj)
    pending, total = count_tasks(proj)
    repo = get_project_path(proj)

    # 简报上下文
    brief_items = [
        f"项目: {proj}",
        f"阶段: {stage}",
        f"任务: 已完成 {total - pending}/{total}"
        + (f"，待完成 {pending}" if pending > 0 else "，全部完成"),
    ]
    brief_result = "正常"
    brief_need_action = False

    # 状态 1：有活跃项目 + 有任务 → 推进开发
    if stage != "idle" or pending > 0:
        advance_project(proj, repo)
        set_idle_count(0)
        brief_items.append("动作: 推进开发")
        log("开发推进完成")
    else:
        # 状态 2：项目空闲且无任务 → 寻找改进机会
        idle = get_idle_count()
        log(f"项目空闲，idle 次数={idle}")
        brief_items.append(f"idle 次数: {idle}")

        if idle >= 3:
            brief_items.append("🔴 连续未找到改进机会")
            brief_items.append("需用户干预")
            brief_need_action = True
            set_idle_count(idle)
        else:
            changed, result = try_optimize(proj)
            if changed:
                set_idle_count(0)
                brief_items.append("动作: 自我改进")
                brief_items.append(f"结果: {result}")
                log("改进实施完成")
            else:
                set_idle_count(idle + 1)
                brief_items.append("动作: 尝试改进")
                brief_items.append(f"结果: {result} (idle {idle}→{idle+1})")
                log(f"改进无实质变更: {result}，idle {idle} → {idle+1}")

    # 产出结构化 JSON，由本脚本调用 card-template.py 发送
    now = datetime.now()
    rows = [
        {"label": "项目", "value": proj, "alert": False},
        {"label": "阶段", "value": stage, "alert": False},
        {"label": "进度", "value": f"已完成 {total - pending}/{total}"
         + (f"，待完成 {pending}" if pending > 0 else "，全部完成"), "alert": False},
    ]
    if stage != "idle" or pending > 0:
        # 从 tasks/INDEX 读取当前 in_progress 的任务
        active_task = _get_active_task(proj)
        # 用 monitor.py card 读取派发时长
        health = _get_task_health(proj)
        if active_task:
            task_id = active_task["id"]
            task_title = active_task["title"]
            worker = active_task["worker"]
            # monitor.py card 输出: cards[].{id, duration_min, stuck, ...}
            matched = next((t for t in health.get("cards", []) if t.get("id") == task_id), None)
            duration = matched.get("duration_min", 0) if matched else 0
            stuck = matched.get("stuck", False) if matched else False
            duration_txt = f" | 已 {duration}分钟" if duration > 0 else ""
            # 任务编号单独一行，在任务名称上方
            rows.append({"label": "任务编号", "value": task_id, "alert": stuck})
            rows.append({"label": "任务名称", "value": task_title, "alert": stuck})
            rows.append({"label": "Worker", "value": f"{worker}{duration_txt}", "alert": stuck})
            rows.append({"label": "完成", "value": f"{active_task['progress']}%", "alert": stuck})
        else:
            # 无 in_progress 任务但有 pending → 准备派发
            rows.append({"label": "当前", "value": "等待派发", "alert": False})
        idle = 0
    else:
        idle = get_idle_count()
        rows.append({"label": "当前", "value": "自我改进", "alert": False})
        rows.append({"label": "idle 次数", "value": str(idle), "alert": False})

    healthy = not brief_need_action
    footnote = ""
    if brief_need_action:
        footnote = "🔴 连续未找到改进机会，需用户干预"
    elif idle >= 2:
        footnote = f"idle 计数 {idle}，接近阈值"

    data = {
        "card": "自动开发",
        "icon": "🤖",
        "healthy": healthy,
        "rows": rows,
        "footnote": footnote,
    }

    # 产出结构化 JSON 文件，由心跳入口统一发送
    data_dir = HERMES_HOME / ".tmp"
    data_dir.mkdir(exist_ok=True)
    json_path = data_dir / "autodev-data.json"
    json_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    print(f"[autodev-heartbeat] ✅ JSON written: {json_path}")
    log("AutoDev 心跳完成")
    return 0


if __name__ == "__main__":
    sys.exit(main())
