#!/usr/bin/env python3
"""T-1048: 心跳派发状态虚报修复的单元测试。

测试场景：
1. 红灯互锁时，dispatch_pending 应返回 False 并输出拒绝信息
2. 无红灯时，dispatch_pending 应正常启动 execute.py 并返回 True
3. 红灯检查异常时，应放行（避免阻断正常派发）
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

# 添加 scripts 目录到路径
SCRIPTS_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(SCRIPTS_DIR))

# 导入被测模块
import heartbeat_autodev as ha


class TestDispatchPendingRedLock:
    """测试红灯互锁场景下的 dispatch_pending 行为。"""

    def setup_method(self):
        """每个测试前的准备。"""
        self.mock_proj = "test-project"
        self.mock_repo = "/tmp/test-repo"
        self.mock_log_file = Path("/tmp/test-dispatch.log")

    @patch("heartbeat_autodev.subprocess.Popen")
    @patch("heartbeat_autodev.log")
    @patch("heartbeat_autodev.info")
    @patch("heartbeat_autodev.count_pending_tasks")
    def test_red_lock_rejects_dispatch(self, mock_count, mock_info, mock_log, mock_popen):
        """场景1: 红灯互锁时，应返回 False 并输出拒绝信息。"""
        # 模拟红灯状态 - patch monitor.red_locked
        with patch("monitor.red_locked", return_value={
            "ts": "2024-08-28T03:30:00",
            "reason": "测试红灯原因：某些条件不满足"
        }):
            mock_count.return_value = 5  # 有 pending 任务

            result = ha.dispatch_pending(self.mock_proj, self.mock_repo)

            assert result is False, "红灯时应返回 False"
            mock_popen.assert_not_called(), "红灯时应启动 Popen"
            # 检查日志中包含拒绝信息
            log_calls = [str(call) for call in mock_log.call_args_list]
            assert any("红灯互锁拒绝" in call for call in log_calls), "应输出红灯拒绝信息"
            mock_info.assert_called_once()
            info_calls = [str(call) for call in mock_info.call_args_list]
            assert any("红灯互锁拒绝" in call for call in info_calls), "info 也应记录拒绝信息"

    @patch("heartbeat_autodev.subprocess.Popen")
    @patch("heartbeat_autodev.log")
    @patch("heartbeat_autodev.info")
    @patch("heartbeat_autodev.count_pending_tasks")
    def test_no_red_lock_allows_dispatch(self, mock_count, mock_info, mock_log, mock_popen):
        """场景2: 无红灯时，应正常启动 execute.py 并返回 True。"""
        # 模拟无红灯状态
        with patch("monitor.red_locked", return_value=None):
            mock_count.return_value = 3  # 有 pending 任务

            result = ha.dispatch_pending(self.mock_proj, self.mock_repo)

            assert result is True, "无红灯时应返回 True"
            mock_popen.assert_called_once(), "应启动 Popen"
            # 检查调用的命令
            call_args = mock_popen.call_args[0][0]
            assert "execute.py" in str(call_args), "应调用 execute.py"
            assert "--project" in str(call_args), "应传递 project 参数"
            assert self.mock_proj in str(call_args), "应传递正确的项目名"

    @patch("heartbeat_autodev.subprocess.Popen")
    @patch("heartbeat_autodev.log")
    @patch("heartbeat_autodev.info")
    @patch("heartbeat_autodev.count_pending_tasks")
    def test_red_lock_exception_allows_dispatch(self, mock_count, mock_info, mock_log, mock_popen):
        """场景3: 红灯检查异常时，应放行（避免阻断正常派发）。"""
        # 模拟红灯检查异常
        with patch("monitor.red_locked", side_effect=Exception("数据库连接失败")):
            mock_count.return_value = 2  # 有 pending 任务

            result = ha.dispatch_pending(self.mock_proj, self.mock_repo)

            assert result is True, "红灯检查异常时应放行"
            mock_popen.assert_called_once(), "异常时应继续启动 Popen"
            # 检查日志中包含警告信息
            log_calls = [str(call) for call in mock_log.call_args_list]
            assert any("红灯检查异常" in call for call in log_calls), "应输出异常警告"

    @patch("heartbeat_autodev.subprocess.Popen")
    @patch("heartbeat_autodev.log")
    @patch("heartbeat_autodev.info")
    @patch("heartbeat_autodev.count_pending_tasks")
    def test_no_pending_tasks(self, mock_count, mock_info, mock_log, mock_popen):
        """场景4: 无 pending 任务时，应直接返回 False，不检查红灯。"""
        # 模拟无 pending 任务
        mock_count.return_value = 0

        result = ha.dispatch_pending(self.mock_proj, self.mock_repo)

        assert result is False, "无 pending 任务时应返回 False"
        # 检查日志中包含无 pending 任务信息
        log_calls = [str(call) for call in mock_log.call_args_list]
        assert any("无 pending 任务" in call for call in log_calls), "应输出无 pending 任务信息"


class TestDispatchPendingEdgeCases:
    """测试边界情况。"""

    def setup_method(self):
        self.mock_proj = "test-project"
        self.mock_repo = "/tmp/test-repo"

    @patch("heartbeat_autodev.AUTODEV_DIR")
    @patch("heartbeat_autodev.subprocess.Popen")
    @patch("heartbeat_autodev.log")
    @patch("heartbeat_autodev.info")
    @patch("heartbeat_autodev.count_pending_tasks")
    @patch("monitor.red_locked")
    def test_popen_exception_handled(self, mock_red_locked, mock_count, mock_info, mock_log, mock_popen, mock_autodev_dir):
        """场景5: Popen 异常时应返回 False。"""
        mock_red_locked.return_value = None
        mock_count.return_value = 1
        mock_popen.side_effect = Exception("系统错误")

        result = ha.dispatch_pending(self.mock_proj, self.mock_repo)

        assert result is False, "Popen 异常时应返回 False"
        log_calls = [str(call) for call in mock_log.call_args_list]
        assert any("派发异常" in call for call in log_calls), "应输出派发异常信息"


def run_tests():
    """运行所有测试。"""
    import pytest
    pytest.main([__file__, "-v"])


if __name__ == "__main__":
    run_tests()
