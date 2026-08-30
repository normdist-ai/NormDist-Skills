# 监控组盲区与纠偏（2026-08-26 审查定稿）

> PMP 监控过程对齐：监控对象 = 任务卡片 + 执行日志。本轮审查从真实日志挖出 4 个问题，2 个已修、2 个流程 bug 已记录。

## 监控对象体系

| 监控面 | 对象 | 检测维度 |
|--------|------|----------|
| 卡片 | tasks/INDEX.md + optimizations/INDEX.md | 僵尸卡片（in_progress 超时）、状态回滚 |
| 日志 | AutoDev 日志（PLAN/STEP0/DO/CHECK 环节） | 派发异常/假执行/写回断链/重试耗尽/worker 泄漏 |

`monitor.py` 两处挂载：
- `cmd_card` 卡片体检（含日志异常扫描，P1 判 unhealthy）
- `cmd_run` 派发期轮询实时告警（补"dispatch 内部重试期无人看"盲区）

日志异常 5 类（聚类，按优先级）：
- P1 派发异常（`派发异常:`）→ 立刻阻断重试
- P1 假执行（`git 无变更`）
- P2 写回断链（`任务不存在:`）
- P2 worker 泄漏（`仍为 busy`）
- P2 重试耗尽

## 流程 bug（已记录，待修）

1. **死循环阻断标记任务完成后未复位**：T-1003 完成（commit + 180 passed）后 INDEX 仍挂 `疑似死循环:3次/60min`。根因：`remediate_redispatch` 用 `--reason` 标 failed 阻断，`cmd_done` 完成时未清此标记。修复点：`sync_index.cmd_done` 成功后删除 `reason` 中含 `疑似死循环` 的字段。
2. **verify 首次误判触发无意义重试**：IDE 还没写完时 verify 报 pending 失败，循环防护立刻计入派发次数，逼近 3 次阈值。修复点：verify 前加 `--waiting-seconds` 缓冲，或循环防护只在 verify 失败+状态仍 pending 时计数（已改，但仍需测）。

## PM 边界（2026-08-26 用户纠正）

- 小美身份是**项目经理**：需求类任务（上游迁移、功能规划、架构选型）产物流 = `需求输入探查 → 规格文档 → 任务卡(验收标准) → 派发 IDE(opencode/pi-agent) → 验证`
- 禁止在需求分析阶段亲写实现代码/脚本（越界破坏 ADP 分工）；仅结构性修 skill/工具 bug 才亲自动手，事后回落到派发流程
- 数据事实探查是 PM 该做的（需求输入），写规格/建卡是 PM 该做的，写代码不是
