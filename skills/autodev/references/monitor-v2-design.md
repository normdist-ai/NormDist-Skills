# 监控体系 v2 设计与实现（2026-08-27 张老师定稿）

> 本次重构的完整设计契约、实现映射、盲区根因、验证配方。SKILL.md 只留索引，细节在此。

## 一、张老师设计原稿（12:02 对齐会 + 12:15/12:20 修正）

1. **基本认知**：监控脚本是独立异步脚本，30s 自循环不间断；判据 `autodev_active`
   （AutoDev 被调用时置 1，工作结束置 0），只要为 1 就无限循环；与其他脚本无任何关系。
2. **监控对象**（人机料法环）：人=Worker（Hermes 自身+IDE）、机=BCE/外部代码仓库、
   料=卡片、法=工法要求。优先级：①Hermes 状态 ②IDE 状态 ③日志（重复/错误）④代码产出（靠后）。
3. **运行机制**：每 30s 一轮 checklist；出现异常**有权终止所有工作并立即拉安灯**；
   安灯链：先自愈 → 重复发生的错误启动 RCA 脚本 → **分析完优先修复自己的工具（生产线）再继续**。
4. **12:15 修正**：监控脚本输入 = Markdown 检查表，放技能 `assets/`；
   凡 `monitor-checklist-` 开头的文件都是监控对象（以后逐步增加对象=加文件）。
5. **12:20 修正**：每一轮检测结果写进日志，方便后面调试。

## 二、实现映射

| 设计 | 实现 | 位置 |
|------|------|------|
| 独立异步进程 | `monitor.py daemon --project X [--interval 30]` | cmd_daemon |
| autodev_active 判据 | execute.py 启动置 1 / finally 清 0；daemon 每轮读旗 | `_read/write_active_flag` |
| checklist 输入 | `assets/monitor-checklist-{HERMES,IDE,LOG,CARD}.md`，11 项 CHK | `load_checklists`（逐行解析） |
| 每轮写日志 | `[CHK]` 逐项 pass/fail + `[DAEMON]` 轮总结 | cmd_daemon |
| 停线权 | kill dispatch/execute/IDE 进程 + workers 回 idle + 清旗 + 飞书 | `_halt_production_line` |
| RCA 链 | 同指纹黄灯连续 3 轮 / 任何红灯 → `rca.py`（时间线+模式库+FIX-卡） | `_fire_rca` / rca.py |

**CHK 块语法：**
```
## CHK-<对象>-<序号> <标题>
- check: <run_check 分发键>
- severity: P1|P2
- on_fail: red|red_if_p1|yellow|yellow_remediate
- <参数名>: <值>        # 数字参数进 spec["params"]
说明：自由文本
```
on_fail 语义：`red`=停线+RCA；`red_if_p1`=pass=False 即红灯（P1 判定在检查器内部）；
`yellow`=只报观察；`yellow_remediate`=报警+自愈（`_remediate_yellow` 按 CHK-ID 分发）。

**新增监控对象 SOP**：复制一份 monitor-checklist-*.md → 改 CHK 块（check 名若新，
需在 `run_check` 加对应 elif 分支）→ 放 assets/ → daemon 下轮自动加载。

## 三、2026-08-27 三盲区根因（当日日志实锤）

**幽灵派发死循环（OPT-008，空转 3h+）：四环相扣**
1. 建卡入口把 OPT-008 写进 `tasks/INDEX.md`（7 列）而非 `optimizations/`（根因①数据错位）
2. `sync_index.py._route_dir` 按 OPT- 前缀硬路由 optimizations/ → claim/done 必报
   "OPT 任务不存在"（rc=1）
3. `dispatch.py` fail-open：claim 失败不中断，照样写 baseline、占 worker、派 IDE →
   状态永远无法流转，下轮心跳再派（根因②）
4. `monitor.py` 双盲区（根因③）：`read_cards` 只认 T-/TASK-/RQA- 前缀 → 错位行读不到；
   `check_redispatch` 的 `live_status.get(tid)` 查无此卡返回 None → `None not in
   active_states` → **跳过告警**——INDEX 缺行的死循环恰是最凶信号，哨兵反而沉默

**修复**：①错位行照读+打 `misrouted_opt` 标记，体检 P1 红灯 fail-fast；②ghost 任务
（派发历史有、INDEX 无）强制报警；③日志重复刷屏检测 `scan_log_repetition`
（消息指纹模板计数，≥20 次判异常；CHK/DAEMON 环节排除防哨兵自噬）。

**止血 SOP（错位卡迁移）**：tasks/INDEX.md 删行 → optimizations/INDEX.md 补行（状态按
实际交付填）→ 卡片 .md 与 .git-baseline 一起 mv 到 optimizations/cards/ → 验证
`check_redispatch` 返回空。

**已知未修缺口**：dispatch claim rc=1 时仍继续派发（fail-open）——当前靠 daemon
CHK-CARD-01 红灯兜底；治本应在 dispatch 对 claim 失败任务 skip+告警。

## 四、本日第二个实证：自愈闭环

首跑 11 项即抓到两个真实异常：pi-agent slot 泄漏（T-1028 派发失败残留，busy 但进程死）
+ 日志风暴残余。自愈（release worker）后复检全绿。

## 五、坑（会再犯的那种）

- **`worker_manager.py release` 是位置参数** `release <project> <task_id> <name>`；
  传 `--name` argparse rc=2 静默失败。task_id 从 workers.json 的 current_tasks 取。
- **checklist 解析器别用 `re.S` 正则块匹配**：贪婪吞全文，首版解析出 0 项。
  用逐行状态机（## 开块 / - key: value 属性行 / 下个 ## 闭块）。
- **CHANGELOG 插行脚本**：replace+insert 双写会插重——只走一种路径，插后校验行数=1。

## 六、验证配方（回归用）

```bash
cd ~/.hermes/skills/normdist/autodev/scripts
python3 -m py_compile monitor.py execute.py rca.py
# checklist 解析（应 11 项）
python3 -c "import monitor; print(len(monitor.load_checklists('fallback')))"
# 单轮巡检 + 自愈闭环
python3 - <<'EOF'
import sys; sys.path.insert(0, '.')
import monitor
monitor._write_active_flag(1, 'verify')
checks = monitor.load_checklists('fallback')
rs = [monitor.run_check('fallback', s) for s in checks.values()]
for r in rs: print(('PASS' if r['pass'] else 'FAIL'), r['id'], r['detail'][:60])
for r in rs:
    if not r['pass'] and r.get('on_fail') == 'yellow_remediate':
        monitor._remediate_yellow('fallback', r)
print('after-remediate:',
      all(r['pass'] for r in (monitor.run_check('fallback', s) for s in checks.values())))
monitor._write_active_flag(0, 'verify-done')
EOF
```

## 七、技能发布流（normdist 技能 → 双远端）

skills 单体仓在 `~/projects/skills-repo`（Gitea origin=权威源 main 受保护走 PR，Gitee=镜像）：
```bash
# 1. 技能目录自身先本地 commit（~/.hermes/skills/normdist/autodev 是内嵌 git 仓）
git -C ~/.hermes/skills/normdist/autodev add -A && git commit -m 'feat(autodev): vX.Y.Z ...'
# 2. 同步单体仓分支
cd ~/projects/skills-repo && git checkout main -q && git pull origin main -q
git checkout -b feat/<name>-v<X-Y-Z> -q
rsync -a --delete --exclude='.git' --exclude='__pycache__' ~/.hermes/skills/normdist/<name>/ <name>/
git add <name>/ && git commit -m '...' -q && git push origin feat/<branch>
# 3. Gitea API 建 PR + merge（token 见 gitea-helper）
# 4. 本地 main pull 回来，gitee 镜像：冲突时 checkout --ours（Gitea 为权威源）
git checkout main -q && git pull origin main -q
git pull gitee main --no-rebase || (git checkout --ours <冲突文件> && git add -A && git commit)
git push gitee main
```
