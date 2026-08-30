# 数据源唯一：活跃项目收口与 heartbeat 职责瘦身（张老师 2026-08-30 22:04–23:50）

本文档取代 `config-centralization-active-project.md`（后者已被本次修正覆盖：分层方向纠正、4 处硬编码已清除、heartbeat 方向已定）。

## 起因：矛盾现象

`config.json` 的 `active_project` 已切到 `normdist-skills`，但监控脚本报告里项目名还是 `fallback`。

根因：活跃项目参数在**多个地方各自定义**——

- 审计范围（41 个脚本）：17 个脚本各自 `json.loads(config.json)`，25 个脚本各自解析 `projects` 列表
- 活跃项目默认值散落 4 处：`monitor.py p_hk`/`p_lockstat` 默认 `"autodev"`、`pipeline.py` 默认 `"fallback"`、`dispatch.py` 默认 `""`
- **真正的根因（23:06 抓到）**：`heartbeat_autodev.py:360` 硬编码 `"--project", "fallback"` 拉起 monitor daemon。config 已切项目，但 daemon 被心跳用旧项目名拉起，所以监控一直报 fallback——**报告里那个"项目名称：fallback"就是这一行造成的**

活跃项目一切换，这些硬编码默认值仍指向旧项目 → 矛盾。

**张老师定则：整个 autodev 技能，只有一处参数定义当前活跃项目。"数据源唯一"——无论经过几道手传递，源头只有一个。**

## 方案：`scripts/config.py`（唯一读写入口）

`scripts/config.py` 是全技能唯一允许读写 `config.json` 的模块。任何脚本不得直接 `open`/`json.loads` 该文件。

公开 API：

```python
import config as cfg

cfg.resolve_project(args.project)  # CLI 显式值 > active_project > 兜底 FALLBACK_PROJECT
cfg.active_project()               # str | None，只读 config.json
cfg.set_active_project(name)       # 唯一写入口
cfg.project_path(name)             # projects[].path
cfg.meta_dir(name) / cfg.card_dir(name)  # 元数据目录 / 任务卡目录
cfg.project_dirs()                 # 项目名列表
cfg.agent_name()                   # agent_name 字段，兜底 "Hermes Agent"
cfg.load() / cfg.save(dict)        # 整体读写；多字段更新用这对（单次读-改-写事务）
cfg.get(key, default) / cfg.set_field(key, val)  # 单字段
cfg.add_project(name, path, **extra)
```

`resolve_project()` 是唯一的项目名解析入口：CLI 显式传入 > `active_project` > `FALLBACK_PROJECT`（常量 `"autodev"`，全技能唯一允许的字面量默认值）。

## 异步脚本独立性 —— 张老师 2026-08-30 23:20 定案

**异步运行的脚本必须高度独立，自己读同一份 config.json，不依赖调用方传项目名。**

这修正了我最初的错误方案：我本来打算让 heartbeat 算好项目名再以参数传给 monitor，被张老师纠正——monitor 是独立运行的脚本，除非调用方显式传参，否则它应该自己运作。

实现方式：`monitor.py` 的 `--project` 全部改为 `default=None`（可选），在 `main()` 解析后统一补：

```python
args = ap.parse_args()
if getattr(args, "project", None) is None:
    args.project = cfg.resolve_project(None)
```

- 显式传参优先生效（编排器可定向调度某个项目）
- 不传则 monitor 自己读 config.json 的 `active_project`

**实测**：`python3 monitor.py card`（不带任何参数）→ 自动解析出 `normdist-skills`，原来是 fallback。

**顺带修正**：`housekeeping`（清全局日志）和 `lockstat`（查全局红灯锁）都是**全局限定操作**，跟具体项目无关，本就不该有 `--project` —— 直接删除参数，而非迁移默认值。原先的 `default="autodev"` 是死参数（handler 是 lambda，从未消费 `args.project`）。

## HERMES_HOME 官方解析（张老师 2026-08-30 纠正）

张老师：「尽可能用官方定义的环境变量定位 `{HERMES_HOME}`。不同操作系统、不同安装方式，用 `~/.hermes/` 是不对的。」

三级解析，**只在 `config.py` 的 `hermes_home()` 里做一次**：

1. 环境变量 `HERMES_HOME`（官方权威）
2. `hermes config path` CLI 推导 → 取父目录（`{HERMES_HOME}/config.yaml` → parent）
3. 兜底 `os.path.expanduser("~/.hermes")`

官方依据：Hermes 文档明确 HERMES_HOME 是定位全部状态（config/memories/skills/sessions）的权威变量，profile 模式与容器模式下该值会变化，且「state 通过 HERMES_HOME 做 profile 隔离，HOME 不是 profile 选择 config/memory/skills 的方式」。

**禁止**在脚本内写 `Path(os.environ.get("HERMES_HOME", str(Path.home())))` 这类重复解析——统一用 `cfg.HERMES_HOME`。

## 分层规则（防循环导入）—— 张老师 2026-08-30 23:40 定案，方向已纠正

**依赖方向唯一：`config.py → log.py`（单向）。**

| 模块 | 角色 | 可 import | 禁止 |
|------|------|-----------|------|
| `log.py` | **纯记录基础设施** | 仅标准库 | ❌ 绝不 import 任何项目内脚本（config/业务脚本都不行） |
| `config.py` | 数据访问层 | ✅ 可 `import log`（如参数变更时记一笔） | ❌ 不 import 任何业务脚本 |
| 业务脚本 | 上层 | ✅ config + log | ❌ 直读 config.json |

**为什么是 config→log 而不是反过来（张老师 23:40 纠正）**：我原先写的方向是「config 禁引 log，允许 log→config」，被张老师纠正。他的判断：log 的职责只是"记录"，像 `print` 一样谁都能用，它不该知道 config、项目、业务的存在；config 是数据层，参数变化时想留痕是合理的——所以 config 依赖 log 顺理成章，反向则会让最高频导入的 log 背上 config 的依赖与子进程兜底。

**实测**：`log.py` 当前仅 import `os/sys/datetime/pathlib`，零项目依赖，已符合。规则已写入两个模块的 docstring 防止改坏。

**性能注意**：`hermes_home()` 在模块加载时执行（`HERMES_HOME = hermes_home()`），含 `hermes config path` 子进程兜底（timeout 10s）。环境变量已设定时检查在子进程之前、零开销；heartbeat wrapper 会显式设 `HERMES_HOME`，实际走不到子进程分支。不要把 config 的 import 加到 log 或其他底层模块里。

## ✅ 已完成并验证

- `scripts/config.py` 落地，自测通过（带/不带 `HERMES_HOME` 两种环境都解析出 `/home/tony/.hermes`）
- `monitor.py` 7 处直读 `config.json` **全部清零**（`grep -c 'AUTODEV_DIR / "config.json"' monitor.py` = 0）
- `monitor.py` 顶层 `HERMES_HOME`/`AUTODEV_DIR` 改为取自 `cfg.HERMES_HOME`/`cfg.AUTODEV_DIR`
- 4 个重复函数改为委托：`_resolve_repo`→`cfg.project_path`、`_active_project`→`cfg.active_project`、`_agent_name`→`cfg.agent_name`、`_write_active_flag`→`cfg.load/save`（3 字段需单次事务）
- 3 个单字段读取简化：`_digest_interval`、`_retention_days`、`_read_active_flag`
- **4 处硬编码项目名全部清除**：
  - `monitor.py p_hk`/`p_lockstat` → 直接删除 `--project`（死参数，全局限定操作）
  - `monitor.py` 其余 10 处 `required=True` → 改 `default=None` + `main()` 统一解析
  - `pipeline.py:498` `default="fallback"` → `default=None` + `cfg.resolve_project(args.project)`
  - `heartbeat_autodev.py:360` `"--project", "fallback"` → `cfg.resolve_project(None)`
- `py_compile config.py log.py monitor.py pipeline.py heartbeat_autodev.py` 全部通过
- `python3 monitor.py card`（无参数）→ 自动解析 `normdist-skills` ✓

验证命令（改完应无输出）：

```bash
grep -n 'default="autodev"\|default="fallback"' ~/.hermes/skills/normdist/autodev/scripts/*.py
```

## ⚠️ 未完成（张老师已定方向，待执行）

### 1. heartbeat 过度膨胀成第二个编排器 —— 待瘦身

张老师（23:20）：「心跳接口不需要搞太复杂……它唯一的作用就是检测 pipeline 有没有运行，如果没有，它就启动一下 pipeline，这是心跳接口的唯一作用。然后一切都是 pipeline 自己的事情了。」

`heartbeat_autodev.py` 现 507 行，函数清单证明它已漂移成第二个编排器：`dispatch_pending`、`self_resolve_red_lock`、`_resolve_red_lock`、`auto_advance`、`_card_status`、`_has_recent_git`、`count_pending_requirements`、`count_in_progress_tasks`……这些全是 pipeline/execute 的职责。

**应收敛为**：读 config.json 拿 active_project → 检查 pipeline 进程是否存活 → 没活就拉起 → 读状态数据展示 → 完。**不做派发、不读 INDEX.md、不解红锁、不推进阶段。**

### 2. 状态快照文件 `status.json` —— 设计已定，未实现

张老师提出：心跳要"显示数据"，那么是不是该有一个文件专门记数据？（vs 从日志里读）

**结论：建专用 `status.json`，不建议从日志读。**

| 方案 | 致命缺陷 |
|------|----------|
| 从日志读 | 日志按天滚动清理（`monitor_log_retention_days=30`），30 天前就没了；append-only 时间序，"当前状态"要全量 grep 聚合；格式一变就崩 |
| 现场扫 INDEX.md | 心跳每 30 分钟解析两次 markdown 表格，脆且慢 |
| **专用 status.json** | 一次读一个文件拿全量；原子写；可 diff 看历史 |

**关键：status.json 的写入方必须是 pipeline**（唯一编排器，天然知道状态），写入点在 `_advance()`（阶段推进的唯一出入口）。否则又是第二个真相，违反数据源唯一原则。

```json
{
  "project": "normdist-skills",
  "stage": "executing",
  "total": 3, "done": 1, "failed": 0,
  "updated_at": "2026-08-30 23:40:00",
  "last_error": null
}
```

数据流单向：`pipeline 干活 → 写 status.json → heartbeat 读并展示`。

### 3. dispatch.py 的 `--project default=""` 尚未迁移

`dispatch.py:1182` 仍是 `default=""`，需 `sys.path.insert(0, ...)` 后改走 `cfg.resolve_project()`。

## 配套：NormDist-Skills 仓库

自建技能统一入库 `normdist/NormDist-Skills`（三端：Gitea `10.28.9.6:3080/normdist-ai/NormDist-Skills`、GitHub `normdist-ai/NormDist-Skills`、Gitee `normdist/NormDist-Skills`）。标杆仓库 `OpenSenseNova/SenseNova-Skills`。技能放 `skills/`，安装路径 Hermes=`{HERMES_HOME}/skills/normdist/`、OpenClaw=`{baseDir}/normdist/`。`scripts/sync-all.py` 三端同步。

同步脚本已知坑：
- `git push` 输出走 **stderr**，不能用 stdout 判成功，必须用 `returncode` —— 实测三端全误判为失败，实际 `Everything up-to-date` 表示成功
- `REPO_DIR = Path(__file__).resolve().parent.parent`（脚本在 `scripts/` 子目录，`parent` 是 `scripts/` 不是仓库根）
- 技能复制排除项：`__pycache__/` `.git/` `.pytest_cache/` `.mypy_cache/` `.autodev/` `*.pyc` `*.pyo` `*.bak*` `data/` `activity/` `*.log` `*.tmp`。**注意 `*.bak*` 而非 `*.bak.*`**（后者匹配不到 `monitor.py.bak`）；`.autodev/` 是运行时元数据（含 git-baseline），必须排除

## 🔴 Gitee 重命名限制

Gitee `PATCH /repos/{o}/{r}` 的 `name` 只改**显示名**，URL `path` 不变（实测：`name: NormDist-Skills` 但 `path: Normdist-Skills`）。两个 URL 都返回 200，无法通过 API 改路径——重命名要么重建仓库，要么接受 path 保留小写。Gitea/GitHub 的 PATCH 能正常改路径。
