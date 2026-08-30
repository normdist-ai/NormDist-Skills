# Step 0 — 需求转化为任务卡

## 问题

`record_requirements.py` 把用户消息存为 REQ 卡片（`requirements/`），但 `heartbeat_autodev.py` 在 step0 阶段只检查 `tasks/INDEX.md` 的 pending 任务，完全不检查 `requirements/INDEX.md` 的 pending 需求。

结果：REQ 永远悬空，autodev 停在 idle 原地打转。

## 根因

`count_pending_tasks()` 只读 `tasks/`，没有 `count_pending_requirements()` 读 `requirements/`。

## 修复

`heartbeat_autodev.py` step0 分支改为两个检查 + 自动转换：

```
step0:
  ① 有 pending requirements → requirements_to_tasks.py 自动转任务 → auto_advance → planning
  ② 有 pending tasks → auto_advance → planning
  ③ 都没 → auto_advance → idle
```

## 自动转换脚本

`requirements_to_tasks.py`（normdist 版，已集成到 `heartbeat_autodev.py`）：

1. 扫描 `requirements/INDEX.md`，找状态为 `pending` 的需求
2. 读取每个 REQ 文件内容
3. 生成 T-xxx 任务卡片（含需求原文引用 + 任务模板）
4. 更新 `requirements/INDEX.md` 状态为 `planned`
5. 追加新任务到 `tasks/INDEX.md`

## 触发场景

- 用户在对话中提出新功能或 bug 修复 → `record_requirements.py` 存 REQ
- 心跳 step0 自动检测到 pending REQ → `requirements_to_tasks.py` 转任务 → 自动推进到 planning

## Gotchas

- **双目录陷阱**：`~/.autodev/` 和 `~/.hermes/.autodev/` 是两个独立目录，脚本只认 `HERMES_HOME/.autodev/`。`write_file` 写入 `/home/tony/.autodev/...` 不会同步到脚本实际读的位置
- **Markdown 表格列偏移**：`"| A | B |"` split 后是 `['', 'A', 'B', '']`，首尾各多一个空列。解析时必须 `[1:-1]` 去首尾，否则列偏移导致状态列取错值
