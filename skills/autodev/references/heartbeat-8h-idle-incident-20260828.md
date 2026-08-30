# 心跳空转 8 小时事故根因链（2026-08-27/28）

**时间**：08-27 22:31 ~ 08-28 07:32，共 9 小时
**现象**：fallback 项目红灯互锁，每 30 分钟 cron 触发一次，但 9 轮里前 7 轮都不自决解锁 → 产线停摆
**根因**：4 层故障叠加，每一层都有独立修复

---

## 时间线（秒级精度，全日志取证）

| 时间 | 事件 | 来源 |
|------|------|------|
| 22:29:46 | T-1044 `git commit 7d644f3` — 实际完成 | git log |
| 22:30:47 | 清理钩子 SIGTERM → T-1044 被强制打回 pending | 08-27.log |
| **22:31:21** | monitor 60min 窗口内 T-1044 派发 3 次 + 仍 pending → **CHK-LOG-03 触发，写入 red_lock.json** | 08-27.log |
| 23:30 → 06:30 | 6 轮 cron，全部红灯拒绝。dispatch 日志全是 220 字节拒绝行 | dispatch log |
| 03:30/04:30 | cron 报告"已派发成功"（**虚报**，日志是拒绝） | cron output |
| 02:32 / 06:31 | cron 诊断出"T-1044 实际 completed"，但选择 L3 等用户 | cron output |
| **07:32** | 第 8 轮 cron 自决 L1：`monitor.py unlock` + 修 INDEX + 勾 PM 验收 | cron output |
| 07:32 agent 后 | 报告"派发已在后台排队"（**虚报**，无新 dispatch 日志） | cron output |

---

## 四层根因

### ① 物理层：清理钩子竞态（T-1047 修复）

`dispatch.py:_cleanup_on_kill` 收到 SIGTERM 时**无条件**把任务打回 pending。若 IDE 此时已完成 git commit，回退 → 死循环哨兵误判 → 红锁。

**修复**：清钩触发时比对该任务 git-baseline 与 HEAD，HEAD 已前进（有 commit）→ 跳过回退。
- 位置：`scripts/dispatch.py` `_ide_already_delivered` 函数 + 清钩钩子
- 测试：`tests/test_dispatch_cleanup_kill.py` 7/7 passed
- **PM 验收必查**：`grep -c "_ide_already_delivered" scripts/dispatch.py` 确认运行副本有代码

### ② 决策层：cron 无自决规则（T-1049 修复）

autodev 推进 cron (12bb541c03c3) 原来 `skills=[]`、prompt 也无红灯误报规则 → 每轮 agent 靠模型自由意志，保守轮次都 L3 等用户。

**修复**：
- `cronjob update 12bb541c03c3 skills=['autonomous-decision']`
- prompt 加"红灯互锁误报自决规则"：任务卡 completed + git 有新 commit → L1 自决 unlock → 修 INDEX + 勾 PM 验收 → 重新派发
- **08:30 已验证生效**（cron 自主派发 T-1049/T-1050）

### ③ 感知层：派发虚报（T-1048 修复）

`heartbeat_autodev.py:dispatch_pending` Popen 启动 execute.py 即 log "执行器已启动" 并返回 True，execute.py 被红灯拒绝时只在日志里写拒绝信息。agent 不看日志就报"已派发"。

**修复**：Popen 前检查 `monitor.red_locked()`，红灯 → 输出"🔴 红灯互锁拒绝派发"，返回 False。
- 位置：`scripts/heartbeat_autodev.py` `dispatch_pending` 函数
- 测试：`tests/test_heartbeat_dispatch_fix.py` 5/5 passed

### ④ 基础层：codex dispatcher 缺失（T-1050 修复）

`dispatchers/` 只有 opencode 和 pi-agent 的脚本，codex worker 在 config.json 里但没有 dispatcher → 派发给 codex 一律 rc=-1，误报 fake_execution P1 → 触发红灯。

**修复**：新建 `scripts/dispatchers/dispatch_codex.py`（参照 dispatch_opencode.py）+ 9 项测试全通过。

---

## 验收 Gotcha（重要）

PM 验收 IDE 交付时，**运行副本 `normdist/autodev` 脚本在 `scripts/` 下**，不是 `autodev/scripts/`。

路径写错 → grep 全空 → 误判"修复没同步"。我在这点上误判了三次，连累 PM 验收驳回。验收前必须：

```bash
cd /home/tony/.hermes/skills/normdist/autodev && ls scripts/
grep -c "<修复标记>" scripts/<file>.py
```

**commit ≠ 生效的另一种形态**：IDE 在 skills-repo 上 commit，但运行副本 `normdist/autodev` 不在同一个 worktree。验收必须 grep 运行副本代码，不能只看 `git log`。

---

## 决策漂移的本质

9 轮 cron 用了相同的证据（任务卡 completed + git 有 commit），7 轮给出"L3 上报"、1 轮给出"L1 自决"——同样的场景、同样的文件、不同的裁决，因为 LLM 模型采样漂移。

**根因不是"模型不稳定"，是"缺少硬规则"**。把"任务卡 completed + git 有新 commit → L1 自决 unlock"写成明确的规则，决策链就不再依赖 LLM 心情。

---

## 修复状态

| 卡 | 修复 | 状态 | 验证 |
|----|------|------|------|
| T-1047 | 清钩 git-baseline 判定 | completed | 运行副本 grep 2 处 ✓ |
| T-1048 | 红灯预检 | completed | 运行副本 grep 4 处 ✓ |
| T-1049 | cron 加自主决策规则 | completed | 08:30 cron 已触发新 prompt ✓ |
| T-1050 | codex dispatcher | completed | 运行副本 dispatcher 存在 + 9 测试 ✓ |

---

## 后续待办

- **T-1046（优化图标加载性能）** 当前状态 completed（之前派发被 codex 拒导致清钩回 pending，现 dispatcher 已修，需重新派发验收或确认原 commit 是否生效）
- **T-1047/1048/1050 的修复代码需在 skills-repo 上建 PR 回合并到 origin/main**（运行副本目前是 feat/autodev-v152-push 分支，比 main 多 T-1048 commit）