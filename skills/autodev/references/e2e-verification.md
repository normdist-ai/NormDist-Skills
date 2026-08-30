# 多模块联动验收 — 端到端 curl 验证模式

> 当功能涉及前端+后端+静态文件三个模块联动时（i18n、主题切换、API 参数等），
> 不能只看单个模块文件是否生成。验收标准必须包含端到端 curl 验证。

## 典型场景

- i18n 多语言（前端 JS + i18n/JSON + 后端 API）
- 深色/浅色主题切换（CSS 变量 + 后端静态文件挂载）
- 前后端接口契约变更（前端请求参数 + 后端响应字段）

## 验收命令模板

```bash
# 1. 静态资源可达性（常见陷阱：FastAPI StaticFiles 只挂 /static 不挂其他目录）
curl -s -o /dev/null -w "%{http_code}" http://host:port/static/xxx.css    # 期望 200
curl -s -o /dev/null -w "%{http_code}" http://host:port/i18n/zh-CN.json   # 期望 200

# 2. API 数据源一致性（常见陷阱：API 从 A 数据源读，i18n 翻译在 B 数据源）
curl -s "http://host:port/api/questions?lang=zh-CN&count=2" | grep "中文内容"

# 3. 前端请求参数正确（常见陷阱：靠 Accept-Language 头，移动端浏览器头常是 en-US）
curl -s http://host:port/ | grep "fetch.*lang="
```

## 已验证的踩坑记录

| 日期 | 项目 | 踩坑 | 根因 |
|------|------|------|------|
| 2026-08-24 | iq-test T-007 | i18n JSON 404 | FastAPI StaticFiles 只挂了 `/static`（public/），没挂 `i18n/` 目录 |
| 2026-08-24 | iq-test T-009 | 题目全英文 | `/questions` 从 SQLite 读英文，i18n 翻译在 `QUESTIONS` 常量，不联动 |
| 2026-08-24 | iq-test T-008 | 切换语言题目不变 | `loadQuestions()` 不带 lang 参数，靠 Accept-Language 头 |
| 2026-08-24 | iq-test T-012 | design-tokens.css 404 | 文件放在仓库根 `static/` 而非 `public/`（StaticFiles 挂载点） |

## 对应派发指令

见 `dispatch-instruction-template.md` 第 6 步"端到端 API 验收"，IDE 派发时强制执行。
