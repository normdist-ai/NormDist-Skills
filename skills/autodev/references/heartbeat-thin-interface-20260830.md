# 心跳薄接口架构（2026-08-30 张老师定调）

> 记录 heartbeat_autodev.py（507 行胖脚本）删除、heartbeat-api.py 薄接口化的决策与落地。定调对话：2026-08-30 23:10–23:48。

## 一、定调原文

1. **"pipeline 是唯一的工作流程。心跳只是为了激活 pipeline。心跳不包括工作流程。monitor 是为了监控 pipeline。pipeline 通过 executor 调用各种工具干活。"**
2. **"心跳的 API 根本就什么参数都不读……唯一的作用就是检测 pipeline 有没有运行，没有就启动一下……然后一切都是 pipeline 自己的事情了。"**
3. **"autodev 技能中，只有一个心跳接口脚本"**（= heartbeat-api.py；heartbeat_autodev.py 删除）。
4. **"心跳技能中，有个任务列表，只要包含 autodev 心跳接口脚本即可。"**（agent-heartbeat 的任务列表只登记各技能的 heartbeat-api.py。）
5. **数据源唯一原则**："对于某一个数据的数据源头肯定是唯一的。不管它怎么传递、经过几道手，源头那个肯定只有一个。"

## 二、最终架构

```
cron(30min) → heartbeat-api.py（薄接口 ~170 行）
                ├─ 检测 pipeline 死活（status.json 心跳戳 <600s 或 pgrep 兜底）
                ├─ 不在 → 后台拉起 pipeline.py（不传 --project，start_new_session 独立进程组）
                └─ 读 status.json → 写 ~/.hermes/.tmp/autodev-data.json（卡片）
pipeline（唯一工作流，自读 config.json active_project）
  ├─ idle+有 pending → 停滞自愈自动 step0 起跑
  ├─ idle+无 pending → 空闲退出（status.json 记 idle）
  └─ 每阶段 _write_status() 写 ~/.hermes/.autodev/status.json
monitor（独立异步：daemon 巡检/安灯/红锁互锁，--project 可选自读 config）
```

## 三、status.json 数据流

pipeline 干活 → 写 status.json → heartbeat-api 只读展示。**心跳不产生数据**。

schema：`project / stage / total / done / failed / task{id,title,worker,progress} / updated_at / pipeline_heartbeat(epoch)`。`pipeline_heartbeat` 用于死活判定（>600s 视为死，回退 pgrep）。

## 四、heartbeat_autodev.py 职责拆分去向

| 原职责（507 行） | 去向 |
|---|---|
| Step 0 幂等拉起 monitor daemon | systemd keeper + execute.py 启动前 ensure（原有，不变） |
| 红灯锁巡检 / self_resolve_red_lock | **未迁移（已知缺口）**——红锁期间需人工 `monitor.py unlock`；后续收口 `unlock --auto` |
| 停滞检测 idle→step0 踢一脚 | pipeline.py `run_full_pipeline` 起点判定 |
| executing 派发 dispatch_pending | pipeline `_stage_executing` → execute.py/dispatch.py |
| PM 活跃锁查锁 | execute.py 手动模式上锁；心跳不再派发，冲突**结构性消除** |
| step0 需求→任务转换触发 | pipeline `_stage_step0` |
| 安灯体检 andon check | monitor daemon 巡检 |
| 优化回流 | heartbeat_optimize.py（cron 50 分，独立 job） |

## 五、config.py 与依赖定则

- 活跃项目唯一源头 = config.json `active_project`；唯一读入口 = `config.resolve_project(cli)`（CLI 显式 > active_project > 兜底）。monitor/pipeline/dispatch/worker_test 全收口，技能内硬编码项目名清零（实测 `grep 'default="fallback"'` = 0）。
- HERMES_HOME 官方解析链（张老师 20:33 纠正：不同 OS/安装方式路径不同，**禁硬编码 `~/.hermes`**）：环境变量 → `hermes config path` CLI 推导（取 dirname）→ `~/.hermes` 兜底。实现：`config.resolve_hermes_home()`。
- 依赖定则（张老师 23:07–23:09 定调）：**log.py 零项目依赖**（只被 import，绝不 import 项目内脚本，像 print 一样谁都能用）；依赖方向单向 **config→log**。

## 六、本次踩坑（工具与流程）

1. **sync-all.py --skill 复制不删除**：rsync 无 --delete，源端已删的 heartbeat_autodev.py 在仓库残留 → 同步后须查 `git status` 并 `git rm` 已删文件。
2. **git push 成功判定**：push 进度输出走 stderr，靠 stdout 判成功必误判为失败——**以 returncode 为准**。
3. **模型长文件写入会出乱码行**：本次 write_file 混入 `json/icon = None`、`+= 刚 1`、`PROJECT Periods_DIR` 等损坏行——**关键脚本落盘后必 py_compile** 再继续（lint/编译抓住，未流入运行）。
4. **argparse 全局参数须在子命令前**：`pipeline.py step0 --dry-run` 报 unrecognized，`--dry-run` 须放子命令前。
5. **终端工具拦 `$()` 嵌套 grep**（exit -1）：拆独立命令或用 search_files。

## 七、验证记录（2026-08-30 23:59）

- `python3 monitor.py card`（不传参）→ `project=normdist-skills` ✓（原 fallback 矛盾根除）
- `python3 pipeline.py`（无任务）→ 空闲退出 + status.json 生成（idle, 4/4）✓
- `python3 heartbeat-api.py` → "已在运行 | 项目=normdist-skills 阶段=idle" + 卡片 JSON ✓
- 全脚本 py_compile 通过；NormDist-Skills 三端 HEAD 一致
- cron job 12bb541c03c3 prompt 已改指 heartbeat-api.py（deliver=local，skills=[autonomous-decision]）
