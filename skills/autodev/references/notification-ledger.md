# 通知账本与命名规范（2026-08-26 张老师三轮纠正沉淀，v1.2.32 实现）

## 一、八行制通知格式

```
【AutoDev】项目状态报告
报告时间：2026-08-26 11:20:00
项目名称：fallback
任务编号：T-1006
任务名称：添加自动回退功能
任务描述：允许用户通过 Fallback-All 模型将所有可用模型加入回退链路
执行人员：Opencode
工作状态：开始
```

| 行 | 内容 | 谁填 |
|----|------|------|
| 1 | 【AutoDev】项目状态报告 — 固定前缀 | 代码自动注入 |
| 2 | 报告时间 | 代码自动注入 |
| 3 | 项目名称 | notify 第 1 参数 |
| 4 | 任务编号 | 第 2 参数；非任务事件传 `""` |
| 5 | 任务名称 | 第 3 参数；动名词结构 |
| 6 | 任务描述 | 第 4 参数；卡片「任务描述」段，≤120字 |
| 7 | 执行人员 | actor（Hermes / Opencode / PiAgent） |
| 8 | 工作状态 | 枚举见下 |

### status 枚举
创建 / 开始 / 暂停 / 变更 / 取消 / 完成 / 异常（重试归入"变更"）

## 二、三条核心纪律（两次用户纠正）

1. **task_name 全程不变**（= 任务卡片真标题）；生命周期只体现在 status。❌"派发 → Opencode"、❌"T-1005 完成"、❌"推进阶段"——状态/事件不是任务名称。若一张卡的名称只能是"推进阶段"这类状态词，说明它压根不是任务，不应建卡、不应发通知（张老师 12:32 原话）。
2. **日志账本**：发给用户的每条通知，`~/.hermes/.autodev/logs/` 必须有对应 `[NOTIFY]` 记录，发送成功时消息八行全文入日志。**通知是日志的投影，日志是唯一完整账本**（张老师 13:28 原话："理论上讲，日志内容是最全面的。发给我的所有项目状态报告，日志里都应该有对应的记录"）。
3. **调用方传空回填**：`notify(project, task_id, "", "", status, actor)`——notify 从 `~/.hermes/.autodev/projects/{project}/tasks/{task_id}.md` 自动回填真标题（首行 `# ` 去编号）+ 真描述（`## 任务描述` 段首行），杜绝与卡片不一致。

## 三、notify.py 实现要点（v1.2.32）

```python
def notify(project, task_id, task_name, task_description, status, actor="Hermes", chat_id="") -> bool
```

- **四路径全落日志**（`[NOTIFY]` 标记）：已发送（八行全文）/ 去重抑制 / 已禁用（AUTODEV_NOTIFY_ENABLE=0）/ 发送失败（无 token）
- **跨进程去重**：`~/.hermes/.autodev/notify_dedup.json` 文件级缓存，同 `project/task_id/status` 只发一次。dispatch 与 sync_index 是不同进程，内存缓存互不可见——只靠内存去重必然重复发（本次实测教训）
- **智能回填**：`_read_card_fields(project, task_id)` 读卡片提取标题/描述

## 四、必须通知的 5 个关键动作

| 动作 | 触发脚本 | status |
|------|---------|--------|
| ① 创建需求/任务 | record_requirements.py / sync_index.py add | 创建 |
| ② 派发（合并认领+派发） | dispatch.py | 开始 |
| ③ 重试 | sync_index.py retry | 变更 |
| ④ 完成 | sync_index.py done | 完成 |
| ⑤ 失败 | sync_index.py fail | 异常 |

## 五、不通知的内部事件（只写日志）

| 内容 | 为什么不发 |
|------|-----------|
| 阶段推进（plan→do→check） | loop_engine 内部状态机流转，不是任务 |
| Worker 健康检查 | 基础设施检测 |
| Git baseline / tag 操作 | 内部流水线步骤 |

## 六、配置

| 变量 | 默认值 | 用途 |
|------|--------|------|
| AUTODEV_NOTIFY_ENABLE | 1 | 通知开关 |
| AUTODEV_NOTIFY_CHAT_ID | oc_95db5285b0d971bead24b48f2eef28d6 | 目标飞书 chat_id |

## 七、调用示例

```python
from notify import notify

# 推荐：名称/描述传空，自动从任务卡回填
notify("fallback", "T-1006", "", "", "创建", actor="Hermes")
notify("fallback", "T-1006", "", "", "开始", actor="Opencode")
notify("fallback", "T-1006", "", "", "完成", actor="Opencode")

# 非任务事件（推远端）— task_id 传空
notify("fallback", "", "推送代码到远端", "Gitea✅ Gitee✅", "完成")
```

## 八、验收通知差异对照（PM 复盘用）

发现通知不合规时按此表排查：

| 症状 | 根因 | 修法 |
|------|------|------|
| 建卡没收到通知 | add 的通知被当重复误删 | sync_index.py cmd_add 里发"创建" |
| 任务名称里混状态词 | 调用方拿事件名当 task_name | 传空回填，让 notify 取卡片标题 |
| 描述=标题截断 | 字段错位 | 传空回填，取卡片描述段 |
| 同一完成事件发两条 | 跨进程内存缓存失效 | notify_dedup.json 文件去重 |
| 用户收到通知但日志无记录 | notify 不落日志 | 四路径全写 [NOTIFY] 日志 |
