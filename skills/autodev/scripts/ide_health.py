#!/usr/bin/env python3
"""IDE 健康检查脚本。

对 config.json 中注册的每个 IDE 执行三层检查：
  1. 存在性 — 可执行文件路径是否存在
  2. 版本响应 — `<exe> --version` 是否正常返回
  3. 派发能力 — `<exe> run "echo ok"` 是否能在超时内返回（opencode 专用）

用法:
  python3 ide_health.py                    # 检查全部 IDE
  python3 ide_health.py --ide opencode      # 只检查指定 IDE
  python3 ide_health.py --skip-dispatch     # 跳过派发测试（快速模式）
  python3 ide_health.py --timeout 30        # 派发超时秒数
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)

HERMES_HOME = Path(os.environ.get("HERMES_HOME", str(Path.home())))
CONFIG_PATH = HERMES_HOME / ".autodev" / "config.json"

sys.path.insert(0, str(Path(__file__).parent))
from log import info, warn, error  # noqa: WPS433

DISPATCH_TEST_MSG = "Reply with exactly: OK"
DISPATCH_EXPECTED = "OK"
DISPATCH_MODEL = "opencode/hy3-free"


def load_ide_list() -> list[dict]:
    if not CONFIG_PATH.exists():
        return []
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    return cfg.get("ide_list", [])


def check_existence(ide: dict) -> tuple[bool, str]:
    path = ide.get("path") or ""
    if not path:
        return False, "path 字段为空"
    p = Path(path)
    if p.exists() and p.is_file():
        return True, f"存在: {path}"
    return False, f"不存在: {path}"


def check_version(ide: dict) -> tuple[bool, str]:
    exe = ide.get("path") or ide.get("executable")
    if not exe:
        return False, "无可执行路径"
    try:
        r = subprocess.run(
            [exe, "--version"],
            capture_output=True, text=True, timeout=10,
        )
        if r.returncode == 0:
            ver = (r.stdout or r.stderr).strip().split("\n")[0][:80]
            return True, ver
        return False, f"exit={r.returncode} {(r.stderr or '').strip()[:120]}"
    except subprocess.TimeoutExpired:
        return False, "超时 (10s)"
    except FileNotFoundError:
        return False, "文件不存在"
    except Exception as exc:
        return False, f"异常: {exc}"


def check_dispatch(ide: dict, timeout: int) -> tuple[bool, str]:
    """对 opencode 执行 `run` 派发测试。其他 IDE 跳过。"""
    name = ide.get("name", "")
    exe = ide.get("path") or ide.get("executable")
    if not exe:
        return False, "无可执行路径"

    # 只有 opencode 支持 `run` 子命令的无 UI 模式
    if name != "opencode":
        return True, f"跳过 ({name} 不支持 run 子命令)"

    try:
        r = subprocess.run(
            [exe, "run", "--model", DISPATCH_MODEL, DISPATCH_TEST_MSG],
            capture_output=True, text=True, timeout=timeout,
        )
        if r.returncode == 0:
            out = _strip_ansi((r.stdout or r.stderr).strip())
            if DISPATCH_EXPECTED in out:
                return True, f"派发成功, 响应: {out[:80]}"
            return True, f"派发完成 (exit=0), 输出: {out[:80]}"
        return False, f"exit={r.returncode} {_strip_ansi((r.stderr or r.stdout)).strip()[:120]}"
    except subprocess.TimeoutExpired:
        return False, f"超时 ({timeout}s) — IDE 可能卡在交互模式"
    except Exception as exc:
        return False, f"异常: {exc}"


def run_health_check(ide_list: list[dict], skip_dispatch: bool, dispatch_timeout: int,
                     only_ide: str = "") -> list[dict]:
    results = []
    for ide in ide_list:
        name = ide.get("name", "?")
        if only_ide and name != only_ide:
            continue

        r = {"name": name, "path": ide.get("path", ""), "checks": {}}

        # 1. 存在性
        ok, msg = check_existence(ide)
        r["checks"]["existence"] = {"passed": ok, "msg": msg}
        if ok:
            info(name, "INIT", f"存在性: {msg}")
        else:
            error(name, "INIT", f"存在性: {msg}")

        # 2. 版本
        if ok:
            ok2, msg2 = check_version(ide)
            r["checks"]["version"] = {"passed": ok2, "msg": msg2}
            if ok2:
                info(name, "INIT", f"版本: {msg2}")
            else:
                warn(name, "INIT", f"版本检查失败: {msg2}")
        else:
            r["checks"]["version"] = {"passed": False, "msg": "跳过 (存在性失败)"}

        # 3. 派发
        if not skip_dispatch and ok:
            ok3, msg3 = check_dispatch(ide, dispatch_timeout)
            r["checks"]["dispatch"] = {"passed": ok3, "msg": msg3}
            if ok3:
                info(name, "DO", f"派发: {msg3}")
            else:
                warn(name, "DO", f"派发失败: {msg3}")
        else:
            r["checks"]["dispatch"] = {"passed": True, "msg": "跳过"}

        # 汇总
        all_pass = all(c["passed"] for c in r["checks"].values())
        r["healthy"] = all_pass
        results.append(r)

    return results


def main() -> int:
    ap = argparse.ArgumentParser(description="IDE 健康检查")
    ap.add_argument("--ide", default="", help="只检查指定 IDE (按 name)")
    ap.add_argument("--skip-dispatch", action="store_true", help="跳过派发测试")
    ap.add_argument("--timeout", type=int, default=30, help="派发超时秒数 (默认 30)")
    args = ap.parse_args()

    ide_list = load_ide_list()
    if not ide_list:
        error("autodev", "INIT", "config.json 中无 IDE，请先运行 init.py")
        print(json.dumps({"healthy": False, "reason": "no ide_list"}))
        return 1

    info("autodev", "INIT", f"开始 IDE 健康检查 ({len(ide_list)} 个)")
    results = run_health_check(ide_list, args.skip_dispatch, args.timeout, args.ide)

    # 打印报告
    print()
    print("=" * 60)
    print("IDE 健康报告")
    print("=" * 60)
    for r in results:
        status = "✅" if r["healthy"] else "❌"
        print(f"\n{status} {r['name']}  ({r['path']})")
        for chk_name, chk in r["checks"].items():
            mark = "✓" if chk["passed"] else "✗"
            print(f"  {mark} {chk_name:12s} {chk['msg']}")
    print()

    all_healthy = all(r["healthy"] for r in results)
    summary = {
        "healthy": all_healthy,
        "total": len(results),
        "healthy_count": sum(1 for r in results if r["healthy"]),
        "results": results,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if all_healthy else 1


if __name__ == "__main__":
    sys.exit(main())
