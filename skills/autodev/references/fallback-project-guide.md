---
name: fallback-project-guide
description: Fallback 网关项目知识库（架构/部署/踩坑记录）
author: normdist
license: MIT
version: 1.1.0
---

# Fallback LLM API Gateway 项目知识库

> 聚合自已合并技能 `fallback-dev`（2026-08-28 删除）。涵盖架构细节、部署纪律与核心踩坑记录。

## 1. 核心配置架构
- **凭证最小单位**：用户输入 `base_url + api_key`，系统自动识别供应商归类。
- **多 Key 轮转**：支持 `api_keys: ["k1", "k2"]`，失败自动切换。
- **路径自适应**：不带 `/v1` 的 base_url 自动追加；adapter 内部使用相对路径避免双重 `/v1`。

```yaml
# fallback.yaml 示例
credentials:
  - base_url: "https://token.sensenova.cn/v1"
    api_key: "sk-xxx..."
    name: "sensenova"
```

## 2. 供应商与品牌逻辑
- **自动识别**：`app/core/config.py` 中的 `SUPPLIER_PATTERNS` 正则匹配。
- **品牌分组**：`/v1/models/grouped` 返回按品牌分组的数据；扁平列表按品牌排序（Fallback 特例排最前）。

## 3. 部署与运行
- **🔖 回退点**：`rollback-point-0.1.1`（commit d25986c，2026-08-28 张老师确认的前端修复可用版）。回退：`git reset --hard rollback-point-0.1.1` + 重启服务。
- **本地裸进程**：`python3 -m uvicorn app.main:app --host 0.0.0.0 --port 3003`。
- **重启铁律**：先 `pkill -9 -f '[u]vicorn app.main'`（方括号防自杀）→ 等 2s 确认 0 进程 → `setsid nohup` 起新进程。本地环境未运行 systemd，不要尝试 systemctl。
- **启动耗时**：72+ provider 健康检查约需 8-10s，启动后等 10s 再 curl 验证。
- **git push 凭据坑**：gitea 远程 URL 内嵌密码含 `@` 会导致 `Bad hostname`。用 credential-helper 方式 push。
- **Docker 部署**：需阿里云 pip 镜像源解决网络超时；DB 路径必须挂载 `data/` 目录防 OperationalError。

## 4. 🔴 核心踩坑与 Gotchas

### 修 Bug 纪律（2026-08-28）
- **铁律：修改线上服务前必须向用户汇报方案和影响范围，获得确认后方可执行。**
- 禁止擅自改动线上数据、配置或文件。
- 临时止血措施（如删缓存、重启服务）也必须先说明后果再执行。

### 静态缓存预热竞态 (T-1060 后续, 2026-08-28)
- **现象**：`/v1/models` 只返回 2 条 `Fallback/Auto`，`/v1/models/grouped` 返回完整 74 模型。
- **根因**：`main.py` 启动预热时 `RouterManager.start()` 刚完成但上游 adapter 的 `health_check` 尚未标记可用。`_collect_models()` 遍历 `endpoints` 时所有 `ep.is_available=False`，返回空字典 `{}`。然后 `_build_flat({})` 只产出链路虚拟模型，再被 `flat.extend(_collect_groups())` 重复追加一次，写入 `models_cache.json` 形成 2 条脏数据。
- **为什么 `/v1/models/grouped` 不受影响**：该端点不读静态缓存，每次实时调用 `_collect_models()`——空字典 TTL 过期后重新聚合时，上游 adapter 已完成健康检查，返回完整数据。
- **修复**（2026-08-28）：
  1. `main.py`：预热时去掉 `flat.extend(_collect_groups())` 重复注入；添加空校验——`len(flat) <= 2 && all owned_by == "Fallback"` 时跳过写缓存
  2. `models_list.py`：`_load_models_cache()` 增加校验——缓存中必须包含 `owned_by != "Fallback"` 的真实上游模型，否则拒绝返回

### 静态缓存时序回归 (T-1055/T-1059)
- **现象**：`data/models_cache.json` 被写入空集，200+ 真实模型全丢。
- **止血**：删除缓存文件，使用 In-memory TTL 60s 后自动重聚合。
- **修复方向**：写入前校验非空；确保 `await rm.start()` 完成后再预热。

### 同仓库多卡串行纪律
- **教训**：并发修改核心文件（`models_list.py` 等）会导致验证失败。派工前检查文件影响范围，有重叠必须排队。

### 模型名规范与双名制 (T-1056)
- **上游用官方名**：请求供应商 API 时必须用原始 `original_id`（大小写敏感）。
- **下游规范名**：对外 `/v1/models` 的 `id` 字段必须规范化。
- **同 ID 跨渠道**：视为两个独立频道，不合并。

### 静态缓存触发矩阵 (12项)
包括定时刷新、手动 POST、增删改供应商/模型/链路、密钥变更等，每项需对应测试用例。

### 关键修复记录 (RCA Reference)
| 文件 | 内容 |
|------|------|
| `references/fallback-docker-deploy.md` | Docker 部署全流程与配置分离 |
| `references/service-restart-storm-rca.md` | 服务重启风暴根因分析 |
| `references/auto-chain-group-display-rca.md` | Auto 显示为独立供应商修复记录 |
