# fallback 模型服务拓扑（2026-08-30 诊断定稿）

张老师定调：接下来一段时间只调试 auto 模型（:3001 freellmapi 的 auto / :3003 产线的 Fallback/Auto），其他不调试。本图是诊断起点，省去重复摸底。

## 三服务对照

| 端口 | 项目 | 技术栈 | 源码位置 | 角色 |
|------|------|--------|----------|------|
| 10.28.9.6:3000 | new-api | — | — | 中转（Qwen/Qwen3.8-27B 等） |
| 10.28.9.6:3001 | freellmapi | TypeScript | `/home/tony/projects/freellmapi-source`（server/src/lib/fallback-loop.ts） | 参考实现；`auto`=路由选最优、`fusion`=MoA panel+judge |
| 本机:3003 | **fallback（AutoDev 产线项目）** | Python/FastAPI | `/home/tony/projects/fallback`（app/core/model_groups.py 等） | 我们开发的对象，照抄 freellmapi |

- 502 报文 `All N routed attempt(s) failed ... retry time budget 45s exceeded` 出自 freellmapi `fallback-loop.ts:681/795`，:3003 Python 版无此串
- `engine is not available temporarily`（500）= sensenova 上游故障，与本项目无关
- key 在 `~/.hermes/.env`：`FREELLMAPI_KEY`（:3001）、`NEW_API_KEY`（:3000）；:3003 用 fal- 前缀 key（fallback.yaml security 段）
- SSH `tony@10.28.9.6` 公钥被拒（Permission denied publickey）——排查 :3001/:3000 服务端需走别的通道

## Hermes 回退链（config.yaml，08-30 快照）

deepseek-v4-flash(custom:sensenova) → sensenova-6.8-flash-lite → **auto(custom:FreeLLMAPI-1 → :3001)** → Qwen/Qwen3.8-27B(new-api) → glm-5.2(bigmodel) → fusion(FreeLLMAPI-1)

- deepseek 常态 429（两日 64 次）→ 频繁落 sensenova-6.8（81 次）→ 再挂落 auto（11 次）
- :3001 auto 实测通（路由到 agnes-2.5-flash，流式正常）；历史 24 次 InternalServerError 全是 freellmapi 上游集体故障窗口

## 🔴 OPEN BUG：:3003 Fallback/Auto 可用但特别慢（张老师 11:47 立案）

- 复现：`curl :3003/v1/chat/completions -d '{"model":"auto",...}'` 90s 超时零字节（11:38 两次）
- 现场链：`route_group_request` → Auto 组无显式成员 → `_get_fallback_members` 动态兜底枚举 **2520 models**（日志 `Dynamic fallback: 2520 models`）→ `route_auto` 顺序尝试（`FALLBACK_MAX_RETRIES=20` 上限）
- 疑点：T-1066 已做枚举缓存（延迟 12-16s→秒级），为何路由仍挂；2520 候选的排序是否用到 model_scores 打标
- 证据库：`fallback.db` 的 `request_logs` 表（attempt 级 latency/status/error_class，T-1081 建）；`logs/fallback.log`（336MB，查尾部勿全读）
- 相关已完成卡：T-1071（请求驱动打标+限额学习）、T-1066（枚举缓存）、T-1082（错误分类 14 类，failed）
- 注意：请求日志显示 03:39 有 auto 两 attempt 成功（sensenova-6.7-flash-lite，第2次 8.2s）——慢是概率性还是必然，需连续压测分辨
