"""Runner 统一接口基类。

每个 IDE 对应一个 Runner，暴露同样的接口：
- check_health() → (passed, message)
- run(task_message, repo_path, timeout, model) → (exit_code, output, timedout)
- get_version() → str
- ping() → (passed, reply)         # 发"你好"看 IDE 能否回复
- list_models() → list[str]        # 列出 IDE 可用的模型列表
"""
from __future__ import annotations

import subprocess
import time
from abc import ABC, abstractmethod
from pathlib import Path

# 通用常量
STALL_SECONDS = 30        # 30s 无输出 → 检查 stall
STALL_GRACE = 30          # stall 检测后宽限时间（日志仍可更新则不算 stall）
MAX_TIMEOUT = 600         # 10 分钟绝对上限
HEARTBEAT_INTERVAL = 30   # 心跳间隔


class BaseRunner(ABC):
    """Runner 抽象基类。每个 IDE 子类实现三个方法。"""

    name: str = ""

    # 通用监控常量（子类可覆写）
    STALL_SECONDS = 30
    STALL_GRACE = 30
    MAX_TIMEOUT = 600
    HEARTBEAT_INTERVAL = 30

    # 每个 IDE 的日志路径（stall 检测使用）
    LOG_FILE: str | None = None

    def __init__(self, exe_path: str) -> None:
        self.exe_path = exe_path

    # ---- 统一输入/输出契约 ----

    def build_instruction(self, payload) -> str:
        """
        把 DispatchPayload 转成当前 IDE 能识别的指令字符串。

        核心设计:
          - dispatch.py 只传结构化 payload（"要做什么"）
          - 每个 runner 自己决定如何呈现（"怎么说"）
          - 换 IDE 改 runner，不动 dispatch.py

        子类必须覆写。
        """
        raise NotImplementedError(
            f"{self.__class__.__name__} 必须实现 build_instruction(payload)"
        )

    @abstractmethod
    def check_health(self) -> tuple[bool, str]:
        """快速检查 IDE 是否可用。不依赖 task 上下文。"""
        raise NotImplementedError

    def run(
        self, task_message: str, repo_path: str, timeout: int, model: str = "",
    ) -> tuple[int, str, bool]:
        """派发编码任务。
        Returns: (exit_code, stdout+stderr, timedout)
        """
        raise NotImplementedError

    def _run_cmd(
        self, cmd: list[str], timeout: int = 30, cwd: str | None = None,
    ) -> subprocess.CompletedProcess:
        return subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd,
        )

    @abstractmethod
    def check_health(self) -> tuple[bool, str]:
        """快速检查 IDE 是否可用。不依赖 task 上下文。"""

    @abstractmethod
    def run(
        self, task_message: str, repo_path: str, timeout: int, model: str = "",
    ) -> tuple[int, str, bool]:
        """派发编码任务。
        Returns: (exit_code, stdout+stderr, timedout)
        """

    @abstractmethod
    def get_version(self) -> str:
        """返回版本字符串。"""

    @abstractmethod
    def ping(self) -> tuple[bool, str]:
        """发"你好"看 IDE 能否回复。测试连通性。"""

    @abstractmethod
    def list_models(self) -> list[str]:
        """列出 IDE 当前可用的模型列表。"""

    # ------------------------------------------------------------------ #
    # 通用辅助：日志活动检测（用于 stall 判定）
    # ------------------------------------------------------------------ #

    def get_log_last_modified(self) -> float | None:
        """返回 IDE 日志文件的最后修改时间（epoch seconds），None 表示文件不存在。

        日志是 IDE 内部活动的直接证据：
        - opencode: ~/.local/share/opencode/log/opencode.log
        - pi-agent: ~/.pi/agent/sessions/ 下最新 session 文件
        只要日志还在更新，说明 IDE 正在思考/调用工具/处理请求，不算 stall。
        """
        if not self.LOG_FILE:
            return None
        try:
            return Path(self.LOG_FILE).stat().st_mtime
        except (OSError, FileNotFoundError):
            return None

    def is_ide_actively_working(self, grace_seconds: int = STALL_GRACE) -> bool:
        """判断 IDE 是否仍在活跃工作（日志在最近 grace_seconds 内有更新）。"""
        mtime = self.get_log_last_modified()
        if mtime is None:
            return False
        return (time.time() - mtime) < grace_seconds