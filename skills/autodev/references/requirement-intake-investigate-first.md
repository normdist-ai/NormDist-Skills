# 需求接收：先实测根因再建卡（investigate-first intake）

> 模式沉淀自 2026-08-28 五需求会话（模型列表并集 / cherrystudio 拉取慢 / 模型链路页 / Auto 照搬 / Fallback 供应商）。
> 触发：用户一次提多个需求，或需求含「优化/慢/照搬 XX」类描述。

## 为什么要先调研

需求卡只写「做什么」时，IDE 要自己重新发现根因——这是 PM 职责的转嫁。PM 在 P 阶段先花 10-20 分钟实测定位，把**根因 + 代码位置 + 参考实现**写进卡里，IDE 直接从已知位置开工，PDCA 轮次显著减少。

## 执行顺序（已验证）

1. **逐条归类**：哪些是新功能（建新卡）、哪些与既有 REQ 卡重叠（update 合并进旧卡，不重复建）。
   - 案例：5 条需求中 3 条与 REQ-20260827-001（命名模型组）高度相关 → update 旧卡扩充需求 B/C，只新建 REQ-20260828-002。
2. **性能类需求先实测**：curl + `time` 拿到具体耗时数字，定位慢代码行。
   - 案例：cherrystudio 慢 → 实测 `/v1/models` 2.96s → 定位 `_collect_models()` 每请求实时聚合所有 adapter 无缓存 → 卡里直接写「加 TTL+事件失效缓存」。
3. **「照搬 XX」类需求先提取参考实现**：从参考系统源码提取算法全貌，存到**项目 docs/**（不是技能 references——那是给 IDE 看的）。
   - 案例：「Auto 完全照搬 freellmapi」→ SSH 提取 `router.js` 的 Thompson 采样/策略轴/惩罚衰减 → 存 `projects/fallback/docs/freellmapi-auto-algorithm.md` → T-1052 卡里直接引用该文档。
4. **建卡时把调研结论写进 detail**：文件路径、函数名、根因一句话、验收指标数字化（如「缓存命中 <200ms」）。
5. **依赖排序 + 并行派发**：无模块冲突的卡并行派（如 T-1051 后端缓存 vs T-1052 新数据表），有依赖的排队（T-1053/T-1054 等 T-1052 表建好）。

## 从运行容器提取参考算法的套路

```
# 1. 找挂载/源码位置
ssh user@host "docker inspect <container> --format '{{range .Mounts}}{{.Source}} -> {{.Destination}}{{println}}{{end}}'"
# 2. 定位实现的文件（编译产物在 dist/）
ssh user@host "docker exec <container> sh -c 'grep -rn -l -i \"<关键词>\" /app/server/dist/{routes,services}/*.js'"
# 3. 拉全源码段（不是只 grep 行号——算法要完整上下文）
ssh user@host "docker exec <container> sh -c 'sed -n \"700,760p\" /app/server/dist/services/router.js'"
# 4. 整理成中文算法文档存项目 docs/，概念映射表（参考系统概念 → 本项目对应）
```

注意：`ssh ... -t` + 非交互 stdin 会报 "Pseudo-terminal will not be allocated"（无害警告，可 grep -v 过滤）；docker exec 跑 CLI 时注意容器用户限制（如 gitea 必须 `-u git`）。

## 反模式

- ❌ 收到需求直接 sync_index add——卡里只有用户原话，IDE 拿到后先花半小时找代码在哪。
- ❌ 调研结果只留在对话里不落盘——IDE 和后续会话都看不到。
- ❌ 重复建 REQ 卡——先 `requirements_crud.py list` 查重叠，update 优先于 add。
