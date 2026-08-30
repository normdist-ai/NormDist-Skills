# Jarvis ADP vs autodev — 对比分析

对比对象：贾维斯（10.28.9.66）的 `auto-develop-plus` 技能 vs 我们 autodev（0.8.x）。
分析时间：2026-08-22

---

## 派发流程

### 贾维斯 ADP（`phase3_develop.py`）

```
① 生成任务卡片（task.md 模板 + 链路状态 Checklist）
   └─ 同时生成 instruction.txt（供 IDE 读取的简化指令）
② 选模型（select_best_model.py → 选最强免费模型）
③ 写 baseline（git status --porcelain + HEAD hash → .git-baseline）
④ 调 opencode-plus / opencode_send.py 派发
   └─ 参数：--file <card_path> --dir <project> --model <model> --timeout 900
⑤ 调 phase3_monitor.py 独立监控
   └─ 参数：--project <dir> --baseline <baseline_file> --max-wait 900
```

### 我们 autodev（`dispatch.py`）

```
① 从 requirements/ 挑未分配的需求
② 生成任务卡片（task template）
③ 通过 Runner 直接跑 IDE CLI
   └─ opencode: `run --model X TASK --format json --auto --dir PROJECT`
   └─ pi-agent: `pi -p INSTRUCTION --provider X --model Y`
④ 内嵌 stdout/log 检测 stall
⑤ verify.py 检查卡片状态 + IDE idle
```

---

## 监控逻辑

### 贾维斯（`phase3_monitor.py`）

每 15s 轮询，**双信号判定**：

| 状态 | 条件 |
|------|------|
| ✅ **completed** | IDE idle ≥ 2轮 + **git diff 有内容** |
| ⚠️ **fake_exec** | IDE idle ≥ 3轮 + **git diff 为空**（AI 没产出代码） |
| ⏰ **timeout** | 超过 max_wait 仍 busy |
| 🔌 **offline** | 连续 3 次检测离线/CDP 断连 |
| ⚠️ **fake_exec** | IDE idle ≥ 3轮 + git diff 文件不匹配预期 |

基线比较：派发前 `git status --porcelain` + `git rev-parse HEAD` → `.git-baseline`。
监控时只看**相对于 baseline 的新增变更**，不受历史未提交文件干扰。

### 我们 autodev

内嵌在 Runner 中，**单信号判定**：

| 状态 | 条件 |
|------|------|
| ✅ **success** | IDE 进程正常退出（exit=0）|
| ⚠️ **stall** | 30s 无 stdout + 日志文件 30s 无更新 |
| ⏰ **timeout** | 超过 MAX_TIMEOUT（600s）|

**缺少 git diff 验证**。一个任务可以"派发成功 + IDE idle + 没改任何文件"，照样判通过。

---

## 关键 gap（优先级从高到低）

1. **假执行检测缺失** — 我们没检查 IDE 是否真的产出了代码。贾维斯用 `git diff` 相对于 baseline 来验证，idle + 无 diff = 假执行。
2. **Baseline 缺失** — 派发前应 snapshot 当前 git 状态，后续验证时只看新变更。
3. **独立监控层** — 贾维斯是**独立进程**（phase3_monitor.py），监控逻辑与派发逻辑分离。我们是内嵌在 Runner 里的 stdout 检测，没有"独立观察员"视角。
4. **模型选择策略** — 贾维斯有 `select_best_model.py`，基于 `opencode models --verbose` 元数据选最强免费模型。我们直接用固定默认模型。
5. **链路 Checklist** — 贾维斯的 task.md 有多个角色的勾选清单（ADP/PM → IDE → 验证 → 监控 → PM 验收），追踪每个环节谁负责。

---

## 任务卡片模板对比

### 贾维斯 task.md 关键字段

- **链路状态 Checklist**：多角色逐步勾选（① ADP 建卡 ② IDE 派发 ③ IDE 执行 ④ 监控确认 ⑤ PM 验收）
- **执行记录**：实际开始/结束时间
- **难度**：低/中/高（影响模型选择）
- **目标版本**

### 我们 task.md 关键字段

- **执行结果**：表格区（执行状态/Worker/完成时间/执行摘要/产物文件/备注）
- **任务 ID/名称/优先级/状态/负责人**

### 模板差异

- 贾维斯：强调**链路追踪**（谁做了什么，是否完成）
- 我们：强调**执行结果汇总**（最终状态、产物、备注）
- 可吸收：把贾维斯的"难度→模型选择"和"链路 Checklist"加入我们的卡片

---

## 派发指令模板对比

### 贾维斯 `dispatch_message.txt`

```
{task_id}: {task_name}

> 任务卡片路径：{card_path}
> 项目路径：{project_dir}

请你阅读上述任务卡片，严格按照其中的指令执行。

- 打开卡片路径查看完整指令
- 修改完成后运行验证命令（卡片中有列出）
- 用 git commit 提交改动，commit 信息格式：[ADP] {action_type}: {描述} | {task_id}
```

### 我们 dispatch instruction

```
# 任务 {task_id}: {task_name}

📋 请阅读任务卡片：{card_path}
📂 项目目录：{project_path}
...
【步骤】
① 阅读任务卡片
② 按指令执行开发
③ git commit（格式：[autodev] {task_id}: {task_name}）
④ 更新任务卡片"执行结果"区
⑤ 处理失败
```

---

## 建议改进路径

按优先级：

1. **Phase 1**: 在 dispatch.py 中派发前写 baseline（git status --porcelain + HEAD），传入 Runner
2. **Phase 2**: Runner.run() 返回时，在 verify.py 中检查 git diff 是否有内容（相对于 baseline）
3. **Phase 3**: 把监控层抽成独立进程（类似 phase3_monitor.py），不再依赖内嵌 stdout 检测
4. **Phase 4**: 接入 select_best_model 逻辑，根据任务难度动态选模型
5. **Phase 5**: task card 加入链路 Checklist 和难度字段