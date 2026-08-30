# Frontend Development Lessons from iq-test Refactor

## Key Lessons Learned

### 1. CSS Variables Only
- **Rule**: Never use hardcoded color values (#hex, rgb(), etc.)
- **Must**: Use CSS variables exclusively: `var(--color-name)`
- **Location**: All tokens defined in `public/design-tokens.css`
- **Violation**: Results in immediate task failure

### 2. CSS File Migration Integrity
- **When moving CSS**: From inline `<style>` to external `.css` file
- **Must**: Remove BOTH opening and closing tags (`<style>` AND `</style>`)
- **Why**: Leaving closing tag causes CSS to display as raw text
- **Test Update**: Modify test `_read()` to read combined content (HTML + external CSS)
- **Verification**: `curl / | head -10` must show proper HTML, not CSS text

### 3. Complete i18n Coverage
- **Must cover**: Both UI strings AND data content
- **Data content includes**: Question text, options, category fields
- **Common pitfall**: Translating UI only, leaving data in English
- **Verification**: API must return translated content for all text fields

### 4. End-to-End Verification Requirement
- **For any frontend-backend integration**: Must use `curl` to verify
- **Check static assets**: `curl /static/design-tokens.css` returns 200
- **Check API parameters**: `curl /api/questions?lang=zh-CN` returns Chinese content
- **Check language params**: Confirm `fetch()` includes `?lang=` parameter
- **Never rely**: On file existence alone - must verify via actual service URL

### 5. CDN Prohibition
- **All resources**: Must be locally hosted in `public/` directory
- **Banned domains**: cdn.jsdelivr.net, unpkg.com, cdnjs, fonts.googleapis.com, fontawesome
- **Reason**: Internal network reliability, version control, data isolation

### 6. HTML Structural Self-Check
- **Tag pairing**: `<style>` and `</style>`, `<link>` and referenced file must be balanced
- **Validation command**: 
  ```bash
  grep -n '<style>\\|</style>\\|<link rel="stylesheet"\\|<title>' public/index.html
  ```
- **Must show**: Equal numbers of opening and closing tags
- **After file migration**: Update all references and test scripts accordingly

## Verification Checklist for Frontend Tasks
[ ] No hardcoded colors (only var(--...))
[ ] CSS file migration: removed both <style> and </style> tags
[ ] i18n covers UI strings AND data content (questions, options, category)
[ ] End-to-end curl verification for static assets and API endpoints
[ ] Zero CDN references in codebase
[ ] HTML structural integrity validated
[ ] Theme switching (light/dark/system) works correctly
[ ] Language switching (zh-CN/en-US/ja-JP) works for ALL text

## Historical Context
These lessons were learned during the iq-test internationalization and design system implementation (August 2026), where multiple rounds of debugging revealed:
- CSS raw text display from orphaned closing tags
- English questions despite UI translation (data source mismatch)  
- Category field showing English instead of translated values
- CI rollbacks due to incomplete verification

Embedding these lessons into the autodev skill prevents recurrence of similar issues in future frontend development tasks.