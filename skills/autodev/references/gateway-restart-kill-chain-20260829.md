# Gateway 重启连坐杀执行链 — 21:05 停线事故分析与三层修复

> 2026-08-29 张老师 20:18 / 21:05 两次报告"产线又停了"。同一根因两次触发。
> v1.7.2 修复（commit a9b3fc9）。

## 事故链（证据完整）

```
Hermes gateway 重启（升级/崩溃恢复）
→ SIGTERM 扫进程组（gateway 是会话首进程）
→ execute.py / dispatch.py / dispatch_opencode.py / opencode 全灭
→ dispatch.py 清理钩子记 "[清理钩子] dispatch 被信号 15 终止" + 任务回 pending（记 failed）
→ 重派只能等心跳 cron（30min 一次）→ 最长 36min 盲区
→ 任务累计 3 次"failed"（全是外因，非任务真失败）
→ check_redispatch 判死循环 → 红灯锁线 → 产线停
```

**实锤证据**：dispatch 被信号15杀的时间点与 `~/.hermes/logs/gateway-exit-diag.log` 的 `gateway.start` 记录比对——
- 15:27:43 dispatch 被杀 ↔ gateway 当分钟重启
- 20:24:42 dispatch 被杀 ↔ 20:24:55 gateway.start（13 秒差）

**诊断口诀**：怀疑连坐时，先 `grep -a '信号 15 终止' ~/.hermes/.autodev/logs/$(date +%F).log`，再比对 gateway-exit-diag.log 的重启时刻（注意 UTC→CST +8）。

## 为何心跳路径没死、手动路径死了

P2-2 修复（1.6.6）只给 `heartbeat_autodev.py` 的 Popen 加了 `start_new_session=True`。
但 **PM 手动派发走的是 execute.py 的 `subprocess.call(cmd)`——裸调用，挂在 agent/gateway 进程组下**。
gateway 一重启，心跳路径活、手动路径死。同一台机器两套存活语义。

## 三层修复（v1.7.2）

| 项 | 文件 | 修复 |
|----|------|------|
| **P0-D 进程组脱离** | execute.py | `subprocess.call(cmd, start_new_session=True)` — 整条执行链脱离调用方会话。daemon 死它也活，gateway 死它也活 |
| **P0-E 守望续跑** | monitor.py `_ensure_production_running()` | daemon 每轮巡检（active 时）发现「有 pending + 无 dispatch 进程 + 无红灯锁 + 距上次拉起 ≥120s」→ 自动拉起 execute.py（Popen + start_new_session）。盲区从 30min 缩到 1 个巡检周期（30s）。冷却文件 `~/.hermes/.autodev/respawn-{project}.ts` 防循环拉起 |
| **P0-F 死循环外因豁免** | monitor.py `check_redispatch()` | 窗口内过半失败带「信号 15 终止 / dispatch 进程被终止」标记 → 放行不锁线。全部外因才放行太严（有一次超时误判就失效），过半是实测校准的口径 |

**P0-E 实弹验证**：21:10:12 daemon 自动发现 T-1086 pending 无 dispatch → 拉起 execute → pi-agent 认领 → 当晚完成。全程无人工介入。

## 设计要点

1. **execute 链的存活语义必须是"自治"**——任何上层（agent 会话/gateway/daemon/心跳）死掉都不能连坐。两处保证：execute.py 的 start_new_session（对上）+ daemon 守望（对下补偿）。
2. **外因失败与内因失败必须区分计费**——任务被信号15杀不是任务失败，不应累计进死循环阈值。判定依据是日志里的终止标记，不是 attempt 计数。
3. **红灯锁激活时禁用守望续跑**——停线状态人工复位优先，自动续跑会绕过安灯语义。

## pi-agent Provider 切换流程（同日附带）

Agnes 余额耗尽（403 `insufficient_user_quota`，剩 $0.0129 < 单次 $0.0198）→ pi 全部命令挂死在唯一 provider。切换到 new-api 的完整流程：

1. **`~/.pi/agent/models.json`** 加 provider 块：`{"baseUrl": "http://10.28.9.6:3000/v1", "api": "openai-completions", "apiKey": "<key>", "models": [{"id": "Qwen/Qwen3.8-27B", ...}]}`
   - ⚠️ apiKey 为空串会导致 **schema 校验失败，整个 models.json 拒载**（报 `apiKey: not have fewer than 1 characters`，pi 报 "No models available" 而不是指向真因）
   - ⚠️ key 不在 shell env（hermes .env 不透传给终端）——从 `/home/tony/.hermes/.env` 的 `NEW_API_KEY=` 行读
2. **`~/.pi/agent/settings.json`** 改默认 provider/model（`{"provider": "new-api", "model": "Qwen/Qwen3.8-27B"}`）——只影响裸 `pi -p` 调用
3. **`dispatchers/dispatch_pi-agent.py` 的 PI_PROVIDER/PI_MODEL 必须同步改**——CLI 显式 `--provider` 传参优先级最高，覆盖 settings.json。漏改这处 = 派发仍走旧 provider 403
4. 验证：`pi --provider new-api --model 'Qwen/Qwen3.8-27B' -p "回复ok"` → 再派一个 S 级真任务实弹

切换后 pi-agent 首单实弹（T-1086 收尾：补 import + commit）一次通过。
