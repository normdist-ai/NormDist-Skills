# 派发指令模板

AutoDev 向 IDE 派发任务时，按以下模板生成指令。IDE 接收后：
1. 阅读任务卡片
2. 在仓库目录完成开发工作
3. git add + git commit
4. 更新任务卡片的「执行结果」区域（把 `执行状态` 改为 `completed` 或 `failed`）

## 指令模板

```
任务编号: {TASK_ID}
任务名称: {TITLE}
仓库路径: {REPO_PATH}
Worker 名称: {WORKER_NAME}

任务卡片路径: {TASK_CARD_PATH}

请执行以下步骤：
1. 读取任务卡片：{TASK_CARD_PATH}
2. 参照任务描述和验收标准，在仓库目录 {REPO_PATH} 下完成开发
3. 完成后 git add + git commit
4. 更新任务卡片的「执行结果」区域：
   - 把 `执行状态` 改为 `completed`
   - 填写 Worker（值为 {WORKER_NAME}，必须与派发时一致，不能写 ide-hub 等假名）
   - 完成时间用 `date` 命令获取（如 `date '+%Y-%m-%d %H:%M:%S'`），不能凭感觉写日期
   - 填写执行摘要、产物文件
5. 写测试并运行测试，把测试命令/输出/通过数/失败数填入「测试报告」区域。**Python 项目测试必须用 `.venv/bin/python -m pytest`（项目虚拟环境），禁止裸 `python3 -m pytest`**——系统 python 缺 pytest-asyncio 等依赖会假失败（2026-08-26 教训）
6. **🔴 端到端 API 验收（多模块联动的任务必做）**：如果改动涉及**前端调用后端**、**前端调静态资源**、**后端调静态文件**，不能只看本地文件是否生成，必须用 `curl` 从**实际服务 URL** 验证完整链路：
   - 前端改页面 JS/CSS → `curl /index.html` 确认脚本版本正确，`curl /static/xxx.css` 200
   - 后端改 i18n/JSON → `curl /i18n/zh-CN.json` 确认 200 且内容正确（**常见陷阱：FastAPI StaticFiles 只挂了 `/static` 不挂其他目录，404 不报错**）
   - 后端改 API 参数 → `curl /api/xxx?lang=zh-CN&count=2` 确认返回体字段正确（**常见陷阱：API 从 A 数据源读，i18n 翻译在 B 数据源，不联动就全英文**）
   - 前端请求带语言参数 → 确认 `fetch('/questions?lang=zh-CN')` 实际发出，不靠 `Accept-Language` 头（移动端浏览器头常是 en-US）
8. **🔴 硬性禁令（违反直接 fail 任务）**：
   - **禁 CDN**：所有 CSS/JS/字体/图标必须本地托管在 `public/` 目录，禁止 `cdn.jsdelivr.net` / `unpkg.com` / `cdnjs` / `fonts.googleapis.com` / `fontawesome` 等外部域名
   - **禁硬编码颜色**：必须用 `var(--...)`，Token 定义在 `public/design-tokens.css`
   - **禁第三方 CSS 库**：不用 Tailwind/daisyUI 等
9. 如果任务无法完成，把 `执行状态` 改为 `failed`，并在 `备注` 中说明原因

10. **🔴 CSS/HTML 结构完整性自检（涉及前端 HTML/CSS 改动必做）**：
    - **标签配对检查**：`<style>` 和 `</style>`、`<link>` 和引用文件必须成对存在。修改时**必须同时删除开标签和闭标签**，避免残留闭标签导致 CSS/内容裸奔为页面文本
    - **验证命令**：`grep -n '<style>\|</style>\|<link rel="stylesheet"\|<title>' public/index.html` 必须成对且数量正确
    - **拆文件后测试同步**：如果 CSS 从内联 `<style>` 移到外部 `.css` 文件，测试脚本的 `_read()` / 查询逻辑必须改为读取合并后的内容（内联 + 外链），不能只查一个文件
    - **页面渲染验证**：`curl http://host:port/ | head -10` 确认 HTML 结构正常，不是原始 CSS/JS 文本
```

## 示例

```
任务编号: T-001
任务名称: FastAPI后端框架 + SQLite数据模型
仓库路径: /home/tony/projects/iq-test
Worker 名称: opencode

任务卡片路径: /home/tony/projects/iq-test/.autodev/tasks/T-001.md

请执行以下步骤：
1. 读取任务卡片：/home/tony/projects/iq-test/.autodev/tasks/T-001.md
2. 参照任务描述和验收标准，在仓库目录 /home/tony/projects/iq-test 下完成开发
3. 完成后 git add + git commit
4. 更新任务卡片的「执行结果」区域：
   - 把 `执行状态` 改为 `completed`
   - 填写 Worker（值为 opencode，必须与派发时一致，不能写 ide-hub 等假名）
   - 完成时间用 `date` 命令获取（如 `date '+%Y-%m-%d %H:%M:%S'`），不能凭感觉写日期
   - 填写执行摘要、产物文件
5. 写测试并运行测试，把测试命令/输出/通过数/失败数填入「测试报告」区域。**Python 项目测试必须用 `.venv/bin/python -m pytest`（项目虚拟环境），禁止裸 `python3 -m pytest`**——系统 python 缺 pytest-asyncio 等依赖会假失败（2026-08-26 教训）
6. 端到端 API 验收（如适用）：curl 实际服务 URL 验证完整链路
7. 硬性禁令：禁 CDN、禁硬编码颜色（用 var(--...)）、禁第三方 CSS 库
8. 如果任务无法完成，把 `执行状态` 改为 `failed`，并在 `备注` 中说明原因
```
