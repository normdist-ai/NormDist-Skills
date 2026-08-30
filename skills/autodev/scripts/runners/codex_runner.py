"""Codex Runner — 适配 codex CLI。"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from .base import BaseRunner


class CodexRunner(BaseRunner):
    name = "codex"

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
        cmd = [self.exe_path, "run", task_message]
        try:
            r = subprocess.run(
                cmd, capture_output=True, text=True, timeout=timeout,
                cwd=repo_path,
            )
            return r.returncode, r.stdout + r.stderr, False
        except subprocess.TimeoutExpired:
            return -1, "TIMEOUT", True

    def get_version(self) -> str:
        try:
            r = self._run_cmd([self.exe_path, "--version"])
            return (r.stdout or r.stderr).strip().split("\n")[0][:120]
        except Exception:
            return "unknown"

    def ping(self) -> tuple[bool, str]:
        """发"你好"看 codex 能否回复。"""
        try:
            r = subprocess.run(
                [self.exe_path, "exec", "你好"],
                capture_output=True, text=True, timeout=30,
            )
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
        """Codex 模型由 OpenAI 端配置，本地无列表命令。"""
        # 尝试从 ~/.codex/config.json 读取
        config_path = Path.home() / ".codex" / "config.json"
        if config_path.exists():
            try:
                cfg = json.loads(config_path.read_text(encoding="utf-8"))
                models = cfg.get("models", [])
                if models:
                    return models
            except Exception:
                pass
        return ["(模型由 OpenAI 端配置, 本地无列表)"]