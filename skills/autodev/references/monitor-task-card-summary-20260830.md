# 监控简报「任务卡片：异常（n/m）」口径与技能自改进卡处置

来源：2026-08-30 张老师询问「监控报告里 3 个异常任务卡片到底是什么」。

## 判定逻辑（monitor.py `_task_card_summary`）

```
遍历 .autodev/projects/ 下所有项目 → read_cards(每项目) → 统计：
  n = in_progress 卡数（claimed 并入 in_progress）
  m = 未完成卡数 = pending + in_progress
判定：
  有 red_lock → 异常
  无 red_lock → normal = (n > 0) or (m == 0)
  → m>0 且 n==0（有活没人在干）→ 简报显示「任务卡片：异常（n/m）」
```

- n = 正在干活的卡数；m = 待办+在办总未完成数。
- 只要没有任何 in_progress 卡、却有 pending 卡，就判异常——即使 pending 卡根本不是产线该派发的。

## 本次实例（08-30）：3 张异常卡

| 卡号 | 项目 | 标题 | 为何永远 pending |
|------|------|------|------|
| T-1061 | autodev | 修复红灯锁 loop 判定误判正常排队为循环并跨项目误伤 | 技能自改进卡 |
| TASK-001 | autodev | push.py git init + dispatch.py | 08-22 老卡，0 次尝试 |
| OPT-012 | autodev-skill | 补充 pipeline 启动预检与全 Worker 饱和派发 | 技能自改进卡 |

三张全是**技能自身改进卡**，非产线业务卡。按 08-29 开发模式（Autodev 技能自身开发剥离生产线、由小美直接写代码不建卡不派发），它们不该进看板等派发——一旦建了卡又挂在 pending，就成监控常驻异常源。

## 口径不一致（易误判）

- daemon 巡检对象 = `--project <单项目>`（本次是 fallback，已 150/150 全绿）；
- `_task_card_summary` 却遍历**所有**项目。
- → fallback 全绿，简报照样喊「任务卡片：异常（0/3）」。这正是 08-29 已记的「聚合展示与触发判定必须同口径」教训的又一次实例。

## 处置结果（✅ 2026-08-30 已完成代码级修复，v1.7.3）

**方案 2 已落地**：`monitor.py` `_task_card_summary` 改为只统计 `config.json` `active_project` 指定项目的未完成卡（当前=fallback）。

- 新增 `_active_project()` 从 config.json 读活跃项目；
- 活跃项目存在 → 只统计该项目；未配置 → 兜底回退旧行为（遍历全部），避免静默漏检；
- 实测：`任务卡片：正常（0/0）`，fallback 150/150 全绿时简报不再喊异常；
- daemon 已用新代码拉起（pid=347592），首轮巡检全绿；
- 3 张历史遗留卡（T-1061/TASK-001/OPT-012）不再进入监控异常统计；技能自改进卡按 08-29 开发模式由小美直接完成后 `sync_index.py done` 归档，或确认不改后标 failed，别留 pending。

## 处置建议（原始，供参考）

1. **技能自改进卡不进生产看板**：小美直接做完后 `sync_index.py done --project X --id T-XXX` 归档；或确认不改后标 failed/归档，别留 pending。
2. **代码级**：`_task_card_summary` 排除自改进项目（autodev / autodev-skill），或只统计产线项目。
3. 看到简报「任务卡片异常」先 `read_cards` 逐卡确认，区分「真卡死」与「技能自改进卡挂 pending」。

## 排查路径（可复现）

```bash
# 列出全部项目未完成卡（n/m 的来源）
cd ~/.hermes/skills/normdist/autodev && python3 -c "
import sys; sys.path.insert(0,'scripts')
from monitor import read_cards, AUTODEV_DIR
for p in sorted(AUTODEV_DIR.glob('projects/*')):
    pend=[c for c in read_cards(p.name) if (c.get('status') or '').lower() in ('pending','in_progress','claimed')]
    if pend:
        print(p.name, [ (c.get('id'),c.get('status'),str(c.get('title'))[:40]) for c in pend ])
"
# 看当前 andon 灯
python3 -c "import json;d=json.load(open('/home/tony/.hermes/.autodev/projects/<proj>/andon.json'));print(d['light'],[e['msg'] for e in d['events'][-5:]])"
```
