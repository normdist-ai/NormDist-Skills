# 自动派发依赖闸门缺失 + worker 自愈判据缺陷 + IDE 自撰测试盲区（2026-08-29）

> 项目: fallback | 相关卡: T-1080（交付带回归）/ T-1081·T-1082（建在脏地基上）/ T-1084（回归修复卡）
> 状态: 本 reference 为待修复缺陷记录，代码未改

## 事故回放

REQ-20260829-002（日志系统建立健全）拆出 T-1079 ~ T-1083 五张卡。依赖关系写在需求卡散文里：
T-1080 → T-1081 → T-1082 → T-1083，T-1079 独立。

12:59 派 T-1080。13:16 IDE commit `d46b558`（latency 修复），但 CHECK 三次全败 → 标 failed。
13:33 autodev 心跳 cron 自动推进，扫到 5 个 pending 盲派 T-1081 + T-1082——
**此时 T-1080 已确认带回归未验收**，两张卡立刻建在脏地基上。
13:40 才建 T-1084（P0 回归修复），但两个 worker 已被占满，修不上队。

## 盲点 A：自动派发无依赖闸门

`heartbeat_autodev.py` 的派发条件只有三条：`in_progress==0`、有 pending、有 idle worker。
无依赖概念——不看卡片之间的前后关系，FIFO 盲派。

依赖写在**需求卡散文**里，卡片头部没有机器可解析的字段，派发器看不到。

后果：P0 回归未修，两张依赖卡已跑在回归代码上。按安灯原则本应先停线修 T-1084。

**修复方向（建议）**：派发处加依赖闸门——卡片头部声明 `依赖: T-XXXX` 时，
依赖未 `done` 则跳过该卡并记日志。闸门要落进 pipeline（铁律18：checklist 不进提示词），
不要写成给 IDE 的提示词。

## 盲点 B：worker 僵尸自愈判据有缺陷

`dispatch.py` 的 `_heal_zombie_worker` + RC2 自愈逻辑已存在，但今天三次没触发
（12:53 派 T-1080 被拒；13:33 派 T-1081/T-1082 前同类问题）。

| 分支 | 判据 | 缺陷 |
|---|---|---|
| `_heal_zombie_worker` | `pgrep -f "opencode run\|pi.*run"` 有输出即算活 | 全局判断，不区分任务归属。机器上有任何 IDE 进程在跑，busy worker 永不判僵尸 |
| RC2 | 心跳 > `STALE_BUSY_SECONDS` = 600s | 阈值过宽。IDE commit 交付后仍在收尾（写卡片/跑测试/写 CHANGELOG），worker 保持 busy 10~20 分钟；新派发在这个窗口内被拒 |

真实场景：T-1079 于 12:50 commit，但 IDE 仍在收尾 → 12:53 派 T-1080 →
`[自决] Worker 非 idle: opencode status=busy` → 派发失败。等约 20 分钟后 worker 才自然释放。

**修复方向**：`pgrep` 改为匹配任务标识（`opencode run.*<TASK_ID>`）只认该 worker 自己的进程；
或派发前先判"该 worker 声称的 current_task 是否真有活跃进程"，没有则直接复位而非拒派。
彻底方案是让 IDE 交付时主动释放 worker，把 busy→idle 绑到交付动作上而非靠超时推断。

**验收判据**：IDE commit 交付后的下一个派发窗口内，新卡片能派上（而非被拒）。

## 验收盲点 C：IDE 自撰测试全绿 ≠ 回归干净

T-1080 的 `tests/test_T1080_latency.py` **3 passed**，掩盖了真实回归：
完整 pytest 暴露 `test_T1042_stream_sse.py::test_stream_records_usage_stats` 失败，
`captured == {}`（spy 完全没被调用）——流式成功路径的 usage_stats **完全缺失**。

根因：`app/api/gateway.py` 的 `finally` 块里
```python
error_class = classify_error(error_message, getattr(e, 'status_code', None))  # ← e 未绑定
```
`e` 只在 `except AdapterError as e` / `except Exception as e` 绑定，**成功请求也走 finally**
→ `UnboundLocalError` → `_record_usage` 被跳过。

**修复**：`try` 之前初始化 `status_code: int | None = None`，
`except` 分支内赋值 `status_code = getattr(e, 'status_code', None)`，
finally 中调 `classify_error(error_message, status_code)`。

**PM 验收必须跑完整回归，不能只看新增测试**。IDE 自撰测试只证明"新逻辑对了"，
不证明"没弄坏旧的"。T-1080 就是在这个环节漏的——完整 pytest 才暴露 `test_T1042_stream_sse` 回归。

判别「spy 捕获空 dict」的两类原因：

1. **签名变更导致 spy TypeError** — `captured == {}` 且 spy 里写死了位置参数个数。
   对照改动前后签名：`git show <基线>:app/api/gateway.py | sed -n '/^def _record_usage/,/^):$/p'`
   T-1080 新增 3 个带默认值参数（`first_token_ms=0 / attempt_count=1 / error_class=""`），
   属向后兼容；但 spy 若按旧签名写死调用，仍可能 TypeError。
2. **调用被异常跳过** — 签名没变但 `captured == {}`，查运行时异常（本次即 UnboundLocalError）。

**跨任务超前引用陷阱**：T-1080 的实现引用了 T-1082 的 `error_class` 模块
（`app/core/error_class.py` 当时已存在）。IDE 实现一个任务时引用了另一个任务声明的模块。
派发卡里要显式声明依赖，否则依赖链断在验收环节才暴露。

## 顺带：pgrep 误杀跨项目进程

`pgrep -f 'uvicorn app.main'` 匹配到 **Lwms3** 的 uvicorn 进程（PID 124936，端口 8030）——
两个项目模块路径同为 `app.main:app`。当时差点误杀，随后确认了 3003 的 `ss` 无监听。

**防护**：pgrep 前用 `ss -tlnp | grep ':<port>' | grep -oP 'pid=\K[0-9]+'` 定位实际 PID；
或匹配包含项目路径的完整 cmdline。

## 关联

- `references/check-fail-triage-20260829.md` — CHECK 失败逐项核实（一真一假案例）
- `references/acceptance-real-format-and-ledger-pitfalls-20260829.md` — 实弹验收方法论
- `references/verify-ci-pitfalls.md` — verify.py 误判场景
- `references/dispatch-concurrency-race.md` — 派发前三查
- `references/post-oom-recovery-procedure.md` — 三重残留清理顺序
- 铁律18 — checklist 必须进 pipeline 不进提示词（依赖闸门也必须进 pipeline）
- 安灯原则 — T-1080 带回归应先停线修 T-1084，而不是让依赖卡继续跑
