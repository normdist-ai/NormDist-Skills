# 任务池扩展一致性 — OPT 死循环事故复盘（2026-08-26）

## 事故
OPT-001~003 在 07:41–08:14 间被反复派发（同任务 60min 内 3–6 次）。张老师 08:13 发现："是在测试还是陷入死循环了？监控有没有发现这个问题？"

## 根因链（三环咬合，缺一不死）
1. **写回失败**：`sync_index.py` 所有状态命令硬编码 `tasks/INDEX.md`。OPT 任务在 `optimizations/INDEX.md`，`done/claim/fail` 全部报"任务不存在"→ 状态永远 pending。
2. **误判通过**：`tasks/OPT-002.md` 存在早期误写的残留旧卡（状态 completed）。verify 的 `check_ide_completion` 读到它 → 每轮验证"通过"。
3. **循环成立**：心跳每轮见 pending → 再派发 → verify 又"通过" → 无限循环。工作其实做了（每任务有真实 commit），浪费在重复派发与 token 消耗。

## 类级教训：新增任务清单目录 = 6 处触点同步改造
任何"第二个任务池"（如 optimizations/）必须同步改齐以下触点，缺一处就断链或死循环：

| # | 触点 | 职责 | 改法 |
|---|------|------|------|
| 1 | `dispatch.py _read_pending_tasks` | 读 pending 派发 | 合并两清单；OPT 6列行归一化为 7列 dict（source 字段标记来源） |
| 2 | `sync_index.py` claim/start/done/fail/retry | 状态写回 | `_route_dir(task_id)`：`OPT-` 前缀 → optimizations/，6列格式原地改状态位（状态在第4列，非 tasks 的第3列） |
| 3 | `verify.py` `check_ide_completion` + `_find_task_card` | 验收 | OPT 卡片路由 optimizations/cards/ + repo `.autodev/tasks/`；先清残留旧卡再验 |
| 4 | `monitor.py read_cards` | 监控 | 合并两清单（OPT 状态位=第4列），否则监控对 OPT 失明 |
| 5 | `loop_engine.py _count_pending_tasks` | 阶段推进 | 合并两清单，否则 OPT 任务"踢一脚→idle→踢一脚"二次循环 |
| 6 | `heartbeat_autodev.py count_pending_tasks` + `heartbeat-api.py count_tasks` | 停滞检测/三态决策 | 合并两清单，计数口径必须一致 |

## 死循环防护（已内建，v1.2.25）
`monitor.py check_redispatch`：同任务 60min 滑动窗口内派发 ≥3 次 **且当前状态未完成** → 告警；`--remediate` 时自动标 failed 阻断再派发。

设计要点（每个都是实测踩出来的）：
- **兼容两种日志行**：dispatch `[自决] 分配: T-x → worker` 和 sync_index `T-x claimed by worker at`。只认前者 → 用 sync_index 模拟的测试全漏报。
- **必须交叉校验当前状态**：completed/failed 任务不告警。否则修复后的历史循环会被误报，甚至被 --remediate 误标 failed。
- **挂在卡片体检链路**（`monitor.py card`），心跳 executing 分支已带 `--remediate`，自动生效。`--no-loop-guard` 可关。

## 排查配方
```bash
# 疑似死循环先看三样
grep "任务不存在" ~/.hermes/.autodev/logs/$(date +%F).log | tail    # 写回失败信号（根因直接暴露）
grep "分配:" ~/.hermes/.autodev/logs/$(date +%F).log | awk -F': ' '{print $2}' | awk '{print $1}' | sort | uniq -c | sort -rn | head   # 重复派发计数
python3 scripts/monitor.py card --project X                          # 循环防护体检（含活性交叉校验）
```

## 监控盲区教训
监控进程活着 ≠ 监控有效。本次 monitor 只检测僵尸卡片（worker 死），没有"重复派发"维度；verify 被残留卡骗过每轮报通过——两层防护同时失明。给监控加维度时问一句：这个检测器自己怎么被验证？（本次用真实日志回溯 + 活性模拟 + 防误报三步验证）
