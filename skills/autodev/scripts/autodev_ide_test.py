#!/usr/bin/env python3
"""
autodev_ide_test.py — IDE 可用性全功能测试

测试 6 项核心能力：
  1. CLI 可用性 — opencode 二进制存在且可执行
  2. 模型列表 — 能获取免费模型列表
  3. 最佳模型选择 — select_best_model.py 能返回可用模型
  4. Dispatcher 健康 — dispatch_opencode.py 能解析 payload 并执行短指令
  5. 快速冒烟 — 发短指令验证 IDE 能正常回复
  6. 心跳就绪 — dispatch.py 能正常加载（不跑完整派发）

用法:
  python3 autodev_ide_test.py              # 全功能测试
  python3 autodev_ide_test.py --only 1,3   # 只测指定项
  python3 autodev_ide_test.py --json       # JSON 报告
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
AUTODEV_DIR = SCRIPTS_DIR.parent
REPORT_DIR = AUTODEV_DIR / "data"
REPORT_DIR.mkdir(parents=True, exist_ok=True)

OPENCODE_CLI = os.path.expanduser("~/.local/bin/opencode")
SELECT_BEST_MODEL = SCRIPTS_DIR.parent.parent / "opencode-plus" / "scripts" / "select_best_model.py"
DISPATCHER = SCRIPTS_DIR / "dispatchers" / "dispatch_opencode.py"

CAPABILITIES = [
    {"id": 1, "name": "CLI 可用性", "func": "test_cli"},
    {"id": 2, "name": "模型列表", "func": "test_models"},
    {"id": 3, "name": "最佳模型选择", "func": "test_best_model"},
    {"id": 4, "name": "Dispatcher 健康", "func": "test_dispatcher"},
    {"id": 5, "name": "快速冒烟", "func": "test_smoke"},
    {"id": 6, "name": "心跳就绪", "func": "test_heartbeat"},
]


def run_cmd(cmd: list[str], timeout: int = 30, env_extra: dict | None = None) -> tuple[int, str, str]:
    """执行命令，返回 (exit_code, stdout, stderr)。"""
    env = {**os.environ, "OPENCODE_NO_TUI": "1", "NO_COLOR": "1"}
    if env_extra:
        env.update(env_extra)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
        return r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired as e:
        return -1, str(e.stdout or ""), str(e.stderr or "")
    except FileNotFoundError:
        return 127, "", f"Command not found: {cmd[0]}"
    except Exception as e:
        return 126, "", str(e)


def test_cli() -> tuple[bool, str, str]:
    """① CLI 存在且可执行。"""
    cli = Path(OPENCODE_CLI)
    if not cli.exists():
        return False, "", f"二进制不存在: {OPENCODE_CLI}"
    if not os.access(str(cli), os.X_OK):
        return False, "", f"二进制不可执行: {OPENCODE_CLI}"
    rc, out, err = run_cmd([OPENCODE_CLI, "--version"], timeout=10)
    if rc != 0:
        return False, "", f"opencode --version 失败 (rc={rc}): {err[:200]}"
    ver = out.strip().split("\n")[0][:60]
    return True, ver, ""


def test_models() -> tuple[bool, str, str]:
    """② 能获取免费模型列表。"""
    rc, out, err = run_cmd([OPENCODE_CLI, "models"], timeout=15)
    if rc != 0:
        return False, "", f"opencode models 失败 (rc={rc}): {err[:200]}"
    models = [m.strip() for m in out.strip().split("\n") if m.strip()]
    free_models = [m for m in models if "free" in m.lower()]
    return True, f"{len(free_models)} 个免费模型 (共 {len(models)} 个)", ""


def test_best_model() -> tuple[bool, str, str]:
    """③ 最优模型选择器能正常工作。
    
    优先读缓存（无网络依赖，秒回）；无缓存时只跑 --json（带超时保护）。
    """
    # 先查缓存
    cache = Path.home() / ".hermes" / ".opencode-model-rank.json"
    if cache.exists():
        try:
            data = json.loads(cache.read_text())
            results = data.get("results", [])
            if results:
                available = [r for r in results if r.get("available")]
                if available:
                    best = available[0]
                    return True, f"缓存: {best.get('model', '?')} (score={best.get('ability_score', '?')})", ""
                return False, "", f"缓存中无可用模型"
        except (json.JSONDecodeError, KeyError) as e:
            return False, "", f"缓存损坏: {e}"

    # 无缓存 → 跑 select_best_model.py --json（--force 跳过缓存，逐个 ping 模型）
    if not SELECT_BEST_MODEL.exists():
        return False, "", f"select_best_model.py 不存在"
    # 带较短 timeout，避免卡死
    rc, out, err = run_cmd(
        [sys.executable, str(SELECT_BEST_MODEL), "--json"],
        timeout=90,
    )
    if rc != 0:
        return False, out, f"exit={rc} stderr={err[:200]}"
    try:
        data = json.loads(out)
        best = data.get("best") or {}
        if best.get("model"):
            return True, f"实时检测: {best['model']} (score={best.get('ability_score', '?')})", ""
        return False, "", f"无可用模型 (total={data.get('total', '?')})"
    except json.JSONDecodeError:
        return False, "", f"输出非 JSON: {out[:200]}"


def test_dispatcher() -> tuple[bool, str, str]:
    """④ Dispatcher 能解析 payload 并尝试执行。
    
    用短 timeout 测试，只验证链路（不跑完整任务）。
    """
    if not DISPATCHER.exists():
        return False, "", f"dispatcher 不存在: {DISPATCHER}"

    # 构建 payload（timeout=5 超短，只验证链路）
    payload = {
        "task_id": "T-TEST",
        "task_title": "",
        "task_description": "",
        "repo": "/tmp",
        "task_card": "/tmp/test.md",
        "task_detail": "",
        "model": "opencode/hy3-free",
        "timeout": 5,
        "steps": [],
        "fail_action": "mark_failed",
    }
    import tempfile
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        json.dump(payload, f, ensure_ascii=False)
        payload_path = f.name

    try:
        rc, out, err = run_cmd(
            [sys.executable, str(DISPATCHER), payload_path],
            timeout=30,
        )
        # 5s 超时是被预期的（因为 opencode 需要 >5s 完成）
        # 只要 dispatcher 不崩溃、输出 JSON 就算通过
        try:
            result = json.loads(out)
            return True, f"dispatcher 返回: exit_code={result.get('exit_code', '?')}, timedout={result.get('timedout', '?')}", ""
        except json.JSONDecodeError:
            return False, "", f"dispatcher 输出非 JSON (rc={rc}): {out[:200]}"
    finally:
        try:
            os.unlink(payload_path)
        except OSError:
            pass


def test_smoke() -> tuple[bool, str, str]:
    """⑤ 快速冒烟 — 用已知可用的免费模型发短指令验证 IDE 能正常回复。"""
    # 先读缓存拿一个可用模型
    cache = Path.home() / ".hermes" / ".opencode-model-rank.json"
    model = None
    if cache.exists():
        try:
            data = json.loads(cache.read_text())
            for r in data.get("results", []):
                if r.get("available"):
                    model = r.get("model")
                    break
        except (json.JSONDecodeError, KeyError):
            pass
    if not model:
        model = "opencode/hy3-free"

    rc, out, err = run_cmd(
        [OPENCODE_CLI, "run", "say ok",
         "--model", model,
         "--format", "json", "--auto", "--dir", "/tmp"],
        timeout=60,
    )
    if rc != 0:
        detail = err[:200] or out[:200] or "(no output)"
        return False, detail, f"rc={rc} model={model}"
    return True, f"IDE 正常运行 (model={model})", ""


def test_heartbeat() -> tuple[bool, str, str]:
    """⑥ dispatch.py 能正常加载（不跑完整派发）。"""
    dispatch_mod = SCRIPTS_DIR / "dispatch.py"
    if not dispatch_mod.exists():
        return False, "", f"dispatch.py 不存在: {dispatch_mod}"
    # 只验证 import + 函数签名，不跑 __main__
    rc, out, err = run_cmd(
        [sys.executable, "-c",
         "import sys; sys.path.insert(0, '.'); "
         "from dispatch import _run_dispatcher, _read_task_detail, _select_best_opencode_model; "
         "print('import OK')"],
        timeout=10,
    )
    if rc == 0 and "import OK" in out:
        return True, "dispatch.py 加载正常, 3 个核心函数可用", ""
    return False, "", f"dispatch.py 加载失败 (rc={rc}): {err[:200]}"


def run_all(only_ids: set[int] | None = None) -> dict:
    """运行所有测试项。"""
    print("=" * 60)
    print(f"  AutoDev IDE 可用性全功能测试")
    print(f"  时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"  opencode: {OPENCODE_CLI}")
    print("=" * 60)

    results = []
    passed = failed = warned = 0

    for cap in CAPABILITIES:
        cap_id = cap["id"]
        if only_ids and cap_id not in only_ids:
            continue
        name = cap["name"]
        print(f"  [{cap_id:02d}/6] {name}... ", end="", flush=True)
        test_fn = globals().get(cap["func"])
        if not test_fn:
            print(f"❌ (缺少测试函数: {cap['func']})")
            results.append({"id": cap_id, "name": name, "status": "error", "detail": "no test function"})
            failed += 1
            continue
        try:
            ok, detail, err = test_fn()
            if ok:
                print(f"✅ {detail[:50]}")
                results.append({"id": cap_id, "name": name, "status": "passed", "detail": detail[:200], "error": ""})
                passed += 1
            else:
                print(f"❌ {detail[:50]}")
                results.append({"id": cap_id, "name": name, "status": "failed", "detail": detail[:200], "error": err[:200]})
                failed += 1
        except Exception as e:
            print(f"💥 {str(e)[:30]}")
            results.append({"id": cap_id, "name": name, "status": "error", "detail": str(e)[:200], "error": ""})
            failed += 1

    print()
    print("=" * 60)
    print(f"  结果: {passed} 通过 / {failed} 失败 / {warned} 警告")
    print("=" * 60)

    report = {
        "timestamp": datetime.now().isoformat(),
        "summary": {"total": len(results), "passed": passed, "failed": failed, "warned": warned},
        "results": results,
    }
    report_path = REPORT_DIR / f"ide-test-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"  报告已保存: {report_path}")
    return report


def main() -> int:
    import argparse
    parser = argparse.ArgumentParser(description="AutoDev IDE 可用性测试")
    parser.add_argument("--json", action="store_true", help="JSON 格式输出")
    parser.add_argument("--only", type=str, help="只测指定项，逗号分隔: 1,3,5")
    args = parser.parse_args()

    only_ids = None
    if args.only:
        only_ids = set(int(x) for x in args.only.split(","))

    report = run_all(only_ids)
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    return 0 if report["summary"]["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())