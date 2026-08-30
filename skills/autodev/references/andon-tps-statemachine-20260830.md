# 安灯 TPS 状态机（2026-08-30 定稿）

张老师 11:50 定调 + TPS Andon 参考资料校正后的完整设计。代码入口：`monitor.py`（状态机+唤醒+pull）、`andon.py`（处置闭环，复用 `andon_write`）。

## 张老师原始规则（语义基准）

1. 绿灯、黄灯 → 发消息给张老师
2. 红灯 → 发消息给张老师**和**小美
3. 小美收到红灯后：立即暂停全部生产任务，集中处理，测试通过后恢复生产
4. 安灯正常是绿色；拉动 1 次变黄色；一个节拍内不能处理 → 红色，整线停产
5. 黄灯、红灯状态下再次拉动安灯 → 恢复绿色

## 状态机

```
🟢 ──拉灯(daemon自动/人工pull)──▶ 🟡  产线不停，通知张老师，起 TAKT_TIME_SEC=300s 倒计时
🟡 ──节拍内自愈(全绿轮)──▶ 🟢      daemon 自动复位，事件记 mttr_sec
🟡 ──超节拍未愈──▶ 🔴             停线+互锁+RCA+通知张老师+唤醒小美
🟢/🟡 ──P1级红灯检查项──▶ 🔴       直接红（不经黄灯节拍）
🔴 ──修复+测试通过→pull──▶ 🟢      清red_lock+清唤醒标记+复产+通知
🟡/🔴 ──再拉绳(pull)──▶ 🟢         TPS 复位语义
```

唯一状态源：`~/.hermes/.autodev/projects/<proj>/andon.json`；唯一写入口：`monitor.andon_write()`（升黄记 `pulled_at`，绿/红时结算 `mttr_sec`）。

## 唤醒小美（`_wake_agent`）

- 命令：`hermes chat -q "<5步处置指令>" --yolo --max-turns 40`，`subprocess.Popen` + `start_new_session=True` 异步脱管，stdout/stderr DEVNULL
- `HERMES_BIN = /home/tony/.local/bin/hermes`（daemon 环境无 `~/.local/bin`，必须绝对路径）
- 防重入：`.autodev/.andon-wake/<proj>.run` 标记；存在且 age < `WAKE_AGENT_TIMEOUT=3600` 跳过；超时视为处置卡死允许重派
- 指令五步：①确认停线无残留 ②读 red_lock/andon/任务卡做根因分析修复 ③跑回归测试 ④`monitor.py pull --project X` 复位复产 ⑤notify.py 飞书汇报。铁律：不得跳过测试直接复位；改产线代码走 IDE（PM 分工）
- 已实证可用：12:08 唤醒的会话 20260830_120818_d3b979 真实启动并开始读现场（state.db 可审计其动作）

## 命令

- `monitor.py pull --project X --reason "..."`：绿→拉黄呼叫；黄→确认解决回绿；红→复位绿+清锁+清唤醒标记+`_ensure_production_running` 复产+通知
- 节拍可调：`TAKT_TIME_SEC`（monitor.py 模块常量，暂 300s，张老师未最终确认）

## 踩坑（本次实测发现）

1. **旧格式黄灯永不升红**：升级迁移来的黄灯无 `pulled_at` → `_yellow_elapsed()` 恒 0 → 永不超节拍。修复：daemon 黄灯分支发现缺 `pulled_at` 时补记（节拍从当下起算）。
2. **`hermes chat -q` 不支持 `@file` 语法**——指令文本直接作参数传入，文件只留审计副本。
3. **andon.py `_finish` 曾直写 andon.json 绕过状态机**（不记 pulled_at/MTTR）——已改为 `from monitor import andon_write` 复用，ImportError 时退回直写保底。
4. 多轮 patch 大函数时常量容易被误删（`WAKE_AGENT_TIMEOUT` 定义被连删一次）——常量集中放模块顶部，改完 `py_compile` + 单测跑函数引用路径。

## 实测证据

- 单测 T1-T6 全过：拉绳→黄+pulled_at；`_yellow_elapsed` 回拨 400s 判超时；黄未超时再拉=回绿+MTTR 结算；红→pull 复位；events 账本链完整；唤醒防重入跳过。
- 真实闭环（非模拟）：fallback 黄灯 12:03:10 起 → 306s 超节拍 → 12:08:16 升红：kill dispatch×2+opencode、落互锁、RCA、飞书安灯、唤醒处置代理全链触发。
