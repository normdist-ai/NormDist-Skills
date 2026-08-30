# 精益映射与安灯（Andon）处置闭环设计

> 版本: 1.0 | 日期: 2026-08-26 | 作者: PM（小美）
> 背景: 张老师用精益管理语言定义 AutoDev 产能模型（单工人串行/多工人并行/一人多机），并提出 andon.py（安灯）。本文固化概念映射、处置链设计与当晚 RCA 教训。

## 一、精益概念 → AutoDev 机制映射（张老师 2026-08-26 讲授）

| 精益概念 | AutoDev 机制 | 备注 |
|---------|-------------|------|
| 单件流 One-Piece Flow | capacity=1 的 Worker 串行取件 | 单 Worker 任务天然串行 |
| 产线宽度（多工人并行） | 多 Worker 各占 slot 并行 | T-T9PA/T-T9PB 验证 |
| 一人多机（Shojinka） | capacity>1：IDE 派发后自跑，Worker 只是 slot 账本 | 合法并行；不是让一个"人"同时思考两件事（上下文切换 = muda） |
| 安灯 Andon | andon.py：拉灯 → 班长处置 | monitor=发现（亮灯），andon=处置 |
| 班长（Team Leader） | andon.py 分诊→处置→复检→升级 | |
| 单件流的阻塞头 | capacity=1 时唯一 slot 被卡 → 全队列堵死 | 安灯存在的理由：卡住立即处置，不带病运行 |
| 单一事实源 | 状态只允许一个写者 | 见"多写者风险" |

沟通方式：张老师提管理概念（精益/PMP），PM 负责映射为工程实现并拿证据说话，不空对空。

## 二、安灯三灯语义与处置链

```
andon.py check --project X   # 心跳 executing 阶段标准入口
  ① 体检（monitor --remediate：fail+retry）
  ② 处置（释放被僵尸任务占用的 worker slot ← monitor 不管的缺口）
  ③ 复检（monitor card 再体检，异常是否清零）
  ④ 定灯：🟢 正常 / 🟡 已自愈 / 🔴 处置后仍异常 → 升 L3 飞书（notify）
```

- 事件账本：`projects/{p}/andon.json`（保留最近 50 条），`status`/`history` 子命令可查
- 退出码：0=绿 1=黄 2=红（heartbeat_autodev.py 按此分派日志级别）

## 三、2026-08-26 RCA：五处断点（僵尸 67 分钟无人救）

1. `sync_index.py` fail/retry/done 三处 `_read_task_detail` 死行 → NameError 崩溃 → fail 写完 INDEX 后 retry 没跑、worker 没释放，之后每轮心跳只反复亮灯
2. heartbeat-api.py 只认 rc=0 → monitor 体检不健康时 rc=1，JSON 被整体丢弃，安灯信号全丢
3. 心跳裸调 monitor（纠偏存在但缺 slot 释放环节）→ 统一为 andon 单入口
4. dispatch.py 失败日志只写 rc 不写 output → rc=1 无原因是排查盲区（已补 output[:300]）
5. 死循环计数无时效校验 → 安灯自伤（见下节）

## 四、哨兵自污染（安灯自伤）——自愈系统通用 pitfall

**现象**: andon fail→retry 产生的**自愈重派**被 `check_redispatch` 计为第 N 次循环 → 活任务刚派出 5 秒被误标 failed（T-T9C2 实战踩坑）。

**根因**: 死循环判定只看「窗口内派发次数 ≥3 且状态未完成」，无时效校验——自愈动作本身污染自己的哨兵。

**修复**: `monitor.py check_redispatch` 加时效条件——**最后一次派发距今 ≥ stale_min（10min）且仍未完成**才判死循环。

**通用规则**: 任何"检测→自动处置"闭环，处置动作产生的事件必须与原生事件可区分（打标记或时效隔离），否则自愈会触发自己的检测器。

## 五、多写者状态风险（kanban.py 结论，2026-08-26）

张老师提议 kanban.py 管控任务。PM 结论：**管控职责已全覆盖**（sync_index=状态机、dispatch --pool=拉动派发、monitor=监控、andon=异常处置），第五个写状态的模块只会放大冲突面——当晚 bug 一半来自 workers.json / INDEX.md 被多方写。真实缺口是可视化：四列看板 + 停留时长（aging）+ 瓶颈提示。

**原则**: 新视图一律**只读渲染**（如未来 kanban.py view），零状态写入；同一状态的写入必须单一写者。（看板视图方案待张老师拍板，未实施。）

## 六、共享脚本防死行纪律

- IDE 改共享脚本后**必跑** `python3 -m pyflakes *.py`：NameError 是运行时错误，`py_compile` 检不出未定义名——当晚死行全部漏网
- 错误路径（fail/retry/done）必须实测一次，不能只测 happy path——死行全藏在错误路径上
- 卡片 .md 的执行状态与 INDEX.md 状态列可能分叉（IDE 只写卡片未回 INDEX）：PM 验收以产物为准（独立运行产物/复跑 pytest），确认后手动 `sync_index done`，勿盲目重派
- `.py` 后缀的 Node 脚本会炸全库 py_compile 扫描（freellmapi_decrypt_keys.py→.js 教训）
