# Install & Configure

简体中文 | [English](INSTALL_EN.md)

本指南说明如何在 Hermes / OpenClaw 中加载 NormDist-Skills 的技能，得到一个可用的技能驱动智能体。

> 两种运行时都遵循 [Agent Skills](https://agentskills.io/) 约定，技能文件无需修改即可在任一运行时使用。

---

## 1. 前置条件

| 项 | 说明 |
|----|------|
| 操作系统 | Linux / macOS / Windows（WSL2） |
| Python | 3.10+（技能脚本依赖） |
| Git | 2.20+ |
| 智能体运行时 | [Hermes](https://hermes-agent.nousresearch.com/docs/) 或 OpenClaw |

---

## 2. 获取仓库

```bash
# 任选其一
git clone https://github.com/normdist-ai/NormDist-Skills.git
git clone https://gitee.com/normdist/NormDist-Skills.git
git clone http://10.28.9.6:3080/normdist-ai/NormDist-Skills.git
```

仓库内技能文件统一位于 `skills/` 文件夹：

```
NormDist-Skills/
└── skills/
    ├── <skill-a>/
    │   ├── SKILL.md
    │   ├── scripts/
    │   └── references/
    └── <skill-b>/
        └── ...
```

---

## 3. 安装到智能体

技能按运行时安装到各自的 `normdist/` 子目录：

### Hermes

Hermes 用官方环境变量 `HERMES_HOME` 定位技能目录。**不同操作系统、不同安装方式（普通安装 / 容器 / profile 模式）下该路径都不同，不要硬编码 `~/.hermes`。** 解析顺序：环境变量 → `hermes` CLI 推导 → 默认值。

```bash
# 解析 HERMES_HOME（官方定义；未设置时用 hermes CLI 推导，最稳）
HERMES_HOME="${HERMES_HOME:-$(dirname "$(hermes config path 2>/dev/null)")}"
[ -z "$HERMES_HOME" ] && HERMES_HOME="$HOME/.hermes"

mkdir -p "$HERMES_HOME/skills/normdist"
cp -r NormDist-Skills/skills/* "$HERMES_HOME/skills/normdist/"
```

### OpenClaw

```bash
mkdir -p "{baseDir}/normdist"
cp -r NormDist-Skills/skills/* "{baseDir}/normdist/"
```

---

## 4. 端到端冒烟测试

安装后重启智能体，验证技能可被发现：

- **Hermes**：确认 `skills/` 目录下出现 `normdist/<skill-name>/SKILL.md`，智能体可通过触发词加载
- **OpenClaw**：确认 `{baseDir}/normdist/<skill-name>/SKILL.md` 存在，触发词命中即加载

---

## 5. 更新技能

```bash
cd NormDist-Skills
git pull
cp -r skills/* "${HERMES_SKILL_DIR}/normdist/"
```

---

## 故障排查

| 问题 | 原因 | 解决 |
|------|------|------|
| 技能未被发现 | 安装路径错误 | 确认路径为 `normdist/` 子目录，非直接放 `skills/` 根 |
| 脚本执行失败 | 依赖缺失 | 查看技能目录 `requirements.txt`，`pip install -r` 安装 |
| 触发词不生效 | SKILL.md 格式问题 | 检查触发词是否与对话匹配，确认 `description` 字段已填写 |
