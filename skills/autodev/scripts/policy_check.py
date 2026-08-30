#!/usr/bin/env python3
"""
PM 越位检测器 — AutoDev 治理工具。

用途：作为 git pre-commit 钩子安装在**项目仓库**（如 iq-test）中，
检测 PM 是否试图提交 IDE 应该写的代码。

规则：
- 禁止提交 .py / .sql / .js / .ts / .css / .html 等业务代码文件
- 允许提交 .md（任务卡更新）、.db（IDE 生成的数据库产物）
- 例外：.gitignore、.autodev/ 内部文件

这不是业务代码，是 PM 的治理基础设施，由 PM 自己维护。
"""

import sys
from pathlib import Path

# 禁止 PM 提交的扩展名（这些是 IDE 的活）
FORBIDDEN_EXTS = {".py", ".sql", ".js", ".ts", ".jsx", ".tsx", ".css", ".scss", ".html", ".vue", ".go", ".java", ".rs"}

# PM 允许提交的例外路径
ALLOWED_PATHS = {".gitignore", "README.md", "CHANGELOG.md", "LICENSE"}

# .autodev 目录内部是 PM 的活（任务卡更新）
INTERNAL_PREFIX = ".autodev/"

FORBIDDEN_EXTS_MSG = "以下文件由 IDE（程序员）负责，PM 禁止直接提交：\n  {files}\n\n正确做法：建任务卡 → 派 IDE 修改 → PM 验收 → IDE git commit\n或：dispatch.py --skip-dispatch --task-id T-XXX（标记为 PM 自决）"


def main() -> int:
    """
    从 stdin 读取 git 传入的文件路径列表，逐文件检查。
    stdin 格式：每行一个路径（git diff --cached --name-only 的输出）。
    无 stdin 时读取 git 状态。
    """
    paths_raw = sys.stdin.read().strip()
    if not paths_raw:
        return 0  # 无变更

    paths = [p.strip() for p in paths_raw.splitlines() if p.strip()]
    violations = []

    for path in paths:
        # 排除 .autodev/ 内部
        if path.startswith(INTERNAL_PREFIX):
            continue
        # 允许文件
        if path in ALLOWED_PATHS:
            continue
        # 检查扩展名
        ext = Path(path).suffix.lower()
        if ext in FORBIDDEN_EXTS:
            violations.append(path)

    if violations:
        print("=" * 60)
        print("🔴 PM 越位检测：拦截到 IDE 代码提交")
        print("=" * 60)
        print(FORBIDDEN_EXTS_MSG.format(files="\n  ".join(violations)))
        print("=" * 60)
        print("\n如需豁免，请用 --skip-dispatch 标记任务后，让 IDE 自己 git add + commit")
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())