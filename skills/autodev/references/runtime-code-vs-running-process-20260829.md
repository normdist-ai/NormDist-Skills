# 运行中进程 vs 磁盘代码 + 进程组隔离（2026-08-29 停线复盘后续）

> 配套 `retro-20260829.md`。复盘修完 6 项后恢复产线时又踩出 3 个新坑，
> 全部属于「修好了但没生效」这一类——**修复动作本身没错，缺的是让修复生效的那一步**。

## 坑 1：磁盘代码 ≠ 运行进程（最常见，已实测一次）

**现象**：16:30 的红灯锁签名是 `CHK-LOG-03:loops=[('REQ-20260829-002', 'ghost')]`，
而 P1-1 修复（REQ/RQA 永不进死循环哨兵）明确已豁免这个签名。锁是 16:30:16 写的，
代码是 15:40 改的——**代码对，进程不对**。

**根因**：monitor daemon 是常驻进程。patch 了 `monitor.py` 源文件，运行中的 daemon
不重读磁盘。它跑的还是旧字节码，所以照样写红灯。

**铁律：改完常驻脚本必须重启，否则等于没改。**

```bash
cd ~/.hermes/skills/normdist/autodev/scripts
pkill -f 'monitor.py daemon --project X'
python3 monitor.py ensure --project X   # 幂等，已存在则 no-op
```

**验证判据（三选一，任一不满足 = 新代码未生效）**：
1. `ps -o pid,lstart -C python3 | grep daemon` —— 启动时间必须晚于 `ls -l monitor.py` 的修改时间
2. 直接跑一次被改的函数（绕开 daemon）：`python3 -c "from monitor import check_redispatch; print(check_redispatch('X'))"` 看是否符合新逻辑
3. 若红灯还在，看 `red_lock.json` 的 `ts` 是否早于代码修改时间——早于 = 陈旧锁，解锁即可；晚于 = 新代码仍有问题

## 坑 2：心跳派发的任务链整条静默死亡（P2-2）

**现象**：16:30:12 日志完整记录 `T-1085 claimed by opencode` → `T-1085 → in_progress` →
`[自决] 分配: T-1085 → opencode` → `opencode 使用模型: opencode/hy3-free`，
然后 **`ps` 全空、无 exit code、卡回到 pending**。claim 和分配都成功了，进程却没了。

**根因**：`heartbeat_autodev.py` 用 `Popen(execute_cmd, ...)` 起 execute.py 时**没加
`start_new_session=True`**。execute.py 继承 cron agent 的进程组；cron 任务结束时
清理自己的进程组 → execute.py / dispatch.py / opencode 整条链被 SIGTERM。

**与 P2-1(exit 241) 的区别**：
| | P2-1 | P2-2 |
|---|---|---|
| 退出码 | 241 (SIGABRT) | 无（进程组被杀） |
| 有失败日志 | 有（派发失败 rc=241） | **完全没有**，只有「派发成功后静默死亡」 |
| 根因 | IDE 崩溃（疑似内存） | 父层进程组被清理 |
| 排查入口 | 查 exit code 分布 | 查「claim 成功但进程消失」 |

**修复**：Popen 加 `start_new_session=True`。

**验证判据**：起任务后看 `ps -o pid,ppid -p <execute_pid>`——
**ppid 应为 systemd(1016) 或 1，不是 cron agent 的 pid**。ppid 是 agent 说明隔离没生效，
cron 一结束仍会连杀。

> 教训迁移：凡是用 Popen 起「要在父进程死后继续跑」的子进程（cron、后台任务、
> 派发链），都必须显式 `start_new_session=True`。这是进程组语义，不是 Python 细节。

## 坑 3：daemon 重启不自动清陈旧红灯

**现象**：16:28 手工解锁成功，16:30 红灯又锁（同一签名）。

**根因**：`cmd_daemon` 明确注释「红灯锁不清——必须人工复位（P0-1 互锁语义）」。
这是有意设计（防止误清导致产线假恢复），但在「修复了根因 + 重启了 daemon」的场景下
变成障碍：新进程带着陈旧锁启动，报「红灯停线」。

**处置顺序（已验证有效）**：
1. 先确认代码真的修好了（跑函数、看时间戳）——**顺序不能反**，否则清完锁还会锁
2. `python3 monitor.py lockstat --project X` 看完整锁内容 + `ts`
3. `python3 monitor.py unlock --project X`
4. 再重启 daemon
5. 观察一轮巡检确认不再重锁

**候选改进（未落地）**：daemon 启动时若发现红锁 `ts` 早于自身启动时间且 checklist
重跑无红灯命中，可自动清。但这是放宽人工复位语义，需张老师拍板——当前保持
「人工复位」设计不变。

## 恢复产线的正确顺序（复盘后 4 次返工总结）

```
1. 修代码        （技能脚本内，不占 IDE）
2. 编译 + 跑函数   （py_compile + import 后直接调用被改函数，别等 daemon）
3. 解锁          （先确认代码对了再解锁）
4. 重启 daemon   （让新代码生效——最容易漏的一步）
5. 复位卡/worker  （sync_index.py retry + workers.json 置 idle）
6. 重派          （execute.py --task-id X）
7. 验进程树存活   （ppid 隔离 + ps 确认，而不是只看日志里的 claim 成功）
```

**最容易漏的两步是 2 和 4**：跳 2 就不知道修没修对，跳 4 就等于白改。
本次实际花了 4 轮才把这 7 步走全（16:28 解锁→16:30 重锁→查代码→16:55 解锁→再派）。

## 快速诊断表

| 症状 | 第一步查 | 结论 |
|------|---------|------|
| 修了代码行为没变 | `ps -o lstart` vs `ls -l 脚本` | 进程比代码旧 → 重启 |
| 红灯停线但代码已豁免 | `red_lock.json` 的 `ts` | 早于修复 → 陈旧锁，解锁 |
| claim 成功但进程消失 | `ps -o ppid -p <pid>` | ppid 是 agent → 缺 `start_new_session` |
| 派发失败 rc=241 | `free -m` + exit code | 崩溃，与父层无关，查内存 |
| 派发失败 rc=1 无原因 | dispatch 日志尾部 | 看 output 片段（可观测性铁律） |
