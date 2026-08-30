# 派发中断恢复：IDE 收尾缺失 + 安全停止

> 来源：2026-08-29 T-1066/T-1068/T-1067 收尾缺失三连 + T-1070 中途叫停事故。
> 姊妹文档：`post-oom-recovery-procedure.md`（崩溃型三重残留）；本文件覆盖**正常派发被外部叫停**的场景。

---

## 1. IDE 收尾缺失（静默半交付）

**现象**：派发进程 exit 0，收到"完成"通知，但三样东西不齐——`git log` 无新 commit、任务卡 `执行状态=pending`、`git status --short` 有未提交文件。文件与测试都写好了，就是没提交。

**实测三连（同日）**：T-1068（health.py 动态版本）、T-1067（logrotate 脚本）、T-1066 的第二次派发。三次都是同一个形态。

### 三重判定（缺一即未完成）

```bash
cd /home/tony/projects/fallback
git log --oneline -1                 # ① 有新 commit？
git status --short                   # ③ 工作区干净？
grep '执行状态' ~/.hermes/.autodev/projects/fallback/tasks/T-XXXX.md   # ② completed？
```

| 检查 | 完成 | 未完成 |
|------|------|--------|
| ① `git log` | 任务 commit 在 top | top 是上一个任务 |
| ② 任务卡 | `执行状态 \| completed` | `执行状态 \| pending` |
| ③ `git status --short` | 空 | 有 ` M` / `??` |

### 关键陷阱：完成通知会提前触发

派发在 **IDE 仍在收尾时**就推"完成"通知。实测 T-1067：通知到达后 `git log` 还是上一个 commit、卡片仍 pending，**再等几分钟 IDE 才补上 commit 并把卡片置 completed**。

→ 收到完成通知后，先确认进程真退出，再验收：

```bash
ps -eo pid,cmd | grep 'opencode run' | grep -v grep | grep -v 'opencode web' | wc -l
# 0 = IDE 已退出，可以验收；>0 = 仍在收尾，等
```

### 收尾缺失时的处理顺序

1. **不自行补 commit**——PM 禁止写项目源码，把代码提交也算越界（pre-commit 有越界检测会拦）。
2. 若判定 IDE 还没退出 → 等，别动。
3. 若判定已退出且确实没收尾 → 重派同任务卡（`sync_index.py retry` → `execute.py`），IDE 会看到自己的半成品继续收尾。
4. 重派后仍缺失 → 上报 L3，附三重判定结果。

---

## 2. 需求方向中途被推翻：停止纪律

**事故 T-1070**：按"TTL 10 分钟"方案建卡并派发；用户随即给出新模型（"每天 1 次 + 3 次重试，共 12 次/天"），旧方案被推翻。误当普通派发继续跑，还因判断失误重派了同一任务 → 两个 opencode 并发写同一批文件。IDE 被杀时已落盘 148 行改动、未 commit。

**为什么危险**：那 148 行涉及 `is_available` 路由闸门语义（`health=None` 时的默认可用性）。带着半成品代码跑服务，路由可能整体失效。

**正确顺序**：
1. 杀进程（见 §3）
2. `git status --short` 确认工作区状态
3. 向用户报告半成品现状（改了哪些文件、多少行、是否涉及关键闸门）
4. 等用户决定回滚还是复用。**不自行回滚**——用户说"先不要动手"就是字面意思，"继续推进"也包含继续停着。

---

## 3. 停止 IDE：revert 为主，kill 为应急（铁律19）

> **口径变更（2026-08-29 08:10，张老师）**：「任务执行到一半，不应该粗暴地停止，而是要求 IDE 退回原样。」
> 因此本节的**首选路径是 `worker_talk.py revert`**（停止 + 退回派发基线），
> 下面的手动 kill 顺序**只作为 revert 不可用时的应急手段**。

### 3.1 首选：`worker_talk.py revert`

```bash
cd ~/.hermes/skills/normdist/autodev/scripts

# 只看现状，不动手
python3 worker_talk.py revert-status --project fallback --task-id T-1070 --repo /home/tony/projects/fallback

# 优雅停止 + 退回原样
python3 worker_talk.py revert --project fallback --task-id T-1070 \
  --repo /home/tony/projects/fallback --reason '需求方向被推翻'

# 只停进程、不回退 git（IDE 会自己收尾时用）
python3 worker_talk.py revert ... --no-reset

# 连未追踪文件一起清（默认不清，需要显式 opt-in）
# ⚠️ 未经实测：argparse 侧尚未接线 `--purge-untracked`，当前只有库函数层支持。
#    需要清除未追踪文件时，暂用手动 `git clean -fd -- <具体文件>`（先人工确认清单）。
python3 worker_talk.py revert ... --purge-untracked
```

**机制**：`worker_control.py` 维护 pidfile（`$AUTODEV_HOME/pids/{worker}-{project}-{task}.json`）；
停止走 **SIGINT → SIGTERM → SIGKILL** 阶梯（SIGINT 等价人工 Ctrl+C / stop 按钮，
给 opencode 写完当前文件的机会）。`dispatch_opencode.py` 已改 `Popen` + `start_new_session=True`
起 opencode 子进程并注册 pidfile。

> ⚠️ 尚未闭环：`dispatch.py` 调 `dispatch_opencode.py` 那层仍是 `subprocess.run` 且**未加**
> `start_new_session=True`（本轮被打断前正在改）。因此 pidfile 里记录的是
> `dispatch_opencode.py` 的 pid，killpg 打的是**该 wrapper 的进程组**（dispatcher + opencode
> 一起），这通常已够用；但若 wrapper 与父链共享进程组，仍可能波及父链。
> 完整隔离需给 `dispatch.py` 那处 subprocess.run 补 `start_new_session=True`。

**三层交付判定（决定 git 动不动）**：

| verdict | 含义 | git 动作 |
|---------|------|---------|
| `delivered` | HEAD 已前进（IDE 已 commit） | **绝不回退**——成果要保住 |
| `dirty-uncommitted` | 有改动但未 commit（半成品） | `git reset --hard <基线>` |
| `clean` | 工作区干净 | 只停进程 |
| `no-baseline` | 无派发基线 | 只停进程（不知道回退到哪） |

基线来源：`<repo>/.autodev/tasks/<task>.git-baseline` 首行 = dispatch.py 派发前 HEAD。

**审计**：回退前自动写 `<task>.pre-revert.json`（基线/HEAD/变更清单/时间戳），出事可查。

**未追踪文件的取舍**：`git reset --hard` 管不到 `??` 文件，所以默认**保留**它们。
IDE 新建的测试文件、`.autodev/` 元数据不是"半成品垃圾"，误删比留着代价大。
要清需显式 `--purge-untracked`（且脚本内硬排除 `.autodev/`）。

**对话通道（同脚本）**：`worker_talk.py send --session ses_xxx "..."` 向已有 session 追加消息
（内核 = answer.py 已验证的 `opencode run --session <id>`）。session_id 为空时显式拒绝，
避免悄悄开一条平行会话。

### 3.2 应急：手动 kill（仅 revert 不可用时）

### 🔴 禁止 `pkill -f` / `pgrep -f` 匹配派发模式

派发模式的字面量（`dispatch_opencode.py`、`opencode run --model`）**包含在 shell 命令行自身**。`pgrep -f` 匹配到的是自己的进程，`pkill -f` 把自己 SIGTERM 掉。

**实测**：
- `pkill -f 'dispatch_opencode.py' ...` → 整个 shell exit -15（SIGTERM）
- `kill -9 $(pgrep -f 'opencode run')` → shell exit -9（自杀）
- `pgrep -fc 'opencode run'` → 返回 4，实际只有 2 个真进程（其余是自己）

### 安全做法：先取 PID 列表，人工确认，再按 PID 杀

```bash
# 1. 取列表（输出到文件，避免管道里再 grep 一次自我匹配）
ps -eo pid,cmd | grep -E 'dispatch_opencode.py|dispatch.py --project fallback|opencode run' \
  | grep -v grep | grep -v 'opencode web' > /tmp/pids.txt
cat /tmp/pids.txt          # 人工确认这确实是目标进程
wc -l < /tmp/pids.txt

# 2. 按精确 PID 杀（不要再用通配模式）
kill -9 70005 70869

# 3. 复核残留为 0
ps -eo pid,cmd | grep 'opencode run' | grep -v grep | grep -v 'opencode web' | awk '{print $1}'
# 空 = 已停
```

### 🔴 必须 wrapper 先杀、IDE 后杀

进程树是 `execute.py → monitor.py → dispatch.py → dispatch_opencode.py → opencode run`。
只杀 `opencode run` 而留下 `dispatch_opencode.py`，wrapper 会**拉起新实例**——实测一次 kill 后 opencode 从 2 个变成 4 个。

**正确顺序**：
1. `dispatch_opencode.py`（最内层 wrapper，先断掉"补位"能力）
2. `dispatch.py`
3. `monitor.py`（它带 `--remediate`，也会重派）
4. `opencode run`（最后杀真正干活的）
5. `execute.py`（最外层，可选）

每步后复核一次残留。

### 收尾残留清理（与 OOM 场景同构）

进程被杀后收尾钩子永不执行，按 **锁 → 台账 → 卡片** 顺序清：

```bash
HERMES_HOME=/home/tony/.hermes
# 锁
python3 ~/.hermes/skills/normdist/autodev/scripts/monitor.py unlock --project fallback
# 台账：worker 置 idle
python3 -c "
import json; p='$HOME/.hermes/.autodev/workers.json'
d=json.load(open(p))
for w in (d.get('workers') or []):
    if isinstance(w,dict):
        w['status']='idle'; w['current_tasks']=[]
json.dump(d,open(p,'w'),ensure_ascii=False,indent=2)
"
# 卡片：in_progress → pending
python3 ~/.hermes/skills/normdist/autodev/scripts/sync_index.py retry --project fallback --id T-1070
```

然后按用户新方向重建卡派发。

---

## 验收判据

- [ ] `ps -eo pid,cmd | grep 'opencode run' | grep -v grep | grep -v 'opencode web'` 为空
- [ ] `workers.json` 中无 `status=busy`
- [ ] 任务卡状态为 `pending`（可重派）而非 `in_progress`
- [ ] `git status --short` 状态已向用户报告（脏 / 干净 / 半成品）
