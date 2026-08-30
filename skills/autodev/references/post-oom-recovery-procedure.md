# OOM 批量死亡后的产线恢复流程

> 实测来源：2026-08-29 00:00–00:37，7.8GB 机开 3 个 opencode 触发批量 exit 241，
> 随后产线陷入「台账脏 → 派发被拒 → 手工修台账 → 重派」的连环恢复。
> 本文件记录的是**已经跑通的恢复序列**，不是推测。

## 为什么不能直接重派

OOM 后有三个残留，**不逐个清掉就重派必然失败**：

| 残留 | 表现 | 不清的后果 |
|------|------|-----------|
| 红灯互锁 | `execute.py` 退出码 3，报「红灯互锁生效…CHK-LOG-01/P1」 | 派发直接被拒，空转 150s 后退出 |
| worker 僵尸状态 | workers.json 显示 `busy`，但 `pgrep -c "opencode run"` = 0 | dispatch 报 `[自决] Worker 非 idle` 后空转退出 |
| 卡片卡 in_progress | `sync_index.py list` 显示 in_progress，实际无进程 | dispatch 报 `状态=in_progress, 不能 claim`，任务永远不推进 |

**关键顺序**：三者必须按 **锁 → 台账 → 卡片** 的顺序清。先清卡片会触发红灯（状态又变成不一致），先释放 worker 而锁还在同样派不出去。

## 恢复序列（已实测）

```bash
# 0. 先确认是不是真 OOM 残留，不是还在跑
pgrep -c "opencode run" || echo "0 残留"      # 必须为 0 才进入恢复
free -h | sed -n '2p'                          # available 应已恢复

# 1. 解锁（根因已解决才解锁，不是先解锁再说）
python3 scripts/monitor.py lockstat            # 看是哪把锁、什么原因
python3 scripts/monitor.py unlock --project <p>
python3 scripts/monitor.py unlock --project <p2>   # 每个项目各解一次

# 2. 修台账：worker busy → idle（仅当进程确实为 0）
python3 - <<'PY'
import json
p = '/home/tony/.hermes/.autodev/workers.json'
d = json.load(open(p))
for w in d.get('workers', []):
    w['status'] = 'idle'
    w['current_task'] = None
json.dump(d, open(p, 'w'), ensure_ascii=False, indent=2)
PY

# 3. 修卡片：in_progress → pending（attempt 归零）
python3 scripts/sync_index.py retry --project <p> --id <TASK>

# 4. 重派（严格按"一次只开一个 opencode"，不并行两路 opencode）
python3 scripts/execute.py --project <p> --task <TASK> --worker opencode
```

## 验收：怎么确认恢复成功

重派后 30–50 秒看这三项，全对才算恢复：

```bash
python3 -c "
import json
d = json.load(open('/home/tony/.hermes/.autodev/workers.json'))
for w in d.get('workers', []):
    print(f'{w[\"name\"]:12} {w[\"status\"]:7} {w.get(\"current_task\") or \"-\"}')
"
pgrep -c "opencode run"        # 应为 1（按策划一次一个）
tail -3 ~/.hermes/.autodev/logs/2026-08-29.log   # 应有 "→ in_progress" 且无 ERROR
```

**注意看板与进程的矛盾**：workers.json 显示 busy 但 `pgrep -c` 为 0 时，**以进程为准**。
状态是台账，进程是事实，不一致就修台账（不要相信台账）。

## 为什么这些残留会产生

OOM 杀掉的是 IDE 进程，但**派发链路的收尾没机会跑**——清理钩子（把卡片回退 pending、
释放 worker、解除红灯）都在 execute.py 正常退出时执行。进程被内核杀，收尾就永不执行，
状态永远停在死亡瞬间。

**这不是偶发**：任何进程被杀（OOM、宿主机重启、手动 kill）都会留这三类残留。
根治方向是 OPT-013 的**状态自愈**——dispatch 在 claim 前主动校验
「worker busy 但无存活进程且 30 秒内无心跳 → 强制置 idle 并记 WARN」，
让机器自愈，不依赖 PM 手工修台账。

## 相关

- `references/concurrency-and-opencode.md` — 并发上限公式、RSS 基线、exit 241 判据
- `references/dispatch-concurrency-race.md` — workers.json 写覆盖竞态根因
- `references/andon-red-lock-monitor-pitfall.md` — 红灯锁与 monitor 静默