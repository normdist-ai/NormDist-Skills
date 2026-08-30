# Worker (IDE) 测试方案

> 版本: 1.0 | 日期: 2026-08-26 | 作者: PM（小美）
> 适用: 任何接入 AutoDev 三层派发架构的 Worker（IDE）
> 已验证: opencode v1.18.23, pi-agent v0.84.2

## 目的

新 IDE 接入（或 IDE 升级/dispatcher 改动）后，用统一方案验证三层链路：
`dispatch.py → dispatchers/dispatch_{name}.py → IDE CLI`

三类测试覆盖：单点链路 → 并发 → 稳定性。全绿才算接入成功。

## 前置条件

1. IDE CLI 已安装且 `--version` 可用
2. `dispatchers/dispatch_{name}.py` 存在（对照 dispatch_opencode.py 模板）
3. `config.json` 的 `ide_list` 已登记，`enabled: true`
4. 测试仓库可用（默认 `/home/tony/projects/fallback`），git 干净

## 测试矩阵

| 阶段 | 测试 | 方法 | 通过标准 |
|------|------|------|----------|
| S1 单点 | health | `worker_manager.py health` | 该 IDE ✅，版本正确 |
| S1 单点 | dispatcher 存在 | `ls dispatchers/dispatch_{name}.py` | 文件存在 |
| S1 单点 | dispatcher 冒烟 | 最小 payload 直接调 dispatcher | rc=0，输出 JSON |
| S1 单点 | hello world 端到端 | 建任务卡 → dispatch --worker {name} → verify.py 4 项全过 | 任务 completed + 产物 commit |
| S2 并发 | 双 IDE 同时各领 1 任务 | auto 模式投 2 个任务 | 2 任务均 completed，无 worker 状态污染 |
| S2 并发 | 重试不串台 | 投 1 个必失败任务（如写只读文件） | 重试次数 ≤3，最终 failed，其他 worker 不受影响 |
| S3 稳定 | 连续 3 轮 hello world | 同一 IDE 连续派发 3 个任务 | 3/3 completed，每轮 worker 回 idle |
| S3 稳定 | 超时处理 | 任务 timeout 设 5s（IDE 实际要跑 60s+） | 超时标记，不挂死，worker 回 idle |

## 执行方式

```bash
# 一键跑全套（约 15-30 分钟，取决于 IDE 速度）
python3 scripts/worker_test.py --ide opencode --repo /home/tony/projects/fallback

# 只跑单点
python3 scripts/worker_test.py --ide opencode --suite s1

# 并发（需要两个 IDE）
python3 scripts/worker_test.py --suite s2 --ide opencode --ide pi-agent
```

## 判定规则

- **S1 任一失败** → IDE 未接入成功，禁止进入 S2
- **S2 失败** → 派发架构有并发 bug（对照 worker 释放逻辑）
- **S3 失败** → 稳定性问题（对照 dispatcher 超时处理）
- 测试产生的任务卡（T-T9xx 系列）跑完自动清理

## 历史缺陷库（测试项来源）

| 缺陷 | 症状 | 修复 | 对应测试 |
|------|------|------|----------|
| info() 缺 phase 参数 | TypeError: info() missing 'msg' | dispatch.py:372 补 "DO" | S1 冒烟 |
| `__main__` 在文件中间 | NameError: _run_dispatcher not defined | 移到文件末尾 | S1 端到端 |
| _set_worker_idle 漏 task_id | worker 永远 busy → 验证死循环 | 4 处调用补全 | S2 重试不串台 |
| pi model 带 provider 前缀 | pi rc=1 秒退 | dispatcher 解析 provider/model | S1 冒烟 |
| payload 无 model 字段 | opencode build_instruction KeyError | dispatcher 默认链兜底 | S1 冒烟 |
| opencode 默认 `$HOME` 无写权限 | `BadResource: FileSystem.access (/dev/null/opencode.jsonc)` | 每次 run 设置独立临时 `$HOME` + `--pure` | S1 端到端 |
| opencode 默认模型链路落到 ModelScope | `unknown certificate verification error` | 固定模型链 `hy3-free → nemotron-3.5-lightning-free → big-pickle`，显式 `--model` | S1 冒烟 |
| pi-agent 默认 `sensenova-6.7-flash-lite` 响应慢 | S1 e2e 卡住不返回 | 改为 `deepseek-v4-flash`（9.7s 完成，前 6 倍耗时） | S1 冒烟 |

## 新 IDE 接入 checklist

1. [ ] 写 `dispatchers/dispatch_{name}.py`（对照模板）
2. [ ] `config.json` 登记（enabled: true）
3. [ ] 跑 S1 → S2 → S3 全绿
4. [ ] 更新本文件"已验证"清单
