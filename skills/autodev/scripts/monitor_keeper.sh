#!/bin/bash
# autodev-monitor-keeper.sh — monitor daemon 兜底守护
# 每 2 分钟检查一次 monitor daemon，死了就 ensure 拉起（幂等）。
# 这是三层相互拉起的第三层：pipeline 入口拉 / 心跳拉 / 本脚本兜底拉。
#
# 数据源唯一原则（2026-08-31 张老师定调）：
#   不传 --project。daemon 自己读 config.json 的 active_project。
#   旧实现硬编码 --project fallback，导致切换活跃项目后监控仍盯旧项目。
cd /home/tony/.hermes/skills/normdist/autodev/scripts
while true; do
    /usr/bin/python3 monitor.py ensure >/dev/null 2>&1
    sleep 120
done