# scripts/ — 仓库脚本

## sync-all.py — 三端同步

NormDist-Skills 同步到三个远端：

| remote | 地址 |
|--------|------|
| `origin` | `http://10.28.9.6:3080/normdist-ai/NormDist-Skills.git`（自建 Gitea） |
| `github` | `https://github.com/normdist-ai/NormDist-Skills` |
| `gitee` | `https://gitee.com/normdist/NormDist-Skills` |

### 用法

```bash
# 检查三端 HEAD 是否与本地一致（无参数，只读）
python3 sync-all.py

# 推送本地到三端（要求工作区干净）
python3 sync-all.py --push

# 从本地技能库复制一个技能到 skills/ 目录
python3 sync-all.py --skill autodev
python3 sync-all.py --skill autodev --src ~/.hermes/skills/normdist
```

### 排除规则

复制技能时自动排除运行时状态、缓存、备份（不进仓库）：

`__pycache__/` `.git/` `.pytest_cache/` `.mypy_cache/` `*.pyc` `*.pyo` `*.bak.*` `data/` `activity/` `*.log` `*.tmp`
