# 活跃度监控设计（activity.py）

> 版本: 1.0 | 日期: 2026-08-26 | 依据: 张老师 22:41 定规则
> 关联: SKILL.md「不打扰/踢一脚」规则表 / monitor.py / activity.py / dispatchers/*

## 张老师规则原文（设计依据）

> 如果你给了他一个大的任务，这个是没问题的，他执行时间很长也没问题。你关键是你的监控脚本能不能判断他仍然在持续的工作。如果你能判断他在持续的工作，就应该允许他继续的工作，而不是去强制的打断它，除非你监控到异常，比如说：1. 它进入死循环了 2. 它卡死了。那你可以去打断它

核心转变：**判断「还在干活吗」，而不是「跑了多久」**。超时判死与死循环防护是同一把尺的两面——尺子拉长防不了死循环，缩短就误杀长任务。必须换判据：产出。

## 三类故障（互斥）

| 故障类 | 信号 | 判定 | 处置 |
|--------|------|------|------|
| 僵尸 | worker 进程不存在 | `worker_alive()`=False（claim 后 2min 宽限） | fail+retry |
| 卡死 | 进程在但双静止 | diff 无产出 **且** 心跳静止 ≥20min | fail+retry |
| 死循环 | 派发层反复重派不收敛 | 60min 内同任务派发 ≥3 次（末次距今 ≥10min，防自愈污染哨兵） | 标 failed 阻断 |

长任务持续产出 → 三类全不命中 → **永不打断**。

## activity.py 双信号

1. **diff 活跃度**：claim 时写 `{task_id}.git-baseline`（SHA），`git diff --stat <baseline>...HEAD` 有变更 = 有产出
2. **IDE 心跳**：dispatcher 写 `~/.hermes/.autodev/activity/{project}-{task_id}.jsonl`，每行 `{"ts":..., "event":...}`

心跳注入点（opencode / pi-agent 两个 dispatcher 相同）：
- `run_started`（链启动）
- `model_switch`（模型回退 = 持续工作证据）
- `run_finished`（终态）

卡死 = `diff_active == False` **且** `heartbeat_idle_min >= IDLE_WARN`（默认 20min）。

## 双重超时

- **任务级**：`dispatch.py _task_timeout()` 默认 1800s（L 级），显式传 ≥60s 的保留。**只防 IDE 自身死锁**，不判卡死
- **IDE 级**：`subprocess timeout`（模型链各候选共享）

## 实施中发现并修复的三个 bug（普遍性教训）

1. **状态归一化缺失**：INDEX.md 中文状态（`[进行中: 执行`）与代码英文（`in_progress`）比较**永不匹配**——monitor 僵尸分支上线以来从未进入过，此前全靠 dispatch 超时兜底。修复：`check_cards` 入口加 `_norm_status` 归一化。教训：跨层状态比较必须归一化，且用真实 INDEX 数据验证分支可达
2. **INDEX 表格空行截断**：`_read_index_rows` 遇空行置 `in_table=False`，中部一个空行后 39/54 行任务对 sync_index 全不可见（retry/fail 报"任务不存在"，T-1013 两小时排障根因）。修复：空行 `continue` 不终止表格。教训：表格解析器容忍中部空行；用 `grep -c '^| T-' INDEX.md` 对比解析器返回行数做回归
3. **dispatcher 子进程 import**：subprocess 调 `dispatchers/dispatch_x.py` 时 `sys.path[0]=dispatchers/`，`import activity`（scripts/ 下）ModuleNotFoundError。修复：文件头 `sys.path.insert(0, str(Path(__file__).resolve().parent.parent))`。教训：`python3 -c "from dispatchers... import"` 直测**测不出**（cwd 不同），必须按真实 subprocess 方式验证

## 验证案例：T-1013（L 级，多表迁移+路由+CRUD）

- 修复前：600s 超时两连杀（22:27 / 22:38），同一任务反复派发失败
- 修复后：1800s + 状态归一化 + INDEX 截断修复 → **一次通过**（23:31 completed，commit f38aa1d）
- 心跳账本全程可见 run_started → run_finished

## 环境变量

| 变量 | 默认 | 用途 |
|------|------|------|
| `AUTODEV_IDLE_WARN` | 20 | 双静止判卡死分钟数 |
| `AUTODEV_IDLE_TIMEOUT` | 1800 | 任务级超时秒数 |
