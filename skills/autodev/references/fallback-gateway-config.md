# Fallback Gateway 配置要点（2026-08-25）

## base_url 自适应模式（已落地）

`BaseAdapter.__init__` 处理 base_url：
- 带 `/v1` 结尾的（如 `https://token.sensenova.cn/v1`）→ 不变
- 不带 `/v1` 的（如 `http://10.28.9.6:3000`）→ 自动追加 `/v1`

**路径标准化**：adapter 内路径用 `/models`、`/chat/completions`（不含 `/v1/` 前缀）

> **关键防坑**：`base_url=/v1` + `_get("/v1/models")` = 双重 `/v1/v1/models` → 404。base_url 归一化后路径不要再带 `/v1`。

## 配置结构：凭证列表

`fallback.yaml` 用 `credentials` 列表（非 `providers`），每条 = base_url + api_key + name + model + weight：
- 支持 `api_keys: [list]`（多 key 轮转）和 `api_key: str`（单 key，自动转 list）
- `CredentialConfig.__post_init__` 自动根据 base_url 正则识别 `supplier` 字段
- 老字段 `providers` 仍兼容（向后兼容）

`BaseAdapter` 中 key 处理：
```python
if "api_keys" in config and isinstance(config["api_keys"], list):
    self.api_keys = [k for k in config["api_keys"] if k]
elif config.get("api_key"):
    self.api_keys = [config["api_key"]]
```

**多 key 轮转**：`chat_completions` 遍历所有 key，失败自动切下一个，全部失败才抛异常。`health_check` 任一成功即可用。

## key 完整性

- **key 必须写入完整字符串，不能是截断的**（`sk-Ifu...Q22K` 只有 21 字符，会导致 401）
- `fallback.yaml` 中 key 值要和 `.env` 一致
- 提交前用 Python 校验 key 长度

## `/v1/models` 聚合（2026-08-25）

`app/api/models_list.py` 的 `GET /v1/models` 从**所有可用 adapter 的 `list_models()`** 并发聚合：

```python
async def list_models():
    all_models: dict[str, dict] = {}
    for ep, result in zip(endpoints, await asyncio.gather(...)):
        supplier = ep.adapter.supplier or ep.adapter.name
        for model_id in result:
            all_models[model_id] = {"owner": owner, "suppliers": [supplier]}
```

**返回格式：**
- `id`：模型名
- `owned_by`：owner（`owner/name` 格式取 `owner`，否则用 supplier 名）
- `suppliers`：标注哪些供应商提供（多供应商提供同一模型时全部列出）

**去重逻辑**：同模型名出现多次只保留一条，`suppliers` 累加不同供应商。

## 当前供应商

| 供应商 | base_url | key 源 | 模型数 | 状态 |
|--------|----------|--------|--------|------|
| new-api | http://10.28.9.6:3000 | NEW_API_KEY | 27 | ✅ |
| freellmapi | http://10.28.9.6:3001 | FREELLMAPI_KEY | 203 | ✅ |
| sensenova | https://token.sensenova.cn/v1 | SENSENOVA_API_KEY_1 | 6 | ✅ |
| modelscope | https://api-inference.modelscope.cn/v1 | MODELSCOPE_API_KEY | 46 | ✅ |
| **去重后** | | | **270** | |

## 多 Key / 多供应商架构（2026-08-26 实证，T-1009 进行中）

**业务常理（张老师指出）**：同一供应商买两个套餐 → 两把 key + 相同 base_url；同名模型跨供应商共存是常态。

**freellmapi 成熟设计（实证来源：`/tmp/freeapi.db` schema + 容器源码）**：

```sql
-- key 与供应商解耦：一 platform 多行 key，label 区分套餐
CREATE TABLE api_keys (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  platform TEXT NOT NULL,           -- 对应 fallback 的 provider_id FK
  label TEXT NOT NULL DEFAULT '',   -- 套餐名，如 "套餐A/套餐B"
  encrypted_key TEXT NOT NULL,      -- AES-256-GCM 密文
  iv TEXT NOT NULL, auth_tag TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'unknown',  -- 每 key 独立健康
  enabled INTEGER NOT NULL DEFAULT 1,      -- 每 key 独立启停
  base_url TEXT,                    -- key 级 base_url 覆盖（可选）
  last_checked_at TEXT, last_health_error TEXT,
  model_scope_json TEXT             -- key 级模型范围（可选）
);
-- 同名模型跨平台共存：复合唯一键（禁止全局 UNIQUE(model_id)！）
-- models: UNIQUE(platform, model_id, endpoint_scope)，models.key_id → api_keys.id
```

**实测多平台同名模型**：agnes-2.0-flash ×2（agnes,nara）、codestral-latest ×3（llm7,mistral,navy）。

**fallback 已落地的等价实现**：endpoints 表 `UNIQUE(provider_id, model_id)`（T-1010 完成迁移）；`/v1/models` 同名聚合带 `suppliers` 数组（如 `ZhipuAI/glm-5.2: ['sensenova','zhipu']`），路由用 `Provider/Model` 命名空间消歧。

**YAML 明文凭证退役**：`retire_yaml_plaintext_keys()` gated 逻辑——仅当 DB 存在同名+已启用+有 endpoints 的 provider 才删对应 YAML 明文 key。触发点：provider 创建/toggle/更新时自动执行。

## Codex 禁用

- `config.json` 中 codex 加 `"enabled": false`
- `workers.json` 中 codex 设 `"status": "disabled"`

---

## 品牌自动分组（2026-08-25）

`GET /v1/models` 返回 `data[]`（扁平列表）+ `groups[]`（品牌分组），`data` 按品牌排序。

**分组逻辑**：`_detect_brand()` 用 `BRAND_KEYWORDS` 按模型 ID 关键词匹配，命中第一个品牌即归类。

```python
BRAND_KEYWORDS = [
    ("OpenAI", ["gpt-", "o3-", "o1-", "o4-"]),
    ("Google", ["gemini", "gemma"]),
    ("DeepSeek", ["deepseek"]),
    ("Meta/Llama", ["llama", "meta-llama"]),
    ("Nvidia", ["nemotron"]),
    ("Mistral", ["mistral", "codestral", "ministral", "magistral"]),
    ("Qwen", ["qwen", "qwen/"]),
    ("SenseNova", ["sensenova"]),
    ("ZhipuAI", ["zhipuai", "glm-"]),
    ("Others", []),
]
```

**返回格式**：
```json
{
  "object": "list",
  "data": [{"id":"...","brand":"OpenAI","suppliers":["freellmapi"]}],
  "total": 270,
  "groups": [{"brand":"OpenAI","icon":"🤖","count":23,"models":[...]}]
}
```

**关键**：第三方客户端只读 `data[]`，忽略 `groups[]`，所以 `data` 也按品牌排序以保证视觉分组效果。

**前端**：`static/index.html` 单页模型浏览器，读 `groups[]` 按品牌分组展示，支持搜索/折叠/复制。