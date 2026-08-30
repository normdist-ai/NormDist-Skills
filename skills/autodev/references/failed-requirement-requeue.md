# 失败需求重启派发 — 取证→诊断→重建任务卡（2026-08-26 REQ-001/002 实战沉淀）

> 适用场景：需求挂 pending 且关联任务 failed（如 T-103/T-105），需要"继续处理没完成的需求"。
> 核心原则：**先查死因再重派**。盲目 re-queue 会重蹈覆辙（同一 bug 再烧 3 轮重试配额）。

## 1. 失败取证三步（重派前必做）

```bash
# ① INDEX.md 失败标注（失败原因直接写在行内）
grep -E "^\| T-10[35]" ~/.hermes/.autodev/projects/<proj>/tasks/INDEX.md
# ② 日志还原死亡时间线
grep -E "T-103" ~/.hermes/.autodev/logs/<日期>.log | grep -E "fail|失败|异常|超时" | tail -6
# ③ dispatch 日志看 CLI 级报错
grep -B2 "unexpected argument" ~/.hermes/.autodev/dispatch/dispatch-<proj>-*.log
```

实测死因分类（fallback 样例）：
- **T-103**：`codex 派发失败: rc=2, unexpected argument` → dispatcher 对 codex 的参数拼接 bug（链路问题，与需求无关）
- **T-105**：`dirty: auto-generated duplicate` → 卡片重复生成被拦截

## 2. 区分「代码没写」vs「配置漂移」（P0 需求卡住的头号根因）

REQ-001（网关真实转发）实测：**转发代码早已实现**，真因是 `fallback.yaml` 配的 `model: deepseek-v3` 已从上游 freellmapi 下架 → 路由永远 503。

**诊断顺序**（先外后内，避免误派开发任务）：
1. 直接 curl 网关端点 → 看错误信息（`All providers failed` = 上游问题，不是代码问题）
2. curl 上游 `/v1/models`（带 key）→ **核对模型目录**，配置里的模型名还在不在
3. 模型下架 → 改配置（如 `model: auto` 自动路由）→ 重启服务 → 端到端复测
4. 上游 key 去哪找：`~/.hermes/config.yaml` 里 provider 的 `key_env` 字段 → 指向 `~/.hermes/.env` 的变量名

**PM 边界**：改 `fallback.yaml` 这类配置文件属 PM 职责（SKILL.md 铁律 3 明确允许），不算越位写源码。

**验收**：改完必须端到端 curl 拿到真实 LLM 响应才能推 `implemented`——证据先行，不凭配置改动推断成功。

## 3. 前端空壳页审计（"页面 200 ≠ 页面完成"）

8 页面全 HTTP 200，但逐项审计发现 5 页空壳。四步审计法：

```bash
# ① 同壳检测：所有路由返回同一个 SPA 文件？
for p in dashboard about; do curl -s http://IP:PORT/$p | md5sum; done   # md5 相同 = 单页壳
# ② 数据源检测：JS 里实际调了哪些 API？
grep -oE "fetch\([^)]{5,80}\)" static/index.html | sort -u
# ③ API 存活性：逐个 curl 前端引用的端点（404 = 空壳页）
# ④ 占位检测：grep -ci "mock\|placeholder\|TODO\|示例数据"
```

产出：**逐页缺口清单表**（页面/路由/现状/缺口），直接写进重建的任务卡——IDE 拿到的是精确作业单，不是"把 8 页面做完"的模糊指令。

## 4. 重启派发流程

1. `requirements_crud.py update --id REQ-x --status implemented`（仅当验收实测通过）
2. 按缺口清单手写任务卡 `tasks/T-xxxx.md`（含现状盘点表 + 新 API 规格 + 逐条验收标准）
3. `sync_index.py add` 登记 → `loop_engine.py set <proj> step0` 唤醒 → `heartbeat_autodev.py` 推进 planning→executing→派发
4. 任务卡里写明测试命令用 `.venv/bin/python -m pytest`（环境纪律）

## 5. CLI 坑（本类操作高频踩）

| 坑 | 正解 |
|---|---|
| `requirements_doc.py mark --id REQ-x` 报缺参 | 参数名是 `--req` 不是 `--id` |
| `requirements_crud.py update --set acceptance=...` 列表字段 | 分号分隔：`--set "acceptance=标准1;标准2"` |
| `worker_manager.py release` 缺参报错 | 三参数：`release <project> <task_id> <name>` |
| systemd 服务改配置不生效 | 配置在启动时加载，需 `systemctl --user restart <svc>` |
