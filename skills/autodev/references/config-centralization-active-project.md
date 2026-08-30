# config.json 收口与活跃项目唯一定义点（张老师 2026-08-30 22:04）

## 起因：矛盾现象

`config.json` 的 `active_project` 已切到 `normdist-skills`，但监控脚本报告里项目名还是 `fallback`。

根因：活跃项目参数在**多个地方各自定义**——

- 审计范围（41 个脚本）：17 个脚本各自 `json.loads(config.json)`，25 个脚本各自解析 `projects` 列表
- 活跃项目默认值散落 4 处：`monitor.py p_hk`/`p_lockstat` 默认 `"autodev"`、`pipeline.py` 默认 `"fallback"`、`dispatch.py` 默认 `""`

活跃项目一切换，这些硬编码默认值仍指向旧项目 → 矛盾。

**张老师定则：整个 autodev 技能，只有一处参数定义当前活跃项目。**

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

## HERMES_HOME 官方解析（张老师 2026-08-30 纠正）

张老师：「尽可能用官方定义的环境变量定位 `{HERMES_HOME}`。不同操作系统、不同安装方式，用 `~/.hermes/` 是不对的。」

三级解析，**只在 `config.py` 的 `hermes_home()` 里做一次**：

1. 环境变量 `HERMES_HOME`（官方权威）
2. `hermes config path` CLI 推导 → 取父目录（`{HERMES_HOME}/config.yaml` → parent）
3. 兜底 `os.path.expanduser("~/.hermes")`

官方依据：Hermes 文档明确 HERMES_HOME 是定位全部状态（config/memories/skills/sessions）的权威变量，profile 模式与容器模式下该值会变化，且「state 通过 HERMES_HOME 做 profile 隔离，HOME 不是 profile 选择 config/memory/skills 的方式」。

**禁止**在脚本内写 `Path(os.environ.get("HERMES_HOME", str(Path.home())))` 这类重复解析——统一用 `cfg.HERMES_HOME`。

## 分层规则（防循环导入）

| 模块 | import config | import log | 说明 |
|------|------|------|------|
| `config.py` | — | ❌ 禁止 | 最低层，纯数据访问不发声 |
| `log.py` | ❌ 当前未引入 | — | 最高频导入模块，不背 config 的子进程兜底 |
| 各业务脚本 | ✅ | ✅ | 只允许这两个基础模块被 import |

规则：`config.py` 绝不可 `import log`（几乎所有脚本都 import log，一旦 config 依赖 log 就会成环）。允许方向仅 `log.py → config.py` 单向。

**性能注意**：`hermes_home()` 在模块加载时执行（`HERMES_HOME = hermes_home()`），含 `hermes config path` 子进程兜底（timeout 10s）。环境变量已设定时检查在子进程之前、零开销；heartbeat wrapper 会显式设 `HERMES_HOME`，实际走不到子进程分支。不要把 config 的 import 加到更底层模块里。

## ✅ 已完成并验证（v1.9.1）

- `scripts/config.py` 落地，自测通过（带/不带 `HERMES_HOME` 两种环境都解析出 `/home/tony/.hermes`）
- `monitor.py` 7 处直读 `config.json` **全部清零**（`grep -c 'AUTODEV_DIR / "config.json"' monitor.py` = 0）
- `monitor.py` 顶层 `HERMES_HOME`/`AUTODEV_DIR` 改为取自 `cfg.HERMES_HOME`/`cfg.AUTODEV_DIR`
- 4 个重复函数改为委托：`_resolve_repo`→`cfg.project_path`、`_active_project`→`cfg.active_project`、`_agent_name`→`cfg.agent_name`、`_write_active_flag`→`cfg.load/save`（3 字段需单次事务）
- 3 个单字段读取简化：`_digest_interval`、`_retention_days`、`_read_active_flag`
- `py_compile monitor.py config.py` OK；`monitor.py --help` OK

## ⚠️ 未完成（下一步必做，勿当已完成）

**4 处 CLI 项目名硬编码默认值尚未迁移**，这是本任务的核心目标，被会话打断：

| 文件:行 | 现状 | 应改为 |
|--------|------|--------|
| `monitor.py` `p_hk` | `default="autodev"` | `default=cfg.resolve_project(None)` 或移除默认 + 解析 |
| `monitor.py` `p_lockstat` | `default="autodev"` | 同上 |
| `pipeline.py:498` | `default="fallback"` | 同上（help 文案也要改） |
| `dispatch.py:1182` | `default=""` | 同上（该文件需先 `sys.path.insert` 才能 import config） |

验证命令（改完应无输出）：

```bash
grep -n 'default="autodev"\|default="fallback"' ~/.hermes/skills/normdist/autodev/scripts/*.py
```

**另一个坑**：`monitor.py p_hk`/`p_lockstat` 的 handler 是 lambda，**根本没消费 `args.project`**——那两个 `default="autodev"` 是死参数。可以安全删除，不必迁移。先确认 handler 是否真用 `args.project` 再动手。

## 配套：NormDist-Skills 仓库

自建技能统一入库 `normdist/NormDist-Skills`（三端：Gitea `10.28.9.6:3080/normdist-ai/NormDist-Skills`、GitHub `normdist-ai/NormDist-Skills`、Gitee `normdist/NormDist-Skills`）。标杆仓库 `OpenSenseNova/SenseNova-Skills`。技能放 `skills/`，安装路径 Hermes=`{HERMES_HOME}/skills/normdist/`、OpenClaw=`{baseDir}/normdist/`。`scripts/sync-all.py` 三端同步。

同步脚本两个已知坑：
- `git push` 输出走 **stderr**，不能用 stdout 判成功，必须用 `returncode`
- `REPO_DIR = Path(__file__).resolve().parent.parent`（脚本在 `scripts/` 子目录，`parent` 是 `scripts/` 不是仓库根）
