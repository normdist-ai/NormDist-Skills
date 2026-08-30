# 单体仓统一托管规范（2026-08-26 张老师定铁律）

> 背景：张老师发现 autodev 技能的远程仓库地址（gitee.com/zhangjing/autodev）是 404 空头支票，
> 且各技能目录各自带独立 .git、remote 五花八门（Gitea 独立仓/github/无 remote），
> 指示："使用统一的这个仓库规范，这个特别重要，不然到时候代码会乱七八糟的"。

## 统一架构（唯一合法路径）

```
本地 {HERMES_HOME}/skills/normdist/<name>/    纯工作区（禁止独立 .git）
        ↓ gitea_sync.py / 手动 cp（PR 流程）
Gitea normdist-ai/skills  main               权威源（main 受分支保护，禁直推，必须 PR+merge）
        ↓ git push gitee main
Gitee normdist/skills      main              异地备份
```

**路径一致性**：本地 `~/.hermes/skills/normdist/<name>/` ↔ 单体仓内 `<name>/` 目录，名字一一对应。

## 铁律

1. **禁止为单个技能自建独立仓库**（Gitea 或 Gitee 均禁止）。2026-08-26 曾误建 `gitee.com/normdist/autodev` 碎片仓，当日删除回滚。
2. **本地技能目录禁止保留独立 `.git`**。双轨制（独立仓+单体仓并行）必然分叉。2026-08-26 已清理 5 个（agent-heartbeat/autodev/gitee/opencode-plus/skill-master）。
3. **Gitea main 分支保护**：直推被 pre-receive hook 拒绝（"Not allowed to push to protected branch main"）。流程：`git checkout -b feat/<name>-sync-<version> main` → push 分支 → API 建 PR → API merge。
4. **Gitea 失联时推 Gitee 兜底**（当晚 Gitea 两次失联，ping 不通），恢复后必须补推 Gitea（单向：Gitea main → Gitee main，Gitee 不反向）。

## 同步操作模板（实测通过）

```bash
# 工作克隆（可长期复用）
git clone http://normdist:<token>@10.28.9.6:3080/normdist-ai/skills.git /tmp/skills-sync
cd /tmp/skills-sync && git remote add gitee https://oauth2:<token>@gitee.com/normdist/skills.git

# 同步一个技能
git fetch origin && git checkout main && git reset --hard origin/main   # ⚠️ 必须先确认在 main！
rm -rf <name> && cp -r ~/.hermes/skills/normdist/<name> <name> && rm -rf <name>/.git
git add -A && git commit -m "sync: <name> <old>→<new>"
git push origin HEAD:refs/heads/feat/<name>-sync-<ver>
# API 建 PR + merge（curl POST /repos/normdist-ai/skills/pulls, 然后 /pulls/{n}/merge）
git fetch origin && git checkout main && git reset --hard origin/main && git push gitee main
```

## 踩坑记录（防再犯）

| 坑 | 症状 | 教训 |
|----|------|------|
| reset/push 落在旧特性分支 | `git push gitee main` 假报 "Everything up-to-date"，Gitee HEAD 不动 | 任何同步前 `git branch --show-current` 确认在 main；`git log --oneline -1` 对比本地 main 与远端 HEAD |
| 单体仓 main 直推 | `remote rejected (pre-receive hook declined)` | main 受保护，一律 PR；管理员也不例外 |
| SKILL.md 仓库地址表与实际不符 | `gitee.com/zhangjing/autodev` 404，从不存在 | 地址表是声明，可信度需实测 `git ls-remote`；发现假地址立即更正并在变更记录里注明废弃原因 |
| 独立仓 remote 指向 github | agent-heartbeat 完全脱离托管体系 | 清单化排查：`ls -d ~/.hermes/skills/normdist/*/.git` 逐个核对 remote |

## 同步状态基线（2026-08-26 22:40）

| 技能 | Gitea 单体仓 | Gitee 备份 |
|------|-------------|-----------|
| autodev | 1.3.1（PR #195） | ✅ 含地址表修正 fbc9509 |
| agent-heartbeat | 1.55.1（PR #196） | ✅ |
| skill-master | 2.11.0（PR #196） | ✅ |
| opencode-plus | 1.2.0 首次纳管（PR #196） | ✅ |

**待办**：Gitea 失联期间最后的 autodev 地址表 commit（fbc9509）只在 Gitee，Gitea main 落后 1 commit，恢复后补推。
