# Task Scheduling Health Monitoring (2026-08-27)

## Overview
This document describes the enhancement to the AutoDev monitoring system to explicitly track task scheduling health, addressing concerns about pending tasks remaining unnoticed.

## New Monitoring Checks

### CHK-TASK-01: Pending Tasks Idle
- **ID**: CHK-TASK-01
- **Severity**: P2
- **On Fail**: yellow_remediate (alert only)
- **Condition**: 
  - There exists at least one task with status "pending" or "claimed"
  - No dispatch process is currently running for the project
  - No tasks are currently in "in_progress" status
- **Purpose**: Detects when work is available but the scheduling system is not processing it
- **Remediation**: This check does not auto-remediate; it relies on the heartbeat-driven dispatch mechanism or manual intervention

### CHK-TASK-02: Pending Task Timeout
- **ID**: CHK-TASK-02
- **Severity**: P2
- **On Fail**: yellow (alert only)
- **Condition**:
  - A pending task has remained in the pending state for longer than the configured timeout (default 1 hour)
  - Creation time is determined from:
    - For OPT tasks: the "创建时间" column in optimizations/INDEX.md
    - For T/RQA tasks: the "创建时间" field in the task card markdown file
- **Purpose**: Identifies tasks that may have been forgotten or stuck in the queue
- **Remediation**: This check does not auto-remediate; it flags the issue for attention

## Implementation Details

### Files Modified
1. **New checklist**: `assets/monitor-checklist-TASK.md`
2. **Monitor logic enhancements** in `scripts/monitor.py`:
   - Added `check_task_pending_idle(project: str) -> bool` function
   - Added `check_task_pending_timeout(project: str) -> bool` function
   - Updated `run_check()` function to handle the new check names
   - The checklist loader automatically detects new `monitor-checklist-*.md` files

### Logic Flow
1. During each monitoring cycle (30 seconds when active, 300 seconds when idle):
   - The daemon loads all available checklists from `assets/monitor-checklist-*.md`
   - For each checklist item, it executes the corresponding check function
   - Results are logged and used to determine system health status
   - P1 failures trigger immediate red alerts; P2 failures trigger yellow alerts
   - Yellow failures with `yellow_remediate` on_fail trigger automatic remediation attempts
   - Repeated failures (3 consecutive cycles) trigger RCA (Root Cause Analysis)

## Verification
- Syntax validation: `python3 -m py_compile scripts/monitor.py` passes
- Functional test: `python3 scripts/monitor.py card --project fallback` executes and returns JSON health report
- The new checks appear in monitor logs when their conditions are met

## Design Rationale
These checks follow the existing monitoring philosophy:
- **Explicit visibility**: Rather than inferring task health from indirect signals, we directly observe scheduling health
- **Alert-only for scheduling**: Scheduling issues are flagged as yellow (warning) rather than red (stop) because they often resolve through the existing heartbeat-driven dispatch mechanism
- **No auto-remediation for scheduling**: To avoid interfering with the intentional pacing of work dispatch, scheduling alerts notify rather than act
- **Consistency with existing patterns**: Uses the same function signatures, logging patterns, and error handling as other monitoring checks

## Operational Impact
- **When healthy**: No additional log output beyond normal monitoring
- **When pending tasks idle**: Logs show `CHK-TASK-01: pending_idle=True` with yellow alert
- **When tasks timeout**: Logs show `CHK-TASK-02: pending_timeout=True` with yellow alert
- **Both conditions can coexist**: Both alerts will appear in the same monitoring cycle if applicable

## Future Considerations
- The timeout threshold (1 hour) is currently hardcoded but could be made configurable via `config.json`
- Additional task health metrics could be added (e.g., average wait time, task age distribution)
- Integration with the existing `scan_log_anomalies` system could provide deeper insights into scheduling failures