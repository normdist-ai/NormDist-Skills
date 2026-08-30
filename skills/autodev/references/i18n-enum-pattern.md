# i18n 枚举字段翻译模式

## 问题

API 返回的字段值是**枚举键**而非翻译文本，例如：

```json
{"question": "Which shape has the most diagonals?", "category": "shape"}
```

前端若直接插值 `${q.category}`，用户看到的是 `shape` 而不是对应语言的翻译（中文 `空间`、日文 `図形`）。

## 根因

- API 返回的是**枚举键**（程序内部标识），不是翻译文本
- 枚举键是**稳定不变的**（后端可能用英文 `shape`/`logic`/`math`/`sequence`/`verbal`）
- 翻译文本**依赖语言**，不适合放在 API 数据中

## 修复模式

### 步骤 1：i18n 文件中加入枚举翻译键

```json
// i18n/zh-CN.json
{"cat_shape": "空间", "cat_logic": "逻辑", "cat_math": "数学", "cat_sequence": "序列", "cat_verbal": "语言"}
```

键名规范：`cat_` + 枚举值 = 完整 i18n 键

### 步骤 2：前端模板用 `t()` 映射

```html
<!-- ❌ 错误：直接插值枚举键 -->
<div class="category-tag">${q.category}</div>

<!-- ✅ 正确：枚举键 → i18n 键 → 翻译文本 -->
<div class="category-tag">${t('cat_'+q.category)}</div>
```

`t('cat_'+q.category)` 的翻译链：
1. `q.category` = `"shape"`（枚举键，稳定）
2. `'cat_'+q.category` = `"cat_shape"`（i18n 键）
3. `t("cat_shape")` = `"空间"`（从当前语言的 i18n JSON 查）

### 步骤 3：所有语言都填 `cat_*` 键

```json
// zh-CN:  "cat_shape": "空间"
// en-US:  "cat_shape": "Shape"
// ja-JP:  "cat_shape": "図形"
```

## 适用场景

- API 返回的**任何枚举字段**（category、type、status、level、difficulty 等）
- 凡是在前端显示的、有语言相关的字段，都必须经过 `t()` 映射

## 验证

```bash
# 1. 三 i18n 文件均含所有枚举的 cat_ 键
grep -c '"cat_' i18n/*.json

# 2. 前端模板使用 t('cat_ 而非直接插值
grep "t('cat_" public/index.html

# 3. 浏览器清缓存后，分类标签显示本地化文字而非枚举键
```

## 陷阱

- 只改 i18n 文件不改前端模板 → 键存在但 `t()` 不会调用 → 仍显示枚举键
- 只改前端模板不改 i18n → `t()` 查不到键，回退返回 key 本身 → 显示 `cat_shape`
- 缺某一语言 → 该语言下显示枚举键或 `cat_` 原始键
- `t()` 函数的 fallback 行为：`uiStrings[key] || key` → 查不到时**原样返回 key**

## 关联教训

- **i18n JSON 浏览器缓存**：加键后浏览器可能仍用旧 JSON，需用 `?_=${Date.now()}` cache-bust
- **i18n 验收完整性**：不仅要测文件存在，还要测 API 返回的数据字段是否被正确翻译