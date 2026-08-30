# Fallback Gateway 服务交付 — PM 验收盲点与陷阱（2026-08-27 集中总结）

> 来源：2026-08-27 fallback 项目集中批次（OPT-005/009/010 重启风暴 RCA + T-1035~T-1045）。所有结论均以实际日志/curl 证据落地，非推测。

## 1. 服务端改动的验收动作铁律

PM 验收服务端改动时，**commit ≠ 生效**。三类操作必须按顺序执行：
1. `systemctl --user daemon-reload`（改 unit 后必做）
2. `systemctl --user restart fallback.service`（**重启，不是另起进程**）
3. `curl` 实测线上返回：状态码 + 响应体 + 目标字段

**禁止**另起裸 `uvicorn` 开发实例。曾导致 3003 端口被抢、systemd 崩溃循环 12.4 小时 / 4394 次。

## 2. IDE 交付的 systemd unit 路径按 Docker 镜像写 ≠ 本机

IDE 常把 unit 写成 `WorkingDirectory=/app` + `ExecStart=/usr/local/bin/uvicorn ...`。本机真实路径：`WorkingDirectory=/home/tony/projects/fallback`、`ExecStart=/home/tony/.local/bin/uvicorn ...`。
IDE 按镜像路径写是**按规范做对的事**，但 PM 验收必须核对：`which uvicorn` 与 unit 中 ExecStart 一致，不一致则打回或部署侧修正。

## 3. `choices: null` 的 TypeError 陷阱

`data.get("choices", [])` **不能**防 JSON 显式 `null`——`get` 的默认值只在键不存在时生效，键存在且值为 null 时返回 None → `TypeError: 'NoneType' object is not iterable`。
修复：`data.get("choices") or []`，并在 null 时抛 AdapterError 透出上游真实 body（如 ModelScope 429 过载）。

## 4. 网关缺 stream 分支 = SSE 客户端全挂

`/v1/chat/completions` 若没有 `request.stream` 分支，客户端发 `stream:true` 也拿到完整 JSON；SSE 解析器把结束当成 `finish_reason:"other"` 抛 `AI_FinishReasonError`。
**不是上游供应商的错**（SenseNova 直连 stream 正常），排查先 grep `StreamingResponse|event-stream` 确认网关是否有流式路径，再查供应商。

## 5. usage_stats 落库是"请求次数"卡片的数据底座

`usage_stats` 表 0 行 → `/api/analytics total_requests` 恒 0 → "请求次数"卡永远 0。修统计卡片前先确认 chat 完成路径（success + failed 都要）有 `_record_usage()` 落库。

## 6. 控制面板卡片口径（2026-08-27 最终版）

| 卡片 | 口径 | 当前值 |
|------|------|--------|
| 供方数量 | `/api/providers` enabled 去重 | 5 |
| 模型数量 | 所有有效供方 model 并集去重 | 70 |
| 渠道数量 | 供方×模型组合行并集不去重 | 72 |
| 累计请求次数 | usage_stats 全表 COUNT | 全量累计 |
| 请求趋势 | 过去 **24 小时**整点聚合，success/failure 双线 | X 轴整点刻度 |

> 口径有变时：正在跑的 IDE 任务指令已注入改不了，正确做法是**派紧随的新卡覆盖**（如 T-1044），不中断旧卡。

## 7. 双远端 push 的连环坑（2026-08-27 亲历）

1. **CI 门失败即硬回滚已验证代码**：`push.py --ci` 的 `ide_completion` 检查把 INDEX=failed 但卡片字段=pending 的历史废卡当未完成，触发 `reset --hard deploy-stable`，回滚刚验收的 T-1037/T-1038。**补救**：reflog 恢复；**长期**：废卡字段先对齐，或 CI 失败不应自动硬回滚。
2. **PM 越界检测误报**：`git add -A` 卷入 runtime 产物 → 加 `.gitignore` 或用显式 `git add`。
3. **Gitea 凭证失效假象**：旧密码 → 401 被包装成 `Repository not found`，用 token 直推验证后更新 `~/.git-credentials`。
4. **push.py 对 `HEAD` 的处理**：`git push gitee HEAD` 报 "not a full refname"，正确形式 `HEAD:main`。

## 8. IDE run_exit=1 ≠ 交付失败

opencode 客户端 520/timeout 会返回 rc=1，但 commit 可能已落地。验收流程：先查 `git log --oneline -1` 是否有该任务 commit → 有则直接验收交付内容，不等 dispatch 的 exit_code。**不要把 dispatch rc 当交付成败的唯一判据**。

## 9. 派发器 payload 的 OPT 卡片路径

`dispatch.py` 曾把 OPT 卡片路径写死为 `{repo}/.autodev/tasks/{id}.md`，实际在 `~/.hermes/.autodev/projects/{project}/optimizations/cards/{id}.md`。**T-1036 已修**：按任务 ID 前缀路由目录。

## 10. 服务部署纪律（张老师 2026-08-27 定）

开发期修订代码后**重新启动**服务，不是全新启动。临时调试实例用独立端口（如 3004），用完即杀。这条是 4394 次崩溃循环的直接根因。
