#!/usr/bin/env python3
"""AutoDev 心跳接口脚本（唯一，张老师 2026-08-30/31 定调）。

心跳是"开关"，pipeline 才是"总路径"。心跳自己不动手，只做两件事：
  1. 先读数据（config.json + status.json）→ 判断活跃项目的工作是否完结
  2. 未完结 → 才拉起 pipeline（后台、不阻塞）；已完结 → 不拉，空转无意义

决策顺序（张老师 2026-08-31 明确）：
  先读配置/数据 → 再决定是否拉起 pipeline。
  不是"看 pipeline 死没死"，而是"看活干完没有"。

不做的事（全部归 pipeline / monitor / executor 工具脚本）：
  - 不派发任务、不推进状态机、不解红锁、不做优化回流
  - 不改任务卡状态（那是 sync_index/dispatch 等工具脚本的职责）

数据流（数据源唯一原则）：
  pipeline 干活 → 写 status.json → 本脚本读并决策/展示
  项目名：config.json 的 active_project（经 config.py 唯一入口）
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
MONITOR = SCRIPTS / "monitor.py"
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
    """读 pipeline 写的 status.json。缺失/损坏返回空 dict。"""
    try:
        return json.loads(STATUS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def should_launch(st: dict, running: bool) -> tuple[bool, str]:
    """决定是否拉起 pipeline。先读数据再决策（张老师 2026-08-31）。

    决策依据：看"活干完没有"，不是看"进程死没死"。
      - 无状态记录 → 拉（首次运行或状态丢失）
      - 已在运行 → 不拉（避免重复）
      - pending > 0 → 拉（有未完成任务）
      - stage 非 idle → 拉（中途异常退出，续跑）
      - 否则（pending==0 且 stage==idle）→ 不拉，工作完结
    """
    if not st:
        return True, "无状态记录（首次运行或状态丢失），拉起 pipeline"
    if running:
        return False, "pipeline 已在运行"
    pending = int(st.get("pending") or 0)
    total = int(st.get("total") or 0)
    done = int(st.get("done") or 0)
    stage = st.get("stage", "idle")
    if pending > 0:
        return True, f"有 {pending} 个未完成任务，拉起 pipeline"
    if stage != "idle":
        return True, f"stage={stage} 未完结且进程不在，拉起续跑"
    return False, f"工作完结（{done}/{total} 完成），无需拉起"


def build_rows(st: dict, action: str = "", reason: str = "") -> list[dict]:
    """status.json → 心跳卡片 rows。"""
    if not st:
        return [
            {"label": "产线", "value": "未启动", "alert": True},
            {"label": "说明", "value": "pipeline 未曾运行（无 status.json）", "alert": False},
        ]
    rows = []
    proj = st.get("project", "-")
    stage = st.get("stage", "-")
    total = int(st.get("total") or 0)
    done = int(st.get("done") or 0)
    failed = int(st.get("failed") or 0)
    pending = int(st.get("pending") or 0)
    task = st.get("task") or {}
    stage_alert = stage in ("checking", "acting") and failed > 0

    rows.append({"label": "项目", "value": proj, "alert": False})
    rows.append({"label": "阶段", "value": stage, "alert": stage_alert})
    rows.append({"label": "进度", "value": f"完成 {done}/{total}"
                 + (f"，待办 {pending}" if pending else "")
                 + (f"，失败 {failed}" if failed else ""), "alert": failed > 0})
    if task.get("id"):
        stuck = bool(task.get("stuck"))
        rows.append({"label": "任务编号", "value": task["id"], "alert": stuck})
        rows.append({"label": "任务名称", "value": task.get("title", "-"), "alert": stuck})
        rows.append({"label": "Worker", "value": task.get("worker", "-"), "alert": stuck})
        rows.append({"label": "完成", "value": f"{task.get('progress', '?')}%", "alert": stuck})
    rows.append({"label": "更新", "value": st.get("updated_at", "-"), "alert": False})
    if action:
        rows.append({"label": "动作", "value": action, "alert": action == "拉起失败"})
    return rows


def main() -> int:
    log("AutoDev 心跳触发")

    # 1. 先读数据（决策的前提，不是拉起之后才读）
    st = read_status()
    running = pipeline_running()

    # 2. 根据数据决策要不要拉起
    launch, reason = should_launch(st, running)
    if not launch:
        action = "保持现状"
    elif start_pipeline():
        action = "已拉起"
    else:
        action = "拉起失败"

    # 3. 出卡片
    rows = build_rows(st, action, reason)
    healthy = not (action == "拉起失败" or (not st and action == "已拉起"))
    data = {
        "card": "自动开发",
        "icon": "🤖",
        "healthy": healthy,
        "rows": rows,
        "footnote": reason if action == "保持现状" else (
            "pipeline 拉起失败，需人工检查" if action == "拉起失败" else
            "pipeline 已由心跳拉起" if action == "已拉起" else ""),
    }

    data_dir = HERMES_HOME / ".tmp"
    data_dir.mkdir(exist_ok=True)
    json_path = data_dir / "autodev-data.json"
    json_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    print(f"{LOG_TAG} ✅ JSON written: {json_path}")
    log(f"{action} | {reason}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
