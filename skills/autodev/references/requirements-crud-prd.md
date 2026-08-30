# 需求管理与 PRD 体系（2026-08-26 张老师两轮审查定稿）

> 覆盖：需求 CRUD（JSON 存储）、三层文档体系、PRD 生成器、环境事实核对纪律。
> 与 `c-phase-and-optimization.md` 互补：那篇讲 C 阶段对标+优化循环，本篇讲需求管理本身。

## 1. CRUD — 需求唯一管理入口（张老师 08:46 意见）

**此前缺口**：只有「增」（record_requirements）+「改状态」（requirements_doc mark），删/查空白。张老师要求：至少增删查改 + 需求目录 + 需求详情用格式化 JSON 保存。

**`requirements_crud.py` 五命令**：

| 命令 | 用法 | 要点 |
|---|---|---|
| add | `--title --desc --type --priority P0-P3 --accept "标准1;标准2"` | 自动生成 REQ-YYYYMMDD-NNN |
| list | `[--status --priority --keyword]` | 首次访问自动迁移旧 md 卡 |
| get | `--id REQ-x` | 返回完整 JSON 详情 |
| update | `--set k=v ... [--status --priority]` | 状态机校验 + 变更历史自动追加 |
| delete | `[--hard]` | 默认软删 archived；--hard 物理删 |

**JSON 双层存储**：
```
requirements/
├── index.json        # 目录（id/title/priority/status）
├── REQ-x.json        # 详情（结构化字段，程序读写）
├── REQ-x.md          # 人类可读（从 JSON 派生，覆盖写）
├── REQUIREMENTS.md   # L2 登记册
└── PRD.md            # L3 产品文档
```

**级联刷新**：每次 CRUD 变更自动刷 派生md → REQUIREMENTS.md → PRD.md（v1.2.24 教训：文档滞后=状态升级靠手动没挂流程）。

## 2. PRD 生成器（`prd_generator.py build [--force]`）

- **数据节（自动，每次覆盖）**：需求范围/优先级（P0 关键路径）、功能详述、NFR、RTM、变更历史
- **人工节（保留）**：背景与目标/用户画像/竞品参考——`load_prev_human()` 从现有 PRD 抽取人工内容，重建时回填，**不会覆盖**（实测验证：写入人工背景→重新 build→内容保留）
- **NFR 自动识别**：关键词模式识别 5 类非功能约束（性能/安全/可用性-降级熔断/兼容性-断点/可观测性），标注来源 REQ
- 占位符判定：以「（待产品负责人填写」开头的视为未填，不保留

## 3. 环境事实核对纪律（端口事件教训）

起草 PRD 背景时把 fallback 端口写成 8180——照抄了过时 README（代码 8/25 已改 3003，README 漂移）。张老师看 PRD 后澄清：**端口 3003，参考软件 freellmapi + new-api**。

**规则**：
1. PRD/需求文档中的环境事实（端口/IP/版本/服务名）写前**必须实测**：`ss -tlnp | grep :端口`、`curl -m 3 http://ip:端口/`，不信仓库文档
2. 发现文档漂移顺手修源头（README 已随 commit ede9aae 修正，IP 同时对齐 10.28.9.61）
3. 用户澄清后：改 PRD 人工节 + 源 REQ JSON（`requirements_crud.py update --set`）→ 级联刷新 → 全局 grep 旧值残留（排除 history 追溯行）

**fallback 权威事实**：端口 **3003**（10.28.9.61，systemd user 服务）；参考软件 **freellmapi（10.28.9.6:3001，模型聚合//models/chat//analytics）+ new-api（10.28.9.6:3000，渠道/密钥/控制面板）**；Lwms3 仅为历史布局参考（REQ-003 已 verified），不属产品参考软件。

## 4. 用户偏好（张老师，PRD 相关）

- 会主动索看需求文档原文，并区分「原始需求记录」vs「专业 PRD」——两层都要随时能拿出
- 会亲自校对 PRD 并给澄清（端口、参考软件）——澄清即事实修正令，全链路同步不能只改一处
- PRD 人工节属产品负责人职责，agent 可代起草但标注待审改；改后重发文件给用户
- 文件交付用 `cp` 到 /tmp + `MEDIA:/tmp/...` 路径发飞书

## 5. 已知缺口（待办）

- RQA 审查 pass → 需求升 verified 仍靠手动 mark，未挂 loop_engine checking 钩子
- REQ-20260825-001（P0 网关真实转发）关联任务 T-103 failed，需求 pending 挂起待重派或需求变更
