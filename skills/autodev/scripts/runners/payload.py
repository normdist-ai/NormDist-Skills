"""派发负载（Dispatch Payload）— dispatch.py 与 Runner 之间的统一契约。

设计原则:
  - dispatch.py 只组织结构化数据（what to do），不写任何 IDE 专属指令文本
  - 每个 Runner 自己把 payload 转成各自 IDE 能识别的指令格式
  - 换 IDE 改 runner，不动 dispatch.py

用法:
  payload = DispatchPayload(
      task_id="T-108",
      task_title="集成 opencode-plus",
      ...
  )
  result = runner.run(payload)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class DispatchPayload:
    """分派器 → Runner 的统一输入契约。所有字段都是结构化数据。"""

    # ---- 任务身份 ----
    task_id: str                          # T-108
    task_title: str = ""                  # 任务标题
    task_description: str = ""            # 任务描述（可空，runner 自行读取 task_card）

    # ---- 仓库 / 卡片 ----
    repo: str = ""                        # 仓库绝对路径
    task_card: str = ""                   # 任务卡片绝对路径
    task_detail: str = ""                 # 任务卡片内容（已读入，可选）

    # ---- 执行参数 ----
    model: str = ""                       # 模型名（dispatch.py 已选最优）
    timeout: int = 600                    # 超时秒数

    # ---- 额外上下文（各 IDE 自行决定怎么用）----
    extra: dict[str, Any] = field(default_factory=dict)

    # ---- 通用步骤模板（dispatch.py 声明"要做什么"，不写"怎么做"）----
    steps: list[DispatchStep] = field(default_factory=list)


@dataclass
class DispatchStep:
    """一个派发步骤。runner 决定是否执行、如何呈现。"""
    id: str                               # P / D / C / A
    label: str = ""                       # 标签：规划 / 执行 / 检查 / 处理
    enabled: bool = True                  # 是否启用（runner 可跳过）
    description: str = ""                 # 步骤说明

    # ---- 步骤的产出要求 ----
    commit: bool = True                   # 是否要求 git commit
    test: bool = True                     # 是否要求写测试
    update_task_card: bool = True         # 是否要求更新任务卡片
    fail_action: str = "mark_failed"      # 失败时动作：mark_failed / rollback

    # ---- 步骤的验收标准 ----
    acceptance_criteria: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)


# 默认步骤模板（P/D/C/A 四步，通用语义，不含任何 IDE 专属语言）
DEFAULT_STEPS: list[DispatchStep] = [
    DispatchStep(
        id="P", label="规划",
        description="读取任务卡片，理解需求",
        commit=False, test=False, update_task_card=False,
        acceptance_criteria=["理解需求"],
    ),
    DispatchStep(
        id="D", label="执行",
        description="在仓库中完成代码开发",
        commit=True, test=True, update_task_card=True,
        acceptance_criteria=["代码变更", "git commit"],
    ),
    DispatchStep(
        id="C", label="检查",
        description="运行测试，验收产出",
        commit=False, test=True, update_task_card=True,
        acceptance_criteria=["测试通过", "更新任务卡片测试报告"],
    ),
    DispatchStep(
        id="A", label="处理",
        description="更新任务卡片执行结果，勾选 checklist",
        commit=False, test=False, update_task_card=True,
        acceptance_criteria=["任务卡片执行状态=completed", "勾选 ②③⑤"],
    ),
]


@dataclass
class RunResult:
    """Runner 的统一返回契约。"""
    exit_code: int                        # 0 = 成功
    stdout: str = ""                      # 标准输出（原始）
    stderr: str = ""                      # 标准错误（可选）
    timedout: bool = False                # 是否超时
    duration: float = 0.0                 # 实际耗时秒数
    tools_used: int = 0                   # IDE 调用工具次数（0 = 可疑假执行）
    error: str | None = None              # 错误信息

    @property
    def passed(self) -> bool:
        return self.exit_code == 0 and not self.timedout and (self.error is None)
