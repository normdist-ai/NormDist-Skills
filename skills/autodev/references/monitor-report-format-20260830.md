# 监控状态报告五段式格式定稿（2026-08-30）

张老师 2026-08-30 08:25–09:00 策划拍板，AutoDev v1.7.4 落地。
本文件记录格式决策与实现要点，供后续维护者对齐口径。

## 一、五段式结构（张老师定义）

| 段 | 内容 | Markdown 标记 |
|----|------|--------------|
| ① 标题 | 【AutoDev】系统监控报告 | `##` 二号标题 |
| ② 元信息 | 报告时间、报告人员 | `>` 引用 |
| ③ 项目信息 | 项目名称、任务卡片 | 正文（小一号） |
| ④ 报告内容 | 产线状态 → 开发工具 → 工作日志 → 代码产出 | 普通文字 |
| ⑤ 工作提示 | 异常处置明细、巡夜巡检计数、红灯停线原因 | `>` 引用 |

各段之间用空行分隔。

## 二、关键决策

### 产线状态 = 安灯状态（合并为一项）
张老师明确：这两个角色项其实是同一个东西，**只显示一个圆点，不写文字**。
- 实现：`_line_state(project)` 读 `projects/<proj>/andon.json` 的 `light`
  → `red→🔴` / `yellow→🟡` / 其他→`🟢`
- 兜底：无 andon 数据时按 `red_locked()` 判定
- 位置：报告内容段**首行**

### 报告人员：写进 config，不从 SOUL.md 读
张老师定则（08:59）：
1. 每个代理知道自己名字 → 技能初始化时写进 config
2. 运行时从 SOUL 读会消耗大量 token → 禁止
3. 认知自我类信息直接落 config，运行时只读

- 存储：`~/.hermes/.autodev/config.json` 顶层字段 `agent_name`
- 读取：`_agent_name()` 只读该字段；缺失/为空兜底 `Hermes Agent`
- 初始化钩子：`init.py --agent-name <名字>`
  优先级：`--agent-name` 显式传入 > 已有 config 值 > 空（记 INIT 日志提示）
- 跨代理隔离：韩梅梅/贾维斯各有独立 `HERMES_HOME`，
  各自执行 `init.py` 填各自名字，互不干扰

### 任务卡片行归入项目信息段
原格式把「任务卡片：正常（n/m）」插在报告内容段行首，
现按张老师要求移到③项目信息段（紧跟项目名称）。

### 「异常处置」改名「工作提示」
原因：该段不再只装异常。巡夜巡检提示（第几次、待办数）也放这里，
段名需中性。

### 巡夜提示文案
守夜模式下 daemon 把 `idle_streak` 传入 `_send_digest(night_count=...)`：
- 未达阈值：`巡夜第 N 次：待办任务 X 张，连续 3 次无工作后监控自动退出`
- 达阈值（`IDLE_EXIT_ROUNDS=3`）：`巡夜第 N 次：待办任务 X 张，本轮巡检后监控将自动退出`
- 产线运行中传 `night_count=0`，不显示巡夜行

### n/m 口径统一
统一为「异常数/该组总数」（与代码实际输出一致）。
旧 docstring 写「合格数/总数」是错的，已同步修正。

## 三、飞书 Markdown 通道（v1.7.5 实测更正，取代 markdown-feishu 技能结论）

### ⚠️ 关键更正（2026-08-30 09:29–09:44 实证）
`markdown-feishu` 技能记录的「飞书 DM text 渲染 H1/H2 与引用块」**不适用于 autodev**——
该技能是在 **Hermes 自身消息通道**上测的；autodev 走**飞书 Open API 直发**，两条通道渲染能力不同：

| 通道 | msg_type | markdown 渲染 |
|------|----------|--------------|
| Hermes feishu adapter（`_build_outbound_payload`） | 自动判定 → `post` + `md` 元素 | ✅ 渲染 |
| autodev notify.py **旧实现** | `text` | ❌ `##`/`>` 原样显示 |
| autodev notify.py **v1.7.5** | `post` + `md` 元素 | ✅ 渲染（09:43:55 实测确认） |

**规则：飞书 Open API 要渲染 markdown 必须用 `msg_type=post` + `{"tag":"md","text":...}` 元素，
`msg_type=text` 恒为纯文本。**

### 降级策略（v1.7.5）
post 优先；飞书拒绝则回退 text（保底不丢消息）；
**降级必打警告日志** `post 被飞书拒绝…已降级纯文本`，避免样式静默丢失（沿用 P0-G 纪律）。

### 段落间距：必须用 post 原生分段（E 方案，2026-08-30 10:15–10:17 实测）

- **问题**：post 单个 md 元素内的 `\n\n` 空行被飞书渲染器**折叠**，段与段之间
  没有可见间距（张老师 10:07 报"没有空行分隔内容"）。
- **实测五方案**（A 双换行 / B 四换行 / C 每段独立元素 / D 行尾双空格 /
  E 每段独立元素+段间空行元素）——张老师 10:17 拍板：**E 方案成功**。
- **实现**：`notify.py _build_markdown_post_segments(segments)`——每段一个 md
  元素（`content` 数组每项=一行），段间插一个全角空格空行元素 `　` 撑出间距；
  `send_digest(segments=...)` 透传；`monitor.py _send_digest` 产出五段列表。
- **注意**：单个 md 元素**内部**的 `\n` 换行正常（引用块多行、项目信息多行
  靠它），但 `\n\n` 被折叠——**段间空行永远不要写在 md 文本里，必须走分段结构**。

### 仍适用的格式约束（模板内容侧，与通道无关）
- 标题只用 `##`（H2）；元信息/工作提示用 `>` 引用块；各段空行分隔
- 全文**不用反引号**（行内代码/代码块在 post+md 下行为未验证，规避）
- 产线状态只放圆点 🟢🟡🔴，不带文字

## 四、n/m 分组映射（不变）

| 组 | 检查项前缀 |
|----|-----------|
| 开发工具 | `CHK-HERMES-*` + `CHK-IDE-*` |
| 工作日志 | `CHK-LOG-*` |
| 代码产出 | `CHK-CARD-*` |

## 五、实施清单（v1.7.4 已完成）

- [x] `monitor.py` 新增 `_agent_name()`（只读 config，不碰 SOUL）
- [x] `monitor.py` 新增 `_line_state()`（andon light → 圆点）
- [x] `monitor.py` `_send_digest` 重写五段式，新增 `night_count` 参数
- [x] `IDLE_EXIT_ROUNDS` 从 daemon 局部变量提升为模块级常量
      （原来 `_send_digest` 访问不到，Pyright 报未定义 → 真 bug）
- [x] daemon 主循环：`night_count=0 if active else idle_streak`
- [x] `config.json` 新增 `agent_name: "小美"`
- [x] `init.py` 新增 `--agent-name` argparse 钩子
- [x] 五场景实测渲染正确

## 六、已知遗留（非本次范围）

- `CHANGELOG.md` 用字面 `\n` 而非真实换行存储（预存在格式问题，
  整文件仅 5 行）。本次按原格式插入未改动该约定，后续可统一规整。
- `init.py` 对 `autodev-skill` 项目建软链接时 `IsADirectoryError` 崩溃
  （该项目自身带 `.autodev` 目录）。预存在问题，不影响 config 写入
  （崩溃发生在软链接阶段，config 已落盘）。
- fallback 当前有 OPT-027/OPT-028 两张 pending 卡，
  故报告显示 `任务卡片：异常（0/2）` 是**如实反映**（2 张待办、0 人在跑），
  正是新口径要暴露的信息。