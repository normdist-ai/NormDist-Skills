# Fallback v0.0.1 — 开发复盘经验

> 来源：2026-08-25 fallback 网关开发全流程复盘。
> 3 条共性已同步到 `skill-master/references/patterns.md`（2026-08-25 条目）。

## 共性 1：规则类需求必须含正/反例表

**现象**：T-105 只写了"统一为驼峰方式"，opencode 自行脑补了 camelCase 实现，实际用户要的是 `{Brand}/{原始名}`。

**教训**：规则表述是模糊的，正反例表是精确的。opencode 读规则时只看指令文字，不会反问确认。

**修法**：`references/task-card-template.md` 新增"格式规范（含正反例）"段落。规则类需求必须在任务卡中同时给出：
- ✅ 正确示例表（原始→期望）
- ❌ 反例表（错误做法+原因）

## 共性 2：派发后改规则必须 kill 重派

**现象**：T-106 中途改了 3 次规则（Google→GoogleAI，Mistral→合并），opencode 已把旧卡载入上下文，按旧卡做了 200+ 行，全废。

**教训**：opencode `run` 是单次上下文注入，不监听文件变化。

**修法**：派发后如果发现规则需要调整，先 `process kill` 停掉 IDE，再改卡重派。不要期望 IDE 自动同步。

## 共性 3：改一处查全局（硬编码陷阱）

**现象**：`dispatch.py` 改了 `WORKER_DEFAULT_MODELS` 默认模型为 `hy3-free`，但 `opencode_runner.py` 第 38 行 `__init__` 和第 164 行 `ping()` 仍硬编码 `mimo-v2.5-free`，导致 dispatch 传的 model 被 runner 内部覆盖。

**教训**：改任何默认值/常量，必须 `grep -rn` 全仓库确认无其他硬编码残留。

**修法**：已修 `opencode_runner.py` 两处硬编码为 `hy3-free`。