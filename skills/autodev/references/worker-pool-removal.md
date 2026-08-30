# Worker 池成员全链路卸载流程（2026-08-28 codex 卸载实测）

> 触发：张老师指示"把 codex 卸载了吧"。教训：卸载一个 IDE worker 不是删包就完事——
> 注册点分散在 5 个脚本 + 2 个运行时 JSON + 1 个 dispatcher，漏一处 `dispatch.py --health` 就持续报错。

## 完整清单（按序执行）

1. **包本体**：`npm uninstall -g @openai/codex`（或对应包管理器）
2. **配置/缓存目录**：`rm -rf ~/.codex`（codex 留了 100M）
3. **dispatch.py** 两处：
   - MODEL 固定链映射 `"codex": "codex/default",`
   - Runner 注册 `"codex": ("runners.codex_runner", "CodexRunner"),`
4. **worker_manager.py**：RUNNERS 注册表同名条目（与 dispatch.py 各有一份，删一处 health 仍报"无 Runner 适配"）
5. **init.py**：IDE 扫描元组 `("codex", "codex"),`
6. **kanban.py**：worker 遍历元组 `for name in ("opencode", "pi-agent", "codex")`
7. **monitor.py**：进程识别 pattern `("opencode run", "pi-agent", "codex exec")`
8. **`~/.hermes/.autodev/workers.json`**：`workers[]` 数组中删该项（运行时状态）
9. **`~/.hermes/.autodev/config.json`**：`ide_list[]` 中删该项（**health 的最终数据源**，前 7 步都删了这里没删照样显示）
10. **dispatcher 脚本**：`rm scripts/dispatchers/dispatch_codex.py`

## 验证

```bash
python3 scripts/dispatch.py --health
# 期望：只剩 opencode + pi-agent 两行，全部 ✅，无"无 Runner 适配"
```

## 卸载后的连锁动作

- 当前派给该 worker 的在途任务：先确认 INDEX 状态，卡回 pending 重派（本例 T-1058 派 codex 实际 rc=2 未派发成功，改派 opencode）
- 提交 autodev 运行副本（`~/.hermes/skills/normdist/autodev`）+ 同步 skills-repo（main 受保护走 PR）
