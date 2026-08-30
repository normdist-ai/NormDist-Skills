#!/usr/bin/env python3
"""worker_test.py — Worker (IDE) 三层链路测试执行器。

按 references/worker-test-plan.md 执行测试矩阵：
  S1 单点链路: health / dispatcher 冒烟 / hello world 端到端
  S2 并发:     双 IDE 并行 / 重试不串台
  S3 稳定性:   连续 3 轮 / 超时处理

用法:
  python3 worker_test.py --ide opencode --repo /home/tony/projects/fallback          # 全套
  python3 worker_test.py --ide opencode --suite s1                                   # 只跑 S1
  python3 worker_test.py --suite s2 --ide opencode --ide pi-agent                    # S2 需双 IDE
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

SCRIPTS_DIR = Path(__file__).parent
ROOT = SCRIPTS_DIR.parent  # autodev skill root
sys.path.insert(0, str(SCRIPTS_DIR))
import config as cfg  # noqa: E402 — 活跃项目唯一源头
from log import info, warn, error  # noqa: E402

# 测试目标项目：数据源唯一原则，默认活跃项目，可用 --project 定向测试其他项目
TEST_PROJECT = cfg.resolve_project(None)

RESULTS: list[dict] = []


def _sh(cmd: list[str], timeout: int = 60, cwd: str | None = None) -> tuple[int, str]:
    """跑 shell 命令，返回 (rc, output)。"""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired:
        return -1, f"TIMEOUT {timeout}s"


def record(suite: str, name: str, passed: bool, msg: str = "") -> None:
    RESULTS.append({"suite": suite, "test": name, "passed": passed, "msg": msg[:200]})
    mark = "✅" if passed else "❌"
    mark2 = "PASS" if passed else "FAIL"
    print(f"  {mark} [{suite}] {name} — {mark2} {msg[:120]}")


# ─────────────────────────── S1 单点 ───────────────────────────

def s1_health(ide: str) -> bool:
    rc, out = _sh([sys.executable, str(SCRIPTS_DIR / "worker_manager.py"), "health"], timeout=120)
    ok = rc == 0 and ide in out and "✅" in out
    line = next((l for l in out.splitlines() if ide in l), "")
    record("S1", "health", ok, line.strip())
    return ok


def s1_dispatcher_exists(ide: str) -> bool:
    p = SCRIPTS_DIR / "dispatchers" / f"dispatch_{ide}.py"
    ok = p.exists()
    record("S1", "dispatcher_exists", ok, str(p))
    return ok


def s1_dispatcher_smoke(ide: str, tag: str) -> bool:
    """最小 payload 直调 dispatcher（超时 180s，真跑 IDE 但任务极小）。
    task_card 使用真实临时 md 文件，避免 opencode 在 /dev/null 上写文件失败。
    """
    tmp_task = Path(f"/tmp/wt_taskcard_{ide}_{tag}_{int(time.time())}.md")
    tmp_task.write_text("# 冒烟测试\n\n## 任务描述\n回复 OK 即可\n", encoding="utf-8")
    payload = {
        "task_id": f"T-T9{tag}S",
        "task_title": f"{ide} 冒烟测试",
        "repo": str(REPO),
        "task_card": str(tmp_task),
        "model": "",
        "timeout": 90,
        "steps": [{"id": "P", "label": "规划", "enabled": True, "description": "回复 OK 即可"}],
        "fail_action": "mark_failed",
    }
    tmp_payload = Path(f"/tmp/wt_payload_{ide}_{tag}_{int(time.time())}.json")
    tmp_payload.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    rc, out = _sh(
        [sys.executable, str(SCRIPTS_DIR / "dispatchers" / f"dispatch_{ide}.py"), str(tmp_payload)],
        timeout=180,
    )
    tmp_payload.unlink(missing_ok=True)
    tmp_task.unlink(missing_ok=True)
    # 冒烟只验证 dispatcher 能跑通返回 JSON（任务本身可能失败，没关系）
    try:
        parsed = json.loads(out.strip().splitlines()[-1])
        ok = "exit_code" in parsed
        record("S1", "dispatcher_smoke", ok, f"rc={rc} exit_code={parsed.get('exit_code')}")
    except (json.JSONDecodeError, IndexError):
        record("S1", "dispatcher_smoke", False, f"rc={rc} 非 JSON 输出: {out[:150]}")
        ok = False
    return ok


def _new_task(task_id: str, title: str, detail: str, timeout_s: int | None = None) -> None:
    cmd = [sys.executable, str(SCRIPTS_DIR / "sync_index.py"), "add",
           "--project", TEST_PROJECT, "--id", task_id,
           "--title", title, "--detail", detail, "--complexity", "S"]
    rc, out = _sh(cmd, timeout=30)
    if rc != 0:
        warn("worker-test", "S1", f"建任务失败 {task_id}: {out[:100]}")


def _task_status(task_id: str) -> str:
    # 数据源唯一：项目名走 TEST_PROJECT（不再硬编码 fallback）
    idx = Path.home() / ".hermes/.autodev/projects" / TEST_PROJECT / "tasks" / "INDEX.md"
    if not idx.exists():
        return "unknown"
    for ln in idx.read_text(encoding="utf-8").splitlines():
        if ln.startswith(f"| {task_id} "):
            parts = [p.strip() for p in ln.strip("|").split("|")]
            return parts[2] if len(parts) >= 3 else "unknown"
    return "unknown"


def s1_hello_e2e(ide: str, tag: str) -> bool:
    """hello world 端到端：建卡 → 派发 → 验证状态 + 产物。"""
    tid = f"T-T9{tag}"
    target = f"hello_{tag}.py"
    _new_task(tid, f"Hello World 测试（{ide} {tag}）",
              f"在仓库根目录创建 {target}，内容为 print('hello {tag}')，运行验证输出。")
    rc, out = _sh(
        [sys.executable, str(SCRIPTS_DIR / "dispatch.py"),
         "--project", TEST_PROJECT, "--repo", str(REPO),
         "--task-id", tid, "--worker", ide],
        timeout=900,
    )
    status = _task_status(tid)
    file_ok = (REPO / target).exists()
    vrc, vout = _sh(
        [sys.executable, str(SCRIPTS_DIR / "verify.py"),
         "--project", TEST_PROJECT, "--repo", str(REPO), "--task-id", tid],
        timeout=120,
    )
    try:
        verify_passed = json.loads(vout[vout.find("{"):vout.rfind("}") + 1]).get("passed", False)
    except Exception:
        verify_passed = False
    ok = status == "completed" and file_ok and verify_passed
    record("S1", f"hello_e2e_{tag}", ok,
           f"status={status} file={file_ok} verify={verify_passed} dispatch_rc={rc}")
    return ok


# ─────────────────────────── S2 并发 ───────────────────────────

def s2_parallel(ide_a: str, ide_b: str) -> bool:
    """双 IDE 各领 1 任务，同时跑。"""
    tids = ["T-T9PA", "T-T9PB"]
    targets = ["hello_pa.py", "hello_pb.py"]
    for tid, tgt, ide in zip(tids, targets, [ide_a, ide_b]):
        _new_task(tid, f"并行测试（{ide}）",
                  f"在仓库根目录创建 {tgt}，内容为 print(\'{tgt}\')，运行验证输出。")
    # auto 模式：FIFO 扫 pending，双 worker 并行
    rc, out = _sh(
        [sys.executable, str(SCRIPTS_DIR / "dispatch.py"),
         "--project", TEST_PROJECT, "--repo", str(REPO)],
        timeout=1200,
    )
    sa, sb = _task_status(tids[0]), _task_status(tids[1])
    fa, fb = (REPO / targets[0]).exists(), (REPO / targets[1]).exists()
    ok = sa == "completed" and sb == "completed" and fa and fb
    record("S2", "parallel_2ide", ok, f"{tids[0]}={sa}/{fa} {tids[1]}={sb}/{fb}")
    return ok


def s2_retry_isolation(ide: str) -> bool:
    """必失败任务：重试 ≤3 次，最终 failed，worker 回 idle。"""
    tid = "T-T9RT"
    _new_task(tid, "重试隔离测试",
              "在仓库根目录创建 /proc/1/cant_write.py（只读路径，必失败）。")
    rc, out = _sh(
        [sys.executable, str(SCRIPTS_DIR / "dispatch.py"),
         "--project", TEST_PROJECT, "--repo", str(REPO),
         "--task-id", tid, "--worker", ide],
        timeout=1800,
    )
    status = _task_status(tid)
    workers = json.loads((Path.home() / ".hermes/.autodev/workers.json").read_text())
    w = next((x for x in workers["workers"] if x["name"] == ide), {})
    idle_ok = w.get("status") != "busy"
    ok = status == "failed" and idle_ok
    record("S2", "retry_isolation", ok, f"status={status} worker_idle={idle_ok}")
    return ok


# ─────────────────────────── S3 稳定性 ───────────────────────────

def s3_consecutive(ide: str, rounds: int = 3) -> bool:
    """同一 IDE 连续 N 轮 hello world。"""
    all_ok = True
    for i in range(rounds):
        ok = s1_hello_e2e(ide, f"C{i}")
        all_ok = all_ok and ok
    record("S3", f"consecutive_{rounds}r", all_ok)
    return all_ok


def s3_timeout(ide: str) -> bool:
    """超时任务：timeout=5s，IDE 跑不完 → 超时标记且 worker 回 idle。"""
    tid = "T-T9TO"
    _new_task(tid, "超时测试",
              "创建 timeout_probe.py：import time; time.sleep(120); print('done')，并运行它。")
    rc, out = _sh(
        [sys.executable, str(SCRIPTS_DIR / "dispatch.py"),
         "--project", TEST_PROJECT, "--repo", str(REPO),
         "--task-id", tid, "--worker", ide, "--timeout", "5"],
        timeout=600,
    )
    status = _task_status(tid)
    workers = json.loads((Path.home() / ".hermes/.autodev/workers.json").read_text())
    w = next((x for x in workers["workers"] if x["name"] == ide), {})
    idle_ok = w.get("status") != "busy"
    ok = idle_ok and status in ("failed", "pending")  # 挂死 = 失败
    record("S3", "timeout_handling", ok, f"status={status} worker_idle={idle_ok}")
    return ok


# ─────────────────────────── 汇总 ───────────────────────────

def summary() -> int:
    total = len(RESULTS)
    passed = sum(1 for r in RESULTS if r["passed"])
    print("\n" + "=" * 60)
    print(f"结果: {passed}/{total} 通过")
    for r in RESULTS:
        mark = "✅" if r["passed"] else "❌"
        print(f"  {mark} [{r['suite']}] {r['test']}")
    print("=" * 60)
    report = Path(f"/tmp/worker_test_report_{datetime.now():%Y%m%d_%H%M%S}.json")
    report.write_text(json.dumps(RESULTS, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"报告: {report}")
    return 0 if passed == total else 1


def main() -> int:
    global REPO
    ap = argparse.ArgumentParser()
    ap.add_argument("--ide", action="append", required=True, help="IDE 名，可多次")
    ap.add_argument("--repo", default="/home/tony/projects/fallback")
    ap.add_argument("--suite", choices=["s1", "s2", "s3", "all"], default="all")
    args = ap.parse_args()
    REPO = Path(args.repo)

    ides = args.ide
    print(f"Worker 测试 | IDEs={ides} | repo={REPO} | suite={args.suite}")
    print("-" * 60)

    if args.suite in ("s1", "all"):
        print("\n[S1 单点链路]")
        for ide in ides:
            print(f"  --- {ide} ---")
            a = s1_health(ide)
            b = s1_dispatcher_exists(ide)
            c = s1_dispatcher_smoke(ide, f"{ides.index(ide)}S") if b else False
            d = s1_hello_e2e(ide, f"E{ides.index(ide)}") if (a and b and c) else False

    if args.suite in ("s2", "all"):
        print("\n[S2 并发]")
        if len(ides) >= 2:
            s2_parallel(ides[0], ides[1])
        else:
            record("S2", "parallel_2ide", False, "需要 2 个 IDE")
        s2_retry_isolation(ides[0])

    if args.suite in ("s3", "all"):
        print("\n[S3 稳定性]")
        s3_consecutive(ides[0])
        s3_timeout(ides[0])

    return summary()


if __name__ == "__main__":
    sys.exit(main())
