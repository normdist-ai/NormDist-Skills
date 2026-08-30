# Alembic 迁移链断裂 — T-1013 回归复盘（2026-08-26）

> PM 验收阶段（Step 3 → Step 4 之间）发现的回归模式。
> 关联: pm-acceptance-blindspots.md / verify.py 第 5 重 PM 独立复跑

## 症状

T-1013 标 completed、自带 44/44 测试全绿，但 PM 全量复跑 `pytest tests/ -q`：

```
FAILED tests/test_migrations.py::test_migration_adds_secret_column   (assert 255 == 0)
FAILED tests/test_migrations.py::test_migration_is_idempotent        (assert 255 == 0)
FAILED tests/test_T1008_endpoint_model_conflict.py::test_...          (assert 0 == 2)
3 failed, 256 passed
```

## 根因：多头分叉（multiple heads）

`alembic upgrade head` 直接炸：

```
ERROR: Multiple head revisions are present for given argument 'head'
```

`alembic heads` 显示两个 head：

```
e1a2b3c4d5e6 (head)   ← T-1013 新表迁移 add_provider_api_keys_table
e4c9b8a7d6f5 (head)   ← T-1010 drop_global_model_unique
```

两个迁移的 `down_revision` **同时指向** `d2f1a9c4e7b0`：

```python
# e1a2b3c4d5e6 (T-1013)
down_revision = 'd2f1a9c4e7b0'
# e4c9b8a7d6f5 (T-1010)
down_revision = 'd2f1a9c4e7b0'
```

链式依赖图分叉成 Y 形。任何 `upgrade head` / `alembic upgrade` 全部失败（rc=255），T-1008 的端点数据迁移也连锁失败（glm_eps 断言 0==2）。

## 为什么 IDE 自己没发现

- IDE 只跑了**自己新增**的测试（provider_api_keys CRUD 相关，44 个）——新链路自洽
- 全量回归（包括前任任务的迁移测试）不在它的验收范围
- **每个迁移任务单独看都是对的**：T-1010 建迁移时 head 是单的；T-1013 建迁移时没 `alembic heads` 检查，直接指了同一个父

## PM 验收标准动作（迁移类任务收尾必做）

```bash
# 1. 单链校验（一条命令，秒出）
python3 -m alembic heads        # 必须恰好 1 个 head
python3 -m alembic history      # 目视链是否线性
# 2. 从零全量升级
python3 -m alembic upgrade head # rc=0
# 3. 全量回归
python3 -m pytest tests/ -q     # 不是只跑新增测试
```

**修复方式**（给 IDE 的任务卡要点）：把后建的迁移 `down_revision` 改指向前一个 head，恢复线性链；或用 `alembic merge` 生成合并迁移。修完 `alembic heads` 必须≤1。

## 普遍教训

1. **共享迁移链的项目里，"新增迁移文件"任务必须带前置检查**：任务卡验收标准加一条 `alembic heads 数量 == 1`
2. **IDE 的测试范围 = 它自己写的**；全量回归是 PM 第 5 重验证的职责，不可省
3. **比对基线用 git worktree**，不在主工作区 checkout 切换（本session stash/checkout 往返把工作区弄脏，worktree 一步到位且不污染）
