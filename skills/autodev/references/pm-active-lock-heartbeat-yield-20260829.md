# PM 活跃锁：心跳让位于手动派发/验收（2026-08-29）

## 张老师定则（原话）

> 心跳机制只是踢一脚。如果当时 AutoDev 正在工作，则心跳不打扰现有工作。

这是 T-1060「不打扰」规则的补全：**"AutoDev 正在工作"不仅指有 in_progress 卡，
也包括 PM（Hermes 会话）正在手动派发/验收的时刻。**

## 事故时间线（13:20–13:34）

```
13:20  T-1080 verify 3 次重试全败 → 卡片标 failed
       （IDE 实际已交付 d46b558；败因=预存 e2e 环境数据污染，
        详见 acceptance-regression-vs-preexisting-20260829.md）
13:33  心跳：状态机 planning → executing
13:34  心跳：count_in_progress_tasks() = 0（T-1080 刚被判 failed）
       → 判定"系统空闲" → dispatch_pending()
       → 派发 T-1081/T-1082 —— 而 PM 正在验收 T-1080、准备建 T-1084
```

后果双重：
1. **撞车**：PM 手动流程与心跳自动派发并发操作同一 INDEX/workers.json
2. **依赖被跳过**：T-1081 规格写明"依赖 T-1080 验收"，心跳不读依赖字段，
   地基卡（T-1080）带回归未验收，上层卡已在建

## 根因

T-1060 的判据只有两个：`in_progress > 0` 或 worker 全忙。**PM 的会话活跃度
对心跳完全不可见**——PM 验收中的卡恰恰处于 failed/pending 状态，两个判据
全部落空，心跳必然误判空闲。

## 修复：PM 活跃锁（三件套，已实装）

| 文件 | 改动 |
|------|------|
| `monitor.py` | 锁原语：`pm_acquire_lock(task_id)` / `pm_release_lock()` / `pm_lock_active()`；锁文件 `~/.hermes/.autodev/pm_active_lock.json`，**TTL 30 分钟自动过期**（防 PM 崩溃死锁） |
| `execute.py` | 手动模式（argv 含 `--task-id`）自动上锁，`finally` 清锁；全自动模式（无 `--task-id`）即心跳路径本身，不上锁 |
| `heartbeat_autodev.py` | executing 阶段派发前查锁：有锁 → 跳过本轮派发 + `info` 记日志（安灯体检等只读环节保留） |

验证四态（全过）：无锁放行 / 上锁生效 / 过期锁自动清 / 主动清锁。

## 已知限制（重要）

锁只覆盖 **PM 正在跑 `execute.py --task-id` 的窗口**。PM 在"验收代码/建卡/
写 reference"但没跑 execute.py 的时段，心跳仍可能因 in_progress=0 派发。

**PM 操作守则**：预感要做较长的手动验收（跑全量 pytest、实弹测试、对照
两个远端）时，先手动上锁再动手：

```python
sys.path.insert(0, SCRIPTS_DIR)
from monitor import pm_acquire_lock, pm_release_lock
pm_acquire_lock(task_id="T-XXXX-acceptance")   # 验收期间
...
pm_release_lock()                              # 完毕即清
```

忘记清也无妨——30 分钟 TTL 兜底。

## 设计要点（为什么是文件锁而非进程锁）

- 复用红灯锁（RED_LOCK）的成熟模式：JSON 文件 + epoch 时间戳 + TTL
- PM 的"工作"横跨多个 terminal 调用（不是一个连续进程），文件锁是唯一
  能跨调用持久的载体
- 心跳侧读锁失败时**放行**（异常不阻塞产线），锁丢失的最坏结果只是
  回到旧行为，不是死锁
