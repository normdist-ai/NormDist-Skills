#!/bin/bash
# autodev-monitor-keeper.sh — monitor daemon 兜底守护
# 每 2 分钟检查一次 monitor daemon，死了就 ensure 拉起（幂等）。
# 这是三层相互拉起的第三层：execute.py 入口拉 / 心跳拉 / 本脚本兜底拉。
cd /home/tony/.hermes/skills/normdist/autodev/scripts
while true; do
    /usr/bin/python3 monitor.py ensure --project fallback >/dev/null 2>&1
    sleep 120
done
