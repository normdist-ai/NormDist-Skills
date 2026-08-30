# 任务中断与重派（需求变更 / 旧口径作废）

> 日期: 2026-08-29 | 场景: AutoDev 派发调度 | 来源: T-1078 旧口径回滚事故
>
> 与 `references/dispatch-concurrency-race.md`（并发竞态）、`references/post-oom-recovery-procedure.md`
> （OOM 三重残留）、`references/dispatch-interrupt-recovery.md`（铁律19 优雅停止+回退）互补：
> 本文件只讲 **需求变更时如何安全重派**，即"任务已经在跑，但口径变了"。

## 触发条件（任一即适用）

- 用户补充/纠正需求，正在执行的任务卡口径已过时（如"过滤"→"删除"）
- 派发后发现验收标准写错，需要改卡重派
- 误派发（同一任务连续两次 execute.py，产生重复进程）
- 派发被 monitor 自动 retry 拉起，但卡片规格已被改过

## 🔴 核心铁律：改卡之前先停链条

**在任务已 in_progress 时修改 `tasks/T-XXXX.md` 是无效的**——monitor 会按旧口径
继续执行已派发出去的 payload（payload 是派发时刻的快照，不读卡片实时内容）。
若不先停链条，会出现：

| 现象 | 后果 |
|------|------|
| monitor 自动 retry 重拉 | 用旧口径的 payload 重派，白跑一遍 |
| 新旧两个 opencode 同跑 | 同 repo 写冲突（单件流纪律破坏） |
| 旧改动未回滚 | 新 IDE 在脏工作区上开发，diff 混乱、验收无法归因 |

## 标准流程（四步，顺序不可颠倒）

### Step 1 — 停链条（三层全停，否则 monitor 会重生）

只杀 opencode 不够，`dispatch.py` 和 `execute.py` 父层还活着，monitor 会看到任务未
完成而重拉。必须自外向内停：

```bash
# 顺序: execute.py(外层) → dispatch.py(中层) → opencode(内层)
for p in $(pgrep -f 'execute.py'); do
  tr '\0' '\n' < /proc/$p/cmdline | grep -q '<TASK_ID>' && kill -INT $p && echo "INT execute $p"
done; sleep 2
for p in $(pgrep -f 'dispatch.py'); do
  tr '\0' '\n' < /proc/$p/cmdline | grep -q '<TASK_ID>' && kill -INT -$(ps -o pgid= -p $p | tr -d ' ') && echo "INT dispatch $p"
done; sleep 3
for p in $(pgrep -f 'opencode run'); do
  tr '\0' '\n' < /proc/$p/cmdline | grep -q '<TASK_ID>' && kill -INT -$(ps -o pgid= -p $p | tr -d ' ') && echo "INT opencode $p"
done; sleep 5
# 验证三层全清（三个数都必须为 0）
pgrep -fc 'execute.py'; pgrep -fc 'dispatch.py'; pgrep -fc 'opencode run'
```

用 SIGINT（等价 Ctrl+C）给 opencode 收尾机会——铁律19。禁止 SIGKILL/pkill -9。

### Step 2 — 回滚旧改动到派发基线

派发时 `dispatch.py` 已写 `.autodev/tasks/<task>.git-baseline`，首行是派发前 HEAD。

```bash
BASE=$(head -1 /path/to/repo/.autodev/tasks/<TASK_ID>.git-baseline)
cd /path/to/repo
git status --short                      # 看清旧口径改了什么
git checkout $BASE -- <旧口径改的文件>    # 只回滚代码文件
rm -f tests/test_<TASK_ID>_*.py         # 旧口径的测试文件也删
git status --short                      # 确认干净（只允许保留非任务产物）
```

**⚠️ 判断基线是否被其他任务推高**：`git log --oneline -3` 看 HEAD。如果 HEAD 已经不是
基线（说明别的任务已 commit 在这之上），`git checkout <BASE> -- <files>` 仍只回滚指定文件，
不会动其他任务的成果——这是安全的设计。

### Step 3 — 改卡片 + 改写 INDEX.md 行

卡片顶部写清"旧规格已作废已回滚"，并加一条**反指令**防止 IDE 惯性重复旧方案：

```markdown
## 备注
- PM 不碰源码，本卡由 IDE 执行
- 基线: <commit-sha>（工作区已回滚干净）
- 前车之鉴: 本卡曾因需求理解偏差派发过一轮（"旧口径"），改动已回滚；
  本轮按"新口径"执行，**不要再做旧口径方案**
```

INDEX.md 行同步：状态改回 `pending`、标题改新口径、attempt 计数归 0。

### Step 4 — 复位 worker 状态后派发

若 Step 1 是异常中断（而非正常交付），worker 状态可能残留 busy：

```python
import json
p = '~/.hermes/.autodev/workers.json'
w = json.load(open(p))
for x in w['workers']:
    if x['name'] == 'opencode' and not x.get('current_tasks'):
        x['status'] = 'idle'
json.dump(w, open(p,'w'), ensure_ascii=False, indent=2)
```

**先核实进程数再复位**：`pgrep -f 'opencode run' | wc -l` 必须是 0。有进程在跑就别
复位——那是真占用，复位会导致双派。

再派发：
```bash
execute.py --project X --task-id <TASK_ID> --worker opencode
```

## 🔴 派发前必查（防重复派发）

本文件配套的第二个事故：同一条 execute.py 在 90 秒内被敲两次，两个 opencode 同跑同一
张卡（`proc_3ba697680d55` exit 0 + `proc_7a57c53789c8` exit 1，一次交付一次被自决拦截）。

派发前必查三件事：

```bash
# 1. 卡片状态（in_progress 就别再派）
grep '<TASK_ID>' ~/.hermes/.autodev/projects/X/tasks/INDEX.md
# 2. 实际进程数（0 才是真空闲）
pgrep -fc 'opencode run'
# 3. worker 台账
python3 -c "import json;[print(x['name'],x['status'],x.get('current_tasks')) for x in json.load(open('~/.hermes/.autodev/workers.json'))['workers']]"
```

**⚠️ 台账 ≠ 真相**：`workers.json` 显示 busy 时进程可能已死（OPT 任务 failed 后状态未
释放，实测 `current_tasks=['OPT-014']` 但 `pgrep opencode run` = 0）。反之台账显示 idle
时 monitor 可能已经拉起新进程。**以 `pgrep` 进程数为准，台账只做参考**。

## 判定"旧口径已作废"的信号

| 信号 | 含义 |
|------|------|
| 用户在同一张卡上下文里改了需求措辞（过滤→删除、修复→重构） | 旧口径作废，按本流程走 |
| 验收标准与用户最新一句指令矛盾 | 以最新指令为准，卡片重写 |
| IDE 交付物与用户指令方向相反 | 视为失败交付，回滚重派 |

## 验收

- [ ] 三层进程数全为 0（execute.py / dispatch.py / opencode run）
- [ ] 工作区 `git status --short` 只剩与任务无关的项
- [ ] 卡片顶部有"旧规格已作废"标注 + 反指令
- [ ] INDEX.md 行状态 pending、attempt=0
- [ ] `pgrep opencode run` = 0 后才复位 worker 状态
- [ ] 重派后 60s 内 `ps` 确认只 1 个 opencode 进程
