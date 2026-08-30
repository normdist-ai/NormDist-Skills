# 前台派发超时杀进程树 → in_progress 僵尸死锁（2026-08-28 T-1060）

## 现象
- T-1060 派发后近 1 小时零产出（无 commit、无代码变更）
- monitor 13 项检查全绿，无任何报警
- 心跳 cron 每半小时 SILENT（"in_progress>0 不打扰"）
- 张老师 17:37 发现并定性："**一小时没产出本身就是异常**"

## 根因链（四因子叠加）
1. **PM 用前台 terminal 跑 execute.py**——前台命令 180s 硬超时，超时后 Hermes 杀掉整棵进程树（execute.py → monitor run → dispatch.py → opencode CLI）
2. IDE 死于代码分析期（16:37 最后活动，一行代码没写）
3. **monitor 盲区**：13 项检查无「in_progress 但 IDE 进程已死」检测项。孤儿卡检测只查"无 claims/{id}.json"，而这次 claim 在、进程死 → 不触发
4. **心跳盲区**：in_progress>0 → 按规则跳过派工（不打扰），每次心跳都"正常跳过"

→ 卡片滞留 in_progress + 无人干活 + 监控全绿 + 心跳沉默 = 静默死锁

## 诊断命令（下次直接用）
```bash
# 1. IDE 最后真实活动时间（opencode.db part 表，毫秒时间戳）
S=$(sqlite3 ~/.local/share/opencode/opencode.db "SELECT id FROM session WHERE directory='/home/tony/projects/<repo>' ORDER BY time_created DESC LIMIT 1;")
sqlite3 ~/.local/share/opencode/opencode.db "SELECT p.time_created, substr(replace(p.data, char(10),' '),1,200) FROM part p JOIN message m ON p.message_id=m.id WHERE m.session_id='$S' ORDER BY p.time_created DESC LIMIT 3;"

# 2. activity 心跳（比 IDE 会话表更直接暴露停滞）
cat ~/.hermes/.autodev/activity/<project>-<T-ID>.jsonl

# 3. dispatch/opencode 进程是否存活
ps aux | grep -E "dispatch\.py|opencode run" | grep -v grep

# 4. git 是否有产出
git -C /home/tony/projects/<repo> log --oneline -3
```
判定：activity.jsonl 最后心跳 / IDE 最后 part 距今 >10min 且无 dispatch 进程 → 僵尸卡。

## 恢复流程（17:39 实测有效）
```bash
S=~/.hermes/skills/normdist/autodev/scripts
# 1. 释放 worker（注意参数顺序：project task_id name）
python3 $S/worker_manager.py release fallback T-1060 opencode
# 2. INDEX.md 对应行状态回退 in_progress → pending
# 3. 清 claim
rm -f ~/.hermes/.autodev/claims/T-1060.json
# 4. 重派——必须 background！
#    terminal(background=true): python3 $S/execute.py --project fallback --task-id T-1060
# 5. 若 monitor daemon 已下班（3 轮无活自动退出，日志见"产线收工确认"）：
python3 $S/monitor.py ensure --project fallback
```
重派后 30s 内确认 dispatch.py + "opencode run" 进程存在；2 分钟后查 IDE 会话 part 有新活动。

## 预防（两道闸）
1. **铁律 16**：execute.py/dispatch.py 一律 `terminal(background=true)`，永不前台
2. **monitor 增强待办**：新增检查项「in_progress 任务 activity.jsonl 心跳 >10min 无更新 → 🔴 僵尸卡报警 + 自愈（release + 回退 pending + 重派）」；heartbeat_autodev.py 的"in_progress>0 跳过"同样要加 activity 新鲜度前置判断

## 关键认知
- **in_progress ≠ 在干活**。跳过派工前必须验活（activity 心跳新鲜度）
- 监控"全绿"只说明检查项覆盖范围内没事，不等于产线有产出；**产出导向指标（commit / 卡片状态推进）必须进监控**
- claim 文件存在只代表"曾经派发"，不代表"进程活着"
