# 命名双层规范与 /v1/models 合并边界（2026-08-28 张老师需求澄清）

> 本文件是 `supplier-channel-model-clarification.md` 的 2026-08-28 增补（该文件定义供应商/频道/模型三元概念）。

## 命名双层规范（11:32 口述）

- **上游请求**：fallback 向上游供应商 API 请求数据时，**必须用上游供应商模型清单中的原始名称**（original_id，不规范化）——否则可能请求不到数据（404）
- **下游提供**：fallback 对外提供 API 时，模型名称**规范化**——与 HuggingFace / ModelScope 官方组织发布的模型名一致
- 双层映射：规范化名（对外 /v1/models）↔ original_id（对上游路由），路由层发请求始终用 original_id

## 官方命名探测方法（实测可用）

```bash
# HF 原站在本机网络不可达时用 hf-mirror
curl -s "https://hf-mirror.com/api/models?author=zai-org&search=GLM-5&limit=20"
# 返回 zai-org/GLM-5.2 / GLM-5.3-Flash / GLM-4.5-Air —— 官方全大写 GLM
```

实测结论：ZhipuAI 官方 org（zai-org）发布 `GLM-5.2`（大写）；下游列表里的 `glm-5.2` 小写条目是错的，需映射为官方名。

## /v1/models 合并边界（只合并两类）

1. **同一供应商内大小写冲突**：`ZhipuAI/GLM-5.2` vs `ZhipuAI/glm-5.2` → 统一为官方大小写
2. **渠道归一化后完全同 ID 撞车**：如 `Qwen/Qwen-Image-Edit` 双条（original_id 为 `MusePublic/Qwen-Image-Edit` 与 `Qwen/Qwen-Image-Edit`，归一化后同 ID）→ 合并一条，suppliers/original_id 聚合

**其余不合并**：跨供应商同名模型 = 两个不同频道，/v1/models 保留两条（11:29 澄清）。

## 大小写冲突检测脚本思路

拉取 /v1/models 后按 `id.lower()` 分组，`len(group)>1` 即冲突组。本轮实测发现 2 组：`GLM-5.2/glm-5.2`、`Qwen-Image-Edit` 双条。

## 相关需求落点（2026-08-28）

| 需求 | 任务卡 |
|------|--------|
| 官方名映射表 `data/official_names.json` + 双层命名 | T-1056（fallback 项目） |
| /v1/models 按供应商名排序，Fallback 特例最前 | T-1055 |
| 静态缓存 + 12 项触发失效矩阵（每日定时/手动/provider 增删改/启停/model 启停/channel 启停增删改/key 变更/健康翻转/链路增删改/启动预热/强制刷新 API） | T-1055 |
| 网页文案「渠道管理」→「频道管理」（约 11 处） | 并入 T-1051 后续 |
