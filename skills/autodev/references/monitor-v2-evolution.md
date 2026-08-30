# 监控体系 v2 演进与最终架构（2026-08-27 定稿，v1.5.1）

> 本文件是 `references/monitor-v2-design.md` 的续篇：当日 12:28 review 之后的三次架构修正。
> 初稿的旗子判据（autodev_active）架构已被推翻，**以本文件为准**。
> monitor-v2-design.md 仍有效的部分：三盲区根因（OPT-008 幽灵派发四环）、CHK 块语法、
> 自愈闭环实证、技能发布流。

## 一、设计决策时间线（12:28 之后三次修正，最终态）

1. **12:28 review**：张老师要求自查。发现三缺口：P0-1 红灯停线无互锁（心跳 30min 后
   自动复活产线）、P0-2 daemon 状态不持久化（重启计数清零+重复建卡）、P1-1 RCA 无静默期。
2. **12:30–12:34 OS 级方案试装又撤回**：systemd user service 全部装好验证完（active running），
   张老师裁定**监控留在 AutoDev 技能内**（"放到技能集里面……毕竟监控运行在 AutoDev 技能里"）。
   服务已 disable+删除。教训：监控者独立于产线脚本 ≠ 独立于 Hermes；代码修复与托管方式
   是正交决策——修复保留（互锁/落盘/静默），托管回退，损失最小。
3. **12:35 定稿（现行架构）**：monitor **彻底解耦**——不由 execute.py 拉起、不读旗子；
   **一旦调用 AutoDev 技能就 ensure 拉起**，与其他脚本零关联；自主感知有活无活。
4. **12:38 下班机制**：项目所有任务完成 / 心跳三轮找不到优化点（最终体现为任务池
   无 in_progress/pending 卡）→ 连续 3 轮守夜确认（15min 窗口防建卡间隙误退）→
   daemon 优雅退出；下次技能调用 ensure 再拉起。monitor 生命周期=产线生命周期，不空转。
5. **12:40 飞书周期简报**：每轮巡检后发监控结果简报（二态：一切正常/异常清单），
   初定 1 分钟一次。1min×24h≈1400 条/天，跑半天嫌吵可改 `green_silence` 或拉长间隔。

## 二、现行实现映射（v1.5.1，独立运作架构）

| 设计 | 实现 | 位置 |
|------|------|------|
| 技能调用即启动 | **PM 加载技能后第一步**：`monitor.py ensure --project X`（幂等：在跑 no-op，没跑后台拉起） | `_cmd_ensure` / `daemon_running` |
| 自主感知（替代旗子） | `_has_work`: dispatch 进程在跑 or 池中有 in_progress/pending 卡 → active | `_has_work` |
| 双周期 | active=30s 全量巡检；idle=300s 守夜（只巡 CHK-HERMES 层——IDE/LOG/CARD 依赖产线状态，idle 无意义） | cmd_daemon |
| 下班机制 | 连续 3 轮守夜（IDLE_EXIT_ROUNDS=3）无工作 → 优雅退出+清 pid 锁 | cmd_daemon idle_streak |
| **红灯互锁** | 停线落 `red_lock.json`；execute.py 启动即拒（**rc=3**）；人工 `monitor.py unlock` 才恢复（安全 E-stop 惯例：互锁必须人工复位）；`lockstat` 查锁 | `_set_red_lock`/`red_locked` |
| RCA 链 | 同指纹黄灯连续 3 轮 / 任何红灯 → `rca.py`；**4h 静默期**（RCA_SILENCE_SEC）同指纹不重复建卡 | `_fire_rca` / rca.py |
| 状态落盘 | fail_streaks / rca_silence → `monitor_state.json`，进程重启不丢 | `_load/_save_state` |
| 单实例锁 | `monitor.pid` + os.kill(pid,0) 活性探测；陈旧锁自动接管 | `_acquire/_release_singleton` |
| 优雅停 | `signal.signal(SIGTERM, raise KeyboardInterrupt)` 复用统一退出路径（清锁+落日志） | cmd_daemon |
| 飞书简报 | 每轮后 `send_digest()`：✅一切正常 / ⚠️异常清单（🟡🔴分级）/ 🔴互锁状态；60s 间隔（config `monitor_digest_interval_sec`）；`AUTODEV_MONITOR_DIGEST=0` 全关 / `green_silence` 只报异常 | `_send_digest` / notify.py `send_digest`（无任务级去重） |
| 日志留存 | `housekeeping_logs()` 按文件名日期清超期 monitor-*.log；daemon 每日首轮跑；主日志=生产账本不清 | cmd_daemon |
| execute.py 职责 | 回归纯编排：红灯互锁检查 → monitor run 体检 → dispatch（**不再拉 daemon/不碰旗子**） | execute.py |

## 三、当日新坑（会再犯的那种）

- **SIGTERM 默认杀进程不清资源**：daemon 必须 `signal.signal(SIGTERM, raise KeyboardInterrupt)`
  走 finally 清 pid 锁，否则 stop 后锁残留（陈旧锁虽可被接管，但日志/状态不完整）。
- **pgrep -f 会匹配到自己的 shell 包装**：验证进程存活时用精确 pattern
  （`pgrep -af 'python3.*monitor.py'`）或加 `| grep -v pgrep`。
- **方案反复是常态**：OS 级 systemd 全装好验证完又撤回。把"代码修复"与"托管方式"
  分开决策，回退托管不回退修复。
- **简报去重陷阱**：复用 notify.py 的 `notify()` 发周期简报会被任务级去重挡住
  （同 status 只发一次）——周期简报必须用新增的 `send_digest()`（直发无去重）。

## 四、遗留优化池（未做，勿当已完成）

- 日志窗口按时间而非行数（tail=200 忙闲采样不均）
- 黄灯自愈加每小时上限（防"自愈→引起新问题→再自愈"空转）
- 阈值（30s/3轮/20次）拍脑袋定的：跑一周按 monitor 日志真实分布再调
- daemon 无 watchdog（OS 级撤回后此问题挂起；心跳四卡可覆盖）

## 五、验证配方（v1.5.1 回归用）

```bash
cd ~/.hermes/skills/normdist/autodev/scripts
python3 -m py_compile monitor.py execute.py rca.py notify.py
# checklist 解析（应 11 项）
python3 -c "import monitor; print(len(monitor.load_checklists('fallback')))"
# ensure 幂等（第二次应报"已在跑"）
python3 monitor.py ensure --project fallback && sleep 2 && python3 monitor.py ensure --project fallback
# 红灯互锁链：造锁 → execute 拒(rc=3) → unlock 复位
python3 -c "import monitor; monitor._set_red_lock('test', [{'id':'CHK-CARD-01','detail':'x'}])"
python3 execute.py --project fallback --pool; echo rc=$?   # 应 rc=3
python3 monitor.py unlock --project fallback
# 优雅停 + 锁释放
python3 monitor.py stop; sleep 2; ls ~/.hermes/.autodev/monitor.pid 2>/dev/null || echo "锁已清"
```
