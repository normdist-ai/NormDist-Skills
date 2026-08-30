# RCA：fallback 服务频繁重启（OPT-005/009/010 三连失败根因）

**日期**：2026-08-27 19:50
**分析人**：小美（PM）
**张老师指导**：3003 只有 fallback 用；开发期修订代码后启动服务，很可能没考虑原有运行中的服务；**正确做法是"重新启动（restart）"而不是"全新启动（另起进程）"**。

## 时间线（journalctl + autodev 日志交叉验证）

| 时间 | 事件 | 证据 |
|------|------|------|
| 08-26 12:58 | fallback.service 正常运行（PID 259866） | systemd ActiveEnterTimestamp |
| 08-27 07:19 | 有人操作 DB（生成 fallback.db.bak-20260827-071924），疑似开发活动开始 | 备份文件名时间戳 |
| 07:21:00 | 老实例收 SIGTERM 优雅退出（无 "Stopping" 行 → 非 systemctl stop，是外部 kill） | journal 259866 "Shutting down" |
| 07:21:05 起 | systemd 拉起新实例 → `[Errno 98] address already in use` → `Restart=always` 每 5-10s 无限重试 | journal 370110+ |
| 07:21–19:46 | **崩溃重启 4394 次**（每分钟约 6 次，持续 12.4 小时） | `grep -c "Main process exited"` |
| 17:33 | log_analysis 检测到 restart 风暴 → 建 OPT-010（第 3 张同题卡） | autodev 日志 |
| 17:38 | hermes-studio cgroup 内起 `uvicorn --reload`（PID 465018）占住 3003 —— 开发实例与 systemd 服务并存 | `ss -tlnp` + `/proc/465018/cgroup` |
| 19:30–19:43 | 心跳派发 OPT-010 → IDE 交付 commit 8250147（熔断+单测）→ 验证 3 次挂 → 标 failed | dispatch 日志 |

## 根因链（三层）

### RC1（直接根因）：开发期"全新启动"撞端口
修订代码后**另起** `uvicorn --reload`（开发实例），不断开 systemd 原服务 → systemd 服务抢不到 3003 → 崩溃循环。07:21 首次触发时同样有先占进程（已消亡不可追溯），17:38 的开发实例是现存实证（cgroup 指向 hermes-studio，即 IDE/开发流程所起）。

### RC2（放大器）：`Restart=always` 无熔断
端口被占是确定性失败，`Restart=always` + `RestartSec=5` 把单次冲突放大成 4394 次重启风暴，日志噪声掩盖真因，log_analysis 只能数 restart 次数建卡。

### RC3（流程缺陷）：OPT 卡三连失败未止血
- OPT-005/009/010 同一指纹三次建卡，前两次 failed 未触发有效 RCA（rca.py 存在但没跑）
- OPT-010 验证挂的直接原因：**回归基线绝对门（0 failed）撞上存量测试债**——10 个失败测试在 OPT-010 之前的提交 aaec5f5 上同样失败（实测 4/10 复现于 baseline，其余 6 个为前端 JS 断言同类问题），非本次修复引入
- **dispatch payload 指错卡片路径**：payload 写 `/home/tony/projects/fallback/.autodev/tasks/OPT-010.md`，实际卡片在 `~/.hermes/.autodev/projects/fallback/optimizations/cards/OPT-010.md`，IDE 读不到原卡（靠 payload 内嵌描述完成，属侥幸）

## 修复与部署（已执行）

1. **杀游离实例**：kill 465018/465020（`--reload` 开发实例），端口释放
2. **部署新 unit**（IDE 交付的 deploy/fallback.service + 部署侧修正）：
   - `Restart=on-failure` + `StartLimitIntervalSec=60` + `StartLimitBurst=10` + `StartLimitAction=none`（熔断：60s 内 10 次失败即停，不再风暴）
   - 部署修正：`ExecStart` 路径 `/usr/local/bin/uvicorn` → `/home/tony/.local/bin/uvicorn`（IDE 交付的路径按 Docker 镜像写，本机不存在，203/EXEC）；`WorkingDirectory=/app` → `/home/tony/projects/fallback`
3. **restart 方式重启**（张老师定的原则）：`systemctl --user daemon-reload && restart`，非另起进程
4. **验收**：active、3003 监听、`GET /` 200、`GET /v1/models` 200、45s+ 无重启

## 规则固化

1. **开发期服务重启纪律（张老师 08-27 定）**：修订代码后启动服务 = `systemctl --user restart fallback.service`（重新启动），**禁止**另起裸 uvicorn 全新启动。临时调试实例用独立端口（如 3004），用完即杀。
2. IDE 服务端改动的验收标准增加：交付的 unit/exec 路径必须与目标机一致（或用 `which uvicorn` 实测），Docker 路径 ≠ 裸机路径。
3. 回归基线门与存量测试债冲突时：先在 baseline 提交上复跑确认"存量 or 新引入"，存量债单独建卡，不阻塞当次修复验收（verify.py 改进另建卡）。
4. OPT 卡同指纹第 2 次失败必须先跑 `rca.py`（纪律已有，本次执行层失守）。

## 遗留

- 10 个存量失败测试（test_router_manager×3、test_migrations×1 缺 alembic、前端 JS 断言×6）→ 建卡 T-1035
- dispatch payload OPT 卡片路径错误 → 建卡 T-1036
- verify.py 回归基线应支持"相对 baseline 比较" → 建卡 T-1037
