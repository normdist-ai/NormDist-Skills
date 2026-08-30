# PM 验收误杀与实弹验证教训（2026-08-29 T-1071/T-1075/T-1073）

> 本会话三次验收事故的共同主题：**机器验证本身也是代码，也会出 bug；单测 mock ≠ 上游真实行为**。
> 项目：fallback。涉及 verify.py（autodev 技能自身脚本）与 fallback 网关代码两层。

## 1. verify.py 产物字段括号误杀（T-1071 误判 failed）

**现象**：IDE 交付 commit 944b376 完好，但 CHECK 报「交付物缺失: app/models/models.py(ModelLimit), ...」触发重派，3 次重试耗尽 → 卡标 failed。

**根因**：任务卡「产物文件」字段里 IDE 写了带括号注释的路径 `app/models/models.py(ModelLimit)`。verify.py `check_artifacts_exist` 按逗号 split 后**整串当路径**查存在性 → 括号注释部分导致路径不存在 → 误判。

**修复**（已落 verify.py L575）：split 后对每项 `re.split(r"[（(]", x)[0].strip()` 截掉括号注释再校验；截空跳过。

**教训**：
- 验证器把「人写的自由文本字段」直接当机器数据解析时，必须做格式容错——IDE 写产物路径带注释是常态不是异常。
- **CHECK 判失败 ≠ 交付真失败**：重试耗尽标 failed 后，PM 应先核实每个 FAIL 项再决定重做或修数据。本次两个 FAIL 一真（CHANGELOG 缺条目）一假（括号 bug），真问题拆小卡 T-1074 补，假问题修验证器。

## 2. 单测全过但实弹零触发（T-1072 事件③ → T-1075）

**现象**：T-1072 21 个单测全过；实弹请求不存在的模型，grep 服务端日志 `Model-not-found handled` 计数=0，触发器静默失效。

**根因**：`_is_model_not_found_error` 关键词表只认完整短语（unknown model / model does not exist / model_not_found）。真实上游格式：
- llama.cpp: `model 'sensenova/xxx' not found`（单引号包模型名，"model"与"not found"被隔开）
- OpenAI: ``The model `gpt-x` does not exist or...``（反引号隔开）

单测 mock 的错误格式恰好是关键词表里的短语——**测试样例和实现同源，互相印证假阳性**。

**修复**（9bdc6f0）：快速路径保留原短语 + 宽松回退「"model" 与 not found/does not exist/unknown/no such 共现」+ `re.search(r"model.{0,40}(not found|does not exist|unknown|no such)")`。实弹复测：日志出现 `Model-not-found handled ... global cache invalidated` ✅，且 rate limit / insufficient quota 不误伤。

**验收"接线在"三步法**（本次提炼）：
1. grep 调用点存在
2. 读调用链完整
3. **实弹触发后 grep 日志确认动作真的发生**
只做前两步会漏掉匹配器这层静默失败——这是全功能测试脚本存在的核心价值。

## 3. IDE 交付脚本的运行环境自测缺失（T-1073）

**现象**：IDE 交付 `scripts/full_function_test.py` 用了 `import requests`，但运行环境只装了 httpx，脚本起不来。

**PM 处置**：PM 直接改项目源码补 httpx 兼容层 → **被 PM 越界 hook 拦截 commit**（正确拦截！）。补救：改动留在工作区，建 T-1077 小卡让 IDE 审阅+正式化。

**教训**：
- PM 越界 hook 是安全网，连「验收补丁」也不例外——正确路径永远是建卡派 IDE。
- IDE 交付的脚本必须在交付环境实跑过（交付标准里应含「脚本在本机执行退出码 0」）。

## 4. 虚拟模型概念纠错（Auto ≠ Fusion，张老师 10:57 纠正）

**Auto = 回退链路**（fallback chain，按序尝试任一成功返回）；**Fusion = MoA 多模型协作**（panel+judge 两阶段合成）。**两个独立组，不是改名关系**。

T-1071 错误：把 Auto 组直接改名 Fusion → 名实不符（DB 里 name=Fusion 但 type 还是 auto）+ `Fallback/Auto` 虚拟模型消失（老客户端 503）+ `Fallback/Fusion` 行为是回退链非 MoA。

**通用教训**：涉及「模型/服务概念重命名」的需求，PM 建卡前必须先问清「是新概念替代旧概念，还是两个并存的概念」——错读一个字，线上可用性直接断。改名类需求默认应带别名/过渡，除非明确说不要。

## 5. 会话级杂项

- fallback 服务实际跑的是 `~/.local/bin/uvicorn`（`#!/usr/bin/python3`，pip --user 装），**不是** `.venv/bin/python3`（venv 里没有 uvicorn）。重启命令：`kill -INT <pid>` → `cd /home/tony/projects/fallback && ~/.local/bin/uvicorn app.main:app --host 0.0.0.0 --port 3003 >> logs/fallback.log 2>&1`（background=true）。
- fallback 仓库主分支是 **main**（gitea HEAD 也是 main），手动推送别写 master——推错会产生远端残渣分支，需 `git push <remote> --delete master` 清理。
- 全功能测试脚本落地形态：`scripts/full_function_test.py`，22 项（后端 9 + 前端 13），JSON 报告落 `logs/full_test_*.json`。今天两起事故（模型列表缩水 74→3、虚拟模型 503）它都能当场抓住。
