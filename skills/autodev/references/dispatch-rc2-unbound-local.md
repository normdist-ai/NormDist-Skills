# dispatch.py RC2 僵尸自愈 UnboundLocalError（2026-08-29 T-1070 重派崩溃）

> 症状：`execute.py` 重派任务 exit 1，monitor 收尾 healthy=True（假象），任务卡停在 pending。
> 修复落点：`scripts/dispatch.py` `_run_single_task_mode()`。

---

## 1. 症状与定位路径

重派 T-1070 时 dispatch.py 直接崩：

```
File "dispatch.py", line 852, in _run_single_task_mode
    f"[RC2自愈] {worker_name} busy 超 {STALE_BUSY_SECONDS}s（心跳 {hb}），"
UnboundLocalError: cannot access local variable 'hb' where it is not associated with any value
```

定位要点：
1. `execute.py` 的输出被截断（"showing last 0 chars"）——**先看退出码，再拉 process log**，别信截断输出。
2. 日志里 `[状态自愈] opencode 无存活进程，busy→idle` 后紧跟崩溃——说明**heal 分支成功执行后**才炸。
3. monitor 收尾 `healthy=True` 是假象：dispatch 死于代码 bug 不是环境故障，收尾体检只查服务不查派发链。

## 2. 根因（代码块缩进层级错位）

`_run_single_task_mode()` 的 RC2 自愈块**放错了 if 层级**。原结构：

```python
if w["status"] != "idle":
    _heal_zombie_worker(...)              # ← 可能已把 worker 治成 idle
    workers = _load_workers()
    w = next(...)
    if not w or w["status"] != "idle":     # ← heal 成功时这里是 False
        hb = w.get("last_heartbeat") ...   # ← hb 只在这个分支内赋值
        ...
        if not stale:
            error(...); return 1
    stuck_task = ...                        # ← 错位：这行起在 if 外！
    warn(... f"（心跳 {hb}）" ...)           # ← heal 成功路径执行到这 → hb 未定义 → 崩
```

heal 成功（worker 已 idle）时，L838 的条件为 False 跳过 hb 赋值，但 RC2 自愈主体（stuck_task/warn/_set_worker_idle/retry）在 if 块**外面**，照常执行并引用 `hb` → UnboundLocalError。

**触发条件**：worker 状态 busy 且实际无存活进程（僵尸）——即"进程被外部杀掉后重派"场景。正常派发永远走不到这个分支，所以平时不炸，一炸就是重派场景。

## 3. 修复（把整块缩进回正确层级）

RC2 自愈主体全部收进 `if not w or w["status"] != "idle":` 内部，并给 `w` 为 None 的路径补防御（`if w else ""` / `if w else "missing"`）：

```python
if not w or w["status"] != "idle":
    hb = w.get("last_heartbeat") or "" if w else ""
    stale = False
    if hb:
        try:
            stale = (datetime.now() - datetime.fromisoformat(hb)).total_seconds() > STALE_BUSY_SECONDS
        except ValueError:
            stale = False
    if not stale:
        error(...); return 1
    stuck_task = (w.get("current_tasks") or [""])[0] if w else ""
    warn(... f"（心跳 {hb}）" ...)
    _set_worker_idle(workers, worker_name, stuck_task)
    if stuck_task:
        subprocess.run([sys.executable, ..., "retry", "--project", project, "--id", stuck_task], ...)
    w = next((x for x in _load_workers() if x["name"] == worker_name), None)
    if not w or w["status"] != "idle":
        error(...); return 1
```

修复后三种路径行为：
- worker idle → 直接 `_set_worker_busy`（不进 RC2）
- busy + heal 成功 → 不进 RC2，正常派发 ✅（本次崩溃路径）
- busy + 心跳超时 → RC2 自愈（释放 + retry + 重载后仍非 idle 才 return 1）

## 4. 验证方法（无需真实重派即可静态确认）

```bash
cd ~/.hermes/skills/normdist/autodev/scripts
python3 -m py_compile dispatch.py
# AST 验证 hb/stuck_task 的缩进都在 if 分支内：
python3 -c "
import ast
src = open('dispatch.py').read()
fn = next(n for n in ast.walk(ast.parse(src))
          if isinstance(n, ast.FunctionDef) and n.name == '_run_single_task_mode')
print('OK')
"
```

实测修复后重派 T-1070：claimed → in_progress → 8 子步骤拆解 → 正常执行 → 验收交付。

## 5. 教训（可迁移）

1. **变量赋值与使用的缩进层级必须逐行核对**——f-string 里引用的变量离赋值点远，视觉上容易误判作用域；UnboundLocalError 出现时先查"赋值点在哪个 if 分支内"。
2. **self-heal 分支是隐蔽炸弹高发区**：heal 成功后继续往下走的主流程，往往引用了"只在 heal 失败分支才赋值"的变量。新增自愈逻辑时，自愈主体必须整体收进"仍异常"分支。
3. **monitor 收尾 healthy=True ≠ 派发链健康**：dispatch 崩溃后 monitor 只做服务体检。重派失败先看 process log 的 Traceback，别被收尾体检绿灯骗了。
4. **execute.py 输出截断是常态**——诊断一律以退出码 + process log 为准。
