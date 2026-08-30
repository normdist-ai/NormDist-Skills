# 心跳报告任务完成度计算说明

## 问题背景
在心跳报告中，经常可以看到类似“84项任务中有83项已经完成，还有1项未完成”的统计信息。本文档解释了此统计信息的计算逻辑及其意义。

## 计算逻辑
此统计由 `scripts/heartbeat-api.py` 中的 `count_tasks` 函数计算得出：

### 总任务数 (Total)
- **定义**: 所有任务卡片数量（包括 completed、failed、pending、claimed 状态）
- **来源**: `tasks/INDEX.md` + `optimizations/INDEX.md`
- **计算方式**: 每个符合任务格式的行（不包括标题和分割线）计为1项

### 待派发任务数 (Pending)
- **定义**: 状态为 `pending` 或 `claimed` 的任务数量
- **说明**: 这些任务需要被调度给 IDE 执行
- **计算方式**: 同总任务数的遍历过程中，检查状态字段是否为 "pending" 或 "claimed"

### 已完成任务数 (Completed)
- **定义**: 在心跳报告的语境中，此数值指的是 `总任务数 - 待派发任务数`
- **包含内容**: 这包括所有状态为 `completed` 和 `failed` 的任务
- **原因**: 失败任务虽然未成功完成，但也不需要重新调度（需要人工介入或其他处理流程）

## 示例计算
若 `count_tasks` 函数返回值为 `(pending=1, total=84)`，则心跳报告将显示：
```
84项任务中有83项已经完成，还有1项未完成
```

其中：
- 84 = 总任务数
- 83 = 已完成任务数 (总任务数 - 待派发任务数 = 84 - 1)
- 1 = 待派发任务数

## 重要说明
> 注意: 此处的"已完成"指非待派发状态的任务，包含实际成功完成的任务以及已失败但不需要重新调度的任务。
> 真正成功完成的任务数量需进一步检查各任务卡片的具体状态（仅统计状态为 `completed` 的任务）。

## 实际应用
此计算逻辑用于心跳报告中，帮助快速了解项目整体任务完成情况，尤其在以下场景中非常有用：
- 快速评估项目推进状态
- 识别是否有任务需要调度（pending/claimed任务）
- 监控任务卡片流转情况

## 相关文件
- `scripts/heartbeat-api.py` - 包含 `count_tasks` 函数的实现
- `/home/tony/.hermes/.autodev/projects/fallback/tasks/INDEX.md` - 主任务清单
- `/home/tony/.hermes/.autodev/projects/fallback/optimizations/INDEX.md` - 优化任务清单