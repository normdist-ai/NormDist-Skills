#!/usr/bin/env python3
"""AutoDev 统一日志模块。按天归档到 {HERMES_HOME}/.autodev/logs/。

格式: [时间] [级别] [项目名] [环节] 消息

架构定则（张老师 2026-08-30）：本模块是纯记录基础设施，**零项目依赖**——
只允许被其他脚本 import（如 config.py 依赖本模块写日志），本身绝不 import
任何 autodev 项目内脚本，也绝不反向依赖 config/log 之外的模块。
"""
from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path

HERMES_HOME = Path(os.environ.get("HERMES_HOME", str(Path.home())))
LOG_DIR = HERMES_HOME / ".autodev" / "logs"

# 环节标记别名
PHASES = (
    "INIT", "STEP0", "PLAN", "DO", "CHECK", "ACTION", "PUSH",
    "OPTIMIZE", "DECISION", "HEARTBEAT", "ERROR",
)


def _ensure_log_dir() -> Path:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    return LOG_DIR


def log(
    level: str,
    project: str,
    phase: str,
    msg: str,
    dest: str = "",
) -> None:
    """写一行结构化日志，同时输出到 stderr。

    Args:
        level: INFO / WARNING / ERROR / DEBUG
        project: 项目名称 (无项目时用 "autodev")
        phase: 环节标记, 如 STEP0 / PLAN / DO
        msg: 消息正文
        dest: 日志目的地。"" = 主日志（按天）；"monitor" = 监控独立日志
              logs/monitor-YYYY-MM-DD.log（张老师 2026-08-27 设计：一进程一日志）
    """
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    phase_tag = f"[{phase}]" if phase else ""
    line = f"[{ts}] [{level}] [{project}] {phase_tag} {msg}"
    print(line, file=sys.stderr)
    fname = f"{dest}-{datetime.now().strftime('%Y-%m-%d')}.log" if dest else f"{datetime.now().strftime('%Y-%m-%d')}.log"
    target = _ensure_log_dir() / fname
    with target.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def info(project: str, phase: str, msg: str, dest: str = "") -> None:
    log("INFO", project, phase, msg, dest)


def warn(project: str, phase: str, msg: str, dest: str = "") -> None:
    log("WARNING", project, phase, msg, dest)


def error(project: str, phase: str, msg: str, dest: str = "") -> None:
    log("ERROR", project, phase, msg, dest)


def debug(project: str, phase: str, msg: str, dest: str = "") -> None:
    log("DEBUG", project, phase, msg, dest)


def phase_ok(project: str, phase: str) -> None:
    """环节通过标记，方便 skill-master 做模式识别。"""
    log("INFO", project, phase, f"[PASS] 环节 {phase} 通过")


def phase_fail(project: str, phase: str, reason: str) -> None:
    log("ERROR", project, phase, f"[FAIL] {reason}")