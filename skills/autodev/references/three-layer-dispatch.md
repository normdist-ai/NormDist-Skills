# 三层派发架构

设计目标：`dispatch.py` 作为通用调度层，不含任何 IDE 专属逻辑。换 IDE 只需新增一个 dispatcher 脚本，不动 `dispatch.py`。

## 架构

```
dispatch.py  ──→  结构化 payload (JSON)  ──→  dispatch_{IDE}.py  ──→  IDE 执行器
  (纯数据)            (标准输入契约)             (第二层转译)         (CLI/API)
```

## dispatch.py 输出契约

`_dispatch_to_worker()` 构建一个 dict，通过 `_run_dispatcher(name, payload)` 写为临时 JSON 文件传给 dispatcher。

**payload 字段**：

| 字段 | 类型 | 说明 |
|------|------|------|
| `task_id` | str | 任务编号（T-108） |
| `task_title` | str | 任务标题 |
| `task_description` | str | 任务描述（可空） |
| `repo` | str | 仓库绝对路径 |
| `task_card` | str | 任务卡片绝对路径 |
| `task_detail` | str | 任务卡片内容（已预读） |
| `model` | str | 模型名（dispatch.py 已选最优） |
| `timeout` | int | 超时秒数 |
| `steps` | list[dict] | 步骤模板：`{id, label, enabled, description, commit, test, update_task_card}` |
| `fail_action` | str | 失败时动作：`mark_failed` / `rollback` |

## dispatcher 脚本约定

**文件**：`scripts/dispatchers/dispatch_{name}.py`（`name` = worker name，如 `opencode`、`pi-agent`）

**输入**：`python3 dispatch_opencode.py <payload.json 路径>`

**输出**（stdout，单行 JSON）：

```json
{"exit_code": 0, "output": "...", "timedout": false}
```

**退出码**：0 = dispatcher 本身正常结束，非 0 = dispatcher 脚本异常

## 已实现的 dispatcher

| 文件 | IDE | 状态 |
|------|-----|------|
| `dispatchers/dispatch_opencode.py` | OpenCode CLI | ✅ |

## 新增 IDE 只需

1. 在 `scripts/dispatchers/` 下写 `dispatch_{name}.py`
2. 实现 `build_instruction(payload) -> str` 把 payload 转成该 IDE 的指令
3. 实现 `run(payload) -> dict` 执行指令、捕获输出、返回 `{exit_code, output, timedout}`
4. 在 `workers.json` 注册对应 worker
5. **不需要改 `dispatch.py`**

## Gotchas

- **`dispatch.py` 的 `__file__`**：`Path(__file__).parent` = `autodev/scripts/`，dispatchers 目录 = `Path(__file__).parent / "dispatchers"`
- **`opencode run` 用 `--dir` 不用 `--workdir`**：`--workdir` 触发 help 输出，命令静默失败
- **TimeoutExpired 下 `e.stdout` 可能是 bytes**：`subprocess` 在 `text=True` 下某些场景仍返回 bytes，dispatcher 中必须用 `_decode()` 兜底转换
- **`select_best_model.py` 的身份匹配**：`_model_key()` 去掉 `-free` 后缀，所以 MODEL_ABILITY 表的 key 不能含 `-free`