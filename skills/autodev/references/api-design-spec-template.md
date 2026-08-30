# API 设计规范（强制前置）

## 原则

1. **先设计再开发** — 任何包含 HTTP 接口的项目，必须先在项目根目录创建 `api-spec.md` 后再写代码
2. **标准优先** — 能用 OpenAI/行业标准的接口，绝不造新接口；所有扩展字段作为可选附加字段加在标准响应体内，不建独立端点
3. **一次设计，全局校验** — 每个新增端点在实现前必须经过 `api-spec.md` 审核

## API 设计 checklist

每次新建项目时，按以下顺序执行：

### Step 1: 接口清单规划（写进 api-spec.md）

对每个接口填写：

| 字段 | 说明 |
|------|------|
| **端点** | HTTP 方法 + 路径（例：`GET /v1/models`） |
| **用途** | 一句话描述这个接口解决什么问题 |
| **来源** | OpenAI 标准？行业标准？项目特需？ |
| **替代方案** | 有没有其他接口已经覆盖了这个需求？ |
| **冗余检查** | 是否和已列端点重复？说明不重复的理由 |

### Step 2: 冗余自检（关键！）

新增端点前必须回答：

```
□ 这个接口在 OpenAI 兼容 API 规范中存在吗？（查 https://platform.openai.com/docs/api-reference）
□ 如果不存在，为什么行业里没有这个接口？
□ 已有的接口是否能通过加一个可选字段来解决同样的需求？
□ 如果不新建端点就无法满足，理由是什么？
```

**如果前两个问题的答案是"存在"/"不知道"，且第三个问题是"能"，则禁止新建端点。**

### Step 3: 标准接口对照表

参考 OpenAI 兼容 API 的标准端点（必须实现的 baseline）：

| 标准端点 | 说明 | Fallback 状态 |
|----------|------|--------------|
| `GET /v1/models` | 模型列表 | ✅ 标准，带可选 `groups` 扩展字段 |
| `POST /v1/chat/completions` | 对话 | 根据项目需要 |
| `POST /v1/completions` | 补全 | 根据项目需要 |
| `POST /v1/embeddings` | 嵌入 | 根据项目需要 |

**注意：** Fallback 已经带 `groups` 字段了，`/v1/models/grouped` 是冗余的——`/v1/models` 已包含全部信息。

### Step 4: 实现后校验

代码写完后，对照 api-spec.md 逐项检查：

- [ ] 所有已实现的端点都在 api-spec.md 中定义了
- [ ] 没有实现未在 api-spec.md 中定义的端点
- [ ] 所有扩展字段都在标准响应体内（不以新端点形式暴露）
- [ ] 端点命名符合 RESTful 惯例

## Fallback 教训

| 错误 | 原因 | 修复 |
|------|------|------|
| 创建了 `/v1/models/grouped` | 开发时直接写代码，没有先规划 API 文档；误以为"分组列表"需要独立接口 | 删除该端点；`/v1/models` 已带 `groups` 字段 |
| 没有冗余检查流程 | 加接口时无视了已有接口的功能重叠 | 引入上述 checklist |

## 使用方式

新建 API 项目时：

```bash
# 1. 先创建规划文件（用此模板）
cp ~/.hermes/skills/normdist/autodev/references/api-design-spec-template.md <project>/api-spec.md

# 2. 填写接口清单，完成冗余检查

# 3. 开始开发

# 4. 实现完成后对照 checklist 验收
```

---
*创建时间：2026-08-28 | 版本：1.0.0 | 来源：Fallback /v1/models/grouped 教训复盘*
