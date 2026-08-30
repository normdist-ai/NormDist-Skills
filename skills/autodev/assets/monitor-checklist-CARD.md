# checklist: 卡片与代码产出（监控对象：料·任务卡 + 代码产出）

> AutoDev 监控清单之一。监控脚本（monitor.py daemon）每 30s 逐项执行。
> 按张老师优先级，代码产出监控排在最后。

## CHK-CARD-01 卡片数据错位
- check: card_misrouted
- severity: P1
- on_fail: red

说明：OPT- 前缀卡片落在 tasks/INDEX.md（sync_index 按前缀路由到
optimizations/，写状态必报"任务不存在"）→ 幽灵死循环。
2026-08-27 OPT-008 事件根因①。发现即红灯（fail-fast）。

## CHK-CARD-02 孤儿/僵尸卡片
- check: card_zombie
- severity: P2
- on_fail: yellow_remediate

说明：复用 check_cards。in_progress 但无 claims 记录（孤儿）或
worker 进程已死（僵尸）→ fail→retry 自愈。
活跃度判 stalled 的仍按原逻辑（等人不算卡死）。

## CHK-CARD-03 git 产物抽查
- check: git_artifacts
- severity: P2
- on_fail: yellow

说明：对刚转 completed 的卡片跑 gitdiff 终态判定（新 commit 或
工作区变更）。无产出 → 假执行嫌疑，转 CHK-LOG-01 流程。
此项只做抽查（completed 后一轮内查一次），不阻塞绿灯。
