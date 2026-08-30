# 需求三层体系与 PRD（2026-08-26 张老师审查确立）

## 背景
张老师审查发现：只有 REQ 卡片（原始）+ REQUIREMENTS.md（登记册）两层，缺专业产品需求文档（PRD）。且 REQUIREMENTS.md 曾滞后（RQA 审查已 pass 但需求状态未升 verified——mark 靠手动，没挂进流程）。

## 三层需求体系

| 层 | 载体 | 回答的问题 | 维护方式 |
|---|---|---|---|
| L1 原始需求 | `requirements/REQ-*.md` | 用户当时说了什么 | 不可变，追溯用 |
| L2 需求登记册 | `requirements/REQUIREMENTS.md` | 要什么、进展如何（RTM） | `requirements_doc.py` 自动聚合 |
| L3 产品文档 | `requirements/PRD.md` | 为什么做、给谁做、约束 | `prd_generator.py build` 数据节自动 + 人工节手填 |

**三件套同步**：`record_requirements.py` 建卡后自动刷新 L2 + L3。

## PRD.md 八节结构
- 1-3 人工维护（背景与目标/用户画像/竞品参考）：**自动刷新不覆盖人工内容**（`load_prev_human` 机制，已实测验证）
- 4-8 自动：需求范围与优先级（P0 关键路径）/ 功能详述 / **NFR 非功能需求自动识别** / RTM / 变更历史

**NFR 识别**（`NFR_PATTERNS`）：从需求文本关键词识别 5 类约束——性能/安全/可用性(降级熔断)/兼容性(断点)/可观测性，标注来源 REQ。fallback 实测识别出 5 类。

## 状态机与升级路径
`planned → implemented → verified`（deviation=发现偏差）
- RQA 审查 pass → 需求升 verified：**目前手动 mark**（`requirements_doc.py mark --req X --status verified`）
- 已知缺口：未挂进 loop_engine checking 钩子，会漏（待办）

## 用户偏好（张老师）
- 会索看需求文档原文，并区分「原始需求记录」vs「专业 PRD」——两层都要能拿出来
- PRD 人工节（背景/用户/竞品）属产品负责人职责，agent 可代起草但须用户审改
