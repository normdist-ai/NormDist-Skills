# 心跳决策架构与分层职责（2026-08-31 定调落地）

> 张老师 2026-08-31 定调："心跳 API 先读配置文件，再决定要不要拉起 pipeline。所有工作都完成了就不应该拉起 pipeline。pipeline 是流程，不自己动手，调用其他脚本；其他脚本才是工具，具体动手的。"
> 本文是 SKILL.md「分层定则 / 心跳决策顺序」章节的实现细节与可复现代码。

## 1. 分层职责表

| 层 | 脚本 | 该做 | 不该做 |
|---|------|------|--------|
| 心跳（开关） | `heartbeat-api.py` | 读数据→决策→拉起 pipeline→出卡片 | 派发/推进状态机/解红锁/回流/改任务卡 |
| 编排（流程） | `pipeline.py` | 读 config 判完结、串联阶段、调工具 | 自己写代码、自己改卡、重复实现工具能力 |
| 工具（手） | `dispatch.py` `sync_index.py` `verify.py` `push.py` | 具体动手 | — |
| 监控（独立异步） | `monitor.py` | 安灯、停工旗、报告 | 不被 pipeline 调用 |

依赖方向：`config.py → log.py` 单向。`log.py` 零项目依赖，绝不反向引用项目内脚本。

## 2. 心跳决策顺序（先读数据，再决策）

**反模式（错）**：`if not pipeline_running(): start_pipeline()` —— 这是"看进程死没死"，工作完结时会反复空转拉起 pipeline。

**正确顺序**：

```python
def main() -> int:
    # 1. 先读数据（决策的前提，不是拉起之后才读）
    st = read_status()
    running = pipeline_running()

    # 2. 根据数据决策要不要拉起
    launch, reason = should_launch(st, running)
    if not launch:
        action = "保持现状"
    elif start_pipeline():
        action = "已拉起"
    else:
        action = "拉起失败"

    # 3. 出卡片
    rows = build_rows(st, action, reason)
```

### should_launch 判定表

| 状态 | 判定 | 动作 |
|------|------|------|
| 无状态记录（首次/状态丢失） | — | 拉起 |
| pipeline 已在运行 | 进程活着 | 不拉（避免重复） |
| `pending > 0` | 有未完成任务 | 拉起 |
| `stage != "idle"` 且进程不在 | 中途异常退出 | 拉起续跑 |
| `pending == 0` 且 `stage == "idle"` | **工作完结** | **不拉** |

### should_launch 参考实现

```python
def should_launch(st: dict, running: bool) -> tuple[bool, str]:
    """决定是否拉起 pipeline。先读数据再决策。

    决策依据：看"活干完没有"，不是看"进程死没死"。
    """
    if not st:
        return True, "无状态记录（首次运行或状态丢失），拉起 pipeline"
    if running:
        return False, "pipeline 已在运行"
    pending = int(st.get("pending") or 0)
    total = int(st.get("total") or 0)
    done = int(st.get("done") or 0)
    stage = st.get("stage", "idle")
    if pending > 0:
        return True, f"有 {pending} 个未完成任务，拉起 pipeline"
    if stage != "idle":
        return True, f"stage={stage} 未完结且进程不在，拉起续跑"
    return False, f"工作完结（{done}/{total} 完成），无需拉起"
```

后台拉起用独立进程组，心跳退出不影响 pipeline：

```python
subprocess.Popen(
    [sys.executable, str(PIPELINE)],
    stdout=f, stderr=subprocess.STDOUT,
    start_new_session=True,   # 独立进程组
    env={**os.environ, "HERMES_HOME": str(HERMES_HOME)},
)
```

## 3. pipeline 侧：status.json 是心跳的唯一数据源

`pipeline.py._write_status()` 每阶段推进写一次，心跳只读不写：

```python
def _write_status(project: str, stage: str, **extra) -> None:
    try:
        total, done, failed = _count_tasks(project)
        # pending 口径必须与 _count_pending_tasks() 一致（pending/claimed），
        # 不能用 total-done-failed——in_progress 任务会被误算成待办。
        pending = _count_pending_tasks(project)
        payload = {
            "project": project, "stage": stage,
            "total": total, "done": done, "failed": failed,
            "pending": pending,
            "task": _get_active_task_snapshot(project),
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "pipeline_heartbeat": time.time(),   # 进程死活判据
        }
        payload.update(extra)
        p = ROOT / "status.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                     encoding="utf-8")
    except Exception as e:
        warn(project, "PIPELINE", f"status.json 写入失败(非致命): {e}")
```

停滞自愈归 pipeline（原 heartbeat 的"踢一脚"逻辑收口于此）：

```python
current_stage = start_stage or st.get("stage", "idle")
if current_stage not in STAGE_HANDLERS:
    if _count_pending_tasks(project) > 0:
        info(project, "PIPELINE", f"stage={current_stage} 但有 pending，自动从 step0 起跑")
        current_stage = "step0"
    else:
        info(project, "PIPELINE", "无 pending 任务，pipeline 空闲退出")
        _write_status(project, "idle")
        return 0
```

## 4. 重试/失败标记在工具层，不在编排层

`dispatch.py` 已完整实现闭环（`_auto_verify_and_retry`，`MAX_ATTEMPTS = 3`）：

```
派发 → 验证失败 → sync_index retry 退回 pending → 重派
     → 重试耗尽 → _update_task_status(project, task_id, "failed", worker, reason)
     → return 0 if passed else 1
```

**结论**：`pipeline.py._stage_executing` 里再写重试循环 = 重复劳动 + 双重验证。
该函数内原有的 `max_retries = 3` / `failed_tasks = []` 是死代码，
且它单独调 `verify.py` 与 dispatch 内部验证重叠。

`sync_index.py fail/retry/done/claim/start` 是标记任务卡状态的**唯一工具**，
编排层不得自己 `read_text()`/`write_text()` 改 INDEX.md。

## 5. 全分支单测（改完心跳决策必跑）

用 `importlib.util.spec_from_file_location` 加载 `heartbeat-api.py`（文件名带横杠，import 名写 `ha`）：

```python
import sys, importlib.util
sys.path.insert(0, '.')
spec = importlib.util.spec_from_file_location('ha', 'heartbeat-api.py')
ha = importlib.util.module_from_spec(spec); spec.loader.exec_module(ha)

cases = [
    ({}, False, '无状态记录'),
    ({'stage':'idle','total':4,'done':4,'pending':0}, False, '工作完结'),
    ({'stage':'idle','total':5,'done':4,'pending':1}, False, '有1个未完成'),
    ({'stage':'executing','total':5,'done':4,'pending':1}, False, '中途异常退出'),
    ({'stage':'idle','total':4,'done':4,'pending':0}, True, '已在运行不重复拉'),
]
ok = 0
for st, running, desc in cases:
    launch, reason = ha.should_launch(st, running)
    want = desc not in ('工作完结', '已在运行不重复拉')
    if launch == want:
        ok += 1
    print(('✓' if launch == want else '✗'), f'[{desc}] → {"拉" if launch else "不拉"}: {reason}')
print(f'{ok}/{len(cases)} 通过')
```

期望输出 5/5 通过。再实测卡片 JSON：

```bash
HERMES_HOME=~/.hermes python3 pipeline.py            # 生成 status.json
python3 heartbeat-api.py                              # 决策 + 出卡片
python3 -m json.tool ~/.hermes/.tmp/autodev-data.json
```

## 6. Pitfalls（本次实测踩坑）

- **pending 双口径打架**：`status.json` 用 `total-done-failed` 算 pending，
  pipeline 自己的 `_count_pending_tasks()` 按 `pending|claimed` 状态数，
  任务 `in_progress` 时两边判断不一致 —— 心跳可能拉起已被 pipeline 判定在跑的任务。
  统一走 `_count_pending_tasks()`。
- **按 docstring 误判实现**：`_stage_executing` docstring 写 "retry up to 3 times"，
  据此判定"重试未实现"，实际在 `dispatch.py:774` 完整存在。
  变量声明（`max_retries = 3`）≠ 实现了重试，必须追调用链读函数体。
- **心跳不传 `--project`**：pipeline 自己读 config.json。
  心跳一旦传项目名，就成了活跃项目的第二个数据源。
- **`heartbeat-api.py` 文件名带横杠**：`import heartbeat_api` 会失败，
  单测必须用 `spec_from_file_location` 动态加载。
- **status.json 缺失时不要判 unhealthy**：首次运行或 pipeline 刚退出都是正常状态，
  卡片显示"未启动"即可。
- **改完心跳决策，daemon 不重启等于没改**：pipeline 是常驻进程，内存旧代码继续跑旧决策。

## 7. 相关文件

| 文件 | 说明 |
|------|------|
| `heartbeat-api.py` | 唯一心跳接口（~185 行薄接口） |
| `pipeline.py` | 唯一编排器，写 status.json，停滞自愈 |
| `dispatch.py:774` | `_auto_verify_and_retry` 重试闭环 |
| `sync_index.py` | 任务卡状态标记唯一工具 |
| `config.py` | config.json 唯一读写入口 + `resolve_project()` |
| `log.py` | 纯记录基础设施，零项目依赖 |
| `~/.hermes/.autodev/status.json` | 心跳卡片唯一数据源 |
