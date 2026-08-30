# free-llm-api 的 Auto / Fusion 算法与请求驱动健康机制

> 用途：设计 fallback 网关的 Auto 路由与健康判定时，作为外部权威参照。
> 来源：`/home/tony/projects/freellmapi-source` 源码阅读（2026-08-29）。
> 核心文件：`server/src/lib/fallback-loop.ts`(1249 行)、`services/ratelimit.ts`(1435 行)、`services/router.ts`(2173 行)、`services/health.ts`(423 行)、`lib/error-classify.ts`(607 行)、`lib/served-model.ts`(82 行)。

---

## 1. 两个概念的精确对应

| 概念 | 本质 | 执行方式 | fallback 现状 |
|------|------|----------|---------------|
| **Auto 模型** | 链（chain），一环套一环 | 一个不行下一个顶上，串行 | `route_auto()`：逐成员串行 `_call_model`，失败进下一个 ✅ |
| **Fusion 模型** | 组（group），一组同时工作 | 并行调用全部成员并聚合 | `route_fusion()`：`asyncio.gather` 并行 + 拼接内容 ✅ |

两个函数的逻辑本身都对。**真正的错位是归属**：fallback 的 DB 里 `model_groups` 表存了一条 `name=Auto, type='auto'`，把**链路**当成了**组**。链路不该出现在模型组表里。

---

## 2. 健康判定：主信号是请求结果（这是张老师要的模型）

freellmapi 的主干**就是请求驱动**——不是"定时探测为主"。

| 机制 | 源码位置 | 行为 |
|------|----------|------|
| 请求成功 → 标健康 | `health.ts:204 markKeyHealthyFromRequest()` | `UPDATE api_keys SET status='healthy'`，并清 `failureCount` |
| 失败累计 → bench 模型 | `fallback-loop.ts:85 noteModelFailure()` | **15 分钟滑动窗口内 ≥3 次失败** → 该模型在**所有能路由到它的 key 上** bench 10 分钟 |
| 请求成功 → 清失败窗口 | `fallback-loop.ts:111 clearModelFailure()` | 一次成功就清窗口，恢复的模型不会被旧 streak 误判 |
| 跨 key 累计 | 同上 | 窗口跨 key 计数——只 bench 最后失败的那个 key 会漏掉同一模型的兄弟 key |

**为什么跨 key 很重要**：只 bench 恰好失败的那个 key，会让同一模型的其它 key 继续被选中直到各自触发自己的 streak。bench 要覆盖所有路由到该模型的 key。

### 关键参数（可直接抄）

```
MODEL_FAILURE_WINDOW_MS    = 15 * 60 * 1000   // 滑动窗口
MODEL_FAILURE_THRESHOLD    = 3                // 窗口内失败次数
MODEL_FAILURE_COOLDOWN_MS  = 10 * 60 * 1000   // bench 时长
FALLBACK_MAX_RETRIES       = 20               // failover 跳数上限
```

### bench 的可逆性契约

- 成功请求清失败窗口（`clearModelFailure`）
- 成功请求清 cooldown 命中计数（`recordRequest → clearCooldownHits`）
- **理由**：一次被服务掉就证明"此刻配额没耗尽"，下一次失败应重新爬阶梯，而不是继承最多 24h 的陈旧阶梯步骤。

### bench 不可缩短原则

`noteModelFailure` 里：如果该 key 已有 cooldown 且 `expiresAtMs >= benchUntil`，**跳过**——绝不缩短。理由：供应商明确给的恢复时间（authoritative）比启发式猜测更知道实情，覆盖它会丢掉 provenance。

---

## 3. 它其实也有定时探测——但收敛得极好

这是容易误读的地方：freellmapi **不是纯按需**。`services/health.ts` 有 scheduled pass，但约束极严。

| 约束 | 值 | 目的 |
|------|-----|------|
| 探测周期 | ~5 分钟 | — |
| 抖动 | ±20%（4-6 分钟） | 防止多实例同相位同步打同一供应商 |
| 近期跳过 | `RECENT_CHECK_SKIP_MS = 3.5 min` | 刚答过的问题不再问 |
| 同供应商间隔 | `MIN_SPACING_MS`（可配） | 防连发 |
| 整轮预算 | `HEALTH_PASS_TIME_BUDGET_MS = interval/2` | 大 fleet 也要在周期内跑完 |
| 并发 | `HEALTH_CHECK_CONCURRENCY`（可配） | — |
| 探测目标 | **凭证有效性** | 不是模型列表 |

**结论**：它的探测是**凭证兜底**，频率低、有抖动、有跳过、有间距、有预算。而 fallback 当前是 **60 秒 × 72 端点无抖动无跳过无间距**——量级差约 300 倍。

---

## 4. 429 恢复时间：两条路，不是只有响应头

### 路 A：`Retry-After` 响应头 → cooldown provenance

`services/ratelimit.ts` 区分 cooldown 来源：

| 来源 | 含义 | 是否可 probe 提前清 |
|------|------|---------------------|
| `authoritative` | 供应商明确给的恢复时间（Retry-After 决定 expiry、日配额重置） | **否**——事实，不猜 |
| `heuristic` | 自己的 transient/escalation 猜测 | 是——probe 可提前清 |
| `credit` | 402 余额不足 | **否**——key 验证通过不代表充值了 |
| `tier` | 403 模型不在套餐 | **否**——同理 |

**细节**：`Retry-After` **短于**我们的 bench 时长时，cooldown **不算** authoritative——超过供应商恢复时间的部分仍是我们的猜测。

### 路 B：从错误文本解析（对免费上游更现实）

`ratelimit.ts:1399 parseProviderLimit()` 从 `err.message` 正则解析：

```
/limit[:\s]+([\d,]+)/i              → 数值
LIMIT_AXIS_PATTERNS                  → 判定 tpm/tpd/rpm/rpd 哪条轴
```

`learnLimitFromError()` 写入 models 表，**只降不升**：

```sql
UPDATE models SET {col} = ? WHERE id = ? AND ({col} IS NULL OR {col} > ?)
```

**理由**：打到天花板说明"预检查放行了太多"，真限额 ≤ 我们以为的，所以只能更保守，绝不放宽。

### 为什么路 B 对我们更重要

很多免费上游（ModelScope 等）的 429 **响应头不带 `Retry-After`**，但错误体会写"limit exceeded, reset at 14:30"。走路 B 才有恢复时间可取。

### 🔴 fallback 的硬阻塞

**当前 `AdapterError` 只带文本**（形如 `"modelscope: upstream HTTP 429 - {body}"`），响应头在抛错那一刻就被丢弃。实现"几点几分恢复写进模型列表"之前，必须二选一：
- 扩展错误对象携带 `status_code` + `headers`（走路 A），或
- 确认错误体文本里有可解析的恢复时间（走路 B）

否则"恢复时间"无源可取，别假装能实现。

---

## 5. served-model 漂移检测（一个值得抄的细节）

`lib/served-model.ts`：网关会把响应里的 `model` 字段覆盖成路由后的模型 id（因为上游元数据不可靠——Reka 对具体模型一律回 `"default"`）。但这个覆盖会毁掉"上游偷偷返回了不同模型"的唯一证据。

它在代理边界**覆盖前**抓取原始值，做规范化比较后报告真实漂移：

```
规范化规则（两侧都过）：
1. 小写
2. 去尾部定价标签 :free / :beta / :extended / :nitro / :standard
3. provider 命名空间——只取最后一个 '/' 段（"meta-llama/llama-3.3-70b" ↔ "llama-3.3-70b"）
4. 分隔符归一——空白/下划线/连字符连续段算一个分隔符
```

- 占位符值（`''`/`'default'`/`'unknown'`）视为"什么都没声明"，不参与比较
- 真实漂移 → 持久化到 `requests.served_model`（匹配时为 NULL，保持表小）
- 日志**每 (platform, requested, served) 三元组每进程仅一次**（`MAX_OBSERVED_TUPLES=1000` 上限，防恶意上游每次造新 id 撑爆集合）
- **响应契约不动**——客户端仍看到路由后的 model

---

## 6. 张老师的目标模型 → 映射

| 张老师的要求 | 映射 |
|--------------|------|
| 供应商健康 = 能否返回模型列表 | 探测 `GET /v1/models`，按需 + TTL |
| 模型健康 = 请求能否返回数据 | `markKeyHealthyFromRequest` + `noteModelFailure`（全套请求驱动） |
| 每天 1 次 + 最多 3 次重试 = 12 次/天 | 对应 `RECENT_CHECK_SKIP_MS=24h` + `failureCount ≥ 3` 自动禁用 |
| 限额恢复时间写进模型列表 | `Retry-After`（路 A）或错误文本解析（路 B）→ `/v1/models` 增 `status`/`remark` |
| 模型列表加状态列 + 备注列 | `requests.served_model` 那种"NULL 保持表小"的做法可借鉴 |

**必须指出的风险窗口**：一天只查 1 次，某个 key 挂了且没人请求它，最长 24 小时才发现。频繁被请求的模型其实请求结果早就标红了——真正的盲区是**低频请求的模型**（ModelScope 46 个端点里没人用的那些）。

---

## 7. T-1070 的教训（已废弃的方案，别再走）

我最初给 T-1070 的方案是"**按需探测 + TTL 10 分钟**"，已建卡派发。张老师随即给出"每天 1 次 + 3 次重试"——旧方案被推翻，10 分钟 TTL 仍是 144 次/天/供应商，完全没解决问题。

**教训**：做健康检查类设计前，先算**调用次数上限**（供应商数 × 每日次数 × 重试次数），跟用户目标对齐后再动手。TTL 方案看着是优化（60s → 10min），实际只降了 60 倍，而目标要求降 300 倍——**优化方向和量级判断都不对**。

详见 `dispatch-interrupt-recovery.md` §2 的停止纪律。
