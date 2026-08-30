# 供应商/渠道/模型概念澄清

基于张老师的澄清，记录Fallback系统中的关键概念区分：

## 概念定义

### 供应商（Supplier）
- 指的是一个具体的组织（企业）
- 一般情况下一个供应商对应一个 Base URL
- 偶尔也会出现一个供应商有两个 Base URL 的情况
- 示例：Agnes、SenseNova、freellmapi 等

### 渠道（Channel/频道）
- 一个供应商提供了5种模型，那么每一种模型加上这个供应商在一起，就应该是5个频道
- 假定有另外一个供应商也提供了3种模型，即便从模型的角度上有重合，那也得额外增加三个渠道
- 渠道 = 供应商 + 模型的组合
- 即使模型在不同供应商间重复，也要分别计数为不同的渠道

### 模型（Model）
- 两个不同的供应商提供了相同的模型（比如都是 `llama-3-8b`）
- 那么这个模型的技术只能算是一个，而不是两个
- 在系统中通过模型ID去重来实现

## 在Fallback系统中的体现

### 数据库结构
- `providers` 表：存储供应商信息（name、base_url、enabled、type等）
- `provider_api_keys` 表：存储供应商的多个Key（用于同一供应商多套餐场景）
- `endpoints` 表：存储供应商-模型的组合（provider_id + model_id）
  - 每个唯一的 (provider_id, model_id) 对代表一个渠道
  - 同一供应商的多个Key会在路由层表现为多个等价端点（负载均衡/轮转）

### API行为
- `/v1/models` 接口：返回所有已注册模型的去重列表（只算一种模型，不管来自多少供应商）
- 路由决策：基于具体的endpoint（供应商+模型+key组合）进行选择

## 验证方式
- 供应商数量：`SELECT COUNT(DISTINCT name) FROM providers WHERE enabled = 1;`
- 渠道数量：`SELECT COUNT(*) FROM endpoints WHERE is_available = 1 AND provider_id IN (SELECT id FROM providers WHERE enabled = 1);`
- 模型数量：`SELECT COUNT(DISTINCT model_id) FROM endpoints WHERE is_available = 1 AND provider_id IN (SELECT id FROM providers WHERE enabled = 1);`

## 更新记录
- 2026-08-27: 基于张老师澄清添加此说明文档