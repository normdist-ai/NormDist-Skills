---
name: fallback-v011-incident-rca
description: fallback 网关 v0.1.1 事故复盘——前端白屏6处JS语法错误跨4提交+版本号三处漂移，verify.py 第6/7重验证的来源
version: 1.0.0
author: normdist
---

# fallback v0.1.1 事故复盘（2026-08-28）

## 事故一：前端白屏（SyntaxError: Unexpected end of input）

- **现象**：所有路由（/、/keys）JS 解析失败，页面全白。浏览器报 `:1656 Unexpected end of input`。
- **根因**：T-1053（commit `ebffc51`，前端模型链路管理页面）引入 6 处 JS 语法错误：
  - 5 处函数双开括号 `async function xxx(){{`（IDE 批量替换事故）
  - 1 处 `let chainsData` 重复声明
- **为何 4 个提交没被发现**（ebffc51 → dd3212d）：verify.py 只跑后端 pytest；前端 JS 无任何语法检查环节。**后端全绿 ≠ 前端可用**。
- **修复**：`(){{` → `(){` + 删重复声明；同时修 `/v1/models/grouped`（已删端点）→ `/v1/models`。
- **定位手法**：curl 拉线上页 → 提取内联 `<script>` → node --check 确认真坏 → git 历史逐提交落盘 + 同法检查二分定位 → diff 找模式。
- **陷阱**：花括号计数差（645/640）不是损坏证据——字符串/模板字面量内的 `{` 无需配对。git checkout 恢复后计数仍 645/640，一度误导判断。node 是唯一权威。

## 事故二：版本号三处漂移

| 声明点 | 事故时值 | 应为 |
|--------|---------|------|
| VERSION | 0.0.1 | 0.1.1 |
| pyproject.toml | 0.1.0 | 0.1.1 |
| CHANGELOG.md 最新条目 | v0.0.6 | v0.1.1 |
| app/api/health.py + app/main.py 硬编码 | 0.1.0 | 0.1.1 |

About 页从 /api/health 读版本 → 显示 0.1.0 与实际部署代码对不上，**回退点无法定位**。修复：五处统一 0.1.1。

## 存档（回退点）

- **tag**: `rollback-point-0.1.1` @ commit `d25986c`（gitea + gitee 双远端已推）
- **回退**：`git reset --hard rollback-point-0.1.1` → `pkill -9 -f '[u]vicorn app.main'` → `setsid nohup python3 -m uvicorn app.main:app --host 0.0.0.0 --port 3003`
- 验证快照：health v0.1.1 / 72 providers；/v1/models 74 models / 17 groups；前端 node --check ✅

## 流程改进（已落地）

verify.py v1.5.8 新增两重验证（双向实测通过）：
1. **第6重 版本一致性** `check_version_consistency()`：收集 VERSION/pyproject.toml/package.json 声明点必须一致 + CHANGELOG 最新条目必须覆盖当前版本。漂移即红。
2. **第7重 前端 JS 语法** `check_frontend_syntax()`：repo 内 HTML（排除 node_modules 等）提取内联 script → node --check。坏 JS 即红。无 node 环境则跳过并提示安装。

铁律新增第 16 条：版本号一致性。`.61` 服务器已补装 node v18.19.1。

## 遗留未决（截至复盘时）

1. **Auto 模型不能对话**（All providers failed）：DB 无 chains 表 → `_get_active_chain()` 返回空。当晚手工补丁（引用不存在的 `config.auto_members`）已还原；"照抄 freellmapi auto 模型"需求待正规建卡。
2. **技能文件并发写无锁**：SKILL.md 被并行子代理同时编辑产生 `\n` 字面量损坏，与 dispatch workers.json 覆盖同根。待建卡。
