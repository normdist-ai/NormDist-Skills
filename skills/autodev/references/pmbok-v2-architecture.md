# autodev PMBoK v2 架构重构策划（草案 v0.1）

> 状态：**讨论沉淀，未实施**。2026-08-28 张老师提出，本文档固化讨论成果，形成待实施架构蓝图。
> 定位：autodev 技能下一轮重构的方向性文档。实施需另建 REQ/TASK 派发 IDE。
> 关联 REQ：REQ-20260828-（autodev脚本职责细分重构）

---

## 1. 重构目标与本意

- **不是**将 37 个脚本压缩成 7 个脚本。
- **而是**从现有脚本中提取符合 PMBoK 专业知识的职责，按 PMBoK 知识领域**重组编排层**。
- 原有其他脚本**保留**，由新的编排脚本**调用**（工具层）。
- 管理类脚本全部**异步运行**。

## 2. 现状盘点（2026-08-28 实测）

### 2.1 代码路径

| 副本 | 路径 | 说明 |
|---|---|---|
| 运行副本 | `~/.hermes/skills/normdist/autodev/` | Hermes 实际加载，当前 `feat/autodev-v152-push` 分支，VERSION 1.3.6 |
| 开发副本 | `/home/tony/projects/skills-repo/autodev/` | git 仓库，origin=Gitea `10.28.9.6:3080/normdist-ai/skills.git`，gitee 镜像 |
| 技能配置 | `~/.hermes/skills/normdist/autodev/config/` | 当前为空 |
| 脚本目录 | `.../autodev/scripts/` | 36 个 py + dispatchers/ |

### 2.2 运行时数据路径

| 用途 | 路径 |
|---|---|
| 全局配置 | `~/.hermes/.autodev/config.json` |
| 任务卡片 | `~/.hermes/.autodev/projects/{项目}/tasks/` |
| 需求卡片 | `~/.hermes/.autodev/projects/{项目}/requirements/` |
| 分派日志 | `~/.hermes/.autodev/dispatch/` |
| 日志 | `~/.hermes/.autodev/logs/`（按天） |
| 红锁 | `~/.hermes/.autodev/red_lock.json` |

### 2.3 项目

| 项目 | 代码路径 | 远端 |
|---|---|---|
| fallback | `/home/tony/projects/fallback/` | Gitee ✓ / Gitea ❌（404 缺失） |
| autodev 自身 | 运行副本 + skills-repo | Gitea / Gitee |

### 2.4 脚本清单（36 个）

```
activity.py            andon.py              answer.py
autodev_ide_test.py    dispatch.py           execute.py
file_guard.py          heartbeat-api.py      heartbeat_autodev.py
heartbeat_optimize.py  ide_health.py         init.py
kanban.py              log_analysis.py       log.py
loop_engine.py         monitor.py            notify.py
optimize_check.py      policy_check.py       prd_generator.py
project_init.py        push.py               rca.py
record_requirements.py requirements_check.py requirements_crud.py
requirements_doc.py    requirements_to_tasks.py spec_generator.py
sync_communications.py sync_index.py         verify.py
version_manager.py     worker_manager.py     worker_test.py
```

---

## 3. PMBoK 七模块架构（用户提出）

| # | 脚本 | PMBoK 定位 | 职责 |
|---|---|---|---|
| 1 | **manager.py** | 整合管理 | 技能入口，统筹其他脚本，报告完整项目管理流程 |
| 2 | **initiate.py** | 启动 Initiating | 建立项目管理配置目录/文件、项目文件目录、项目 AGENTS.md、既定初始化工作 |
| 3 | **plan.py** | 规划 Planning | 策划工作范围、进度计划、建立任务卡片 |
| 4 | **execute.py** | 执行 Executing | 发现待办任务卡片，调用分派器，进而调用 IDE 执行 |
| 5 | **monitor.py** | 监控 Monitoring | 监控整个项目过程，从需求到交付到用户确认 |
| 6 | **close.py** | 收尾 Closing | 确认项目任务全部完成，标记项目完结 |
| 7 | **resource.py** | 资源 Resource | 管理 IDE、Git 等资源 |

> 用户补充：7 个脚本可能不全面，需小美进一步策划。

---

## 4. 小美补充策划

### 4.1 两层架构模型

```
┌───────────────────────────────────────────────┐
│ 编排层（PMBoK 语义，7 入口，管理类，异步）        │
│   manager → initiate → plan → execute →        │
│             monitor → close                    │
│                               └── resource     │
├───────────────────┬───────────────────────────┤
│                    │ 调用                      │
├───────────────────▼───────────────────────────┤
│ 工具层（现有 36 脚本，原子能力，全部保留）        │
│   init.py  dispatch.py  verify.py  push.py     │
│   sync_index.py  worker_manager.py  ...        │
└───────────────────────────────────────────────┘
```

- 编排层：懂"项目管理流程"，管理者。
- 工具层：懂"怎么干一件事"，执行者。
- 36 脚本不删不改（除非撞 bug），只加编排层。

### 4.2 7 脚本子命令设计（知识领域内聚）

| 脚本 | 知识领域 | 子命令设计 | 调用的现有工具 |
|---|---|---|---|
| **manager.py** | 整合+沟通+相关方 | `status / run / report / check` | loop_engine, notify, sync_communications, policy_check |
| **initiate.py** | 启动过程组 | `init / config / agents` | project_init, init, file_guard, version_manager |
| **plan.py** | 范围+进度 | `req / prd / backlog / schedule` | requirements_crud, prd_generator, spec_generator, requirements_to_tasks, record_requirements, requirements_doc, sync_index |
| **execute.py** | 执行+质量门禁 | `dispatch / verify / retry` | execute(保留), dispatch, verify |
| **monitor.py** | 监控+风险 | `watch / andon / rca / kanban` | monitor, andon, rca, kanban, activity, log_analysis, heartbeat-api |
| **close.py** | 收尾+质量验收 | `accept / push / tag / archive` | push, version_manager, requirements_check |
| **resource.py** | 资源+成本 | `worker / ide / git / cost` | worker_manager, ide_health, worker_test, autodev_ide_test |

### 4.3 PMBoK 十大知识领域覆盖矩阵

| 知识领域 | 落点 | 说明 |
|---|---|---|
| 整合管理 | manager | 状态机 + 全流程编排 + 报告 |
| 范围管理 | plan | 需求→PRD→任务卡 |
| 进度管理 | plan | 进度计划 + 迭代节奏 |
| 成本管理 | **resource.cost** | 新增：token/耗时/费用记录 |
| 质量管理 | execute.verify + close.accept | 执行中验证 + 收尾双确认 |
| 资源管理 | resource | IDE/worker/Git |
| 沟通管理 | manager.report | 报告、通知、干系人同步 |
| 风险管理 | monitor.andon/rca | 红锁/安灯/根因分析 |
| 采购管理 | — | 不适用（内部工具） |
| 相关方管理 | manager + close.accept | 用户确认即相关方验收 |

---

## 5. 待拍板决策点（3 个）

1. **子命令模式**：7 脚本 + 知识领域子命令（推荐） vs 严格 9-10 个独立脚本。
2. **成本维度**：resource 加 `cost`（token/耗时）还是先不做。
3. **异步落点**：所有编排层脚本异步 vs 仅 manager 异步其余同步。推荐后者：**写操作串行、读可并行**（防双派发互踩）。

---

## 6. 已知隐患与红线（重构时必须遵守）

1. **写操作串行化**：管理脚本异步运行，但对状态文件（INDEX.md / red_lock.json / 任务卡）的写操作必须串行（文件锁或单一 writer），读可并行。2026-08-28 曾发生双派发互踩。
2. **monitor 有停线权但只检+锁+报，不改状态**：改动作永远回到 manager 决策链。
3. **close 双确认制**：①机器侧 requirements_check + verify 全绿 ②PM 验收勾选。两套都过才打 tag 归档。
4. **manager 弱耦合**：只做阶段状态机 + 调起 + 汇总报告，不内嵌业务逻辑（god class 禁区）。
5. **commit ≠ 生效**：IDE 交付必须同步到运行副本（铁律15），验收以运行副本为准。

---

## 7. 实施路线（后续）

1. 拍板决策点
2. 出正式架构文档（含调用链、状态存储、异步机制）
3. 建 REQ + TASK 派 IDE：先 manager 骨架，再按 initiate → plan → execute → monitor → close → resource 逐个封装
4. 每个封装："新脚本调旧脚本"，风险低、可回滚