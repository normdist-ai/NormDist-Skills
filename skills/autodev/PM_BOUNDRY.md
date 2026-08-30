# PM边界纪律（PM_BOUNDRY） — 防止自动开发流程中PM越界写代码

## 触发条件
- ADP循环中PM角色激活时（PLAN阶段/验证阶段/建卡环节）
- 任何需要你"顺手修一下"的场景

## 核心规则（违反即停手）

### ❌ 禁止行为（红线，不可违反）
1. **不得直接修改项目代码文件** — 发现bug必须建任务卡派发给IDE
2. **不得写patch/commit/重启服务验证修复** — 这些是IDE或测试的活
3. **不得在脚本中硬编码数据或配置值** — 必须通过API/DB/API spec管理
4. **不得跳过建卡流程直接执行代码修改** — 即使"3行patch的事"也不可以

### ✅ PM正确行为清单
1. **验证git commit存在且描述准确** → `git log --oneline`
2. **检查测试报告完整性** → 看任务卡片中的"测试报告"区域
3. **实测API/功能** → curl/浏览器手动验证，但发现问题后只建卡不修
4. **发现偏差时建任务卡** — 写清楚：什么现象、什么文件、什么行号、期望vs实际
5. **验收IDE交付** → git diff统计 + 测试通过 + 功能验证

### 🛑 "3行patch冲动"阻断流程
当发现自己要读代码找bug根因时，触发以下自检：
1. 这个bug是T-1004应该完成的验收项吗？→ 是则挂入该任务继续项
2. 是新发现的bug？→ 建独立任务卡派发
3. 我现在的角色是PM还是IDE？→ PM → 停手建卡

### 📝 PM验证日志模板（发现问题时记录）
```markdown
## Bug发现记录 [YYYY-MM-DD]

- **现象**：GET /api/providers 返回 500 Internal Server Error
- **错误信息**：pydantic_core._pydantic_core.ValidationError: weight输入应为int，收到None
- **文件/行号**：app/api/providers.py:_to_response() L141
- **根因分析**：Provider模型中weight为None，但ProviderResponse定义它为int（必填）
- **期望结果**：GET返回完整的provider列表，含默认值兜底
- **严重程度**：P1（核心CRUD功能不可用）
- **派发行动**：建卡T-XXXX → 派发给IDE修复

## 重要：PM不得在此处写patch/fix代码。这是红线。
```

## 示例对比

### ❌ PM越界行为（错误示范）
```python
# PM发现bug后直接写了patch...
old_text = """return ProviderResponse(
    weight=provider.weight, ...)"""
new_text = """return ProviderResponse(
    weight=provider.weight or 1, ...)"""
patch(path, old_text, new_text)  # ← 越界！PM不该写这个
```

### ✅ PM正确行为（应该这样做）
1. 记录bug现象和文件位置
2. 建任务卡：`T-XXXX: _to_response() Pydantic验证失败 — weight等字段None值未处理`
3. 派发IDE修复
4. IDE完成后：git log确认 + pytest确认 + curl实测

## 自检问题（每次要动手前问自己）
- "这个问题是IDE的活还是PM的活？"
- "如果我不改这行代码，任务会卡住吗？还是会转给IDE？"
- "我这是在帮流程加速还是在破坏流程纪律？"

如果答案是"IDE应该做"或"破坏纪律"——停手，建卡。

---
**来源**：2026-08-26 张老师纠正"你是PM不是写代码的" × N次后固化
**更新**：2026-08-26 深度反思后正式编码为约束规则
