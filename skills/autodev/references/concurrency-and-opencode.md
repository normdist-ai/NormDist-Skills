# Worker 并发容量与 opencode 使用约束

> 源自 2026-08-28/29 晚实测复盘：3 个 opencode 并行触发批量 exit 241（进程被杀），
> 后加内存至 9.7GB 恢复。本文件是"饱和派发"（OPT-012）落地的实测基线，不是理论值。

## 实测进程内存基线

| 组件 | RSS 实测 |
|------|---------|
| opencode run（含 node 运行时，峰值） | ~600MB |
| opencode web / 桌面服务 | ~220MB |
| monitor.py + dispatch.py 配套 | ~80MB |
| hermes 自身 | ~1.5–2GB |

## 并发上限公式

```
并发上限 = floor((available - hermes自身 - 系统预留1GB) / 700MB)
```

- **7.8GB 机**（23:32 事故现场）：理论上限 2，实际开 3 → 批量 OOM。exit code 241 是进程被杀的典型特征，`dmesg` 无 root 看不到 OOM 记录，但多个后台进程**几乎同时**死亡即为信号。
- **9.7GB 机**（2026-08-29 加 2GB 后）：available 6.3GB → 上限 2 个 worker，充裕。
- **120GB 机**（.6 模型服务器）：内存不是瓶颈，8-10 worker 只用 4%。真实瓶颈是 **16 核 CPU** 与 **免费模型限流**——免费模型高并发会集体 rate limit，机器空转。

**结论：机器内存是必要条件，模型限流是真实上限。** 别用内存算产能就停下。

## ⚠️ opencode CLI 硬约束（踩过的坑）

1. **裸 `opencode run` 在本机不可用**：不带 `--model` 时回退到内置默认 `ZhipuAI/GLM-4.6`，而本机无 Zhipu key → `Error: Model id : ZhipuAI/GLM-4.6 , has no provider supported`。dispatch 一直**显式传 `--model opencode/hy3-free`** 才没踩这个坑。任何手工调用 opencode 都必须带 `--model`。
2. **`opencode/hy3-free` 是官方内置免费模型**，不是我们配的第三方。`opencode models | grep "^opencode/"` 列出的全部是官方免费档（zen）。不要误删当成"我们的模型配置"。
3. **配置文件语义**：`~/.config/opencode/opencode.jsonc` 里的 `defaultModel` 只是裸调用的兜底默认值。删掉它 = 裸调用必崩（回退 Zhipu）。dispatch 链路不受影响（一直显式传参）。
4. **rate limit 修复**：`opencode run --model opencode/hy3-free` 报 `Rate limit exceeded` 时，重装（见下）会刷新 session，实测重装后立即恢复（返回正常）。
5. **官方安装/重装**（已实测可用）：
   ```bash
   curl -fsSL https://opencode.ai/install | bash     # 安装/重装
   opencode --version                                 # 当前 1.18.23
   opencode auth list                                 # 检查 credentials
   ```
   装后路径：`/home/tony/.local/bin/opencode`。装前备份配置：`cp ~/.config/opencode/opencode.jsonc /tmp/opencode.jsonc.bak`。

## 超发根因（23:32 事故的代码级根因）

事故链，按时间顺序：

1. `dispatch.py` 派发失败时**错误重置 worker 状态为 idle**（实际 IDE 进程还在跑）
2. 依据错误状态**超发**任务 → 峰值 3 个 opencode run 并行
3. 内存临界 → 3 个后台进程同时 exit 241
4. monitor 检测到卡片卡 `in_progress` → 红灯互锁（`CHK-LOG-03`）正确触发

**修复方向（OPT-012 验收项）**：dispatch 前检查**实际存活进程数**——
`pgrep -f "opencode run" | wc -l` ≥ 上限就拒绝派发。机器检查，进 pipeline，不依赖任何模型记性。
**同时必须修 worker 状态机**：派发失败不能重置 busy 状态，否则同一个 bug 会反复超发。

## 排查速查

```bash
free -h | sed -n '2p'          # used / available
pgrep -c "opencode run"        # 实际并发数（bracket 技巧防自匹配: pgrep -f "opencode [r]un"）
ps -eo pid,rss,cmd | grep opencode | grep -v grep | awk '{printf "%.0fMB\n",$2/1024}'
ps -p <pid> -o pid,stat,etime   # 确认进程是否活着（worker 状态 ≠ 进程事实）
python3 scripts/monitor.py lockstat   # 红灯锁状态
python3 scripts/monitor.py unlock --project <p>  # 复位（确认根因修复后）
```

**判断纪律**：worker 状态是台账，进程事实是真相。两者不一致时以进程为准，修台账。
