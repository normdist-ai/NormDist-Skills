# LLM Gateway Architecture — Fallback 网关设计参考

## 架构概览

Fallback 是一个 LLM API 网关（Python/FastAPI），聚合多个上游供应商到统一的 OpenAI 兼容接口。

```
客户端 → Fallback :3003/v1/chat/completions
           ↓
    智能路由（fastest/weighted/smart）
           ↓
    适配器层（OpenAI/Anthropic/...）
           ↓
    多 key 轮转 → 上游供应商
```

## 参考项目（已下载到 /home/tony/projects/）

| 项目 | 路径 | 技术栈 | Provider 架构 | Provider 数 |
|------|------|--------|------------|-----------|
| **new-api** | `projects/new-api-source/` | Go, Gin, GORM | `relay/channel/{provider}/` 每 provider 一个**目录** | 40+ |
| **freellmapi** | `projects/freellmapi-source/` | TypeScript (Elysia) | `server/src/providers/{provider}.ts` 每 provider 一个**文件** | 20+ |

### new-api 架构

```
relay/channel/
├── openai/           # OpenAI
├── claude/           # Anthropic
├── gemini/           # Google
├── deepseek/         # DeepSeek
├── moonshot/         # Kimi
├── zhipu/            # GLM
├── baidu/            # 文心
├── ali/              # 通义
├── minimax/          # MiniMax
├── siliconflow/      # 硅基
├── xunfei/           # 讯飞
└── ...               # 共 40+
```

统一入口：`relay/channel/adapter.go` 分发。

### freellmapi 架构

```
server/src/providers/
├── base.ts           # 抽象基类
├── openai-compat.ts  # OpenAI 兼容通用适配器
├── google.ts         # Gemini（专用）
├── anthropic.ts      # Claude（专用）
├── modelscope.ts     # ModelScope（专用）
├── zhipu.ts          # GLM（专用）
├── cloudflare.ts
├── cohere.ts
├── aihorde.ts
├── pollinations.ts
└── index.ts          # 统一分发入口
```

**特点**：20+ 内置平台，每平台独立 `register()`，`resolveProvider()` 根据 platform 名分发。

## Fallback 设计决策

### 凭证管理：按凭证（secret）为单位

- 用户输入的最小单位：`base_url + api_key`
- 系统**自动识别**供应商（正则匹配 base_url → 供应商名）
- 同一供应商多条凭证自动归类（比如 sensenova 有 2 个 key = 2 条凭证）
- **不要**让用户选下拉菜单或手动分组

### 供应商识别（detect_supplier）

```python
SUPPLIER_PATTERNS = [
    (r"token\.sensenova\.cn", "sensenova"),
    (r"api-inference\.modelscope\.cn", "modelscope"),
    (r"api\.z\.ai|bigmodel\.cn", "zhipu"),
    (r"api\.moonshot\.cn|api\.kimi\.com", "kimi"),
    (r"api\.minimax", "minimax"),
    (r"generativelanguage\.googleapis\.com", "google"),
    (r"api\.anthropic\.com", "anthropic"),
    (r"api\.openai\.com", "openai"),
    (r"api\.deepseek\.com", "deepseek"),
    (r"dashscope\.aliyuncs\.com", "qwen"),
    (r"openrouter\.ai", "openrouter"),
    (r"siliconflow\.cn", "siliconflow"),
    (r"10\.28\.9\.6:3000", "new-api"),
    (r"10\.28\.9\.6:3001", "freellmapi"),
]
```

### 多 key 轮转

```yaml
credentials:
  - base_url: "https://token.sensenova.cn/v1"
    api_key: "sk-xxx"     # sensenova key #1
    model: "sensenova-6.8-flash-lite"
    weight: 100
  - base_url: "https://token.sensenova.cn/v1"
    api_key: "sk-yyy"     # sensenova key #2
    model: "sensenova-6.8-flash-lite"
    weight: 100
```

- 每次请求 `_current_key()` 轮询取 key
- 请求失败时 `_rotate_key()` 自动切换下一个 key
- health_check 遍历所有 key，任一可用则标记 available

### 适配器架构

| 类型 | 实现 | 路由 |
|------|------|------|
| `openai-compatible` | `OpenAIAdapter` — 通用，支持所有 OpenAI 兼容 API | 主流 |
| `anthropic` | `AnthropicAdapter` — Claude Messages API | 专用 |
| 未来：`google` / `kimi` / `zhipu` | 各自独立适配器（参考 freellmapi 专用 provider） | 专用 |

**原则**：每家供应商独立适配器，即使都是 OpenAI 兼容协议，也要独立（base_url 不同、图标不同、未来可能有特殊逻辑）。

### fallback.yaml 配置结构

```yaml
credentials:
  - base_url: "..."
    api_key: "..."      # 必填
    name: "..."         # 可选：自定义名称（为空则自动识别）
    model: "..."        # 可选：默认模型
    weight: 100         # 可选：路由权重（默认 100）
```

## 已知上游（当前已接入）

| 供应商 | base_url | 状态 | 备注 |
|--------|----------|------|------|
| new-api | `http://10.28.9.6:3000` | 本地代理 | OpenAI 兼容，27 models |
| freellmapi | `http://10.28.9.6:3001` | 本地代理 | 203 models，20+ 上游 |
| sensenova | `https://token.sensenova.cn/v1` | 云 API | key_env=SENSENOVA_API_KEY_1 |
| modelscope | `https://api-inference.modelscope.cn/v1` | 云 API | key_env=MODELSCOPE_API_KEY |

## 关键代码路径

- `app/core/config.py` — `CredentialConfig` + `detect_supplier()`
- `app/adapters/base.py` — `BaseAdapter`（含多 key 轮转 `_current_key`/`_rotate_key`）
- `app/adapters/openai.py` — `OpenAIAdapter`（chat/stream/health_check 遍历所有 key）
- `app/adapters/factory.py` — `_ADAPTER_REGISTRY` 路由分发
- `app/core/router_manager.py` — 从 credentials 加载，注入 weight/supplier
- `app/router/router.py` — smart 路由（fastest/weighted/smart）