# Gitea push 404 / 认证失败 排查速查

> 归属：autodev A 阶段 `push.py` 双远端推送时 Gitea 报 404 或认证失败。
> 触发信号：`git push` → `Repository not found` 或 `Authentication failed`。

## 三层根因（按顺序排查，不跳过）

### 1. 命名空间一致性

所有项目 Gitea 远端统一使用 `normdist-ai` 组织（不是 `normdist` 单字，不是个人名）。

```bash
git config --get remote.gitea.url
# 正确：http://.../normdist-ai/<repo>.git
# 错误：http://.../normdist/<repo>.git     ← 404 常见原因
```

### 2. 仓库是否存在

```bash
TOKEN="73369a69459b6095ff5a9fba48bf0fef4024e929"  # admin
curl -s "http://10.28.9.6:3080/api/v1/repos/normdist-ai/<repo>" \
  -H "Authorization: token $TOKEN" -w "\nHTTP %{http_code}\n"
```

**不存在 → 创建**（推已有本地仓库必须 `auto_init:false`）：
```bash
curl -s -X POST "http://10.28.9.6:3080/api/v1/orgs/normdist-ai/repos" \
  -H "Authorization: token $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name":"<repo>","description":"...","private":false}'
```

### 3. 账号 active 状态（最易漏）

`Authentication failed` 不一定是凭证错——**账号 inactive 也会导致**。

```bash
curl -s "http://10.28.9.6:3080/api/v1/users/xiaomei" \
  -H "Authorization: token $TOKEN" | python3 -c \
  "import sys,json; d=json.load(sys.stdin); \
   print('active:',d.get('active'),'| restricted:',d.get('restricted'),'| prohibit_login:',d.get('prohibit_login'))"
```

`active: false` + `last_login: 1970-01-01` = 账号从未登录。

**替代方案**：用 xiaomei 的 all-scope token 直接推（优先）；或用 normdist admin token 直推（兼容旧项目）：
```bash
# 方案 A（推荐）：xiaomei all-scope token（2026-08-28 生成）
git remote set-url gitea "http://6832dbf2952b41986b2d8ec3be0f2e9e22c0f905@10.28.9.6:3080/normdist-ai/<repo>.git"
git push gitea main

# 方案 B（兼容旧项目）：normdist admin token
git remote set-url gitea "http://73369a69459b6095ff5a9fba48bf0fef4024e929@10.28.9.6:3080/normdist-ai/<repo>.git"
git push gitea main
```

**持久修复（账号激活）**：API 的 `PATCH /admin/users/{u}` 需要 `write:admin` scope，normdist token 缺此 scope。实际生效路径是 **SSH → 容器 CLI**（gitea-helper v1.1.1 SSH 章节）：
```bash
sshpass -p "$SSHPASS" ssh -o StrictHostKeyChecking=no -o ConnectTimeout=10 -t tony@10.28.9.6 \
  "docker exec -u git gitea gitea admin user generate-access-token -u xiaomei -t xiaomei-new --scopes all --raw"
# → 返回新 token，更新 git-credentials 即可
```
`-u git` 不可省（Gitea 容器 root 保护）。

## 加 collaborator

```bash
curl -s -X PUT "http://10.28.9.6:3080/api/v1/repos/normdist-ai/<repo>/collaborators/xiaomei" \
  -H "Authorization: token $TOKEN" \
  -H "Content-Type: application/json" -d '{"permission":"write"}'
# 204 = 成功，幂等
```

## 双远端一致性验证

```bash
GITEA=$(git ls-remote gitea HEAD | awk '{print $1}')
GITEE=$(git ls-remote gitee HEAD | awk '{print $1}')
echo "Gitea: ${GITEA:0:7} | Gitee: ${GITEE:0:7} | Local: $(git rev-parse --short HEAD)"
```

## 08-28 fallback 事故

| 根因 | 症状 | 修复 |
|------|------|------|
| namespace=`normdist`（单字） | curl 404 | 改 `normdist-ai` |
| 仓库未创建 | push "Repository not found" | admin API 创建 |
| xiaomei `active: false` | push "Authentication failed" | admin token 直推 + collaborator 补权 |