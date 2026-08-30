"""OpenCode Runner — 适配 opencode CLI。"""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

from .base import BaseRunner


class OpenCodeRunner(BaseRunner):
    name = "opencode"

    # opencode 日志是 IDE 内部活动的直接证据
    # 每轮思考、工具调用、LLM 请求都会写日志
    LOG_FILE = str(Path.home() / ".local/share/opencode/log/opencode.log")

    STALL_SECONDS = 30    # 30s 无 stdout → 检查日志
    STALL_GRACE = 30      # 日志 30s 内更新 → 在思考/工作中，不算 stall
    MAX_TIMEOUT = 600     # 10 分钟绝对上限

    def check_health(self) -> tuple[bool, str]:
        try:
            r = self._run_cmd([self.exe_path, "--version"])
            if r.returncode == 0:
                ver = (r.stdout or r.stderr).strip().split("\n")[0][:80]
                return True, ver
            return False, f"exit={r.returncode} {r.stderr.strip()[:120]}"
        except FileNotFoundError:
            return False, "文件不存在"
        except subprocess.TimeoutExpired:
            return False, "超时"
        except Exception as exc:
            return False, f"异常: {exc}"

    def run(
        self, task_message: str, repo_path: str, timeout: int, model: str = "",
    ) -> tuple[int, str, bool]:
        """
        opencode run 参数：
          --model X       必须显式（否则误选 modelscope）
          --format json   非交互 JSON 模式
          --auto          自动执行工具调用
          --dir PROJECT   指定项目目录
        环境变量：OPENCODE_NO_TUI=1 NO_COLOR=1

        监控策略（日志驱动）：
          1. 记录派发开始时刻的日志 mtime
          2. 每 1s 轮询 stdout + 检查 opencode.log 的 mtime
          3. 30s 无 stdout → 检查 opencode.log 是否有更新
             - 日志 30s 内更新 → IDE 在思考/工作中，继续等
             - 日志也 30s 未更新 → 真正 stall，终止
          4. 每 30s 输出心跳（含日志活动状态）
          5. 绝对上限 10 分钟（MAX_TIMEOUT=600）
        """
        cmd = [
            self.exe_path, "run",
            "--model", model,
            task_message,
            "--format", "json",
            "--auto",
            "--dir", repo_path,
        ]
        env = {**os.environ, "OPENCODE_NO_TUI": "1", "NO_COLOR": "1"}

        max_timeout = min(timeout, self.MAX_TIMEOUT) if timeout > 0 else self.MAX_TIMEOUT
        # 记录派发开始时刻的日志 mtime，后续只关心"有没有新增活动"
        log_mtime_at_start = self.get_log_last_modified()

        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, cwd=repo_path, env=env,
        )

        output_buf: list[str] = []
        last_output = time.time()
        last_heartbeat = time.time()
        start_time = time.time()

        try:
            while True:
                line = proc.stdout.readline()  # type: ignore[union-attr]
                if line:
                    output_buf.append(line)
                    last_output = time.time()
                    clean = line.rstrip()
                    if clean:
                        print(f"[{self.name}] {clean}", flush=True)

                if proc.poll() is not None:
                    remaining = proc.stdout.read()  # type: ignore[union-attr]
                    if remaining:
                        output_buf.append(remaining)
                        clean = remaining.rstrip()
                        if clean:
                            print(f"[{self.name}] {clean}", flush=True)
                    break

                now = time.time()
                seconds_since_output = now - last_output
                seconds_elapsed = now - start_time

                # 30s 无 stdout → 检查日志判断是思考还是 stall
                if seconds_since_output > self.STALL_SECONDS:
                    # 检查 opencode.log 是否在工作
                    log_active = self._log_actively_writing(log_mtime_at_start, self.STALL_GRACE)
                    if log_active:
                        # 日志在更新 → IDE 在思考，继续等
                        continue

                    # 日志也不更新了 → 真正 stall
                    proc.kill()
                    stall_msg = (f"[STALL] {seconds_elapsed:.0f}s 无输出，"
                                 f"日志 30s 内无更新，已终止")
                    output_buf.append(f"\n{stall_msg}\n")
                    print(f"[{self.name}] {stall_msg}", flush=True)
                    return -1, "".join(output_buf), True

                if seconds_elapsed > max_timeout:
                    proc.kill()
                    timeout_msg = f"[TIMEOUT] 超过 {max_timeout}s 上限，已终止"
                    output_buf.append(f"\n{timeout_msg}\n")
                    print(f"[{self.name}] {timeout_msg}", flush=True)
                    return -1, "".join(output_buf), True

                # 每 30s 心跳
                if now - last_heartbeat > self.HEARTBEAT_INTERVAL:
                    last_heartbeat = now
                    log_active = self._log_actively_writing(log_mtime_at_start, 30)
                    status = "active" if log_active else "idle"
                    heartbeat_msg = (f"[heartbeat] {seconds_elapsed:.0f}s elapsed, "
                                     f"stdout={seconds_since_output:.0f}s, log={status}")
                    print(f"[{self.name}] {heartbeat_msg}", flush=True)

                time.sleep(1)
        except Exception:
            proc.kill()
            raise

        stdout = "".join(output_buf)
        return proc.returncode, stdout, False

    def _log_actively_writing(self, log_mtime_start: float | None, grace: int) -> bool:
        """检查日志是否在最近 grace 秒内有更新。"""
        mtime = self.get_log_last_modified()
        if mtime is None:
            return False
        # 日志有更新且比派发开始时刻新 → 说明 IDE 在做事
        return mtime > (log_mtime_start or 0) and (time.time() - mtime) < grace

    def get_version(self) -> str:
        try:
            r = self._run_cmd([self.exe_path, "--version"])
            return (r.stdout or r.stderr).strip().split("\n")[0][:120]
        except Exception:
            return "unknown"

    def ping(self) -> tuple[bool, str]:
        """发"你好"看 opencode 能否回复（用 hy3-free 免费模型）。"""
        try:
            cmd = [
                self.exe_path, "run",
                "--model", "opencode/hy3-free",
                "你好", "--format", "json", "--auto",
            ]
            env = {**os.environ, "OPENCODE_NO_TUI": "1", "NO_COLOR": "1"}
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=30, env=env)
            output = (r.stdout or r.stderr).strip()
            if r.returncode == 0 and output:
                return True, output[:200]
            if not output:
                return False, "无回复"
            return False, f"exit={r.returncode} {output[:200]}"
        except subprocess.TimeoutExpired:
            return False, "超时（30s）"
        except Exception as exc:
            return False, f"异常: {exc}"

    def list_models(self) -> list[str]:
        try:
            r = self._run_cmd([self.exe_path, "models"], timeout=15)
            models = [line.strip() for line in r.stdout.splitlines() if line.strip()]
            return models if models else ["(无模型列表)"]
        except Exception as exc:
            return [f"(获取失败: {exc})"]