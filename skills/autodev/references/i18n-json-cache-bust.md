# i18n JSON 浏览器缓存陷阱

## 问题

前端 `fetch('i18n/zh-CN.json')` 会被浏览器强缓存（浏览器认为 `.json` 是静态资源，默认 cache）。导致：
- 改了 `i18n/zh-CN.json` 加新键（如 `cat_sequence`）后，浏览器仍用旧 JSON
- 前端 `t('cat_sequence')` 查不到键 → 回退返回 key 本身 → 用户看到原始键 `cat_sequence`

## 修复

`loadUiStrings()` 加时间戳查询参数：

```js
const r = await fetch(`i18n/${lang}.json?_=${Date.now()}`);
```

`Date.now()` 让每次请求 URL 唯一，绕过 HTTP 缓存。

## 根因

`fetch()` 对静态文件默认发送 `Cache-Control: no-cache` 但**浏览器仍遵守本地缓存策略**（`immutable` 指令或长时间 max-age）。加查询参数是最简单的 cache-bust。

## 适用场景

- 前端加载 JSON/JSONP 配置时遇到缓存问题
- i18n 翻译文件动态变更后需要即时生效
- 任何通过 fetch 加载的可缓存静态文件

## 教训

前端验收阶段必须**清除浏览器缓存**再验证，不能只靠 curl（curl 默认不缓存）。