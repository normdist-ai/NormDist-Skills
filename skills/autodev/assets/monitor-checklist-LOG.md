# checklist: 日志（监控对象：法·执行记录）

> AutoDev 监控清单之一。监控脚本（monitor.py daemon）每 30s 逐项执行。

## CHK-LOG-01 日志错误聚类
- check: log_anomalies
- tail: 200
- severity: P1
- on_fail: red_if_p1

说明：复用 scan_log_anomalies（派发异常/假执行/任务不存在/
worker 卡 busy/重试耗尽 五类关键词聚类），新鲜度 10 分钟窗口。
P1 类（派发异常/假执行）拉红灯。

## CHK-LOG-02 日志重复刷屏检测
- check: log_repetition
- tail: 400
- threshold: 20
- severity: P2
- on_fail: yellow

说明：复用 scan_log_repetition（消息指纹模板计数）。
同一模板 ≥20 次 → 疑似循环重算/死循环刷屏。
2026-08-27 实例：`[OPT] 任务描述N字,自动拆为N子步骤` 刷 100+ 条无人察觉。

## CHK-LOG-03 同任务重复派发（死循环哨兵）
- check: redispatch_loop
- window_min: 60
- threshold: 3
- severity: P1
- on_fail: red

说明：复用 check_redispatch。同任务 60 分钟内派发 ≥3 次
且最后一次派发距今 ≥10 分钟（防自愈重派污染哨兵）→ 红灯停线。
幽灵任务（派发历史有、INDEX 无此 ID）也在此报警（ghost）。
