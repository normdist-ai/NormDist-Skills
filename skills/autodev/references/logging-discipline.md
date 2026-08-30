# AutoDev 日志纪律

## 核心原则

**日志是调试开发最重要的工具。** 任务卡片的整个生命周期（创建→派发→执行→完成/失败）每一个关键节点都必须写日志。监控、排查、复盘都靠日志。

日志的核心作用：**实事求是**。出了什么问题，就在那记一笔，不判断对错。

## 日志格式

```
[时间] [级别] [项目名] [环节] 消息
```

级别：`INFO`（正常）/ `WARNING`（异常但可继续）/ `ERROR`（需要关注）

环节：`STEP0`（需求提炼）/ `PLAN`（策划）/ `DO`（执行）/ `CHECK`（检查）/ `ACTION`（改进）/ `HEARTBEAT`（心跳）/ `PUSH`（推送）

日志文件位置：`~/.hermes/.autodev/logs/YYYY-MM-DD.log`

## 任务卡片全生命周期（每个节点都记一笔）

### 1. 创建 | 需求创建（STEP0）

需求创建时形成需求卡片，创建时间记录到日志：
```
[INFO] [项目] [STEP0] 需求 REQ-XXX.md 已创建 (时间=YYYY-MM-DD HH:MM:SS)
```

### 2. 生成 | 需求→任务卡（STEP0）

需求卡片转化为任务卡片时，任务卡片的生成时间写到日志：
```
[INFO] [项目] [STEP0] 需求 文件.md → 任务 T-XXX (时间=YYYY-MM-DD HH:MM:SS)
```
写入时机：`requirements_to_tasks.py` 转化完成时。

### 3. 执行（DO + HEARTBEAT）

任务卡片的执行过程，**三个关键节点必须记日志**：

**a. 开始被执行** — 记一笔
```
[INFO] [项目] [DO] T-XXX claimed by Worker at YYYY-MM-DD HH:MM
[INFO] [项目] [DO] T-XXX → in_progress
[INFO] [项目] [DO] 写 git baseline: ...
```
派发时间戳同时写入 `~/.hermes/.autodev/claims/T-XXX.json`，供健康检测计算持续时长。

**b. 执行过程出了问题** — 记一笔
```
[WARNING] [项目] [HEARTBEAT] 僵尸进程: T-XXX worker=xxx 卡N分钟
[ERROR]  [项目] [DO] T-XXX 派发异常: xxx
[ERROR]  [项目] [CHECK] T-XXX → failed (attempt N)
```

**c. 执行完之后** — 记一笔
```
[INFO] [项目] [CHECK] T-XXX → completed
[INFO] [项目] [CHECK] T-XXX → failed (attempt N)
```

### 4. 异常停顿（HEARTBEAT）

任务停顿/僵尸，记录并处理：
```
[WARNING] [项目] [HEARTBEAT] 僵尸进程: T-XXX worker=xxx 卡N分钟
[INFO]    [项目] [HEARTBEAT] 僵尸任务 T-XXX 已 retry，下次心跳重新派发
```

### 5. 重试（DO）

```
[INFO] [项目] [DO] T-XXX retry → pending (attempt N)
```
写入时机：`sync_index.py retry`。

### 6. 取消（CHECK，可选）

```
[INFO] [项目] [CHECK] T-XXX → cancelled (原因: xxx)
```

## 通过日志判断状态

| 想查什么 | 怎么查 |
|---------|--------|
| 任务 X 现在什么状态 | `grep "T-XXX" ~/.hermes/.autodev/logs/今天.log` |
| 有没有异常 | `grep -E "WARNING\|ERROR" ~/.hermes/.autodev/logs/今天.log` |
| 什么时候派发的 | `grep "claimed" ~/.hermes/.autodev/logs/今天.log` |
| 派发多久了 | `cat ~/.hermes/.autodev/claims/T-XXX.json` → `claimed_at` |
| 有没有僵尸 | `python3 ~/.hermes/skills/normdist/autodev/scripts/task_health.py <项目>` |

## 僵尸进程处理流程

1. **检测**：心跳健康检测发现 `in_progress` 任务 + worker 进程不存活
2. **标记失败**：`sync_index.py fail --reason "僵尸进程(N分钟)"`
3. **自动 retry**：`sync_index.py retry` 回到 pending
4. **下次心跳重新派发**：`heartbeat_autodev.py` 扫描 pending → 后台派发

如果 retry 超过 3 次仍失败，标记为终态 failed，心跳卡片触发"需用户干预"。

## 派发时间戳

`sync_index.py claim` 时写入 `~/.hermes/.autodev/claims/<task_id>.json`：
```json
{"project": "iq-test", "task_id": "T-006", "worker": "pi-agent", "claimed_at": "2026-08-23 20:30:02"}
```

`task_health.py` 优先读 claims.json，其次读任务卡片的"转化时间"/"创建时间"，最后用文件 mtime 兜底。