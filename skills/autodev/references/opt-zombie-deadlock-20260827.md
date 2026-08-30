# OPT 僵尸状态死锁（2026-08-27 RCA）

## 问题

fallback 项目 3 个 OPT 任务（OPT-005 服务频繁重启 46 次 / OPT-006 ValidationError / OPT-007 5xx 错误率 4/170）卡在 `optimizations/INDEX.md` 的 `in_progress` 状态，但无 worker 实际执行，心跳从 2026-08-26 11:32 到 08-27 06:24 持续空跑 ~19 小时，安灯始终 🟢，fallback 进度停在 67/70。

## 症状-根因对应

| 症状 | 根因 |
|------|------|
| 心跳报告 "待完成 3" | `count_tasks` 把 `in_progress` 计入 pending |
| 安灯 🟢，无告警 | `heartbeat-api._get_active_task` 只读 `tasks/INDEX.md`，OPT 不在 tasks 目录里 |
| 派发池 pending=0 | `dispatch.py._read_pending_tasks` 只处理 OPT 的 `status=="pending"` 行 |
| 状态不一致 | INDEX.md 写 `in_progress`，卡片文件 `OPT-005.md` 写 `pending`，`log_analysis.py` 创建时无统一写入 |

## 四合一死锁链

```
log_analysis create → OPT INDEX: in_progress
  ├─ (①) dispatch.py._read_pending_tasks 只读 status=="pending"
  │     → 派发器看不到 OPT-005/006/007
  ├─ (②) heartbeat-api._get_active_task 只读 tasks/INDEX.md
  │     → 安灯看不到 OPT（误报 🟢）
  ├─ (③) count_tasks 把 in_progress 计为 pending
  │     → loop_engine.auto-advance: "executing 阶段仍有 3 个未完成，跳过推进"
  │     → return → 下轮心跳重复
  └─ (④) sync_index 无 kill/remove/cleanup 命令
        → 僵尸 OPT 永不清理
```

## 修复方案（4 处，均需 IDE 执行，PM 只建卡）

| # | 文件 | 改动 |
|---|------|------|
| 1 | `scripts/dispatch.py` 的 `_read_pending_tasks` | OPT 处理逻辑：把 `in_progress` 超 N 分钟（建议 60min）无 worker 的自动降级为 `pending` 或纳入派发；保持 `status=="pending"` 的原有行为 |
| 2 | `scripts/heartbeat-api.py` 的 `_get_active_task` | 在现有 `tasks/INDEX.md` 读取后追加扫描 `optimizations/INDEX.md` 中 `in_progress` 的 OPT 行，返回第一个作为 active task |
| 3 | `scripts/sync_index.py` | 新增 `kill` 或 `cleanup` 子命令，接受 `--project X --id OPT-xxx --reason`，把僵尸 OPT 从 `in_progress` 强制回 `pending` 或标记为 `failed` |
| 4 | `scripts/log_analysis.py` 的 `create` | 创建 OPT 卡片和 INDEX 行时，状态字段统一写 `pending`（由派发器 `execute.py` 在派发时写 `in_progress`），保持两处一致 |

## 应急处理（本次会话可执行，不等 IDE）

```bash
# 将 OPT-005/006/007 从 in_progress 改回 pending，让派发器能看见
# 修改 ~/.hermes/.autodev/projects/fallback/optimizations/INDEX.md
# | OPT-005 ... | in_progress | → | OPT-005 ... | pending |
```

## 后续动作

1. 立即应急（改 INDEX.md 状态）→ 心跳这轮能正常派发
2. 建任务卡 `T-1025` 派 IDE 修 4 处根因（dispatch.py / heartbeat-api.py / sync_index.py / log_analysis.py）
3. 修完后补 `verify` + `push.py --optimize`