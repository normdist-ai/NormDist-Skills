# checklist: Hermes 本体（监控对象：人·Hermes 自身）

> AutoDev 监控清单之一。监控脚本（monitor.py daemon）每 30s 逐项执行。
> 本文件由 PM 维护，新增检查项只需追加 CHK 块，无需改代码。

## CHK-HERMES-01 Hermes 网关进程存活
- check: hermes_alive
- severity: P1
- on_fail: yellow

说明：pgrep 检查 Hermes 主进程。Hermes 死了监控自身也活不成，
此项只拉黄灯记录归因（Hermes 假死 vs 产线故障），不停线——
停线处置由外部代理执行（代理互救原则：小美不管自己的 Hermes）。

## CHK-HERMES-02 Hermes 日志心跳新鲜度
- check: hermes_log_fresh
- max_silent_min: 30
- severity: P2
- on_fail: yellow

说明：Hermes 主日志（~/.hermes/logs/ 或 state 目录）最近写入时间。
超 30 分钟无任何写入 → Hermes 可能假死（进程在但不干活），
拉黄灯提醒，由外部代理处置（代理互救原则：小美不管自己的 Hermes）。
