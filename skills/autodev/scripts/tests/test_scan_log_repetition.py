#!/usr/bin/env python3
"""tests/test_scan_log_repetition.py — 2026-08-30 12:08 红灯误报复盘修复验证。

事故：CHK-LOG-02 判「2类重复」→ 黄灯超节拍(306s>300s) → 红灯停线杀 OPT-031。
根因两层：
  1. 白名单漏项——旧实现只豁免 ("CHK","DAEMON")，未豁免 NOTIFY/MONITOR/ANDON/
     HEARTBEAT/DEPLOY/PLAN/STEP0/ACTION/LOG-ANALYSIS 等控制面环节。哨兵数的是
     monitor 自己每分钟写的「已发送: 【AutoDev】系统监控报告」日志（68+48 次）。
  2. 窗口语义错配——tail=400 是行数不是时间。今天 742 行跨 06:19→12:08 近 6 小时
     (00:34 后有 5.5h 近乎无日志)，400 行横跨近 6 小时，把"6 小时发 6 次简报"
     误判成刷屏。

测试（双向：真刷屏要拦住，例行节拍要放行）：
  1. 控制面环节（NOTIFY 等）同模板刷 100 次 → 不报（白名单生效）
  2. 产线环节（DO/CHECK）真实刷屏 → 报（检测能力未退化）
  3. 同模板 200 次但分散在 3 小时 → 只算时间窗内的（行数窗误判消除）
  4. 边界：20 次判异常、19 次放行
  5. 容错：空日志 / 无时间戳 / 其他项目 → 不报不炸
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS_DIR))

import monitor  # noqa: E402


def _write_log(monkeypatch, lines: list[str]) -> Path:
    """建临时 AUTODEV_DIR/logs/<today>.log，返回日志路径。"""
    tmp = Path(tempfile.mkdtemp())
    (tmp / "logs").mkdir()
    log = tmp / "logs" / (_today() + ".log")
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    monkeypatch.setattr(monitor, "AUTODEV_DIR", tmp)
    return log


def _today() -> str:
    import datetime as dt
    return dt.date.today().strftime("%Y-%m-%d")


def _line(offset_sec: int, phase: str, msg: str,
          level: str = "INFO", proj: str = "fallback") -> str:
    """生成一行标准日志。时间 = 2026-08-30 01:00:00 + offset_sec（单日内单调递增）。"""
    import datetime as dt
    ts = dt.datetime(2026, 8, 30, 1, 0, 0) + dt.timedelta(seconds=offset_sec)
    return f"[{ts.strftime('%Y-%m-%d %H:%M:%S')}] [{level}] [{proj}] [{phase}] {msg}"


# ---- 1. 白名单：控制面例行环节放行 -----------------------------------------

def test_notify_phase_excluded(monkeypatch):
    """监控自己的简报发送日志不算刷屏（本次红灯直接原因）。"""
    lines = [_line(i, "NOTIFY", "已发送: 【AutoDev】系统监控报告 (10行/136字符)")
             for i in range(0, 300, 30)]  # 100 次，间隔 30s
    _write_log(monkeypatch, lines)
    assert monitor.scan_log_repetition("fallback") == []


def test_all_control_plane_phases_excluded(monkeypatch):
    """白名单每个环节都放行，且白名单与实现声明一致。"""
    expected = {"CHK", "DAEMON", "NOTIFY", "MONITOR", "ANDON",
                "HEARTBEAT", "DEPLOY", "PLAN", "STEP0", "ACTION", "LOG-ANALYSIS"}
    assert monitor.EXCLUDED_PHASES == expected
    lines = []
    for ph in sorted(expected):
        for i in range(0, 400, 20):
            lines.append(_line(i, ph, f"{ph} 例行日志 第{i}次"))
    _write_log(monkeypatch, lines)
    assert monitor.scan_log_repetition("fallback") == []


# ---- 2. 真刷屏仍要拦住 ----------------------------------------------------

def test_production_phase_still_detected(monkeypatch):
    """产线环节真实刷屏（2026-08-27 日志风暴那类）必须仍然报警。"""
    lines = [_line(i, "DO", f"OPT-0{i % 9} → in_progress")
             for i in range(0, 400, 5)]  # 80 次，集中在 10 分钟内
    _write_log(monkeypatch, lines)
    hits = monitor.scan_log_repetition("fallback")
    assert len(hits) == 1
    assert hits[0]["phase"] == "DO"
    assert hits[0]["count"] == 80
    assert hits[0]["priority"] == "P2"
    assert "window_span_sec" in hits[0]


def test_original_storm_signature_detected(monkeypatch):
    """原始设计目标案例（08-27 日志风暴）仍能被抓住。"""
    lines = [_line(i, "OPT-017", "任务描述3000字,自动拆为8子步骤")
             for i in range(0, 600, 5)]  # 120 次
    _write_log(monkeypatch, lines)
    hits = monitor.scan_log_repetition("fallback")
    assert any(h["count"] >= 120 for h in hits)


# ---- 3. 时间窗替代行数窗 -------------------------------------------------

def test_spread_out_not_flagged(monkeypatch):
    """同模板 30 次分散在 2.5 小时（每 5 分钟一次）→ 不算刷屏（本次误报根因②）。

    30 行恰好落在旧实现 tail=400 行数窗内 → 旧代码判 30>=20 误报；
    新实现 900s 时间窗只取尾部 15 次 → 放行。
    反例见 test_genuine_spam_at_30s_interval_still_flagged：每 30s 一条是真刷屏。
    """
    lines = [_line(i * 300, "DO", "同一模板") for i in range(30)]  # 每 5min 一次
    _write_log(monkeypatch, lines)
    hits = monitor.scan_log_repetition("fallback")
    assert hits == [], f"2.5 小时分散的 30 次（5min 间隔）被误判刷屏: {hits}"


def test_genuine_spam_at_30s_interval_still_flagged(monkeypatch):
    """每 30s 一条 = 30 次/小时 → 真刷屏，必须仍报警（防止白名单过宽）。"""
    lines = [_line(i, "DO", "同一模板") for i in range(0, 3600, 30)]
    _write_log(monkeypatch, lines)
    hits = monitor.scan_log_repetition("fallback")
    assert len(hits) == 1 and hits[0]["count"] >= 20


def test_tail_is_upper_bound_not_window(monkeypatch):
    """tail 参数是行数上限，不是窗口——窗口由时间决定。"""
    lines = [_line(i, "DO", "同一模板") for i in range(0, 3600, 2)]  # 1800 行/小时
    _write_log(monkeypatch, lines)
    hits = monitor.scan_log_repetition("fallback", tail=400)
    # 400 行 ≈ 13 分钟，若真刷屏则窗内必然远超 20 次
    assert len(hits) == 1 and hits[0]["count"] > 20


# ---- 4. 阈值边界 ---------------------------------------------------------

def test_threshold_boundary(monkeypatch):
    """20 次判异常、19 次放行（阈值语义不变）。"""
    _write_log(monkeypatch, [_line(i, "DO", "x") for i in range(0, 600, 25)])  # 24 次
    assert len(monitor.scan_log_repetition("fallback")) == 1
    _write_log(monkeypatch, [_line(i, "DO", "x") for i in range(0, 560, 25)])  # 23 次
    assert len(monitor.scan_log_repetition("fallback")) == 1
    lines = [_line(i, "DO", "x") for i in range(19)]
    _write_log(monkeypatch, lines)
    assert monitor.scan_log_repetition("fallback") == []


# ---- 5. 容错 ------------------------------------------------------------

def test_other_project_excluded(monkeypatch):
    """非目标项目的日志不计入（跨项目污染防护）。"""
    lines = [_line(i, "DO", "x") for i in range(0, 300, 2)]
    _write_log(monkeypatch, lines)
    assert monitor.scan_log_repetition("other-project") == []


def test_empty_and_malformed_log(monkeypatch):
    """空日志 / 全乱码 / 尾部有效但中间夹乱码 → 返回空，不抛异常。"""
    _write_log(monkeypatch, [])
    assert monitor.scan_log_repetition("fallback") == []
    _write_log(monkeypatch, ["", "   ", "not a log line", "[] [] []", "garbage"])
    assert monitor.scan_log_repetition("fallback") == []
    # 末行有效时间戳、中间夹大量非标准行 → 乱码行被跳过而非炸掉
    _write_log(monkeypatch,
               ["garbage", ""] * 200 + [_line(10, "DO", "只有一条有效行")])
    assert monitor.scan_log_repetition("fallback") == []


def test_mixed_warning_level(monkeypatch):
    """WARNING 级日志同样参与检测（不只抓 INFO）。"""
    lines = [_line(i, "DO", "重试耗尽", level="WARNING") for i in range(0, 300, 2)]
    _write_log(monkeypatch, lines)
    assert len(monitor.scan_log_repetition("fallback")) == 1
