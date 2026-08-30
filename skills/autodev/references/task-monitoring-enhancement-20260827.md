# Task Monitoring Enhancement (2026-08-27)

## Background
During session on 2026-08-27, the user raised concern that the monitoring script might be in a "空转" (idle/spinning) state despite having pending tasks in the system. Investigation revealed that while the monitor was functioning correctly for card and process checks, it lacked explicit monitoring of task scheduling health.

## Added Monitoring Checks
Two new checks were added to `assets/monitor-checklist-TASK.md` to explicitly monitor task scheduling:

### CHK-TASK-01 待派发任务存在且无人处理
- **Purpose**: Detect when pending/claimed tasks exist but no dispatch process is running and no tasks are in progress
- **Severity**: P2
- **On Fail**: yellow_remediate (alert only, no automatic remediation)
- **Logic**: 
  - Check for pending/claimed tasks via `read_cards()`
  - Check for running dispatch processes via `pgrep -f "dispatch.py --project"`
  - Check for in-progress tasks
  - Trigger if: has pending tasks AND no dispatch running AND no in-progress tasks

### CHK-TASK-02 待派发任务超时滞留
- **Purpose**: Detect when pending tasks have remained unprocessed beyond a threshold (default 1 hour)
- **Severity**: P2
- **On Fail**: yellow (alert only)
- **Logic**:
  - Scan tasks/ and optimizations/ INDEX.md for pending tasks
  - For each pending task, attempt to extract creation time from:
    - INDEX.md creation time column (for OPT tasks)
    - Task card file's "创建时间" field (for T/RQA tasks)
  - Trigger if: (current_time - creation_time) > 3600 seconds

## Implementation
- New checklist file: `assets/monitor-checklist-TASK.md`
- Updated monitoring logic in `scripts/monitor.py`:
  - Added `check_task_pending_idle()` function
  - Added `check_task_pending_timeout()` function
  - Updated `run_check()` function to handle `task_pending_idle` and `task_pending_timeout` check names
  - Updated checklist loading to automatically detect the new TASK checklist

## Verification
- The monitor script passes syntax check: `python3 -m py_compile scripts/monitor.py`
- Card check executes successfully: `python3 scripts/monitor.py card --project fallback`
- New checks appear in monitor logs as `CHK-TASK-01` and `CHK-TASK-02` entries when conditions are met

## Rationale
These checks provide explicit visibility into task scheduling health, addressing the user's concern that pending tasks might remain unnoticed by the monitoring system. They follow the existing pattern of alert-only (yellow) failures for scheduling issues, allowing human intervention or higher-level automation (like heartbeat-driven dispatch) to resolve the underlying cause.