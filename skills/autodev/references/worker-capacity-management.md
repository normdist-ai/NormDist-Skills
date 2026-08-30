# Worker Capacity Management in AutoDev

## Overview
AutoDev supports configurable worker capacity, allowing each IDE to handle multiple concurrent tasks based on its capability.

## Configuration

### config.json
Each IDE can specify a `capacity` field (default: 1):

```json
{
  "ide_list": [
    {
      "name": "opencode",
      "path": "/home/tony/.local/bin/opencode",
      "version": "1.18.21",
      "capacity": 2
    },
    {
      "name": "pi-agent",
      "path": "/home/tony/.local/bin/pi",
      "version": "0.84.2",
      "capacity": 1
    },
    {
      "name": "codex",
      "path": "/home/tony/.local/bin/codex",
      "version": "codex-cli 0.145.0",
      "capacity": 1,
      "enabled": false
    }
  ]
}
```

### workers.json
Tracks per-worker state:
- `current_tasks`: list of task IDs currently being processed
- `status`: idle/busy/offline/disabled
- `capacity`: from config.json (not stored in workers.json)

## Core Logic

### Slot Management
A worker has an available slot when: `len(current_tasks) < capacity`

### Dispatch Algorithm (FIFO with Slot Awareness)
1. Scan pending tasks from INDEX.md (FIFO order)
2. Find all workers with available slots
3. Assign tasks to available workers in order:
   - Take first N pending tasks where N = number of available slots
   - Assign each task to a worker with available slot
   - Update worker's current_tasks list
4. If no workers have available slots, wait 30s and retry (don't force dispatch)

### State Transitions
- When a task is claimed: add task ID to worker's `current_tasks`
- When a task completes/fails: remove task ID from worker's `current_tasks`
- Worker status becomes "busy" when `len(current_tasks) > 0`, "idle" when empty

## Implementation Details

### Key Functions in dispatch.py
- `_load_workers()`: Reads capacity from config.json
- `_worker_has_slot(w)`: Returns True if `len(w["current_tasks"]) < w["capacity"]`
- `_worker_pending_count(w)`: Returns `len(w["current_tasks"])`
- `_run_auto_mode()`: Main dispatch loop implementing FIFO slot-aware dispatch

## Verification
The system verifies:
- Workers don't exceed their capacity
- Tasks are processed in FIFO order when workers become available
- No task starvation (every pending task eventually gets processed)