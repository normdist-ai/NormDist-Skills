# skills/ — 技能文件

每个技能一个目录，目录名小写 + 连字符，含 `SKILL.md`。安装到智能体时复制到 `normdist/` 子目录：

| 运行时 | 目标路径 |
|--------|---------|
| Hermes | `${HERMES_SKILL_DIR}/normdist/` |
| OpenClaw | `{baseDir}/normdist/` |

## 目录约定

```
skills/<skill-name>/
├── SKILL.md          # 技能定义（必需）：触发词 / 能力 / 执行流程 / 验证步骤
├── scripts/          # 可执行脚本
├── references/       # 参考文档（API 端点、差异对照、案例等）
└── requirements.txt  # Python 依赖（如需要）
```

## 标杆参考

[NormDist-Skills](../README.md) 目录结构对标 [SenseNova-Skills](https://github.com/OpenSenseNova/SenseNova-Skills)。
