# AutoDev 软件开发规范 · 通用篇

> 版本：v1.0.0 (2026-08-24)
> 适用：网页 / Android / Windows 三平台

---

## 1. 项目结构

```
{PROJECT_NAME}/
├── README.md                 项目说明 + 启动方式
├── DESIGN.md                 前端设计规范（如适用）
├── CHANGELOG.md              语义化版本变更记录
├── {SRC_DIR}/                源码目录（平台各自定义）
├── static/ 或 public/         静态资源（前端用）
├── tests/                    测试
├── data/                     数据/配置（不进 git）
└── .autodev/                 ADP 任务卡（不进 git）
```

## 2. 通用规范

### 2.1 版本管理

- **语义化版本**：`major.minor.patch`。功能新增 → minor，bug 修复 → patch，不兼容 → major
- **CHANGELOG.md**：每次升版必更新，格式 `### 新增 / ### 修复 / ### 优化`
- **Git 提交**：每次任务结束必须 `git add -A && git commit`，推送远端（双远端：Gitea + Gitee）
- **分支**：`main`（稳定）、`feature/*`（开发）、`hotfix/*`（紧急修复）

### 2.2 代码质量

- **测试驱动**：每个功能必须配测试，测试先于或同时于代码提交
- **全量测试门禁**：每次提交后跑全量测试，失败不推送
- **覆盖率目标**：核心业务逻辑 ≥ 80%
- **CI**：`verify.py` 通过后才允许 `push.py --ci`

### 2.3 安全

- **禁止硬编码密钥**：密钥放环境变量或 `.env`（不进 git）
- **输入校验**：所有外部输入必须验证 + 转义
- **依赖安全**：定期 `pip audit` / `npm audit`

### 2.4 日志

- **结构化日志**：`[时间] [级别] [模块] 内容`
- **按天轮转**：日志文件 `logs/{module}-{YYYYMMDD}.log`
- **敏感信息过滤**：密码/Token 等不写日志

## 3. 三平台对比

| 维度 | 网页 (Web) | Android | Windows |
|------|-----------|---------|---------|
| 架构 | SPA + REST API | APK + Android API | 单文件 .exe 或安装程序 |
| 语言 | HTML/CSS/JS + Python 后端 | Kotlin / Java | Python + PyInstaller 或 C#/.NET |
| 打包 | Nginx/Docker 部署 | APK/AAB | exe + 安装程序 |
| 发布 | 局域网 / 公网 | Google Play / 内测分发 | 下载 exe / 商店 |
| 更新方式 | 服务端直接覆盖 | 应用商店/侧载 | 服务端覆盖或安装包升级 |
| 适配 | 响应式布局 | 多屏幕/多设备 | 多分辨率 + DPI 感知 |

## 4. 平台特定规范

详见：
- `platform-web.md` — 网页应用规范
- `platform-android.md` — Android 应用规范
- `platform-windows.md` — Windows 应用规范
