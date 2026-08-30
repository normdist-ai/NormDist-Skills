# dispatch.py Worker 并发派发竞态

> 日期: 2026-08-28 | 场景: AutoDev 派发调度 | 状态: 根因已定，未落卡修复

## 现象
2026-08-28 12:21 起，fallback 项目出现 4 张卡同时 in_progress（T-1059/T-1055/T-1054/T-1056），两个 opencode 进程同时改同文件 `app/api/models_list.py` 和 `app/main.py`，造成写冲突和测试失败。

## 根因（2 个）

### 根因 1: workers.json 写入覆盖而非追加
`dispatch.py` 分配 worker 时写 `current_tasks` 字段**覆盖整条 worker 记录**，而不是原子追加：
- T-1059 分配给 opencode（`current_tasks=['T-1059']`）
- 心跳 12:30 自动派工拉起 T-1055，写 `current_tasks=['T-1055']` —— **覆盖掉了 T-1059**
- dispatch 的负载选择器读 workers.json 显示 opencode 0/1 空闲（因为 T-1059 注册被擦掉）→ 又把 T-1055 派给 opencode

日志证据：`[dispatch] [DO] 自动选择负载最低的 opencode（占用 0/1）` 出现在 T-1059 明明在跑时。

### 根因 2: 派发源无互斥锁
至少三个派发源同时操作同一 worker 池：
- 用户手动 `execute.py`（小美）
- 心跳 `heartbeat_autodev.py` 自动 dispatch_pending
- monitor 的 CHRON-LOG 自动 retry

三者对 workers.json 的读/改/写**无文件锁**，竞态必现。

## 修复方向（建议纳入 T-1061 或新建 T-1063）
1. workers.json 写操作使用文件锁（fcntl.lockf）保证原子性
2. 分配前先做**进程级实占校验**（`pgrep -f "opencode run.*<task-id>"`），而非只看 workers.json
3. 分配失败（worker 已被真实进程占用）时抛异常+释放 slot，不让同一 worker 领两张卡
4. dispatch_pending 与手动 execute.py 之间加互斥（dispatch_pending 只在手动派发空闲时段激活）

## 单件流纪律再确认
同 repo 多张卡同时派 = 必撞（今天 T-1055/T-1059 都改 models_list.py 直接证据）。**同 repo 同时只能 1 张卡 in_progress**，除非用户明确要求并行。
