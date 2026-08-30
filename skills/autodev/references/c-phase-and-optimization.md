# C 阶段需求对标 + 心跳空闲优化（2026-08-26 张老师意见落地）

> 设计定稿：v1.2.21/1.2.22。本文记录架构决策、执行顺序和实现 pitfalls，
> 后续改 AutoDev 任务体系前必读。

## 1. 需求文档双层结构

- **REQ 卡片**（`requirements/REQ-*.md`）= 原始输入，用于追溯，只增不改语义
- **REQUIREMENTS.md**（`requirements_doc.py update` 生成）= 唯一权威需求文档
  - 张老师原话：不同时间的需求会有差异，必须维持一份唯一文档，最终需求以此为准
- 需求状态机：`planned → implemented → verified`；`deviation`=对标发现偏差；`refused`=明确不做
- 状态更新命令：`requirements_doc.py mark --project X --req REQ-xxx --status verified [--note ...]`
  （同步改卡片头部 + INDEX + 重新聚合文档 + 追加变更历史）
- 状态推断规则：卡片 status 字段优先；卡片还是 planned/pending 但关联任务全 completed → 显示 implemented

## 2. C 阶段两层对标（张老师 2026-08-26 意见 #2a）

| 层 | 内容 | 实现 |
|----|------|------|
| 第 1 层 任务卡级 | 需求→关联任务映射，统计 completed + checklist 验收完成度 | `requirements_check.py check` |
| 第 2 层 代码级 | 为「implemented 但未 verified」的需求派 IDE 审查任务（RQA-*），对照 REQUIREMENTS.md 逐项核对代码，写 `reports/audit/{req}_deviation.md` | `requirements_check.py task` |

- 触发点：`loop_engine.py advance_stage()` 进入 checking 时自动跑第 1 层；needs_audit>0 自动建第 2 层任务
- RQA 任务卡必须写明：审查目标 REQ、关联任务、产出报告路径、步骤 4 条

## 3. 心跳「不打扰 / 踢一脚」（张老师 07:32 意见）

心跳本质 = 启动 AutoDev 的脚本，不是并行第二套逻辑：

| 场景 | 动作 |
|------|------|
| executing + in_progress + worker 存活 | **不打扰**（饱和等待，不强行派发） |
| 僵尸卡片（worker 进程死） | `monitor.py card --remediate` 自动 fail+retry |
| stage=idle 但清单有未完成任务 | **踢一脚**：`loop_engine.py set <proj> step0` 唤醒 |
| stage=idle 且清单全完成 | 进入优化环节 |

**未完成任务判定 = 查清单**（张老师明确）：`tasks/INDEX.md`（T-/RQA- 前缀）+
`optimizations/INDEX.md`（OPT- 前缀）中 pending/claimed/in_progress 之和。

## 4. 优化环节执行顺序（张老师指定，勿改）

```
全部任务完成后 →
  ① log_analysis.py    运行日志挖掘（最重要输入源）
  ② optimize_check.py  静态扫描 perf/ux/config
  ③ skill-master       audit→iterate→push（技能自优化回流）
```

- **Bug 修复算优化**（张老师认可）：由日志暴露的 bug 走 ①建卡（category=bug）；
  对标需求发现的偏差走 RQA 审查任务。两条路都进可派发池
- 一切优化卡的硬性约束：**功能不变**，对照 REQUIREMENTS.md 验收
- 日志源优先级：journalctl（config.json `projects[].service` 配 systemd 服务名）
  > 项目 `logs/*.log` > （docker logs 待扩展）
- 实战首例：log_analysis 首跑即发现 fallback.service 8/25 22:52 重启循环 34 次
  （`status=3/NOTIMPLEMENTED`）→ OPT-003 P1

## 5. 🔴 Pitfalls（实现时踩过的坑）

### 5.1 前缀可达性 — 新任务类型必须全链路登记
INDEX 扫描器遍布各脚本且按 ID 前缀过滤。新增前缀（RQA-/OPT-）漏改任何一处，
该类任务就「建得出、派不出/数不到」：
- `dispatch.py _read_pending_tasks`（派发可达性）
- `monitor.py read_cards`（僵尸体检）
- `heartbeat_autodev.py count_pending_tasks`（踢一脚判定）
- `heartbeat-api.py count_tasks`（心跳卡片进度）
- `requirements_check.py parse_tasks_index`（幂等去重依赖）
**规则：加新前缀时 `grep -rn 'startswith.*T-' scripts/` 全量核对。**

### 5.2 建卡幂等 — 每个建卡入口都要去重
心跳周期性重跑，creator 不去重 = 重复卡片刷屏：
- RQA：按 REQ ID 查已有未 failed 的审查任务 → 跳过
- OPT：按标题查已有未 failed 条目 → 跳过（log_analysis 与 optimize_check 共用 optimizations/INDEX.md，两边都要查同名）

### 5.3 optimizations/INDEX.md 列结构 ≠ tasks/INDEX.md
OPT 表为 `| OPT ID | 标题 | 类别 | 状态 | 优先级 | 创建时间 |`——无 worker/stage/attempts，
status 在第 4 列（tasks 表在第 3 列）。扫描器必须按 `is_opt` 分支解析；
dispatch 读 OPT 任务时归一化补齐 `worker="-" stage="do" attempts="0"`。

### 5.4 sync_index.py add 无 --link 参数
给 `sync_index.py add` 传未定义参数会报错，但若在循环里不检查 returncode 会静默吞掉。
子进程调用后必须检查 rc + stderr。

### 5.5 旧 REQ 卡标题在第二行
历史卡片 `# 功能需求: ` 后换行，标题实际在 body 首行。解析时标题为空或以 `:` 结尾
→ 回退 body 首非空行（截 80 字符）。

### 5.6 patch 工具的 return 语句陷阱
用 patch 改「函数开头 + return 字典」结构时，old/new 缩进对不齐会把 return 行挤进
错误缩进层级（IndentationError）。改这类结构后必须 `py_compile` 验证。

## 6. 相关文件

| 文件 | 职责 |
|------|------|
| `scripts/requirements_doc.py` | 聚合 REQUIREMENTS.md + mark 状态 |
| `scripts/requirements_check.py` | C 阶段两层对标 + RQA 建卡 |
| `scripts/optimize_check.py` | 静态扫描 + OPT 建卡（optimizations/） |
| `scripts/log_analysis.py` | journalctl/文件日志分析 + OPT 建卡 |
| `scripts/heartbeat_autodev.py` | 不打扰/踢一脚/停滞检测 |
| `scripts/heartbeat-api.py` | try_optimize 三段式（日志→静态→skill-master） |
