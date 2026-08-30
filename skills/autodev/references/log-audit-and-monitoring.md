# 日志链审计 + 监控组日志监控职责（2026-08-26 张老师 08:25 意见落地）

> 张老师设计观：系统参照 PMP 分「执行组 + 监控组」，监控对象=任务卡片为中心 + **日志（执行记录）**。
> 本篇记录日志链审计方法、发现的异常分类、monitor 补齐的日志监控职责。

## 1. 日志链完整性审计方法

**环节标记统计**（判断链路断没断）：
```bash
grep -oE "\[(INIT|STEP0|PLAN|DO|CHECK|ACTION|PUSH|OPTIMIZE|HEARTBEAT|MONITOR|DECISION|LOG-ANALYSIS)\]" ~/.hermes/.autodev/logs/<日期>.log | sort | uniq -c | sort -rn
```
健康基线（fallback 2026-08-26 实测 1368 条）：CHECK/DO 数百级、HEARTBEAT/PLAN 数十级、MONITOR/INIT 个十级。某环节为 0 = 该环节没写日志或没执行。

**ERROR 聚类**（从日志挖问题）：
```bash
grep "\[ERROR\]" <日志> | sed 's/.*\] //' | sort | uniq -c | sort -rn | head -12
```

## 2. 异常分类字典（scan_log_anomalies 的 5 类）

| 类型 | 日志关键词 | 优先级 | 含义/建议 |
|---|---|---|---|
| dispatch_exception | 派发异常 | P1 | 派发链路异常（执行器/代码缺陷），重试大概率无效 |
| fake_execution | git 无变更 | P1 | 假执行：任务标完成但无代码产出 |
| state_writeback_broken | 任务不存在 | P2 | 状态写回断链：清单与执行不同步 |
| worker_stuck_busy | 仍为 busy | P2 | Worker slot 泄漏 |
| verify_exhausted | 已达最大重试次数 | P2 | 重试耗尽转终态 failed |

## 3. monitor.py 日志监控挂载点（两个）

1. **`cmd_card` 体检**：`scan_log_anomalies(project)` 结果并入报告 `log_anomalies`；**P1 存在 → healthy=False**（不只看卡片僵尸）
2. **`cmd_run` 轮询循环**：dispatch 执行期间每轮（DEFAULT_POLL_INTERVAL）扫最近 100 行，**P1 异常增量实时告警**（`log_anomaly` action 输出）——补「dispatch 内部重试期 MONITOR 零记录」盲区（2026-08-26 00:11-00:19 T-999 假执行 8 分钟无人看的事故根因）

## 4. 实测挖出的历史问题（审计样例）

- **9 次 `派发异常: name '_run_dispatcher' is not defined`**：三层派发重构期函数引用早于定义。教训：**派发异常应阻断重试**（异常≠任务失败，重试烧配额无效），当时照样 verify→fail→retry 烧了 3 轮
- **23 次 git 无变更**：全部来自上述异常期的假执行，verify 忠实抓到（验证体系工作正常的证据）
- **66 次「任务不存在: OPT-xxx」**：写回断链全程留痕（v1.2.24 修复）
- **19 次 worker 卡 busy**：dispatch 异常退出不释放 slot → `worker_manager.py release <proj> <task> <worker>`（三参数，缺一报错）

## 5. 环境一致性坑：系统 python vs venv

IDE 用系统 `python3 -m pytest` 跑 asyncio 测试假失败（系统缺 pytest-asyncio；项目 venv 内 144 全过）。修复：
- 系统补装：`python3 -m pip install --break-system-packages pytest-asyncio`（Ubuntu PEP 668 管制，--break-system-packages 属正常操作，张老师已授权自装）
- 派发模板已固化：**Python 项目测试必须 `.venv/bin/python -m pytest`**，禁裸 python3（双保险）
- 判别方法：同套测试 venv 全过、系统 python 挂 → 环境问题不是代码问题，查依赖不查逻辑

## 6. 审计报告三问模板（张老师原话框架）

1. **日志链完整吗？** 环节标记统计，找 0 值环节
2. **日志里能挖出什么问题？** ERROR 聚类 + 5 类异常字典对照
3. **监控有没有从卡片+日志发现问题并及时纠偏？** 检查：卡片僵尸检测 / 死循环防护（check_redispatch）/ 日志 P1 实时告警 三层都有没有挂
