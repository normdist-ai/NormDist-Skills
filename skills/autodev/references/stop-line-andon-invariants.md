# 停工/开工机制 + 红灯锁不变量（2026-08-30 复盘）

> 日期: 2026-08-30 | 场景: AutoDev 监控 daemon / 产线停工 | 状态: 已实现 + 已验证
> 关联: `andon-red-lock-monitor-pitfall.md`（08-28 红灯锁下监控静默事故）

## 背景

2026-08-30 张老师发现"监控报告绿灯但任务卡异常"矛盾，并定调："停产（全停，包括监控脚本）→ 复盘 → 用技能大师优化 → 加停工/开工脚本（不要老是杀掉进程）"。本会话把复盘结论与机制固化于此。

## 停工/开工机制（stop-line / start-line）

**定调（张老师 08-30）：** 停工/开工做成正式子命令，替代裸 `pkill`——优雅、幂等、可审计。

### stop-line（停工）
`monitor.py stop-line --project X [--reason "..."]`，执行链：
1. 落停工旗 `~/.hermes/.autodev/stop-line/<project>.flag`（写 reason + 时间戳）
2. 优雅停 worker：`worker_control.stop_all(project)` 阶梯信号（SIGINT→SIGTERM→SIGKILL），给 worker 15s 收尾窗口，避免写一半半成品（08-29 教训）
3. 停 dispatch/execute 链（dispatch_opencode / execute.py）
4. in_progress 卡回滚 pending（`sync_index retry`，**不 bump 重试次数**——停工不是任务失败，不消耗重试、不发"异常"通知）
5. 停 daemon

幂等：重复执行安全。

### start-line（开工）
`monitor.py start-line --project X [--reason "..."]`：
1. 清停工旗
2. 查红灯锁：有红锁则提示先 `monitor.py unlock`（不自动解锁，人工决定）
3. 拉起 daemon，`_ensure_production_running` 守望续跑，自动重派 pending 卡

### 停工旗防复活
`_ensure_production_running` 开头检查 `_stop_line_active(project)`，停工旗在则直接 return——daemon 可活着（监控/巡检照常），但**不续跑产线**。防停工期间误触 ensure 后产线复活。

## 红灯锁不变量（监控三 bug 修复）

本会话"绿灯 + 任务卡异常"矛盾的三处根因，均已修复：

| # | 根因 | 现象 | 修复 |
|---|------|------|------|
| ① | `_line_state()` 只读 `andon.json` 的 light，不看 `red_lock.json` | 红灯锁存在（产线实停）但灯色显示绿，"绿灯 + 任务卡异常"矛盾 | 判定顺序：**红灯锁存在 > andon.json light > 默认绿**（红灯锁在 = 产线实停 = 🔴） |
| ② | `worker_alive()` 用 `pgrep -f "opencode"` 全文 cmdline 匹配 | 命中常驻 `opencode web` 服务 pid + shell 包装器，凑够 ≥2 条误判存活 → 僵尸卡漏检 | 改用 `/proc/PID/exe` 可执行文件路径精确匹配，排除 web 服务与 shell 包装器 |
| ③ | 黄灯分支在红灯锁激活期间仍执行 fail+retry 自动复产 | "你停线系统自动复产"，僵尸卡被重新排队 | 黄灯处理块加 `if red_locked(): continue` 守卫；禁止降级灯色、禁止重启节拍倒计时、重复升红加幂等保护 |

## 复盘教训

1. **"停"是明确的人工指令，系统绝不自动复产。** 停工旗 + 红灯锁双保险；红灯锁期间两条守卫（不自动复产、不降级灯色）。
2. **状态判定优先级：红灯锁 > 灯色。** 物理停线才是事实，灯色只是展示。两者矛盾时以锁为准。
3. **进程存活判定必须用 `/proc/PID/exe`。** `pgrep -f` 全文 cmdline 匹配不可靠——常驻服务（opencode web）与 shell 包装器（bash -c）都会误命中。
4. **停工/开工做成正式子命令，不裸 `pkill`。** 裸 kill 无审计、无幂等、无卡片回滚，且 `pkill -f` 会自匹配杀自己的 shell（08-30 教训）。stop-line 是"落旗 + 优雅停 + 卡片回滚 + 停 daemon"的完整链路，可审计。
5. **无外部 watchdog。** crontab/systemd/cron 实测均无外部调度器会拉起 daemon，停工干净（不会被自动复活）。将来若加 watchdog，必须同步加停工旗检查。

## 验证证据（2026-08-30 实测）

- `python3 -m py_compile monitor.py` 通过
- `stop-line --project fallback` 实跑：`ps` 验证 monitor daemon / dispatch_opencode / execute.py / opencode run **全 0**（全停干净）
- 停工旗 `fallback.flag` 已落（含 reason + 时间戳）
- 无 in_progress 卡残留（T-1091 已 done，commit 9907e3f）
- 无红灯锁（此前已 unlock 解除）

## 关联文件

- `scripts/monitor.py` — `_cmd_stop_line` / `_cmd_start_line` / `_ensure_production_running` 停工旗守卫 / `_line_state` 红灯锁优先 / `worker_alive` /proc 判定
- `scripts/worker_control.py` — 阶梯信号停止（SIGINT→SIGTERM→SIGKILL）
- `~/.hermes/.autodev/stop-line/<project>.flag` — 停工旗
- `~/.hermes/.autodev/red_lock.json` — 红灯锁（全局路径，不在项目目录内）
- `references/andon-red-lock-monitor-pitfall.md` — 08-28 红灯锁下监控静默事故
