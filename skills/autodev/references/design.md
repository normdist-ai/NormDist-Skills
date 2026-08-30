# AutoDev — 自动软件开发技能设计方案

> 本文件记录 AutoDev 的设计初衷、功能架构和职责边界。
> 所有后续优化必须以本文件为参照，偏差需要在本文件说明后修正实现。

## 基本信息

| 字段 | 值 |
|------|-----|
| 技能名称 | autodev |
| 版本 | 1.5.4 |
| 作者 | normdist |
| 设计日期 | 2026-08-27 |
| 类型 | multi-step（≥4阶段，有分支） |
| 触发方式 | user/PM 需求 → `sync_communications.py sync` → `record_requirements.py`；PM 手动调用 `execute.py --project X` |

## 定位

PM（项目经理）驱动的自动软件开发系统，管理完整 PDCA 循环——需求提炼、规划拆解、任务派发、IDE 执行、四重验证、双远端推送。PM **只负责**建卡/派发/验收/推进；**绝不写项目源码**。所有代码修改必须由 IDE 通过 `dispatch.py` 完成。

## 主要功能

| # | 功能 | 说明 |
|---|------|------|
| 1 | 需求管理 | `requirements_crud.py` CRUD，`REQUIREMENTS.md` 权威文档，飞书消息同步 → REQ 卡片 |
| 2 | 规划生成 | `spec_generator.py` PRD + 规格文档，拆解为任务卡入 `tasks/` 目录 |
| 3 | 看板管理 | `kanban.py view --project X [--full]` — 四列+aging（只读视图） |
| 4 | 任务池调度 | INDEX.md P0-P3 优先级 + FIFO；FIFO 轮询或按 worker/worker-capacity 派发 |
| 5 | 三层派发 | `dispatch.py`（payload）→ JSON → `dispatch_{IDE}.py`（转译+执行）→ IDE |
| 6 | Worker 管理 | `worker_manager.py` — 池化、capacity、claim/release/health/ping |
| 7 | 安灯系统 | `andon.py check --project X` — 🟢正常/🟡自愈/🔴升L3 |
| 8 | 四重验证 | `verify.py` — ide完成 + working_tree + test_report + smoke_test + regression_baseline |
| 9 | 双远端推送 | `push.py --project X --msg "..." [--ci] [--optimize]` — Gitea+Gitee + auto-advance |
| 10 | 监控守护 | `monitor.py ensure --project X` — daemon模式，30s巡检/300s守夜，3轮无工作优雅退出 |
| 11 | RCA 回溯 | `rca.py --project X --fingerprint "..."` — 重复故障自动：时间线+模式库+建FIX-*卡 |
| 12 | 飞书简报 | monitor_digest_interval_sec=60 周期推送，三组n/m（HERMES+IDE/LOG/CARD），无异常隐藏 |
| 13 | 日志分析 | `log_analysis.py` — 挖掘候选问题 |

## 输入 / 输出

### 输入

| 来源 | 内容 |
|------|------|
| PM (用户/AutoDecision) | 需求描述 → REQ 卡片 |
| Worker（IDE）心跳 | 进程存活 + JSON 状态推送 |
| monitor.py 周期巡检 | 30s/300s 定时触发 |
| cronjob `:00`/`:30` | 每30分钟 heartbeat-api 调度 |

### 输出

| 场景 | 输出 |
|------|------|
| 需求产出 | `{project}/requirements/` REQ-*.md + INDEX.md |
| 任务产出 | `{project}/tasks/` T-*.md + INDEX.md（7→8列升级） |
| IDE交付物 | Git commit + working_tree 变更 |
| 监控简报 | 飞书卡片，三组分类计数（HERMES+IDE/LOG/CARD） |
| 异常警报 | 🟡自愈记录 / 🔴升L3报告 |
| 部署产物 | Gitea + Gitee 双远端推送 + auto-advance 下一轮 |

## 设计原则

| 原则 | 说明 |
|------|------|
| **独立技能** | `autodev` 不 import ADP 或其他技能脚本，所有代码自包含 |
| **PM 定位铁律** | PM = 项目经理：建卡/派发/验收/推进；IDE = 程序员：写代码/写测试/跑测试 |
| **PM 禁止写项目源码** | 所有代码修改必须由 IDE 执行器通过 `dispatch.py` 完成 |
| **试错优于停顿** | L1 自决，默认不停下来等用户 |
| **可追溯** | 每环节独立写日志（log.py） |
| **范围纪律** | 只做被明确要求的 |
| **饱和等待** | 所有 worker 满载时不派发新任务，等新卡位释放 |

## 职责边界

### 负责

- ✅ 需求管理、规划拆解、任务卡片创建/更新
- ✅ Worker 池管理（claim/release/health）
- ✅ 任务调度（FIFO + P0-P3优先级）
- ✅ 三层派发（dispatch → dispatch_*.py → IDE）
- ✅ 四重验证（ide completion / working tree / test report / smoke + regression）
- ✅ 安灯系统（异常状态判定与升降级）
- ✅ 监控守护（daemon巡检 + 飞书简报）
- ✅ 双远端推送（Gitea+Gitee）和 auto-advance
- ✅ RCA 回溯分析（重复故障模式识别）

### 不负责

- ❌ **写项目源码** — PM 绝对不碰 `.py/.js/.ts` 等代码文件
- ❌ 编写 IDE 任务指令 — 由 dispatch-instruction-template 生成标准格式，内容填充由 PM 完成
- ❌ 模型推理 — 交给 Opencode-plus / Pi-agent
- ❌ 用户沟通理解 — 需求提炼交由 `sync_communications.py` + autonomous-decision

## 依赖关系

| 依赖 | 类型 | 说明 |
|------|------|------|
| `autonomous-decision` | skill | Step 0-P4 每阶段决策引擎（L1自决→L2枚举→L3升卡） |
| `gitea` | skill | A 阶段双远端推送之一 |
| `gitee` | skill | A 阶段双远端推送之二 |
| `agent-heartbeat` | skill | Kickoff 驱动心跳触发 |
| `opencode-plus` | skill | IDE Worker：模型选择 + Web Server 重启 |
| `skill-master` | skill | 自我进化（优化/审计/push） |

## 版本演进

| 版本 | 日期 | 变更 |
|------|------|------|
| v1.0 | — | 初始设计：PDCA + PM铁律 + dispatch.py |
| v1.3.x | 2026-08-26 | 安灯系统 + answer.py + 活跃度探针 + 心跳断链修复 + 三层派发 |
| v1.4.0 | 2026-08-27 | 监控体系 v2：daemon + checklist + 停线权 + rca.py |
| v1.5.1 | 2026-08-27 | monitor 独立运作：幂等拉起 + 自主感知 + 飞书周期简报 |
| v1.5.2 | 2026-08-27 | 任务卡 P0-P3 优先级 + 监控简报三组分类 |
| v1.5.3 | 2026-08-27 | 对外输出格式统一：监控简报三组分类 + notify 三段式 |
| v1.5.4 | 2026-08-27 | ECRS 体积压缩：440→245行，保留全部审计关键词骨架 |
