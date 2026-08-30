# LLM API 网关项目模式

> Fallback (2026-08-25) 验证的架构模式。Python + FastAPI 构建 OpenAI 兼容网关。

## 项目结构

```
{PROJECT}/
├── app/
│   ├── main.py                 # FastAPI 入口（端口 8180）
│   ├── core/
│   │   ├── config.py           # YAML + 环境变量配置
│   │   └── db.py               # SQLAlchemy + SQLite
│   ├── models/                 # 数据库模型（ORM）
│   ├── adapters/               # Provider 协议适配器
│   │   ├── base.py             # BaseAdapter 抽象
│   │   ├── openai.py           # OpenAI 兼容协议
│   │   ├── anthropic.py        # Claude/Anthropic 协议
│   │   └── factory.py          # 适配器工厂
│   ├── router/                 # 智能路由引擎
│   │   └── router.py           # HealthCheck + 多策略 + Failover + Sticky
│   └── api/                    # API 端点
│       ├── health.py           # GET /api/health
│       ├── providers.py        # CRUD Provider
│       ├── models_list.py      # GET /v1/models
│       └── gateway.py          # POST /v1/chat/completions
├── static/                     # SPA 前端（FastAPI 单端口挂载）
│   └── index.html
├── fallback.yaml               # 配置文件
├── .env.example
├── pyproject.toml
└── README.md
```

## 核心设计决策

### 1. OpenAI 兼容端点不套 /api 前缀

```python
# main.py
v1_router = APIRouter(prefix="/v1")
app.include_router(v1_router)              # /v1/...
admin_router = APIRouter()
app.include_router(admin_router, prefix="/api")  # /api/...
```

### 2. 单端口 SPA 挂载

```python
STATIC_DIR = Path(__file__).parent.parent / settings.frontend.static_dir

@app.get("/{full_path:path}", include_in_schema=False)
async def spa_catch_all(full_path: str):
    if full_path.startswith(("api/", "docs", "openapi.json", "redoc")):
        return JSONResponse({"error": "Not Found"}, status_code=404)
    file_path = STATIC_DIR / full_path
    if file_path.is_dir():
        return FileResponse(file_path / "index.html")
    if file_path.exists():
        return FileResponse(file_path)
    return FileResponse(STATIC_DIR / "index.html")
```

### 3. 适配器模式 — 每个 Provider 协议一个 Adapter

- `BaseAdapter` 定义 `chat_completions / stream_completions / list_models / health_check`
- `OpenAIAdapter` 实现 OpenAI 兼容协议（通用，覆盖 80% provider）
- `AnthropicAdapter` 实现 Claude Messages 协议（消息格式不同：system 分离、content block）
- `Factory` 按 `provider_type` 字符串创建适配器

### 4. 智能路由引擎

```python
router = Router({
    "strategy": "smart",           # fastest | weighted | smart
    "max_failover": 5,             # 失败切换上限
    "sticky_ttl": 1800,            # 粘性会话（秒）
    "health_interval": 60,         # 健康检查间隔
})
router.add_endpoint(adapter, model, weight=3)
result = await router.route(request, session_id="user-1")
```

三种策略：
- **fastest** — 按延迟排序
- **weighted** — 按权重排序，同权重看延迟
- **smart** — 综合评分：延迟(40%) + 成功率(30%) + 权重(30%)

### 5. 配置管理

```python
# fallback.yaml + 环境变量覆盖
settings = Settings.from_yaml("fallback.yaml")
# 环境变量优先级 > YAML 文件
```

## 快速启动模板

```bash
python3 -m uvicorn app.main:app --host 0.0.0.0 --port 8180 --log-level info
```

## 集成测试方法

```python
import asyncio, os
from app.adapters.openai import OpenAIAdapter
from app.adapters.base import ChatRequest

async def test():
    adapter = OpenAIAdapter({
        "name": "provider-name",
        "type": "openai-compatible",
        "base_url": "http://host:port",
        "api_key": os.environ["PROVIDER_KEY"],
    })
    # 健康检查
    metrics = await adapter.health_check()
    # 聊天
    resp = await adapter.chat_completions(ChatRequest(
        model="MODEL_ID",
        messages=[{"role": "user", "content": "test"}],
    ))
    print(resp.choices[0]["message"]["content"])

asyncio.run(test())
```

## 常见坑

| 坑 | 表现 | 解决 |
|----|------|------|
| OpenAI 端点 404 | 客户端请求 `/v1/...` 但服务端在 `/api/v1/...` | 不套 `/api` 前缀 |
| CORS 403 | 跨域请求被拦截 | 配置 CORS middleware |
| SQLite 多线程 | `database is locked` | 用 `StaticPool` + `check_same_thread=False` |
| Adapter stream 类型不匹配 | Pyright 报错 | BaseAdapter 声明返回 `AsyncGenerator` |
| uvicorn 找不到模块 | `ModuleNotFoundError` | 从项目根目录启动，确保 `app/__init__.py` 存在 |
| catch-all 吃掉 API 路由 | `GET /api/health` 返回 index.html | catch-all 必须排除 `api/` 开头 |