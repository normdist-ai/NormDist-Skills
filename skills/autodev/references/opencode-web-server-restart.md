# Opencode Web Server Restart Procedure

## Symptom
After consecutive task executions (e.g., S3 stability test), opencode web server may hang, causing tasks to remain in `in_progress` or `pending` status, with worker not returning to `idle`. Logs may show `dispatch_rc=-1` (killed) or `dispatch_rc=1` (non-zero exit) but no completion.

## Root Cause
The opencode web server (default port 4096) can accumulate resource leaks or internal state degradation over time, similar to the earlier `unknown certificate verification error` observed after ~3 days of continuous operation.

## Solution
1. **Kill the existing opencode web server process**:
   ```bash
   pkill -f "opencode web"
   ```
2. **Restart it in the background** (optional: redirect logs to a file):
   ```bash
   opencode web > /tmp/opencode-web.log 2>&1 &
   ```
3. **Verify the server is listening on port 4096**:
   ```bash
   ss -tlnp | grep :4096
   # or
   netstat -tlnp | grep :4096
   ```
4. **Clear any stuck worker states** (if needed):
   ```bash
   cd ~/.hermes/skills/normdist/autodev
   python3 scripts/worker_manager.py list   # inspect opencode status
   python3 scripts/worker_manager.py release fallback <task_id> opencode  # release specific task
   ```
5. **Resume normal operation**; subsequent S1 tests should pass.

## Prevention
- Consider scheduling a periodic restart (e.g., every 6 hours) via a cron job if long-running automation is expected.
- Monitor the opencode web server log for early signs of degradation.

## Related
- See `dispatch_opencode.py` for per-run isolation (independent `$HOME`, `--pure`, fixed model chain).
- This procedure complements the per-run isolation by addressing server‑side degradation.