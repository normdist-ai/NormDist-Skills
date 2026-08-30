# 任务卡长度卫生与派发拆步

> 2026-08-27 会话固化：T-1026 原卡 2951 字/3 个 bug 揉合 → pi-agent 两次启动即死（08:14 重派 + 08:27 andon 自愈）。
> 根因：IDE 读指令失焦。治本已上线 `_enrich_steps_from_detail`，但实测**治本没治完**。

## 任务卡撰写规范（PM 侧）

| 规则 | 说明 | 反例 |
|------|------|------|
| 单一关注点 | 一张卡只写一个 bug/一个需求 | T-1026 揉合 3 个 bug（reasoning 空 content + failover 404 + 独有模型路由） |
| 长度上限 | 单张卡 ≤ 1000 字符；超过则**必须拆卡**而非依赖自动拆步 | T-1028/1029/1030 仍各 3000 字，拆步只出 1 子步骤 |
| 句式 | 用 `。` 句号分段，每句 ≤ 100 字 | `①xxx②xxx③xxx` 枚举写一整句，拆步器识别不到 |
| 长描述场景 | 复杂背景/验收 → 写进 specs/ 规格文档，卡里只写"参考：specs/xxx.md" | T-1026 把所有诊断证据塞进任务卡 |

## 拆步器局限（`dispatch.py._enrich_steps_from_detail`，2026-08-27 现状）

- **只认** `。！？；;` 切分
- **实测 3000 字只拆 1 子步骤**：T-1028/1029/1030 描述全是 `①xxx②xxx③xxx` 枚举 + 中文逗号写长句，整段无句号
- **待修**：同时识别 `①②③④⑤⑥⑦⑧⑨⑩`、`A.` `B.` 枚举 + 中文逗号；子步骤上限从 200 字降到 100 字（IDE 单步舒适阈值）

## andon 僵尸误伤判据（`monitor.py`，2026-08-27 RQA-004 误伤）

**误伤根因**：andon 检查时 IDE 进程已**自然退出**（`exit_code=0` 已写入日志），但 monitor 用"ps 找不到 PID"判僵尸并 fail+retry，把已完成任务判成失败。

**判据**：

| 信号 | 含义 |
|------|------|
| `ps` 找不到 PID + **activity.jsonl 末条是 `run_finished exit_code=0`** | ✅ 正常完成，**不判僵尸**，应 `done` 而不是 `fail` |
| `ps` 找不到 PID + activity.jsonl 末条是 `run_started`（零后续） | ❌ 真僵尸，应 fail+retry |
| `ps` 找不到 PID + claims/{id}.json 存在 | ⚠️ 可能是僵尸也可能是正常完成——必须交叉 activity.jsonl 判 |

## 额度耗尽语义（fallback 专用，2026-08-27 张老师明确）

- 429 insufficient balance = **预期行为**，不是故障，不触发 andon 安灯
- Fallback 核心定位 = 聚合各家免费额度，一家耗尽 Router 自动 failover 到别家
- 检测到额度耗尽 = 正常工作；Router 未触发 failover 才是真 bug
- 相关日志：`logs/fallback-3003.log`，grep `429|Failover`

## 治本优先级

1. **任务卡侧**：PM 建卡遵守"单一关注点 + ≤1000 字"，最长治本
2. **拆步器**：扩充识别字符集 + 降上限 100 字
3. **andon**：加 `run_finished exit_code=0` 防误伤