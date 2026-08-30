# 事件驱动缓存失效规则与 PDCA-Check 实弹验收（2026-08-29 T-1072）

> 张老师规格（09:09/09:10/09:18 三轮补充形成）：**凡是可能导致模型列表更新的情况，都要更新缓存**。
> 项目：fallback。落地卡：T-1072（29e0b6a，21 测试过）。实弹缺口：事件③匹配器漏检 → T-1075。

## 1. 四类触发事件（张老师定，2026-08-29 09:09）

| # | 触发事件 | 动作 |
|---|---|---|
| 1 | 供应商 增/删/改/禁/启 | 失效模型列表缓存 |
| 2 | 模型(端点) 增/删/改/禁/启 | 失效模型列表缓存 |
| 3 | 请求报错=模型ID不存在 | **先刷新该供应商列表**（剔除死链）→ 再失效全局缓存 |
| 4 | 每日定时刷新成功 | 失效两缓存（兜底） |

**频道列表一并更新**（09:10 补充）：四类事件同时失效频道列表缓存（providers 聚合，即 /api/health providers 与前端渠道管理页数据源），不能只刷模型列表不刷频道。

**sensenova 场景**（张老师给的验收样例）：9月1日请求 sensenova 6.7 失效报错 → 自动刷新 sensenova 供应商列表 → 死链剔除 → 全局缓存重建（新列表不含失效模型）。

## 2. PDCA-Check（张老师 09:18）：缓存更新后自检

每次缓存重建落盘后（无论哪类事件触发）立即执行一致性检查：
- 对比：缓存内模型总数（data 数组长度） vs 实时可用模型数（DB 启用端点聚合）
- 一致 → INFO 一行（`[Models] Cache check passed: cached=73, expected=73`）
- 不一致 → WARNING（带两数差异）+ 拒用该缓存 + 触发一次重建（上限 1 次防循环）+ 仍不一致持续 WARNING 进心跳卡
- 结果写缓存文件元字段 `_check: {checked_at, cached, expected, match}` 供前端/日志中心展示

**实弹验证（T-1072 重启后）**：`curl /v1/models` → 74 模型 + `_check: {'cached': 73, 'expected': 73, 'match': True}` + 日志双写 ✅。

## 3. 加固项（同卡落地）

- mtime 新鲜度：缓存 mtime 早于最近一次成功刷新时间戳 → 过期
- 合理性下限：真实上游模型数 < 阈值（可配，默认 20）→ 无效 + WARNING
- 重建重试上限 1 次（防失效循环）

## 4. 实弹缺口（T-1075 建卡）：事件③匹配器漏检真实格式

T-1072 单元测试 21 个全过，但**实弹零触发**（grep `Model-not-found handled` 日志计数=0）：

```
请求 sensenova/nonexistent-model-xyz
→ llama.cpp 上游返回 HTTP 400: "model 'X' not found"
→ gateway.py L172-173 确实调了 _notify_model_not_found
→ 但 _is_model_not_found_error 判 False：
   匹配表只有 unknown model / no such model / model does not exist / model_not_found
   真实格式 "model 'X' not found" 一个都不命中
```

OpenAI 的 `The model \`gpt-x\` does not exist or you do not have access`（反引号隔开短语）同样命中不了。

**修复方向**：放宽为共现正则（如 `model.{0,40}(not found|does not exist|unknown|no such)` 或 `"not found" in t and "model" in t`），保留原短语作快速路径；单测补两组真实格式样例。

## 5. 可迁移教训

1. **单元测试 mock 的错误格式 ≠ 上游真实格式**——错误文本匹配类逻辑，验收必须拿真实上游（本例 llama.cpp 400 body）实弹打一发，grep 服务端日志确认触发链闭合。这是"全功能测试脚本"（T-1073）存在的核心价值。
2. **验收"接线在"三步法**：grep 调用点 → 看调用链完整 → 实弹触发后 grep 日志确认动作发生。只做前两步会漏掉匹配器这层静默失败。
3. **事件驱动缓存失效要"事件清单+数据联动"双完整**：只列事件不失效频道列表，或只失效列表不刷供应商，用户视角都是"没生效"。
