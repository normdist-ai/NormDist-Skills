# AutoDev 实战踩坑记录

来源：2026-08-24 iq-test 多语言(i18n)需求全链路推进实战。

---

## P01 — `push.py --ci` 误判导致 git reset --hard，本地未推送 commit 被丢弃

**症状**：CI 验证失败后 `push.py` 自动执行 `git reset --hard deploy-stable`，把本地 T-008 + T-009 两个 commit（2230651..6b5b970）直接丢弃。

**根因**：`completed (skip)` 被 CI 的 IDE 完成检查器计为 pending，触发 "8 completed, 3 pending" → 回滚。

**紧急恢复**：从 `git reflog` 找回 commit hash，`git cherry-pick <hash>` 逐个恢复。

**预防**：
1. 跳过任务用 `done`（标准状态），不要用 `completed (skip)`
2. 推送前先 `grep -E "pending|in_progress|failed" tasks/INDEX.md` 确认无遗留状态
3. `push.py --ci` 前先确保工作区干净 + 所有任务都是标准 completed

**本次意外收获**：push.py 在 CI 失败回滚后又重新 cherry-pick 了丢失的 commit 到远端。但**不要依赖此行为**——它是脚本的副作用，不保证每次都有。

---

## P02 — `dispatch.py --worker X` 参数无效于重试

**症状**：`dispatch.py --task-id T-007 --worker codex` 首次用 codex，验证失败重试时自动扫 idle Worker，实际用了 opencode。

**根因**：dispatch.py 只在首次派发读 `--worker` 参数，重试时 `next((w for w in workers if w["status"] == "idle"), None)` 无脑扫。

**修复**：手动 `sync_index.py retry --project iq-test --id T-007` 退回 pending → 换 pi-agent 重新派发。

---

## P03 — 同模型 Worker 并行派发撞后端

**症状**：两个 opencode 同时派发 → opencode 服务端返回 `UnknownError - Unexpected server error`（`ref: err_c7499037`）。

**根因**：opencode 后端对同模型并发有限制。

**修复**：多任务分不同 Worker（opencode / pi-agent / codex 各 1）。

---

## P04 — 卡片文件路径混淆

**现象**：`~/.hermes/.autodev/projects/.../tasks/*.md`（运行时索引副本）vs `/home/tony/projects/iq-test/.autodev/tasks/*.md`（仓库内 IDE 修改的版本）。

**正确路径**：IDE 修改的是仓库内的 `/home/tony/projects/<repo>/.autodev/tasks/*.md`。

---

## P05 — 全量测试 ≠ 可以推送

**教训**：各任务独立测试通过、全量 125 tests passed，但 push.py CI 仍可能因任务状态判定失败回滚。**测试通过 + 任务状态干净 = 才能推送**。

---

## P06 — INDEX 状态用中文，代码用英文判断，僵尸检测失效（根因级 bug）

**症状**：`monitor.py` 的 `check_cards()` 用 `c["status"] == "in_progress"` 判定执行中任务，但 `INDEX.md` 里实际存的是中文 `"[进行中: 执行 | do | 1440]"`。**判定永远不匹配**——僵尸检测、活跃度检测整段时间里从没真正触发过。

**证据**：2026-08-26 T-T9C2 卡 67 分钟被救，靠的是 dispatch 超时兜底，不是 monitor 的僵尸检测。

**根因**：`read_cards()` 把 INDEX 中文原始串原样传入，`check_cards()` 却用英文枚举比对——存储层与代码层语言不一致。

**修复**（v1.3.4）：
```python
if raw_status.startswith("[进行中") or raw_status == "in_progress":
    _norm_status = "in_progress"
# 其他中文→英文归一化类推
```

**教训**：
1. **PM 建卡工具（sync_index）的状态枚举必须与消费方一致**——sync_index 输出中文 `"[进行中: ...]"`，monitor/verify/andon/loop_engine/heartbeat_autodev 都要归一化
2. 所有依赖状态比对的脚本都要做一次中文/英文枚举审计
3. 测试套件必须包含"中文状态卡"样本，否则这类断链永远不被发现

---

## P07 — 活跃度探针必须外部只读，不侵入 IDE

**背景**：要判断 IDE "还在干活吗" vs "卡死了"，不能靠 timeout（timeout 是"跑了多久"，不是"在不在干活"）。

**方案**（v1.3.4 `activity.py`）：两件套外部探针——①git diff 活跃度（baseline SHA → 有新增/修改=活跃）；②IDE 心跳（dispatcher 每完成子步骤写 `.autodev/activity/<project>-<task_id>.jsonl`）。两者同时静止 ≥20min 才判卡死。

**纪律**：
- 探针必须**只读**——不启动 IDE、不查 IDE 内部进程细节、不侵入 dispatcher
- 心跳由 dispatcher **主动写**（`run_started`/`model_switch`/`run_finished`），不用 agent 轮询 IDE
- 卡死判断优先级低于僵尸——进程死了是更硬的问题，先过僵尸判定再过活跃度判定（两者互斥）

---

## P08 — 技能仓库统一走 skill-master 单体仓，禁止独立 .git

**教训**（2026-08-26 今晚实战）：
- 本地 5 个技能目录各自带独立 `.git`（agent-heartbeat/autodev/gitee/opencode-plus/skill-master），与 skill-master 的 `gitea_sync.py` 单体仓路径双轨并行
- agent-heartbeat 的 remote 甚至指到 github.com，完全脱离 Gitea/Gitee 体系
- opencode-plus 从未纳管进单体仓，Gitee 备份停在 08-21

**收敛结果**：全部 `.git` 移除，回归单一事实源 `normdist-ai/skills` 单体仓（Gitea main）+ Gitee `normdist/skills` 备份。PR #195/#196/#197 同步四技能。

**纪律**：本地技能目录 `~/.hermes/skills/normdist/<name>/` **不再保留独立 `.git`**。所有推送走 `gitea_sync.py`（PR 进 Gitea main）+ 手动 `git push gitee main` 备份。

---

## P09 — 技能仓库双通道实战：Gitea 整机重启时靠 Gitee 兜底

**证据**：2026-08-26 今晚 Gitea 两次失联（21:38 推送超时、22:35 ping 不通），全靠 Gitee `normdist/skills` 备份通道把 commit 先行推送。Gitea 恢复后通过 PR #197 补回权威源。

**纪律**：push 必须双端，Gitee 不是"可选备份"而是"失联兜底"。