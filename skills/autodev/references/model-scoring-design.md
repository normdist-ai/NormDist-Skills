# 模型三轴评分设计（FreeLLMAPI 借鉴）

> 来源：FreeLLMAPI `server/src/services/scoring.ts`（10.28.9.6:3001，源码 ModelBase `~/freellmapi-src`）
> 用途：fallback 模型列表三轴评分（REQ-20260826-002 / T-112 后端 / T-113 前端表格）

## 三轴定义（全部归一 [0,1]）

### 1. 速度 speed
```
speed = 0.6 × throughput + 0.4 × ttfb
throughput = 1 - exp(-tok_per_sec / 60)   # 饱和曲线：60 tok/s ≈ 0.63
ttfb: ≤300ms = 1，≥5000ms = 0，中间线性递减
无数据 → 先验 0.6
```

### 2. 稳定性 reliability
```
reliability = (successes + 1) / (successes + failures + 2)   # Beta(1,1) 后验期望
```
- 数据：fallback `usage_stats` 表按 model_id 聚合，7 天窗口（latency_ms / status / completion_tokens）
- FreeLLMAPI 原版路由用 Thompson 采样探索；展示用期望值即可

### 3. 智能 intelligence
```
composite = tier × 1000 - sqrt(rank) × 31    # tier 严格分层，rank 层内排序
score = (composite - min) / (max - min)       # min-max 归一
tier: Frontier=4 / Large=3 / Medium=2 / Small=1；rank 1..1000，1=best
```
- 数据源：BenchLM / LLM-Stats 适配器（参考 `research/llm-benchmark` 技能 `scripts/adapters/` 架构：BaseAdapter + 自动发现 + priority 去重）
- 别名映射是关键坑：上游 ID ≠ benchmark 官方名（如 hy3-free ≠ Hy3Tencent）

## 综合分
```
score = (0.5×R + 0.25×S + 0.25×I) × headroom × rateLimit
```
预设：balanced(0.5/0.25/0.25) / smartest(0.35/0.1/0.55) / fastest(0.35/0.55/0.1) / reliable(0.7/0.15/0.15)。
guardrails（额度余量折减、429 惩罚折减）FreeLLMAPI 有，一期不做。

## API 设计
`GET /api/models/scores` → `{model_id, speed, reliability, intelligence, composite, untested, source}`
- 无数据轴返回先验值（speed=0.6, reliability=0.5, intelligence=0）+ `untested:true`
- 权重 query 参数覆盖：`?w_rel=0.5&w_speed=0.25&w_intel=0.25`

## fallback 数据基础
- `usage_stats` 表字段：latency_ms / status(success|failed) / completion_tokens / model_id / created_at
- tok/s ≈ completion_tokens / (latency_ms/1000)；非流式无 TTFB，先用总延迟近似

## 采集方式（逆向路径备忘）
FreeLLMAPI 网页 API（/api/fallback/routing 等）是 session 鉴权，API key 无效（401 Authentication required）。
有效路径：ModelBase `~/freellmapi-src/server/src/services/scoring.ts` 直接读源码——算法完整、带注释。
其前端压缩 JS 中可搜 `sizeLabel`/`intelligenceRank`/`reliability:1/3` 定位三轴定义，但读源码更可靠。
