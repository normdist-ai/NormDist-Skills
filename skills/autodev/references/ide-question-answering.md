# IDE 提问应答器（answer.py）— 等人 ≠ 卡死

> 版本: 1.0 | 日期: 2026-08-26 | 依据: 张老师 23:37/23:52 提出的两个场景
> 关联: activity-monitoring.md（三信号判活）/ monitor.py / answer.py / dispatchers/dispatch_opencode.py

## 张老师场景原文

> IDE在执行一些复杂任务时，也会提问。如果没有回答，就会停下来。这种情况，看起来和卡死一样，但并非真的卡死。这时候，就需要你回答问题，推动继续。

## 四态判定（监控哲学终态）

| 状态 | 信号 | 处置 |
|------|------|------|
| 正常干活 | session parts 在涨 / diff 在写 | **不打扰**，跑多久都行 |
| 等人回答 | parts 停 + 最后 assistant 文本是问句 | **answer.py 自动应答**续会话；同任务 >3 次升 L3 |
| 真卡死 | parts 停 + 无问句 + diff 静止 + 心跳静止 ≥20min | fail + retry |
| 死循环 | 同任务 60min 内派发 ≥3 次 | 阻断升 L3 |

关键区分：**"等人"和"卡死"外部表现相同（进程在、无产出），唯一区别是最后一条 assistant 文本是否为问句**。判错方向就是误杀（fail 一个正在等回答的 IDE）或挂死（永远等一个没人回答的问题）。

## opencode 会话机制（实测验证）

- **会话持久化在 SQLite**：`~/.local/share/opencode/opencode.db`，表 `session` / `part` / `message`。每条 assistant/user 消息是若干 part（text/reasoning/step-start/step-finish/tool）
- **续会话**：`opencode run --session <ses_xxx> "回答内容"` 在原会话上下文继续，IDE 记得之前所有内容（实测："你上一个问题是让我回复'收到'两个字"）
- **sessionID 获取**：`opencode run --format json` 每个 event 都带 `sessionID` 字段；dispatch_opencode.py 从 stdout 正则 `"sessionID"\s*:\s*"(ses_[^"]+)"` 抓取后写心跳 `session_id` 事件
- **辅助命令**：`opencode session list --format json`；`opencode export <sessionID>`；`--continue` 续最近会话、`--fork` 分叉

## 读库判活（第三信号 session_idle_min）

```sql
SELECT MAX(time_updated) FROM part WHERE session_id=?  -- 毫秒时间戳
```

parts 持续新增 = IDE 在 reasoning/调工具，**哪怕 diff 还没落盘**。这是比 git diff 更早、更强的活跃信号。`activity.session_idle_min(sid) < 20` → 判活，豁免卡死。

注意：`part.time_updated` 是**毫秒**，对比 `time.time()*1000`。

## 提问检测（detect_question）

读 session 最后一条 text part，同时满足：
1. 以 `？`/`?` 结尾（或尾部 80 字含问号）
2. 命中 marker（中英 26 个）：请告诉我/请确认/请选择/是否/需要我/要不要/你希望/请问/**先了解**/需要了解/需要知道/需要明确/还不清楚/请提供/请补充/无法确定/取决于/tell me/should i/do you want/need to know/which/would you like/clarify/what task/which task

**踩坑**：初版 marker 只有"请告诉我"类显式词，实测 IDE 常用"我需要先了解：1.你要完成什么任务？2.有什么约束吗？"——"先了解"这类间接词必须收录。判定规则宁滥勿缺：waiting 误报的代价只是多查一次库，漏报的代价是误杀。

## PM 自动应答策略

回答模板（朴素原则，不引入 LLM 二次决策）：
```
（PM 自动应答，第N次）请按任务卡执行，不要等待人工确认：
优先满足任务卡的验收标准；如仍有歧义，选择最贴近验收标准的方案继续，
并把你的假设写入任务卡备注。任务上下文：<任务卡摘要>
```

- **异步发射**：应答本身是一次新的 opencode run（可能几分钟），必须 `subprocess.Popen(start_new_session=True)` 落盘日志，**绝不阻塞监控主循环**。初版同步 `subprocess.run(timeout=300)` 直接把监控卡住 300s——已改
- **次数上限**：同任务 >3 次（`AUTODEV_MAX_ANSWERS`）→ 升 L3。连续提问说明任务卡本身有歧义，继续自动回答会偏离本意，该由人定夺
- **状态账本**：`~/.hermes/.autodev/answers/<task_id>.json` 记 count/last_question/last_ok

## 闭环实测（2026-08-26）

模拟：给 IDE 一个无上下文任务 → IDE 回问"1.你要完成什么具体任务？2.有什么约束？" → detect 捕获 waiting=True → 异步应答发射 → IDE 收到"按任务卡执行+假设写备注" → 创建目标文件 → 会话以"任务已完成"收尾。全程无人值守。

## dispatcher 配合

`dispatch_opencode.py` 在 subprocess.run 返回后从 output 抓 sessionID 写 `session_id` 心跳——这是 answer.py 反查会话的锚点。**没有这个心跳，answer 拿不到 session_id，整个链路失效**。新 IDE dispatcher 必须同样记录。
