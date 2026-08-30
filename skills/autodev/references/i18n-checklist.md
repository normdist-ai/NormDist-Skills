# i18n 需求专项验收清单（8 项必检）

**历史教训（2026-08-24）**：多语言需求首次验证只看了 UI 文案加载（通过），没查题目内容（后端 GET /questions 从 SQLite 取英文，i18n 翻译在 QUESTIONS 常量里没被读）→ 用户说「不对」。验收不完整直接导致返工。

| # | 检查项 | 验证方式 |
|---|--------|---------|
| 1 | i18n/{lang}.json 存在且可 json.load | curl /i18n/{lang}.json → 200，key 用 snake_case |
| 2 | 前端 loadQuestions 必须带 &lang={lang} 参数（不依赖 Accept-Language 头） | 查前端源码含 lang=getStoredLang() |
| 3 | 后端 GET /questions 必须优先读含 i18n 的 QUESTIONS 常量（db 仅兜底） | curl /api/questions?lang=zh-CN → 中文 |
| 4 | 后端 GET /questions 必须返回 lang 字段回显 | curl 输出含 "lang":"zh-CN" |
| 5 | GET /api/health 必须返回 supported_languages | curl /api/health → ["zh-CN","en-US","ja-JP"] |
| 6 | Accept-Language 头探测 | curl -H 'Accept-Language: en-US' /api/questions → "lang":"en-US" |
| 7 | localStorage('i18nextLng') 持久化 | 切语言后刷新 → 保持 |
| 8 | <html lang> 属性同步 | 切语言后查 DOM → <html lang="en-US"> |

完整 i18n 验收 = 前端（2,4,7,8）+ 后端（1,3,5,6）双端覆盖，缺一即不通过。
