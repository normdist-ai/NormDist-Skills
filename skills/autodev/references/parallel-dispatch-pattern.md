# 并行多 Worker 派发模式（张老师 2026-08-27 00:13/00:18 定方向）

> 产线宽度模型：多个 IDE Worker 同时干活 = 产线加宽；PM 在 IDE 干活时备卡 = 不让产线等料。

## PM 职责转变（从串行等待 → 主动备料）

| 旧模式 | 新模式 |
|--------|--------|
| 建一张卡 → 派发 → 等完成 → 验收 → 下一张 | IDE 干活期间持续拆卡备料，pending 队列永远满 |
| 大任务一张 L 卡跑到底 | 大任务拆成 S/M 小卡（单卡 5-15min），不确定性和执行时间双降 |
| 担心 IDE 忙不忙 | 只监控：谁一停（前卡完成）立即补位下一卡 |

**张老师原话（00:18）**："你其实不用担忧 IDE 会有多么忙碌，你关键是要监控他们，他们只要一停下来，就是前面一个任务完成了，立马让他们去完成下一个任务，尽可能把大任务分解成小任务。一个复杂的任务，往往执行的时间长，而且不确定性也会比较高。"

## 标准作战流程

```
1. `dispatch.py --project X --pool`         # 看池子：谁忙谁闲
2. 拆卡：对照 requirements/specs/*.md 缺口，拆成 S/M 小卡批量 add
3. 派发：execute.py auto 守候自动补位；或手动 --task-id X（不带 --worker，自动选负载最低）
4. IDE 干活时：PM 继续对照需求拆下一批卡（不让队列空）
5. 交付通知到 → 验收（git log + pytest + 任务卡勾选）→ 确认补位
```

## ⚠️ 并行陷阱与纪律

### 1. 双通道派发竞争（正常，不是 bug）
execute.py auto 模式与手动 dispatch 可能同时抢同一任务。症状：`[自决] Worker 非 idle: opencode status=busy`——这是**防重复机制正确工作**，不要重试，先 `--pool` 确认状态。

### 2. 同仓并行的 git 纪律（写进任务卡）
两个 IDE 同改一个仓库时，任务卡必须写明文件域隔离：
- 卡内注明"只改 frontend/"或"只改 app/+migrations/+tests/"
- **严禁 `git add -A` / `git add .`**——只 add 本任务明确改动的文件
- commit 前先 `git log --oneline -1` 确认没把别人的文件带进来

### 3. payload.project 空串陷阱（PR #202 根因，2026-08-27）
**症状**：IDE 在跑但 `~/.hermes/.autodev/activity/` 目录空——dispatcher 心跳守卫 `if project and task_id` 全跳过，监控全盲。
**根因**：dispatch.py 构建 payload 时读 `task.get("project")`，但 `_read_pending_tasks()` 产出的 task dict 根本没有 project 键 → 恒为空串。
**修复**：`task.get("project") or worker.get("current_project", "")`（`_set_worker_busy` 在派发前已把 current_project 写对）。
**排查特征**：activity/ 目录空 + 任务 in_progress = 立刻查 payload JSON 的 project 字段。

### 4. 建卡前查重（T-1017 教训，2026-08-27）
建任务卡前**必须**查 `requirements/REQUIREMENTS.md` 总览表的"关联任务"列——需求可能早已被之前的 T 卡完成。T-1017（响应式适配）就是重复卡：REQ-20260826-001 关联的 T-1001 早已 completed，pi-agent 白跑 5 分钟做校验补齐。代价小但流程必须堵：**add 之前 grep 一下需求 ID 和标题关键词**。

### 5. 超时映射（v1.3.4 后语义）
任务级超时统一 1800s（`AUTODEV_IDLE_TIMEOUT` 可调），只防 IDE 自身死锁；"卡死"判定交给活跃度探针（diff + 心跳 + session parts 三信号，见 `activity-monitoring.md`）。IDE 跑 30 分钟+但有产出/心跳 = 正常大任务，不干预。
