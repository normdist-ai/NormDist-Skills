# checklist: 任务状态监控（监控对象：料·任务卡片的调度状态）

> AutoDev 监控清单之一。监控脚本（monitor.py daemon）每 30s 逐项执行。
> 此清单用于监控任务的调度健康状况：是否有待派发任务长期无人处理。

## CHK-TASK-01 待派发任务存在且无人处理
- check: task_pending_idle
- severity: P2
- on_fail: yellow_remediate

说明：当存在 pending/claimed 任务且没有派发进程在运行且没有 in_progress 任务时，说明任务被卡住，需要调度。此检查不自动派发，仅报警，由心跳或用户触发派发。

## CHK-TASK-02 待派发任务超时滞留
- check: task_pending_timeout
- severity: P2
- on_fail: yellow

说明：检测 pending 任务自创建起已超过一定阈值（默认 1 小时），可能被遗忘或系统卡死。仅报警，不自动处置。