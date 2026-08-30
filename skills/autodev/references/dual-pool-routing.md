# 双任务池路由与防护 — OPT 死循环复盘（2026-08-26）

> 引入 optimizations/ 第二任务池时因"半吊子改造"（读的地方合并了、写的地方没合并）引发死循环的完整复盘。
> **任何新增触碰任务状态的脚本，先过本文清单再动手。**

## 1. 双池 Schema

| 池 | 路径 | 列结构 | 状态列取法 |
|----|------|--------|-----------|
| 任务池 | `projects/{p}/tasks/INDEX.md` | 7列：ID/标题/状态/复杂度/Worker/阶段/尝试 | `strip("|").split("|")` → parts[2]；`split("|")` → cols[3] |
| 优化池 | `projects/{p}/optimizations/INDEX.md` | 6列：OPT ID/标题/类别/状态/优先级/创建时间 | `strip("|").split("|")` → parts[3]；`split("|")` → cols[4] |

**坑**：两种 split 方式状态列下标不同。每个脚本必须固定一种解析方式并按对应 schema 取列，换解析方式=换下标。

卡片文件位置也不同：
- `T-`/`RQA-`：`projects/{p}/tasks/{id}.md`（+ repo `.autodev/tasks/{id}.md` 软链）
- `OPT-`：`projects/{p}/optimizations/cards/{id}.md`（+ repo `.autodev/tasks/{id}.md`）

**同 ID 双卡残留 = verify 误判根源**。tasks/ 下不得残留 OPT-*.md（早期误写会带着 completed 状态骗过验证）。

## 2. 路由铁律 + 触碰点清单

任何读写任务状态的代码必须按 ID 前缀路由：`OPT-` → optimizations/，其余 → tasks/。

| 脚本 | 触碰点 | 落地版本 |
|------|--------|---------|
| sync_index.py | `_route_dir()` + `_opt_claim`/`_opt_update_status`（claim/start/done/fail/retry 全部走） | 1.2.24 |
| dispatch.py | `_read_pending_tasks` 合并双池（按各自列结构解析状态位） | 1.2.22 |
| verify.py | `check_ide_completion` 卡片路径 + `_find_task_card`（OPT 加 optimizations/cards/ 候选） | 1.2.24 |
| monitor.py | `read_cards` 合并（OPT 状态列=cols[3]，worker 占位 '-'） | 1.2.24 |
| loop_engine.py | `_count_pending_tasks` 合并（status_idx：tasks=3，optimizations=4） | 1.2.26 |
| heartbeat_autodev.py | `count_pending_tasks` 合并 | 1.2.22 |
| heartbeat-api.py | `count_tasks` 合并 | 1.2.22 |

新增脚本的两条硬要求：
1. **幂等去重**：建卡前查同名标题（已存在且未 failed → 跳过）；RQA 按 REQ-ID 映射去重
2. **双 schema 自测**：同一行分别用两种解析方式验证状态列取对，再上线

## 3. 死循环复盘（07:30–08:14，66 条 ERROR 日志）

根因链（每步有日志证据）：
1. dispatch 完成 → `sync_index.py done` → `任务不存在: OPT-002`（写回失败，INDEX 状态永远 pending）
2. 永远 pending → 心跳下轮再派发
3. verify 读到 `tasks/OPT-002.md` 残留旧卡（状态 completed）→ 误判"通过"
4. 循环成立：OPT-002/003 各重复派发 5+ 次

修复分三层：
- **根修**：双池路由（上表）
- **数据清理**：删 tasks/ 残留 OPT 卡 + `worker_manager.py release` 释放卡死 worker
- **防护**：`monitor.check_redispatch` — 同任务 60min 滑动窗口内派发 ≥3 次 **且** 当前状态 ∈ {pending, claimed, in_progress} → 告警；`--remediate` 时自动标 failed 阻断再派发。**交叉校验当前状态防误报**（completed 的历史循环不告警、不纠偏）

派发日志两种格式都要匹配（检测器只认一种会漏）：
- dispatch：`[自决] 分配: T-x → worker`
- sync_index：`T-x claimed by worker at 2026-08-26 08:21`

## 4. 回归基线关卡（"功能不变"的唯一证明）

Fowler 重构前提：**改动前测试全绿 + 改动后仍全绿**，行为不变才可证明。红基线下做优化 = 无安全网走钢丝（失败分不清新伤旧伤）。

事故：fallback venv 在 pyproject 声明了 pytest-asyncio/pycryptodome 但未安装 → 1/124 失败 → OPT 验收歧义。补装后 124/124，后续 RQA 审查任务自然增长到 144（审查任务会补测试，测试资产自增长）。

规则：
- `verify.check_regression_baseline`（第 5 重验证）：**PM 独立复跑全量测试**（四眼原则——IDE 自填的测试报告不能当唯一验收人）
- OPT-/RQA- 任务自动启用；`--regression` 可强制任意任务
- IDE 测试命令必须 `.venv/bin/python -m pytest`（系统 python 缺依赖 → asyncio 测试假失败，已写入 dispatch-instruction-template.md）

## 5. 监控组职责（PMP 监控过程对齐）

监控对象 = 任务卡片 + 运行日志 + 派发进程，四层机制：

| 层 | 机制 | 说明 |
|----|------|------|
| 卡片 | `check_cards` + 僵尸纠偏 | in_progress 但 worker 进程已死 → fail+retry |
| 死循环 | `check_redispatch` | 见第 3 节 |
| 日志 | `scan_log_anomalies` | 5 类：派发异常P1/假执行P1/写回断链P2/worker泄漏P2/重试耗尽P2；P1 → healthy=False |
| 实时 | `cmd_run` 轮询循环 | 派发期间 P1 异常增量即刻告警（补"dispatch 内部重试期无人看"盲区） |

教训：凌晨假执行时段（00:11–00:19）MONITOR 零记录——监控只在派发启动时快照一次不够，**执行期必须持续轮询**。日志链本身是完整的（问题全在日志里躺着），缺的是从日志里看问题的眼睛。
