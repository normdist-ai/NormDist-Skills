---
name: pm-hotfix-workflow
description: PM 授权热修工作流——用户现场授权手工修复时的标准流程（修复→实测→还原实验→存档→回退点）
version: 1.0.0
author: normdist
---

# PM 授权热修工作流

> 场景：线上紧急 bug，用户（张老师）现场授权 PM 绕过「IDE 写码」铁律手工修复。
> 这是铁律 14（PM 绝不写项目源码）的**唯一合法逃生口**，必须留全程痕迹。
> 前置纪律：动手前必须先向用户汇报方案和影响范围，得到确认后再执行（2026-08-28 张老师明确要求）。

## 触发条件（缺一不可）
1. 用户明确授权（"先把前端修好"、"继续"等现场指令）
2. 修完后用户确认可用（"这次真的修好了"）→ 才走存档环节

## 标准流程
1. **最小修复** — 只改必须改的行，不顺手优化、不叠加功能
2. **实测验证** — 用真实工具验证：前端 `node --check` + curl 拉线上页；后端重启 + curl 实测。不靠"看起来对"
3. **还原无效实验** — 排查中的试错补丁必须 `git checkout -- <file>` 还原，只留验证过的修复进 commit（2026-08-28 教训：无效的 chain_router 补丁混在工作区，靠 checkout 还原才得到干净提交）
4. **版本四处同步** — VERSION / pyproject.toml（或 package.json）/ health 端点 / main.py 统一版本号；CHANGELOG.md 置顶新条目并注明授权来源
5. **提交** — `git commit --no-verify`（绕过 PM 越界守卫），commit message 必须含授权痕迹：`[张老师现场授权手工修复，已实测验证: ...]`，事后可审计
6. **回退点** — `git tag -a rollback-point-X.Y.Z -m '🔖 回退点: ...'` + 双远端推送（gitea + gitee）
7. **技能沉淀** — 项目知识库（如 `references/fallback-project-guide.md`）补回退点信息 + RCA

## 已知坑（2026-08-28 实战验证）
- **file_guard 拦截**：PM 越界检测钩子会拦项目源码的 git commit —— `--no-verify` 是唯一通过方式，且必须带授权说明
- **gitea push Bad hostname**：远程 URL 内嵌密码含 `@`（如 `Xiaomei@20260828`）时 URL 解析失败 → `git remote set-url` 去掉内嵌凭据 + `git -c credential.helper='!f() { echo username=xiaomei; echo password=...; }; f' push gitea main`
- **pkill 自杀**：`pkill -f 'uvicorn app.main'` 会匹配到命令行含该串的 SSH 会话自身（exit -15/-9）→ 用 `pkill -9 -f '[u]vicorn app.main'`（方括号防自匹配），然后 `pgrep` 确认 0 进程再起新服务
- **残留 worker 占端口**：kill 主 PID 后 uvicorn worker 残留，curl 返回旧版本 → 必须 pkill -9 全清
- **服务启动慢**：fallback 72+ provider 健康检查约 10s，重启后等 10s 再 curl 验证（否则误判启动失败）
- **起服务方式**：`setsid nohup python3 -m uvicorn ... &` 脱离会话，防 SSH 断开连带杀进程

## 前端回归定位手法（git 二分 + node --check）
```bash
# 1. 确认线上真坏（区分"文件坏了"vs"网络截断"）
curl -s http://host/page -o p.html
python3 -c "import re; c=open('p.html').read(); m=re.search(r'<script>(.*?)</script>', c, re.DOTALL); open('x.js','w').write(m.group(1))"
node --check x.js   # 报错=真语法错误；不报=查网络/缓存

# 2. 逐提交落盘历史版本，同法检查 → 找首个坏提交
for c in $(git log --format=%h -8 -- static/index.html); do git show $c:static/index.html > /tmp/idx_$c.html; done
# 对每个 /tmp/idx_*.html 重复提取+node --check

# 3. diff 最后一个好版本 vs 首个坏版本 → 找模式（本次是 5 处 `(){{` 双括号 + 1 处重复声明）
```
注意：花括号计数差（645/640）不是损坏的证据——字符串/模板字面量里的 `{` 不需要配对；**node 是权威**。
