# dispatch.py 状态机单元测试规范

**触发条件**：写任何 dispatch.py / worker_manager.py 相关的自愈/状态转移函数时，必须遵守本规范。**直接跑完整 dispatch 链路做测试是错的**（会污染 workers.json / 项目配置）。

## 标准 harness

```python
import json, importlib.util, datetime
from pathlib import Path

P = '/home/tony/.hermes/.autodev/workers.json'   # 状态文件
orig = Path(P).read_text()                        # ← 先备份

spec = importlib.util.spec_from_file_location('dp', '/home/tony/.hermes/skills/normdist/autodev/scripts/dispatch.py')
dp = importlib.util.module_from_spec(spec); spec.loader.exec_module(dp)

def save(state):  # 保持 {"workers":[...]} 包装层！
    json.dump({"workers": state}, open(P,'w'), ensure_ascii=False, indent=2)

def restore():
    Path(P).write_text(orig)

# 场景 1: 僵尸 busy（无 current_tasks + 无心跳）→ 应自愈
ws = dp._load_workers()
for w in ws:
    if w['name']=='opencode':
        w['status']='busy'; w['current_task']=None; w['current_tasks']=[]; w['last_heartbeat']=''
save(ws)
healed = dp._heal_zombie_worker(dp._load_workers(), 'opencode', 'fallback')
assert healed is True, "僵尸状态必须被自愈"

# 场景 2: 真在跑（busy + 刚有心跳）→ 不应自愈（否则误杀）
for w in dp._load_workers():
    if w['name']=='opencode':
        w['status']='busy'; w['current_task']='T-XXX'; w['current_tasks']=['T-XXX']
        w['last_heartbeat'] = datetime.datetime.now().isoformat()
save(ws)
assert dp._heal_zombie_worker(dp._load_workers(), 'opencode', 'fallback') is False, "真在跑的不能误杀"

restore()
print("已还原")
```

## 关键陷阱

- 🔴 **写入必须保持 `{"workers": [...]}` 包装层**：`dispatch._load_workers` 读 `state['workers']`。直接写数组会抛 `AttributeError: 'list' object has no attribute 'get'`，dispatch 全链路崩溃，必须手工修复。
- 🔴 **绝不跑完整 dispatch 链路做测试**：某些项目缺 `optimizations/INDEX.md` 等文件，`sync_index.py` 直接崩。自愈函数要**直接单元验证**，不走派发。
- 🔴 **测试完必须 `restore()`**：`workers.json` 是生产状态，污染后下次派发会踩坑。
- 🔴 **`importlib` 加载 dispatch.py 会执行 main 逻辑**：如果 dispatch.py 有 `if __name__ == '__main__'` 保护就没事，没有的话要检查导入是否触发副作用。
- 🔴 **`_set_worker_busy` 用 `current_tasks` 列表，`_heal_zombie_worker` 检查 `current_tasks` 是否为空**：造场景时两个字段都要一致设置，否则判据失效。

## 验收判据

单测跑完输出应包含：
1. 场景 1 打印 `status=idle`（自愈成功）
2. 场景 2 打印 `status=busy`（未误杀）
3. 无 `AttributeError` / `FileNotFoundError`
4. 测试结束时 `workers.json` 内容与 `orig` 一致（`diff <(cat workers.json) <(echo "$orig")` 为空）

## 反模式（今日踩坑）

**反例**：直接 `json.dump(list, open(P,'w'))` 把 workers.json 写成数组根。
**后果**：`_load_workers` 全线崩溃，必须手工重写回 `{"workers":[...]}`。
**教训**：状态文件读前先 `type()` 确认结构，写前先备份。

## References

- `scripts/dispatch.py::_heal_zombie_worker` — 自愈实现（OPT-013）
- `scripts/dispatch.py::_load_workers` — 读 `{"workers":[...]}` 包装层
- 判据核心：**进程存活 OR 心跳 < 30s**，两者都不满足才自愈
