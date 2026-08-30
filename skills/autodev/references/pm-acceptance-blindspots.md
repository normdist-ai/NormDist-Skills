# IDE 报完成 ≠ 真完成 — PM 验收盲区实录（2026-08-26 fallback 项目）

## 三连案例（同一根因的三层暴露）

| 任务 | IDE 报告 | PM 实测 | 漏在哪 |
|------|---------|--------|--------|
| T-1006 | verify 通过（7 passed） | 线上 3003 仍是旧行为 | 服务没重启，新代码没加载 |
| T-1007 | verify 通过（25 passed） | endpoints 表 0 行、YAML 明文 key 还在 | 发现逻辑挂在创建/启用钩子，存量 provider 没触发；YAML 退役 gated 未走到 |
| T-1008 | verify 通过 | Zhipu toggle 仍 500：`UNIQUE constraint failed: endpoints.model_id` | 迁移加了 `(provider_id, model_id)` 联合唯一但没拆旧全局 `UNIQUE(model_id)`，两约束并存 |

**模式**：verify.py 四重确认（卡片+Worker+git产物+测试报告）全部围绕"仓库里的代码"。
线上服务跑的是"重启前加载的旧代码 + 真实 DB 数据 + 真实上游网络"，三层都会让仓库绿灯失效。

## PM 验收标准动作（代码类任务收尾必做）

1. **重启服务**：`systemctl --user restart fallback && sleep 3`（慢启动：DB 迁移+路由重建需数秒，立刻 curl 会拿到 000/连接拒绝——等 3-5s 再测，勿误判服务挂了）
2. **curl 实测线上行为**，不是看测试报告：
   ```bash
   curl -s -X POST http://10.28.9.61:3003/api/providers/2/toggle -o /dev/null -w "%{http_code}\n"
   ```
3. **查 schema 落地**（迁移类任务）：
   ```bash
   python3 -c "import sqlite3; print(sqlite3.connect('fallback.db').execute(\"SELECT sql FROM sqlite_master WHERE name='endpoints'\").fetchone()[0])"
   ```
4. **报错定位**：`journalctl --user -u fallback -n 40 --no-pager | grep -B3 -A12 "IntegrityError\|Traceback"`

## SQLite 迁移陷阱（T-1008 教训）

- SQLite **不能 `ALTER TABLE DROP CONSTRAINT`**——改唯一约束必须：建新表（目标 schema）→ 搬数据 → 原子改名
- IDE 常犯：只加新约束（`CONSTRAINT uq_x UNIQUE(a,b)`），忘拆旧列级 `UNIQUE(col)`——两者并存，新迁移看似生效，旧行为照旧
- **验证 SQL**：`SELECT sql FROM sqlite_master WHERE name='<table>'` 必须逐字检查，确认旧约束已消失、只剩目标约束
- 迁移必须幂等（已是目标 schema 时跳过）+ 保留存量行数

## 业务常理优先（张老师 13:40/13:42 指出）

- **同名模型跨供应商共存是常态**：ModelScope 暴露 `ZhipuAI/GLM-5.2`，Zhipu 官方也返回 GLM 系列——schema 设计必须允许，路由用 `Provider/Model` 命名空间消歧
- **同一供应商多 key 是常态**：用户在同供应商买两个套餐 → 两把 key + 相同 base_url。freellmapi 的成熟设计：独立 `api_keys` 表（platform 多行 + label 区分套餐 + 每 key 独立 status/enabled/base_url），`models.key_id` 指定模型用哪把 key，`UNIQUE(platform, model_id, endpoint_scope)` 复合唯一
- **借鉴现成实现前先取实证**：`docker exec <容器> sh -c 'cat 迁移JS'` / 拷 DB 到本地 `sqlite3` 查 schema——不要凭印象设计
