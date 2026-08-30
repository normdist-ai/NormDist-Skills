# 渐进吸纳模式 — 从半成品/遗留技能吸收价值

> 来源：2026-08-22 autodev v0.4.0 开发实践
> 原则：旧技能不整块迁移，逐个识别有价值的模式，一个一个吸纳

## 吸收流程

1. **列出候选技能** — 找到同领域的半成品/遗留技能（如 ads-agent、adp-parallel-dev-pattern、auto-develop-system）
2. **逐个读取** — skill_view / read_file，只读不改
3. **提取可吸纳模式** — 每个旧技能提取 1-5 个有价值的知识点/方法
4. **排优先级** — P1（立即吸纳）→ P2（后续）→ P3（观察）
5. **逐个实现** — 一次只做一个，写脚本 + 测试 + py_compile
6. **todo 追踪** — 每个吸纳项一个 todo，完成即标记

## 已吸收模式（autodev v0.4.0）

| 来源技能 | 吸收的模式 | 实现脚本 | 优先级 |
|----------|-----------|----------|--------|
| ads-agent | Worker 心跳超时检测（45s 阈值，auto-offline，recover on heartbeat） | `worker_manager.py` heartbeat/reclaim | P1 |
| session_sync.py | 从 state.db 增量同步飞书聊天记录（过滤脏消息+关键词筛选） | `sync_communications.py` | P1 |
| spec_engine.py | 确定性规格文档生成（自动提取文件清单+验收条件，无 LLM 调用） | `spec_generator.py` | P2 |
| adp-parallel-dev-pattern | 并行派发前文件隔离检查（防多 Worker Git 冲突） | `file_guard.py` | P3 |

## 关键设计决策

### "代理即 LLM" 原则

用户原话："那个所谓的 LLM 就是你本人啊。我跟你对话的时候，你不就已经把需求提取出来了吗？而你本人只是需要一个提取需求的规则就行了。"

**含义**：不需要再调一个独立的 LLM API 来"理解"用户需求。代理在对话过程中已经理解了需求，脚本的作用只是：
- 将已理解的结构化信息（kind/priority/files/acceptance）转成标准格式存盘
- 确定性规则转换（如从需求文本中正则提取文件名、验收条件）

**对比**：旧 autodev-system 的 `req_extractor.py` 依赖 LLM API 调用（从 model_configs 读模型配置），过重且不稳定。autodev 的 `record_requirements.py` 纯参数传入，`spec_generator.py` 纯规则，零 LLM 依赖。

### 吸收完毕的旧技能处理

- 保留现状（用户选择 "保留现状"）— 不删除旧技能，作为基础设施继续运行
- 在 autodev 的 SKILL.md 中不引用旧技能路径，完全自包含
