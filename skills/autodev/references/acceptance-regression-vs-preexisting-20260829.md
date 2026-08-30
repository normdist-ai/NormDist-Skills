# 回归 vs 预存失败：如何判定"是谁引入的" + finally 块作用域陷阱

## 判定方法（T-1080 → T-1084 实战）

全量 pytest 出现 N 个失败时，**先分类再动手**，不要全推给刚交付的卡：

```
1. git show <IDE交付commit> --stat           # 看改了哪些文件
2. 失败测试逐个看根因：
   - 测试 mock 的行为与新签名/新流程不匹配 → 大概率回归
   - 日志显示环境数据问题（如 Group 'X' has no enabled members）→ 预存
3. 拿"改动前基线"跑同批失败测试复核（git show <prev>:file 或直接对照日志）
```

### 实例：8 failed 的拆分（2026-08-29 T-1080 d46b558）

| 失败测试 | 判定 | 证据 |
|---|---|---|
| test_T1042 `test_stream_records_usage_stats`（spy 捕获 `{}`） | **回归** | `_record_usage` 完全没被调用——finally 抛 UnboundLocalError 吞掉了 |
| test_e2e 3 个（503） | **预存** | 日志 `Group 'Auto' has no enabled members and no fallback models available`——测试环境 DB 无 Auto 组成员，与 latency 改动无关 |
| test_T1000/T-109 layout 2 个 | **预存** | 断言旧 DOM 结构，历史遗留 |
| test_T1031 lucide 本地化 1 个 | **预存** | 与本卡无交集 |

**要点**：`8 failed` 若不拆分，verify 会把 T-1080 整卡判死（实际已发生），
而真回归只有 1 个。拆分后：回归建修复卡（T-1084），预存建环境治理卡，分开处理。

## Python 陷阱：finally 块引用 except 绑定的变量

```python
try:
    ...  # 成功路径
except AdapterError as e:
    ...
except Exception as e:
    ...
finally:
    # 💥 成功请求也走 finally，此时 e 未绑定 → UnboundLocalError
    error_class = classify_error(error_message, getattr(e, 'status_code', None))
    _record_usage(...)   # 永远执行不到（成功路径）
```

**症状特征**（识别这个坑的指纹）：
- 成功路径的副作用（记日志/记账/埋点）完全消失
- 失败路径反而正常（e 已绑定）
- 没有可见报错（生成器/SSE 场景下异常被吞）

**修复模式**：
```python
status_code: int | None = None      # try 前初始化
try:
    ...
except AdapterError as e:
    status_code = getattr(e, 'status_code', None)   # except 内赋值
finally:
    error_class = classify_error(error_message, status_code)  # finally 只用已初始化变量
```

**规则**：finally 块里只能引用 **try 之前已初始化** 的变量。`except X as e`
的 e 在 3.0+ 还会在块结束时被删除（PEP 3110），双重不可靠。

## IDE 测试盲区：新测试过 + 旧测试败 ≠ 没回归

T-1080 的 IDE 自建 `test_T1080_latency.py`（3 passed）没覆盖流式成功场景，
而项目已有的 `test_T1042` 恰好覆盖。**新测试全绿只是新场景全绿**。

验收守则：任务卡的验收标准必须包含**全量 pytest**，且失败要逐一分类归属
（回归→本卡修复；预存→单独立卡），不能"有失败就算失败"一刀切，
也不能"预存失败忽略"不记录。
