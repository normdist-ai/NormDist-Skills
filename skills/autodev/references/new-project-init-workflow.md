# 新项目的 AutoDev 初始化全流程

> 从一个需求到派发 IDE 的完整步骤。Fallback (2026-08-25) 验证。

## 完整流程

### Step 0 — 调研竞品（可选）
```bash
# 用 internet-search 调研同类项目，获取 stars/技术栈/功能列表
curl -s 'http://10.28.9.60:8888/search?q=PROJECT+GitHub+LLM&format=json&language=zh-CN' | python3 -c "
import sys, json
d = json.load(sys.stdin)
for r in d.get('results', [])[:10]:
    print(f'{r.get(\"title\",\"\")} | {r.get(\"url\",\"\")}')
"
```

### Step 1 — 创建双远端仓库

```bash
# Gitea (内网)
curl -s -X POST "http://10.28.9.6:3080/api/v1/user/repos" \
  -u "normdist:73369a69459b6095ff5a9fba48bf0fef4024e929" \
  -H "Content-Type: application/json" \
  -d '{"name":"PROJECT_NAME","description":"DESC","private":true,"auto_init":false}'

# Gitee (外网)
curl -s -X POST "https://gitee.com/api/v5/user/repos" \
  -u "normdist:d8fb2d343938850984c37054a780468d" \
  -H "Content-Type: application/json" \
  -d '{"name":"PROJECT_NAME","description":"DESC","private":true,"auto_init":false}'
```

### Step 2 — 项目初始化

```bash
python3 ~/.hermes/skills/autodev/scripts/project_init.py \
  --project PROJECT_NAME \
  --path /home/tony/projects/PROJECT_NAME \
  --register
```

### Step 3 — 添加双远端

```bash
cd /home/tony/projects/PROJECT_NAME
git remote add gitea http://10.28.9.6:3080/normdist/PROJECT_NAME.git
git remote add gitee https://gitee.com/normdist/PROJECT_NAME.git
git push gitea main
git push gitee main
```

**🔴 注意**：`project_init.py` 初始分支是 `master`，但 Gitea/Gitee 用 `main`。
如果 `git push gitea main` 报 `src refspec main does not match any`：
```bash
git checkout -b main   # 新建 main 分支（master 保留）
git push gitea main
git push gitee main
```

### Step 4 — 设置活跃项目 + 推进 PDCA

```bash
python3 ~/.hermes/skills/autodev/scripts/loop_engine.py set-active PROJECT_NAME
python3 ~/.hermes/skills/autodev/scripts/loop_engine.py set PROJECT_NAME planning
python3 ~/.hermes/skills/autodev/scripts/loop_engine.py advance PROJECT_NAME
# → 状态推进到 executing
```

**🔴 注意**：`set-active` 是 `advance` 的前置条件。没有活跃项目，心跳不会推进。

### Step 5 — 记录需求 + 创建任务卡片

```bash
# 需求
python3 ~/.hermes/skills/autodev/scripts/record_requirements.py \
  --project PROJECT_NAME --text "需求描述"

# 任务（可批量）
python3 ~/.hermes/skills/autodev/scripts/sync_index.py add \
  --project PROJECT_NAME --id T-001 \
  --title "任务标题" --detail "详细描述" --complexity M

python3 ~/.hermes/skills/autodev/scripts/sync_index.py add \
  --project PROJECT_NAME --id T-002 \
  --title "任务标题" --detail "详细描述" --complexity L
```

### Step 6 — 派发 IDE

```bash
# 后台派发（避免 180s 超时）
python3 ~/.hermes/skills/autodev/scripts/dispatch.py \
  --project PROJECT_NAME \
  --task-id T-001 \
  --worker opencode \
  --repo /home/tony/projects/PROJECT_NAME
```

**🔴 注意**：`dispatch.py` 必须在后台运行（`terminal(background=true)`），前台会超时。
`&` 语法在 terminal 中会被拒绝，用 `background=true` 参数。

### Step 7 — 完成 + 推送

```bash
cd /home/tony/projects/PROJECT_NAME
git add -A
git commit -m "feat: 任务描述"
git push gitea main
git push gitee main

# 更新任务状态
python3 ~/.hermes/skills/autodev/scripts/sync_index.py done --project PROJECT_NAME --id T-001
```

### Step 8 — 推送后自动推进

```bash
# push.py 会自动 auto-advance，无需手动
python3 ~/.hermes/skills/autodev/scripts/push.py \
  --project PROJECT_NAME \
  --repo /home/tony/projects/PROJECT_NAME \
  --msg "feat: 任务描述" --ci --optimize
```

## 任务状态查看

```bash
# 查看所有任务（注意是 list 不是 status）
python3 ~/.hermes/skills/autodev/scripts/sync_index.py list --project PROJECT_NAME
```

## 常见坑

| 问题 | 原因 | 解决 |
|------|------|------|
| `src refspec main does not match any` | `project_init.py` 创建 master 分支 | `git checkout -b main` |
| `sync_index.py: error: invalid choice: 'status'` | 命令是 `list` 不是 `status` | 用 `list` |
| `advance` 不推进 | 没有 `set-active` | 先 `set-active PROJECT_NAME` |
| `dispatch.py` 超时 | 前台 180s 硬限制 | `terminal(background=true)` |
| `push.py` 404 | 远端仓库未创建 | 先 Step 1 创建仓库 |
| 心跳不推进项目 | 项目未设为活跃 | `loop_engine.py set-active PROJECT_NAME` |

## 快速验证（新骨架）

```bash
# 1. 语法检查
find app -name "*.py" -exec python3 -m py_compile {} \; 2>&1

# 2. 服务启动
python3 -m uvicorn app.main:app --host 0.0.0.0 --port PORT --log-level warning &
sleep 3

# 3. 端点验证
curl -s http://localhost:PORT/api/health
curl -s -X POST http://localhost:PORT/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"test","messages":[{"role":"user","content":"hi"}]}'

# 4. OpenAPI
curl -s http://localhost:PORT/openapi.json | python3 -c "import sys,json; d=json.load(sys.stdin); print(list(d.get('paths',{})))"
```