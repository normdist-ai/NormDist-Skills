# 派发僵尸泄漏 RCA（2026-08-26，v1.2.31 修复）

## 故障现象

T-1006 派发连续失败 3 次（12:25 / 12:40 / 12:54），症状递进：

1. `[自决] Worker 非 idle: opencode status=busy`
2. 同上（busy 泄漏持续 22min+）
3. `T-1006 状态=in_progress, 不能 claim`

## 根因链

| 层级 | 根因 | 证据 |
|---|---|---|
| RC1 代码缺陷 | dispatch.py 被超时强杀（SIGKILL）时 finally 不执行 → workers.json 永久 busy | `grep signal\|atexit` = 0 处 |
| RC2 设计缺陷 | `worker_manager release` 只复位 worker 不复位任务卡；in_progress 卡死 claim 状态机 | 12:54 两条 ERROR 日志 |
| 元根因 | 每次失败后直接"再试一次"，未先 RCA → 症状处理循环 | 故障重复 3 次才停 |

## 修复

1. **RC1** → `_run_single_task_mode` 注册 SIGTERM/SIGINT 清理钩子：被杀时释放 worker + `sync_index retry` 复位任务卡
2. **RC2** → 派发入口对 busy 且心跳 >`STALE_BUSY_SECONDS`(600s) 的 worker **自动自愈**（释放+retry 后继续派发），不再直接拒绝
3. **元根因** → RCA 纪律写入 SKILL.md 核心原则 #7

## 触发条件（复现）

- 前台跑 dispatch → terminal 180s 超时杀进程树 → 必现泄漏
- 正确用法：`terminal(background=true)`（SKILL.md 已有铁律，违反即引爆 RC1）

## 验证方法

```bash
# 伪造 30min 前心跳的僵尸 busy → 验证自愈判定
python3 /tmp/test_rc2_selfheal.py   # stale判定=True ✅
# AST 确认清理钩子存在
python3 -c "import ast; t=ast.parse(open('scripts/dispatch.py').read()); \
  assert any('cleanup' in n.name for n in ast.walk(t) if isinstance(n, ast.FunctionDef))"
```

## 通用教训

- **SIGKILL 下 finally 不可靠**：长任务进程必须装信号钩子，或由看门狗按心跳超时回收
- **双状态要同步复位**：worker 状态与任务卡状态是两个账本，任何释放路径必须同时写两边
- **"释放+重派"是症状处理**：重复故障先查状态机哪里没闭环，再动手
