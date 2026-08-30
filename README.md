# NormDist-Skills

**简体中文 | [English](README.md)**

<p align="center">
  <img src="assets/logo.webp" width="100%" alt="NormDist-Skills">
</p>

<p align="center">
  <a href="https://www.normdist.com"><img src="https://img.shields.io/badge/Website-NormDist-1f6feb?style=flat-square&logo=googlechrome&logoColor=white" alt="Website"></a>
  <a href="https://github.com/NousResearch/hermes-agent"><img src="https://img.shields.io/badge/Agent-Hermes-8957e5?style=flat-square" alt="Hermes"></a>
  <a href="https://hermes-agent.nousresearch.com/docs/"><img src="https://img.shields.io/badge/API_Docs-Global-2ea44f?style=flat-square&logo=readthedocs&logoColor=white" alt="API Docs"></a>
  <a href="https://img.shields.io/badge/License-MIT-dc2f02?style=flat-square"><img src="https://img.shields.io/badge/License-MIT-dc2f02?style=flat-square" alt="License: MIT"></a>
</p>

NormDist-Skills 是自建技能库，遵循 [Agent Skills](https://agentskills.io/) 约定，为 Hermes / OpenClaw 等智能体提供开箱即用的端到端能力。每个技能独立成目录，通过 `SKILL.md` 声明触发词、能力与执行流程，可在任一兼容运行时中直接使用，无需修改。

## 覆盖能力

- **自动软件开发（AutoDev）** — PDCA 闭环，需求→派发 IDE→验证→双远端推送
- **MLOps / 模型服务** — 模型部署、推理服务、GPU 环境管理、TTS 服务栈
- **DevOps / 自托管** — 路由器、NAS、Docker 部署、系统健康巡检
- **研究方法论** — 深度研究、竞品分析、技术选型、循证调研
- **GitHub / 代码协作** — PR / Issue / Code Review / CI 全流程

## How to Use

技能在兼容 Agent Skills 约定的智能体内运行。安装路径按运行时区分：

| 运行时 | 技能安装路径 |
|--------|-------------|
| **Hermes** | `{HERMES_HOME}/skills/normdist/` |
| **OpenClaw** | `{baseDir}/normdist/` |

> `HERMES_HOME` 是 Hermes 的官方环境变量，**不要硬编码 `~/.hermes`**：普通安装默认为 `~/.hermes`，但 profile 模式 / 容器模式下该值不同。未设置时可用 `dirname "$(hermes config path)"` 推导。

仓库内的技能文件统一存放在 `NormDist-Skills/skills/` 文件夹中；安装到智能体时，将 `skills/` 下的各技能目录复制到对应安装路径的 `normdist/` 子目录下即可。

## Hermes 路径解析

**官方定义：** Hermes 用环境变量 `HERMES_HOME` 定位所有状态（配置、记忆、技能、会话）。**不同操作系统、不同安装方式（普通安装 / 容器 / profile 模式）下该路径都不同，不要硬编码 `~/.hermes`。**

| 方式 | 说明 |
|------|------|
| 环境变量 | `HERMES_HOME`（官方权威；profile 模式、容器模式下该值会变） |
| CLI 推导 | `dirname "$(hermes config path)"` —— 不依赖环境变量，最稳 |
| 默认值 | 未设置时为 `~/.hermes`（`$HOME/.hermes`） |

Hermes 技能目录 = `{HERMES_HOME}/skills/`，本仓库技能装到 `{HERMES_HOME}/skills/normdist/`。

## 仓库结构

```
NormDist-Skills/
├── README.md / README_EN.md      # 项目说明（中文 / English）
├── INSTALL.md / INSTALL_EN.md    # 安装与配置指南（中文 / English）
├── LICENSE                        # MIT License
├── skills/                        # 技能文件（每个技能一个目录，含 SKILL.md）
│   └── <skill-name>/
│       ├── SKILL.md               # 技能定义（触发词 / 能力 / 执行流程）
│       ├── scripts/               # 可执行脚本
│       ├── references/            # 参考文档
│       └── requirements.txt       # 依赖清单（如需要）
├── docs/                          # 详细文档与使用案例
├── examples/                      # 端到端示例
└── assets/                        # 图片资源（Logo / 二维码等）
```

## 如何贡献

所有自建技能遵循统一约定：

1. 在 `skills/` 下新建技能目录，目录名小写 + 连字符
2. 编写 `SKILL.md`，包含触发词、能力声明、执行流程、验证步骤
3. 脚本放 `scripts/`，参考文档放 `references/`，依赖写 `requirements.txt`
4. 提交 PR，经审核后合并

## License

MIT License — 详见 [LICENSE](LICENSE)。
