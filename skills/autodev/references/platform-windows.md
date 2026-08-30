# AutoDev 软件开发规范 · Windows

> 版本：v1.0.0 (2026-08-24)
> 依据：Windows 桌面应用开发最佳实践

---

## 1. 技术栈

| 层 | 技术 | 版本约束 |
|----|------|---------|
| 语言 | Python（首选，PyInstaller 打包） / C# + .NET 8 | Python ≥ 3.10 |
| UI 框架 | PyQt6 / Tkinter（Python） 或 WinForms / WPF（C#） | 跨平台用 PyQt6 |
| 打包 | PyInstaller（Python）或 MSIX（C#） | PyInstaller ≥ 6.0 |
| 安装 | Inno Setup（可选）或单文件 exe | 单文件优先 |
| 平台 | Windows 10 / 11（64-bit） | 32-bit 可选支持 |

## 2. 项目结构

```
{PROJECT_NAME}/
├── src/
│   ├── main.py              入口
│   ├── app.py               应用主类
│   ├── ui/                  UI 模块
│   ├── core/                业务逻辑
│   └── config.py            配置
├── assets/
│   ├── icons/               图标
│   └── translations/        翻译文件
├── tests/
├── build/
│   ├── build.spec           PyInstaller 配置
│   └── inno-setup.iss       Inno Setup 脚本
├── dist/                    打包产物（不进 git）
├── requirements.txt
├── CHANGELOG.md
└── README.md
```

## 3. UI 规范

### 3.1 主题系统

- **浅色/深色**：读 Windows 系统 `LightTheme` 注册表键（`HKCU\SOFTWARE\Microsoft\Windows\CurrentVersion\Themes\Personalize`），支持应用内覆盖
- **CSS/样式表**：PyQt6 用 `QSS`（QSS 与 CSS 兼容），样式集中定义
- **字体**：用系统字体（Windows 11 用 `Segoe UI`），字号跟随系统 DPI 设置

### 3.2 DPI 感知

- **Windows 10+ DPI 感知**：必须在 `pyinstaller --manifest` 或 APPX Manifest 中声明 `PerMonitorV2`
- **Python**：`os.environ["QT_ENABLE_HIGHDPI_SCALING"] = "1"` 在 import PyQt 前设置
- **C#**：`Application.SetHighDpiMode(HighDpiMode.PerMonitorV2)` 在 `Main` 方法第一行

### 3.3 窗口行为

- 窗口初始大小可配置（`config.json` 记录宽高，启动时恢复）
- 最大化时布局自适应（Grid/Flex 布局）
- 最小化到系统托盘（可选）

## 4. 多语言

- **翻译文件**：`assets/translations/zh-CN.json` / `en-US.json` / `ja-JP.json`
- **加载时机**：应用启动时读取，菜单可切换
- **持久化**：用户选择存入 `config.json`
- **资源加载**：所有 UI 文案通过 `tr(key)` 函数获取，禁止硬编码字符串

## 5. 打包规范

### 5.1 PyInstaller

```bash
pyinstaller --noconfirm     --onefile     --windowed     --name IQ-Test     --icon=assets/icons/app.ico     --add-data "assets;assets"     --add-data "i18n;i18n"     build/build.spec
```

- `--onefile`：单文件 exe
- `--windowed`：无控制台窗口（GUI 应用）
- `--icon`：桌面图标
- `--add-data`：包含静态资源

### 5.2 图标资源

- **app.ico**：256×256，含 16/32/48/64/128/256 多种尺寸
- **启动图**：splash screen（可选，1024×600）

### 5.3 安装程序（可选）

```inno
[Setup]
AppName=IQ Test
AppVersion=1.0.0
OutputDir=dist
OutputBaseFilename=IQ-Test-Setup
```

## 6. 配置管理

- **配置文件**：`%APPDATA%\{APP_NAME}\config.json`
- **默认配置**：首次运行创建默认值
- **配置热更新**：应用运行时修改配置需要重启生效

## 7. 日志

- **日志文件**：`%APPDATA%\{APP_NAME}\logs\app-{YYYYMMDD}.log`
- **日志轮转**：按天自动轮转
- **错误上报**：异常时弹窗提示 + 日志路径，方便用户反馈

## 8. 安全

- **配置文件加密**：敏感字段（Token 等）用 `cryptography` 库加密
- **防篡改**：exe 签名（可选，`signtool.exe`）
- **运行时防护**：关键路径检查 `__file__` 是否在预期目录

## 9. 版本管理

- **版本号**：Python `__version__` 变量 + `config.json` 内 `version` 字段
- **自动更新**（可选）：启动时检查远端版本号文件，有新版本提示下载
- **CHANGELOG**：应用内"关于"页面显示版本 + 更新日志

## 10. 验收 Checklist

- [ ] `python3 main.py` 正常启动，无崩溃
- [ ] `pyinstaller build/build.spec` 打包成功
- [ ] `dist/{name}.exe` 双机运行正常（非开发机）
- [ ] Windows 深色/浅色系统主题切换跟随
- [ ] 高分屏（150%/200% DPI）显示正常
- [ ] 中/英/日三语言切换正确
- [ ] 卸载后 `%APPDATA%` 残留配置可清理
- [ ] 异常时无白屏，有错误提示 + 日志路径
