# AutoDev 软件开发规范 · Android

> 版本：v1.0.0 (2026-08-24)
> 依据：Google Android 官方开发指南

---

## 1. 技术栈

| 层 | 技术 | 版本约束 |
|----|------|---------|
| 语言 | Kotlin（首选） / Java | Kotlin ≥ 1.9 |
| 构建 | Gradle + Android Gradle Plugin | AGP ≥ 8.0 |
| 最小 SDK | `minSdk 26`（Android 8.0） | 覆盖 ≥ 85% 设备 |
| 目标 SDK | `targetSdk 34` 或更高 | 跟最新 Android 版本 |
| 架构 | MVVM + Room + Retrofit | 或 Jetpack Compose 纯声明式 |
| 测试 | JUnit + Espresso + MockK | 单元测试 + UI 测试 |

## 2. 项目结构

```
app/src/main/
├── java/{package}/
│   ├── data/              数据层（Repository、Room DB、Retrofit API）
│   ├── domain/            领域层（Model、UseCase）
│   └── presentation/      展示层（ViewModel、Activity/Fragment/Composable）
├── res/
│   ├── drawable/          矢量图标
│   ├── layout/            XML 布局（非 Compose 项目）
│   ├── values/            字符串/颜色/尺寸
│   ├── values-night/      深色主题覆盖
│   └── mipmap/            启动图/图标
├── AndroidManifest.xml
```

**命名约定**：包名 `com.{公司}.{项目}`，类名 PascalCase，方法 camelCase，资源 snake_case。

## 3. UI 规范

### 3.1 主题系统

- 使用 **Material Design 3** 主题（`Theme.Material3.DayNight`）
- **深色模式**：`values/`（浅色）+ `values-night/`（深色）双配置
- **颜色 token**：定义在 `colors.xml`，按角色命名（`colorPrimary` / `colorOnSurface`），禁止硬编码 hex
- **字体**：用系统字体 `sans-serif-medium` 等，不引用外部字体文件（除非明确需要）

### 3.2 响应式布局

- **ConstrainLayout**（XML）或 **LazyColumn/LazyRow**（Compose）
- **多屏幕适配**：`sw600dp/`（平板横屏）、`sw720dp/`（大屏）资源目录
- **图片**：`VectorDrawable` 优先，`WebP` 次之，禁止 `PNG` 用于图标

### 3.3 无障碍

- 所有按钮必须有 `contentDescription`（Compose 的 `label` 参数）
- 文字大小跟随系统无障碍设置（`sp` 单位）
- 对比度符合 WCAG AA（浅色 ≥ 4.5:1，深色 ≥ 4.5:1）

## 4. 网络规范

### 4.1 API 层

- **Retrofit** 封装 HTTP 客户端，禁止裸 `HttpURLConnection`
- **OkHttp 拦截器**：统一添加 Token、日志（Debug 模式）
- **超时设置**：连接 10s，读取 30s
- **错误处理**：网络错误、超时、4xx、5xx 分别处理

### 4.2 数据缓存

- **Room DB**：离线数据持久化，SQLite 引擎
- **网络数据**：优先读缓存，缓存未命中或过期再发请求
- **图片缓存**：`coil` 或 `Glide`，禁止手动 `InputStream` 加载

### 4.3 多语言

- 字符串资源 `res/values/strings.xml`（中文）+ `res/values-en/`（英文）+ `res/values-ja/`（日文）
- 系统语言自动适配，应用内切换用 `Configuration` API

## 5. 安全规范

- **禁止在 APK 内硬编码 API Key**：用 `BuildConfig` 从 Gradle 注入
- **HTTPS 强制**：`network_security_config.xml` 配置域名固定（域名固定可选）
- **敏感数据存储**：用 `EncryptedSharedPreferences` 或 `DataStore`
- **权限最小化**：只在必要时申请，动态权限 `ActivityResultContracts.RequestPermission`

## 6. 构建与发布

### 6.1 签名

- **Debug 构建**：自动 debug key
- **Release 构建**：专用 `keystore.jks`，密码放 CI 环境变量

### 6.2 混淆

- **启用 ProGuard / R8** 混淆 + 代码压缩
- **保留注解**：`@Keep` 标注序列化类、反射类

### 6.3 打包

```bash
./gradlew assembleRelease
# 产物：app/build/outputs/apk/release/app-release.apk
./gradlew bundleRelease
# 产物：app/build/outputs/bundle/release/app-release.aab（Google Play 用）
```

## 7. 版本管理

- **版本号**：`versionCode`（整数递增）+ `versionName`（语义化 `1.0.0`）
- **CHANGELOG**：在 `app/src/main/res/values/strings.xml` 里维护 `changelog` 字符串
- **更新提示**：应用内检测最新版本号，提示用户更新

## 8. 验收 Checklist

- [ ] `./gradlew testDebug` 全量测试通过
- [ ] `./gradlew lintDebug` 无 Error
- [ ] `./gradlew assembleRelease` 打包成功
- [ ] 真机安装运行，无崩溃
- [ ] 深色/浅色系统切换跟随正常
- [ ] 中/英/日三语言切换正确
- [ ] 网络异常（无网/超时）有降级提示
- [ ] 权限被拒有友好引导
