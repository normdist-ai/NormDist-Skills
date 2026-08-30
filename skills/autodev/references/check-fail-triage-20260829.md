# CHECK 失败逐项核实与重试耗尽恢复（T-1071 事故）

> 日期: 2026-08-29 | 项目: fallback | 状态: verify.py 括号容错已修复落地

## 事故回放

T-1071（照抄 freellmapi 五机制）IDE 已完成开发并 commit（944b376），16 测试过，版本 0.1.7。但 dispatch.py 的 CHECK 自动验证连续失败 3 次 → 重试耗尽 → 标 failed → 第 4 次盲重派（约 6 分钟后新一轮 opencode 又跑了一遍）。实际工作早已交付，浪费一整轮重做。

## 两个失败点，一真一假

| CHECK FAIL 点 | 核实结果 | 处置 |
|---|---|---|
| CHANGELOG 最新条目 0.1.6 ≠ 当前版本 0.1.7 | **真问题**：IDE 升了 VERSION 忘加 CHANGELOG 条目 | 拆 S 小卡 T-1074 让 IDE 只补条目，**不整卡重做** |
| 交付物缺失 5 个文件 | **假问题**：IDE 写的产物路径带括号注释（`app/models/models.py(ModelLimit)`），verify.py 把整串当路径 → 误判不存在；文件实际全在 | PM 修卡片数据（去括号）+ 修 verify.py 容错 |

## 根因 1：verify.py artifacts_exist 括号不容错

IDE 填「产物文件」字段的自然写法是带说明：`app/core/db.py(惰性迁移)`、`app/api/models_list.py(status/remark)`。验证脚本必须剥离括号注释再查存在性。

**修复（已落地 verify.py check_artifacts_exist, 2026-08-29）：**
```python
listed = [x.strip().strip("`") for x in m.group(1).split(",") if x.strip() and x.strip() != "-"]
# 括号容错（T-1071 事故）：括号属于说明不属于路径——截掉再校验
clean = []
for x in listed:
    cut = re.split(r"[（(]", x)[0].strip()
    if cut:
        clean.append(cut)
missing = [x for x in clean if not (repo / x).exists()]
```

## 根因 2：CHECK 失败 → 自动整卡重派，无逐项核实环节

dispatch.py 的重试循环把「真问题 + 假问题」打包处理：任何一个 FAIL 都触发整卡重派。当失败点是验证脚本自身 bug 时，重试永远不可能通过（每轮都撞同样的假 FAIL），3 次耗尽标 failed——**任务被自己的验收工具误杀**。

## 纪律：CHECK 失败逐项核实（PM 职责）

CHECK 失败 ≠ 任务失败。重派或判 failed 前，PM 必须把每个 FAIL 点单独核实：

1. `grep 'FAIL' /logs/<today>.log | tail` 列出全部失败点
2. 逐项核实真伪：
   - **真问题**（IDE 交付确实缺东西）→ 拆 S 小卡单一职责修复（T-1074 模式），不整卡重做
   - **假问题**（verify.py bug / 卡片数据格式 / 环境噪声）→ PM 直接修验证脚本或卡片数据，不惊动 IDE
3. 处置完手动复验：`verify.py --project X --task-id Y` → 全绿
4. 手动复位 INDEX：`failed → done`（补 commit hash 到交付列）
5. 复盘 verify.py 是否需要容错（防下次误杀别的卡）

## 判别「已交付却被判 failed」的信号

- `git log` 有该任务的 commit（交付判定的金标准）
- 任务卡「执行状态」= completed、执行摘要/产物文件齐全
- CHECK FAIL 理由是 artifacts_exist / task_card_fields 类**格式类**检查而非 git_product（无新 commit）
- 重试多轮后 FAIL 点一字不差地重复 → 高概率验证脚本 bug 而非 IDE 交付问题

## 关联

- `references/verify-ci-pitfalls.md` — verify.py 历史误判场景（老卡误判 pending / CI 回滚）
- 铁律 16/18 — 版本一致性进 pipeline；checklist 不进提示词
- SKILL.md 故障排查表「验收时 IDE 改了代码却没 git commit」条目 — 反向场景（真未完成）
