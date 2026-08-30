#!/usr/bin/env python3
"""AutoDev 心跳接口脚本（唯一，张老师 2026-08-30 定调）。

心跳接口职责边界（严格限定，不承载任何工作流）：
  1. 检测 pipeline 是否在运行 → 不在则启动 pipeline（后台、不阻塞）
  2. 读 status.json → 输出心跳卡片 JSON（显示数据）

不做的事（全部归 pipeline / monitor / execute）：
  - 不派发任务、不推进状态机、不解红锁、不做优化回流
  - 不读项目细节（任务卡、INDEX、需求）——显示数据全部来自 status.json

数据流（数据源唯一原则）：
  pipeline 干活 → 写 status.json → 本脚本读并展示
  项目名：读 config.json 的 active_project（经 config.py 唯一入口）
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

HERMES_HOME = Path(os.environ.get("HERMES_HOME", str(Path.home() / ".hermes")))
AUTODEV_DIR = HERMES_HOME / ".autodev"
SCRIPTS = Path(__file__).parent
PIPELINE = SCRIPTS / "pipeline.py"
STATUS_FILE = AUTODEV_DIR / "status.json"

LOG_TAG = "[autodev-heartbeat]"

# pipeline 进程判定窗口：超过此时长无心跳更新视为死进程
PIPELINE_STALE_SEC = 600


def log(msg: str) -> None:
    print(f"{LOG_TAG} {msg}")


def run(cmd: list, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


# ── 1. pipeline 检测与启动 ─────────────────────────────────────

def pipeline_running() -> bool:
    """检测 pipeline 进程是否存活。

    判定依据（按优先级）：
      a) status.json 的 pipeline_heartbeat 时间戳（< PIPELINE_STALE_SEC 秒）
      b) pgrep 实际进程（status.json 未生成时的兜底）
    """
    # a) status.json 心跳时间戳
    try:
        st = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
        hb = st.get("pipeline_heartbeat")
        if hb:
            age = time.time() - float(hb)
            if age < PIPELINE_STALE_SEC:
                return True
    except (OSError, ValueError, KeyError, TypeError):
        pass

    # b) pgrep 兜底（status.json 尚未生成时）
    r = run(["pgrep", "-f", "pipeline.py"], timeout=10)
    return r.returncode == 0


def start_pipeline() -> bool:
    """启动 pipeline（后台、不阻塞心跳）。

    注意：不传 --project。pipeline 自己读 config.json 的 active_project
    （张老师 2026-08-30：心跳接口不读项目参数，唯一作用是拉起 pipeline）。
    """
    log_file = AUTODEV_DIR / "logs" / "pipeline-launch.log"
    log_dir = log_file.parent
    log_dir.mkdir(parents=True, exist_ok=True)
    try:
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} heartbeat 拉起 =====\n")
            subprocess.Popen(
                [sys.executable, str(PIPELINE)],
                stdout=f,
                stderr=subprocess.STDOUT,
                start_new_session=True,  # 独立进程组，心跳退出不影响 pipeline
                env={**os.environ, "HERMES_HOME": str(HERMES_HOME)},
            )
        return True
    except Exception as e:
        log(f"❌ pipeline 启动失败: {e}")
        return False


# ── 2. 状态展示（读 status.json） ──────────────────────────────

def read_status() -> dict:
    """读 pipeline 写的 status.json。缺失/损坏返回空 dict（卡片显示未知）。"""
    try:
        return json.loads(STATUS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def build_rows(st: dict) -> list[dict]:
    """status.json → 心跳卡片 rows。"""
    if not st:
        return [
            {"label": "产线", "value": "未启动", "alert": True},
            {"label": "说明", "value": "pipeline 未曾运行（无 status.json）", "alert": False},
        ]
    rows = []
    proj = st.get("project", "-")
    stage = st.get("stage", "-")
    total = st.get("total", 0)
    done = st.get("done", 0)
    failed = st.get("failed", 0)
    task = st.get("task") or {}
    stage_alert = stage in ("checking", "acting") and failed > 0

    rows.append({"label": "项目", "value": proj, "alert": False})
    rows.append({"label": "阶段", "value": stage, "alert": stage_alert})
    rows.append({"label": "进度", "value": f"完成 {done}/{total}"
                 + (f"，失败 {failed}" if failed else ""), "alert": failed > 0})
    if task.get("id"):
        stuck = bool(task.get("stuck"))
        rows.append({"label": "任务编号", "value": task["id"], "alert": stuck})
        rows.append({"label": "任务名称", "value": task.get("title", "-"), "alert": stuck})
        rows.append({"label": "Worker", "value": task.get("worker", "-"), "alert": stuck})
        rows.append({"label": "完成", "value": f"{task.get('progress', '?')}%", "alert": stuck})
    rows.append({"label": "更新", "value": st.get("updated_at", "-"), "alert": False})
    return rows


def main() -> int:
    log("AutoDev 心跳触发")

    # 1. 检测/拉起 pipeline
    running = pipeline_running()
    action = "已在运行"
    if not running:
        if start_pipeline():
            action = "已拉起"
        else:
            action = "拉起失败"

    # 2. 读 status.json 展示
    st = read_status()
    rows = build_rows(st)

    healthy = True
    footnote = ""
    if not st:
        healthy = False
        footnote = "pipeline 未启动且无状态记录"
    elif action == "拉起失败":
        healthy = False
        footnote = "pipeline 拉起失败，需人工检查"
    elif action == "已拉起":
        footnote = "pipeline 已由心跳拉起"

    data = {
        "card": "自动开发",
        "icon": "🤖",
        "healthy": healthy,
        "rows": rows,
        "footnote": footnote,
    }

    # 3. 写卡片 JSON（agent-heartbeat 的 heartbeat-run.py 消费）
    data_dir = HERMES_HOME / ".tmp"
    data_dir.mkdir(exist_ok=True)
    json_path = data_dir / "autodev-data.json"
    json_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    print(f"{LOG_TAG} ✅ JSON written: {json_path}")
    log(f"pipeline: {action} | 项目={st.get('project', '?')} 阶段={st.get('stage', '?')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
