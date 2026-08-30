# AutoDev 软件开发规范 · 网页 (Web)

> 版本：v1.0.0 (2026-08-24)
> 依据：`iq-test` 项目实战沉淀

---

## 1. 技术栈

| 层 | 技术 | 版本约束 |
|----|------|---------|
| 后端 | Python FastAPI + SQLite | FastAPI ≥ 0.100，Python ≥ 3.10 |
| 前端 | 纯 HTML + CSS + JS（无框架） | 浏览器 ≥ Edge 90 / Chrome 90 |
| 部署 | Uvicorn / Docker / Nginx | 反向代理建议 Nginx |

**禁止项**：第三方前端框架（React/Vue/Angular）、第三方 CSS 库（Tailwind/daisyUI）。除非需求明确要求，优先纯手写。

## 2. 前端规范

### 2.1 零 CDN 原则

- **所有 CSS/JS/字体/图标必须本地托管**（`public/` 目录内）
- **禁止引用**：`cdn.jsdelivr.net` / `unpkg.com` / `cdnjs.cloudflare.com` / `fonts.googleapis.com` / `fontawesome` / `bootcdn`
- **字体**：用系统字体栈（`--font-family`）
- **图标**：Unicode emoji 或内联 SVG

### 2.2 CSS 设计 Token

- 所有视觉值**禁止硬编码**，必须用 `var(--...)`
- Token 集中在 `public/design-tokens.css`，页面用 `<link>` 引用
- **颜色**：`:root`（浅色）+ `[data-theme="dark"]`（深色）两主题覆盖
- **主题切换**：`prefers-color-scheme` 跟随系统 + localStorage 持久化
- **间距**：4px 基准网格（`--space-1~8`）
- 详见项目 `DESIGN.md`

### 2.3 多语言 (i18n)

- **UI 文案**：`i18n/{lang}.json`，snake_case key
- **题库**：`seed_questions.json` 内 `i18n` 字段
- **语言探测**：URL 参数 `?lang=`（优先）→ Accept-Language 头（兜底）
- **持久化**：localStorage `i18nextLng`
- **HTML lang 同步**：切换语言时同步 `<html lang="zh-CN">`

## 3. 后端规范

### 3.1 API 设计

- **RESTful**：`GET /api/xxx`（查询）、`POST /api/xxx`（提交）
- **参数校验**：用 Pydantic model，非法参数返回 422
- **错误处理**：统一 `{code, message, detail}` 结构
- **健康检查**：`/api/health` 返回状态 + 元信息（版本、支持语言）

### 3.2 静态文件挂载

- **必须显式挂载**：`app.mount("/static", StaticFiles(directory=PUBLIC_DIR))`
- **常见陷阱**：FastAPI 不自动挂载子目录，`/i18n/`、`/fonts/` 等必须逐个 `app.mount`
- **验收方式**：`curl http://host:port/{路径}` 确认 200

### 3.3 数据源一致性

- **单一数据源原则**：API 读取的字段和 i18n 翻译必须在同一数据源
- **常见陷阱**：API 从 SQLite 读，i18n 翻译在 Python 常量里 —— 不联动则返回全英文
- **修复原则**：API endpoint 优先读含翻译的常量，SQLite 仅兜底

## 4. 部署规范

### 4.1 服务端绑定

- **必须绑 `0.0.0.0`**，不能用 `localhost`/`127.0.0.1`（局域网不可达）
- **端口**：8000（开发），80/443（生产 via Nginx）

### 4.2 反向代理（Nginx）

```nginx
server {
    listen 80;
    location / { proxy_pass http://127.0.0.1:8000; }
}
```

### 4.3 Docker

```dockerfile
FROM python:3.10-slim
WORKDIR /app
COPY . .
RUN pip install --no-cache-dir -r requirements.txt
EXPOSE 8000
CMD uvicorn backend.main:app --host 0.0.0.0 --port 8000
```

## 5. 验收 Checklist（每次提交必查）

- [ ] `python3 -m pytest tests/ -q` 全量通过
- [ ] `grep -c "cdn\|googleapis\|jsdelivr" public/index.html` = 0
- [ ] `curl http://127.0.0.1:{port}/` 200 且含核心内容
- [ ] `curl http://127.0.0.1:{port}/api/health` 200
- [ ] 浏览器手机模式截图：无布局错乱
- [ ] 深色/浅色切换均正常
- [ ] 三语言（zh-CN/en-US/ja-JP）切换题目+UI 均变
