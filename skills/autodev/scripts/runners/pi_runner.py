"""Pi-Agent Runner — 适配 pi CLI。"""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

from .base import BaseRunner


class PiRunner(BaseRunner):
    name = "pi-agent"

    # pi-agent 把 session 记录写入 ~/.pi/agent/sessions/<project>/ 下的 .jsonl 文件
    # 每次 LLM 调用、工具调用都会追加写 session 文件
    STALL_SECONDS = 30
    STALL_GRACE = 30
    MAX_TIMEOUT = 600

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

    def _find_latest_session_file(self, repo_path: str) -> Path | None:
        """找 pi-agent 在指定项目下的最新 session 文件。"""
        safe = repo_path.replace("/", "--")
        session_dir = Path.home() / ".pi/agent/sessions" / safe
        if not session_dir.exists():
            return None
        jsonls = sorted(session_dir.glob("*.jsonl"), key=os.path.getmtime, reverse=True)
        return jsonls[0] if jsonls else None

    def _log_actively_writing(self, repo_path: str, log_mtime_start: float | None, grace: int) -> bool:
        """检查 pi-agent session 文件是否在工作。"""
        fpath = self._find_latest_session_file(repo_path)
        if fpath is None:
            return False
        try:
            mtime = fpath.stat().st_mtime
        except OSError:
            return False
        return mtime > (log_mtime_start or 0) and (time.time() - mtime) < grace

    def run(
        self, task_message: str, repo_path: str, timeout: int, model: str = "agnes/agnes-2.5-flash",
    ) -> tuple[int, str, bool]:
        """
        pi CLI 参数：
          -p INSTRUCTION    直接用 -p 传指令（不用 pi run）
          --provider X      provider
          --model Y         model
        环境变量：NO_COLOR=1 PI_SKIP_UPDATE_CHECK=1

        监控策略（日志驱动）：
          1. 派发前找到对应 session 文件
          2. 30s 无 stdout → 检查 session 文件 mtime
             - 文件 30s 内更新 → 在思考，继续等
             - 文件也不更新 → stall
          3. 每 30s 心跳
          4. 绝对上限 10 分钟
        """
        parts = model.split("/", 1)
        provider = parts[0] if "/" in model else "sensenova"
        model_name = parts[1] if "/" in model else "deepseek-v4-flash"

        cmd = [
            self.exe_path, "-p", task_message,
            "--provider", provider,
            "--model", model_name,
        ]
        env = {**os.environ, "NO_COLOR": "1", "PI_SKIP_UPDATE_CHECK": "1"}

        max_timeout = min(timeout, self.MAX_TIMEOUT) if timeout > 0 else self.MAX_TIMEOUT
        # 记录派发前 session 文件 mtime
        _pre_file = self._find_latest_session_file(repo_path)
        log_mtime_start = _pre_file.stat().st_mtime if _pre_file else 0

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

                if seconds_since_output > self.STALL_SECONDS:
                    log_active = self._log_actively_writing(repo_path, log_mtime_start, self.STALL_GRACE)
                    if log_active:
                        continue

                    proc.kill()
                    stall_msg = (f"[STALL] {seconds_elapsed:.0f}s 无输出，"
                                 f"session 文件 30s 内无更新，已终止")
                    output_buf.append(f"\n{stall_msg}\n")
                    print(f"[{self.name}] {stall_msg}", flush=True)
                    return -1, "".join(output_buf), True

                if seconds_elapsed > max_timeout:
                    proc.kill()
                    timeout_msg = f"[TIMEOUT] 超过 {max_timeout}s 上限，已终止"
                    output_buf.append(f"\n{timeout_msg}\n")
                    print(f"[{self.name}] {timeout_msg}", flush=True)
                    return -1, "".join(output_buf), True

                if now - last_heartbeat > self.HEARTBEAT_INTERVAL:
                    last_heartbeat = now
                    log_active = self._log_actively_writing(repo_path, log_mtime_start, 30)
                    status = "active" if log_active else "idle"
                    heartbeat_msg = (f"[heartbeat] {seconds_elapsed:.0f}s elapsed, "
                                     f"stdout={seconds_since_output:.0f}s, session={status}")
                    print(f"[{self.name}] {heartbeat_msg}", flush=True)

                time.sleep(1)
        except Exception:
            proc.kill()
            raise

        stdout = "".join(output_buf)
        return proc.returncode, stdout, False

    def get_version(self) -> str:
        try:
            r = self._run_cmd([self.exe_path, "--version"])
            return (r.stdout or r.stderr).strip().split("\n")[0][:120]
        except Exception:
            return "unknown"

    def ping(self) -> tuple[bool, str]:
        """发"你好"看 pi-agent 能否回复（用本地 sensenova 模型）。"""
        try:
            cmd = [
                self.exe_path, "-p", "你好",
                "--provider", "sensenova", "--model", "deepseek-v4-flash",
            ]
            env = {**os.environ, "NO_COLOR": "1", "PI_SKIP_UPDATE_CHECK": "1"}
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
            r = self._run_cmd([self.exe_path, "auth", "check", "--provider", "agnes", "--json"], timeout=10)
            lines = r.stdout.splitlines()
            models = [l for l in lines if l and not l.startswith("provider") and not l.startswith("agnes") and not l.startswith("sense")]
            models = [l.strip() for l in models if l.strip()]
            return models if models else ["(无模型列表)"]
        except Exception as exc:
            return [f"(获取失败: {exc})"]