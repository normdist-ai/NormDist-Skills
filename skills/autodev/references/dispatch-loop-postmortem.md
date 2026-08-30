# 派发死循环根因复盘（2026-08-26 OPT-001~003 事故）

## 事故现象
OPT 任务在 tasks/INDEX.md 与 optimizations/INDEX.md 分池后，被反复派发（60min 内同任务派发 5+ 次），每轮 IDE 都真实执行并 commit，但 PM 侧状态永远 pending → 无限循环。张老师通过重复的状态报告发现。

## 根因链（三环缺一不成循环）
1. **写回断链**：`sync_index.py` 所有状态写回硬编码 `tasks/INDEX.md`。OPT 任务在 `optimizations/INDEX.md`，`done/claim/fail` 报「任务不存在」→ 状态永远 pending。
2. **误判放行**：`verify.py check_ide_completion` 读到 `tasks/OPT-002.md` 残留旧卡（早期误写、状态 completed）→ 验证「通过」。
3. **循环成立**：心跳看到 pending → 再派发 → IDE 真干活 → 写不回 → verify 误判通过 → 下一轮。

## 修复（v1.2.24-1.2.26）
- `sync_index.py`：`_route_dir()` 按任务 ID 前缀路由（`OPT-` → optimizations/，6 列格式原地改状态位）；claim/start/done/fail 全适配。
- `verify.py`：卡片路径路由（OPT → `optimizations/cards/`）；`_find_task_card` 同步。
- **双清单合并**：凡是消费任务清单的脚本，一律合并 `tasks/` + `optimizations/`：
  - `dispatch.py _read_pending_tasks`（派发可达性）
  - `monitor.py read_cards`（监控视野）
  - `loop_engine.py _count_pending_tasks`（阶段推进）
  - `heartbeat-api.py count_tasks`（心跳决策）
  - `heartbeat_autodev.py count_pending_tasks`（踢一脚判定）
  - 漏任何一处 → 新断链（loop_engine 漏改导致「踢一脚→idle→踢一脚」二次循环，v1.2.26 补）。
- 清残留旧卡（误判源）+ 释放卡死的 worker。

## 循环防护（监控组职责，v1.2.25）
`monitor.py check_redispatch`：同任务 60min 滑动窗口内派发 ≥3 次**且当前状态未完成** → 告警；`--remediate` 自动标 failed 阻断再派发。
- 兼容双日志格式：dispatch「`分配: T-x → worker`」+ sync_index「`T-x claimed by worker`」（只认前者会漏检！）
- 交叉校验当前状态：completed 的历史循环不告警（防误报误纠偏）。
- 挂载点：`cmd_card` 体检默认开启（`--no-loop-guard` 关）。

## 验证方法（三重）
1. 真实日志回溯：检测器应命中历史死循环任务。
2. 活性模拟：造 pending 任务连 claim/retry 3 次 → 必命中。
3. 防误报：completed 任务不告警。

## 类级教训（Checklist）
**新增任务类型（新前缀/新池目录）时，必须同步改 6 处清单消费方 + sync_index 路由 + verify 卡片路径。** 建议在 SKILL.md 搜索「双清单」确认全改完再收工。事故的共同模式：**写状态的人、读状态的人、监控状态的人看的是三份不同的数据**——任何状态机改造前先问：谁写、谁读、谁监？
