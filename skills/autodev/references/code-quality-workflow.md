# 代码质量审计 + 重构完整工作流

> 来源：2026-08-23 autodev v1.0.9 重构实战
> 模式：audit → scan-cc → refactor → re-audit → push

## 完整工作流

### Step 1: SKILL.md 审计

```bash
python3 ~/.hermes/skills/normdist/skill-master/scripts/audit.py .
```

目标 100/100。先修文档层，再修代码层。

### Step 2: 代码质量扫描

```bash
python3 ~/.hermes/skills/normdist/skill-master/scripts/scan-cc.py scripts/
```

**红灯阈值：** cc ≥ 12 或 单函数 ≥ 80 行。**目标：** 重构后所有函数 cc ≤ 10。

### Step 3: 重构热点函数

| 优先级 | 手法 | 适用场景 | 实战案例 |
|--------|------|---------|---------|
| ① | 函数抽取 | 单函数 >80 行、含多个逻辑块 | `run_parallel_dispatch` 125行→拆3子函数，cc=27→14 |
| ② | 表驱动 | 多层 if/elif 判断 | `_PLATFORM_ALIASES` 模式（skill-master） |
| ③ | 信号返回模式 | 函数内多个独立检查串联 | `check_git_product` 拆 `_check_new_commit` + `_check_working_tree_changes`，cc=24→13 |
| ④ | 三层兜底→单函数 | 多来源数据查询 | `check_worker_idle` 拆出 `_find_worker_for_task`，cc=25→15 |

**信号返回模式：** 每个子函数返回 `(bool, str) | None`，主函数依次调用，遇到非 None 立即返回。

### Step 4: 重新审计 + 编译

```bash
python3 ~/.hermes/skills/normdist/skill-master/scripts/audit.py .
for f in scripts/*.py scripts/runners/*.py; do python3 -m py_compile "$f" || echo "❌ $f"; done
```

### Step 5: 推送 Gitea

```bash
git add -A && git commit -m "refactor: vX.Y.Z - 代码质量重构"
git push origin master
```

## Pitfalls

- **先修文档再修代码**：文档层扣分应先修完，否则代码重构后审计分不升反降。
- **函数抽取后必须加类型注解**：避免 pyright 报类型不匹配误警。
- **信号返回模式的 None 语义**：子函数返回 None = "该信号未命中"，不是"信号失败"。
- **重构后必跑 scan-cc 验证**：光靠感觉不准确。
- **改动后立即编译**：`py_compile` 是最快的安全检查。