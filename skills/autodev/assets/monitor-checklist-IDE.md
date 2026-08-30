# checklist: IDE Worker（监控对象：人·IDE 执行器）

> AutoDev 监控清单之一。监控脚本（monitor.py daemon）每 30s 逐项执行。

## CHK-IDE-01 IDE 进程存活与状态一致
- check: worker_health
- severity: P1
- on_fail: yellow_remediate

说明：对照 workers.json 声称的状态 vs pgrep 实际进程。
- 声称 busy 但进程死了 → 僵尸：释放 slot + 卡片 fail→retry（自愈）
- 声称 idle/offline 但进程在 → 状态漂移：以进程为准修正 workers.json

## CHK-IDE-02 busy worker 心跳超时
- check: worker_heartbeat
- stale_sec: 600
- severity: P2
- on_fail: yellow_remediate

说明：busy 状态超 10 分钟无心跳 → 按 STALE_BUSY 规则强制释放并重试，
防止 slot 永久泄漏（2026-08-26 RC2 已建，此处为守护巡检）。

## CHK-IDE-03 IDE 会话假执行检测
- check: ide_fake_execution
- severity: P1
- on_fail: yellow_remediate

说明：日志出现「git 无变更」类 P1 → 假执行。fail→retry 一次；
同任务第 2 次假执行 → 升红灯 + RCA（重复故障必先根因分析）。

## CHK-IDE-04 代码产出停滞（10分钟无变化）
- check: code_output_stall
- severity: P1
- on_fail: yellow_remediate

说明：对每个 in_progress 的任务卡，检查其对应 repo 路径下在最近10分钟内是否有任何文件被修改（基于文件 mtime）。若有 in_progress 任务但代码文件10分钟未变化 → 判定为停滞，触发黄灯自愈（释放 worker + 卡片回 pending）。
