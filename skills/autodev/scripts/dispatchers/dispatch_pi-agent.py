#!/usr/bin/env python3
"""dispatch_pi-agent.py — Pi Agent IDE 的指令分派器。

职责：
  读取结构化 payload (JSON)，转成 pi CLI 能识别的指令，执行，返回结果。

输入:
  $ python3 dispatch_pi-agent.py /path/to/payload.json

输入 payload 格式（由 dispatch.py 生成）:
{
  "task_id": "T-108",
  "task_title": "...",
  "task_description": "",
  "repo": "/path/to/repo",
  "task_card": "/path/to/task_card.md",
  "task_detail": "...",
  "model": "sensenova-6.7-flash-lite",
  "timeout": 600,
  "steps": [{"id": "P", "label": "规划", ...}, ...],
  "fail_action": "mark_failed"
}

输出 (JSON 到 stdout):
  {"exit_code": 0, "output": "...", "timedout": false}
"""
from __future__ import annotations

import json
import subprocess
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parent.parent))
import activity
import sys
import time
from pathlib import Path

PI_CLI = "/home/tony/.local/bin/pi"
# PI_PROVIDER/PI_MODEL (2026-08-29 20:10 切换): agnes 余额耗尽(403 insufficient_user_quota),
# 切到 new-api 的 Qwen/Qwen3.8-27B(张老师指定)。pi 默认 provider 在 ~/.pi/agent/settings.json
# 也已同步改为 new-api, 但 CLI 显式传参优先级最高, 这里必须同步改。
PI_PROVIDER = "new-api"
PI_MODEL = "Qwen/Qwen3.8-27B"


def build_instruction(payload: dict) -> str:
    """把结构化 payload 转成 pi 能理解的指令字符串。"""
    steps = payload.get("steps", [])
    step_text = ""
    for s in steps:
        if s.get("enabled"):
            step_text += (
                f"  - [{s.get('id')}] {s.get('label', '')}：{s.get('description', '')}\n"
                f"    commit={s.get('commit', False)} test={s.get('test', False)} "
                f"update_task_card={s.get('update_task_card', False)}\n"
            )

    instruction = (
        f"任务编号: {payload['task_id']}\n"
        f"任务名称: {payload.get('task_title', '')}\n"
        f"仓库路径: {payload['repo']}\n\n"
        f"任务卡片: {payload['task_card']}\n\n"
        f"请执行以下步骤：\n"
        f"1. 读取任务卡片：{payload['task_card']}\n"
        f"2. 参照任务描述和验收标准，在仓库目录 {payload['repo']} 下完成开发\n"
        f"3. 完成后 git add + git commit\n"
        f"4. 写测试：为变更的代码写对应单元测试，运行测试，把结果写入任务卡片「测试报告」\n"
        f"5. 更新任务卡片「执行结果」区域（执行状态=completed，填写 Worker/完成时间/摘要/产物文件）\n"
        f"6. 勾选「链路状态 Checklist」②③⑤\n"
        f"7. 如果无法完成，把 `执行状态` 改为 `failed`，在 `备注` 中说明原因\n\n"
        f"步骤详情：\n{step_text}"
    )
    return instruction


def _decode(s) -> str:
    if s is None:
        return ""
    if isinstance(s, bytes):
        return s.decode(errors="replace")
    return s


def _parse_model(model: str) -> tuple[str, str]:
    """解析 'provider/model' 格式，返回 (provider, model)。"""
    if "/" in model:
        p, m = model.split("/", 1)
        return p, m
    return PI_PROVIDER, model


def run(payload: dict) -> dict:
    project = payload.get("project", "")
    task_id = payload.get("task_id", "")
    if project and task_id:
        activity.heartbeat(project, task_id, "run_started",
                            f"model={payload.get(chr(109)+chr(111)+chr(100)+chr(101)+chr(108),chr(45))}")
    """执行 pi 任务，返回结构化结果。"""
    instruction = build_instruction(payload)
    timeout = payload.get("timeout", 600)
    repo = payload.get("repo", "")

    provider, model = _parse_model(payload.get("model") or PI_MODEL)
    cmd = [
        PI_CLI, "-p", instruction,
        "--provider", provider,
        "--model", model,
    ]

    start = time.time()

    try:
        r = subprocess.run(
            cmd, capture_output=True, text=True,
            timeout=timeout, cwd=repo or None,
        )
        output = (r.stdout or "") + (r.stderr or "")
        return {
            "exit_code": r.returncode,
            "output": output,
            "timedout": False,
        }
    except subprocess.TimeoutExpired as e:
        duration = time.time() - start
        output = _decode(e.stdout) + _decode(e.stderr)
        return {
            "exit_code": -1,
            "output": f"超时 {duration:.0f}s\n{output[:2000]}",
            "timedout": True,
        }
    except FileNotFoundError:
        return {"exit_code": -1, "output": f"pi 不存在: {PI_CLI}", "timedout": False}


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: dispatch_pi-agent.py <payload.json>", file=sys.stderr)
        return 1

    payload_path = Path(sys.argv[1])
    if not payload_path.exists():
        print(f"payload 不存在: {payload_path}", file=sys.stderr)
        return 1

    payload = json.loads(payload_path.read_text(encoding="utf-8"))
    result = run(payload)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["exit_code"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
