# AutoDev 设计原理文档

> 版本：v0.1.0
> 撰写日期：2026-08-21
> 作者：张老师 + 小美
> 定位：AutoDev 技能的最终设计指南，相当于"AutoDev 讲述 AutoDev 的原理"

---

## 1. AutoDev 是什么

AutoDev 是一个基于 **PDCA 循环理论**的自动软件开发技能。它是 ADP（auto-develop-plus）的**进化版本**——保留 ADP 已验证的核心能力，增量实现新功能，最终替代 ADP。

### 1.1 核心原则

1. **全新独立技能** — AutoDev 的代码完全自包含，绝不 `import` ADP 或其他技能的脚本，也不跨技能穿插代码。可以借鉴 ADP 的设计思路，但实现必须独立。
2. **PM/调度器定位** — AutoDev 本身是项目经理，负责调度，不直接写代码、不直接读代码。所有代码写入工作由 IDE 执行器完成。
3. **试错优于停顿** — 宁可多试几次再修正，也不要停下来等用户（源自 autonomous-decision L1 原则）。
4. **自我进化** — A 阶段集中调用 skill-master 优化自身，实现"越用越聪明"。
5. **可追溯** — 每个环节独立写日志，结构化的日志服务于自我进化时的跨项目模式识别和问题定位。

---

## 2. 关联技能

| 技能 | 职责 | 调用时机 |
|------|------|---------|
| `autonomous-decision` | 三级决策链路（L1 自决 / L2 MoA 决策 / L3 问用户） | 每阶段遇到不确定决策时 |
| `gitea` | 本地 Gitea（10.28.9.6:3080）仓库操作 | A 阶段 git push |
| `gitee` | 远程 Gitee 仓库操作 | A 阶段 git push |
| `heartbeat` | 心跳驱动 AutoDev 循环推进 | cron 每 30 分钟触发 |
| `plan`（software-dev-workflow → Planning） | 项目策划、PRD 生成、任务拆解 | Plan 阶段 |
| `software-dev-workflow` | 软件开发生命周期方法论 | Plan 阶段（Planning） + Check 阶段（Code Review） |
| `skill-master` | 技能优化、进化 | Action 阶段（每个任务完成一次） |

---

## 3. 目录结构

```
{HERMES_HOME}/.autodev/
├── config.json                          ← 全局配置（IDE 列表、项目列表等）
├── logs/                                ← 统一日志目录（按天归档）
│   └── 2026-08-21.log
└── projects/
    └── {project-name}/
        ├── requirements/                 ← 需求卡片
        ├── issues/                       ← 问题/缺陷卡片
        ├── tasks/                        ← 任务卡片
        └── logs/                         ← 项目独立日志（可选）
```

---

## 4. 初始化流程

触发条件：首次调用 AutoDev，或 `{HERMES_HOME}/.autodev/config.json` 不存在。

1. **检测运行环境**：Python ≥ 3.10、git 可用、Gitea/Gitee 可达
2. **建立数据目录**：`mkdir -p {HERMES_HOME}/.autodev/logs`
3. **检测本机 IDE**：依次检测 opencode、pi-agent、codex、claude，可用写入 config.json
4. **写入 config.json**：版本号、IDE 列表、空项目列表
5. **记录初始化日志**

---

## 5. PDCA 循环

### 5.1 循环引擎

```
          ┌──── heartbeat 触发 ────┐
          ▼                         │
    idle ──→ step0 ◄────── acting (失败/纠偏)
          │                      │
          ▼                      │
      planning ──→ executing ──→ checking ──→ acting (通过)
                                                     │
                                                 git push + skill-master
                                                     │
                                                     ▼
                                                 下一轮
```

### 5.2 各阶段职责

- **Step 0**：需求提炼，delegate software-dev-workflow → Planning
- **Plan（P）**：生成 PRD + TASK，写入 `{project}/tasks/`，更新 INDEX.md
- **Do（D）**：从 INDEX.md 读取任务，派发 IDE 执行（可多 IDE 并行）
- **Check（C）**：三层验证（语法→冒烟测试→MoA 代码评审）
- **Action（A）**：git commit + 双远端 push + skill-master 集中优化

偏差作为新需求进入下一轮主 PDCA（不外嵌循环）。

---

## 6. 代码仓库策略

- **双远端**：Gitea（10.28.9.6:3080）+ Gitee，本地和远程都建
- **推送时机**：C 阶段确认完成 → A 阶段自动 push
- **首次推送**：自动创建两个私有仓库
- **版本策略**：SemVer（新功能→minor，修复→patch，不兼容→major）

---

## 7. 日志系统

统一日志目录：`{HERMES_HOME}/.autodev/logs/`，按天归档。

格式：`[时间] [级别] [项目名] [环节] 消息`

| 级别 | 用途 | | 环节 | 标记 |
|------|------|-|------|------|
| INFO | 正常流程 | | 初始化 | `[INIT]` |
| WARNING | 异常可继续 | | 需求提炼 | `[STEP0]` |
| ERROR | 失败/阻塞 | | 规划 | `[PLAN]` |
| DEBUG | 调试详情 | | 执行 | `[DO]` |
| | | | 验证 | `[CHECK]` |
| | | | 行动 | `[ACTION]` |
| | | | 推送 | `[PUSH]` |
| | | | 优化 | `[OPTIMIZE]` |
| | | | 决策 | `[DECISION]` |

统一日志比"每项目一个日志"更适合自我进化 — skill-master 需要跨项目识别模式。

---

## 8. 自主决策链路

| 级别 | 含义 | 执行方式 |
|------|------|---------|
| 🟢 L1 | 有事实依据、低风险、可回滚 | 直接执行 `[自决]` |
| 🟡 L2 | 需要多角度分析 | 调 moa-plus `[Moa决策]` |
| 🔴 L3 | 红线、超能力范围 | 问用户 `[暂存·切换]` |

P 阶段首次确认需求 = L3；其余默认 L1；评审分歧 = L2。

---

## 9. 铁律

1. 工具不可用时报阻塞，等用户
2. AutoDev 不直接写代码
3. 建卡即派发
4. 任务卡片放 `{project}/tasks/`
5. 每次创建/完成 TASK 必须更新 INDEX.md
6. 版本号先升后提交
7. 前端静态导出必须 `npm run build`
8. **不跨技能 import**
9. 每个环节必须写日志

---

## 10. 与 ADP 的关系

| 维度 | ADP（v1） | AutoDev（v2） |
|------|-----------|--------------|
| 关系 | 已禁用 | 全新独立 |
| 双仓库 | 仅 Gitea | Gitea + Gitee |
| IDE 发现 | 固定 | 运行时自动扫描 |
| 日志 | 相对路径 | 统一 `{.autodev/logs/}` 结构化 |
| A 阶段优化 | 无 | skill-master 集中优化 |
| 推送时机 | 无自动 push | C→A 双远端 push |
| 策划 | 自己写 PRD | delegate software-dev-workflow |

---

## 11. 前端结构安全规范

### 11.1 CSS/HTML 结构完整性

**🔴 CSS 外链或 `<style>` 块修改时，必须同时处理开标签和闭标签**：
- `patch` 工具可能只删开标签而留闭标签（或反之），导致 CSS 裸奔为页面文本
- **验证**：`grep -c '<style>' public/index.html` == `grep -c '</style>' public/index.html`
- **测试同步**：CSS 拆到外部文件后，测试的 `_read()` 必须合并读取内联 + 外链

### 11.2 FastAPI StaticFiles 路径铁律

**`app.mount("/static", StaticFiles(directory=PUBLIC_DIR))` 只挂 `PUBLIC_DIR` 这一个目录**。
- `i18n/`、`fonts/` 等子目录必须**逐个 `app.mount`**
- 静态文件必须放在 `public/` 内（即 `PUBLIC_DIR`），放在项目根 `static/` 会 404
- 常见 404 陷阱：文件在 `public/` 外，路径正确但挂载点不匹配

### 11.3 CSS 外链后测试同步

| 改动 | 测试影响 | 处理 |
|------|---------|------|
| CSS 内联 → 外部 `.css` 文件 | `_read()` 查不到 `:root`/`prefers-color-scheme` | 合并读取两个文件 |
| HTML 结构重组 | `grep` 查不到预期结构 | 用完整 URL curl 验证 |
| 文件路径变更 | `curl` 404 | 检查 StaticFiles 挂载点 |

---

## 12. 待办（后续开发）

- [x] 设计指南
- [x] SKILL.md 已创建
- [x] init.py
- [x] loop_engine.py
- [x] record_requirements.py
- [x] dispatch.py (IDE 派发)
- [x] verify.py
- [x] push.py
- [x] log.py
- [x] sync_index.py (任务索引+建卡)
- [x] version_manager.py (版本控制)
- [x] worker_manager.py (Worker 管理 + 状态检测)
- [x] runners/ (IDE 适配层)
- [ ] 心跳集成（tasks.yaml）
- [ ] 多 IDE 编排（心跳驱动的完整自动 PDCA）