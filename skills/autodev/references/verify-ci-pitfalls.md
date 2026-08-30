# verify.py / push.py --ci 误判与误回滚经典场景

## 场景：CI 验证把"老任务卡"误判 pending，触发自动回滚

**日期**：2026-08-24
**项目**：iq-test
**影响**：push.py --ci 自动 `git reset --hard deploy-stable`，本地 T-008/T-009 commit 丢失，需从 reflog cherry-pick 恢复

### 根因

`verify.py check_ide_completion()` 全量扫描 `tasks/*.md`，对**没有「执行状态」字段的老卡**（如 T-001/T-005，v1 格式）调用 `_parse_card_status()`，fallback 返回 `"pending"` → 计入 pending 列表 → CI 统计 `8 completed + 3 pending` → 触发回滚。

此外 `"completed (skip)"` 等带后缀的状态也不匹配 `"completed"`，被算作 pending。

### 修复（已落地 verify.py）

```python
# 跳过不含「执行状态」字段的老卡
if "| 执行状态 |" not in raw:
    continue

# 兼容带后缀的状态
if status.startswith("completed"):
    status_norm = "completed"
elif status.startswith("failed"):
    status_norm = "failed"

# 历史 failed 是终态，不算阻塞
# all_done = bool(completed) and not pending  （pending 只含真正未完成的）
```

### 教训

- **`verify.py` 不能假设所有任务卡都是标准格式**。历史项目有 v1 老卡（无字段），新卡才含"执行状态"字段。
- **历史 `failed` 状态是终态**，不应阻塞 CI（`push.py --ci` 是推前验证，只应拦住"当前未做完"的任务）。
- **push.py 的回滚是破坏性动作**（`git reset --hard`）。触发条件要保守，误判代价高。

### 验证命令

```bash
python3 verify.py --project iq-test --repo /home/tony/projects/iq-test
# 应输出: "9 completed, 2 failed, 0 pending" → passed
```

## 场景：`verify.py` 扫描包含 INDEX.md（被当任务卡）

`tasks/INDEX.md` 与 `T-*.md` 在同一目录，`glob("*.md")` 会扫到 → INDEX 不含"执行状态"字段，会被旧逻辑误判 pending。**修复同场景1**（跳过无字段卡即可），但如果未来 INDEX 也被误匹配，可改用 `glob("T-*.md")` 只扫任务卡。

## 场景：单任务 verify 通过但全量 verify 失败（状态不一致）

`dispatch.py` 单任务派发后 `--task-id T-009` 验证通过（卡片有字段），但 `push.py --ci` 不带 `--task-id` 走全量验证时因为老卡被误判而失败。**修复**：全量验证过滤无字段卡 + 兼容后缀。

## 快速排查 checklist（push.py --ci 回滚后）

1. 看 `push.py` 的 CI 输出，记录失败原因（如 `11 个任务: 8 completed, 3 pending`）
2. 查 `verify.py` 扫描的所有 `*.md` 文件状态
3. 定位误判的卡（无字段 → 老卡；状态后缀 → `completed (skip)`）
4. **不要重跑 push.py --ci**（会再次回滚）
5. 从 git reflog 恢复 commit：
   ```bash
   git reflog | head -15
   git cherry-pick <commit-hash>
   git push origin master
   ```