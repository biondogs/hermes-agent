# RX-2b R5-P9 Known-Gap Record (corrected — replaces prior close_fds claim)

## Status: known gap, not fixed in RX-2b. Handed to pilot (t_643c8e96) and RX-3 hardening.

### Prior record was materially false on three counts (review t_1b22d8af B5)

1. **close_fds=True is a no-op** — it restates Python's POSIX default. Base 017213a130
   passes no close_fds, behavior is bit-identical. Grandchildren holding std pipes
   are not affected by close_fds.

2. **Parent-exits shape drops real stdout** (silent corruption of frozen
   remote_exec → {exit,stdout,stderr} contract — review's highest severity):
   `bash -c "echo REAL-OUTPUT; sleep 12 &"` → 3/3 deterministic at ~4.05s:
   exit=0, timed_out=false, stdout="" (empty). Cause: executor's drain threads
   do blocking read(65536) which only returns at EOF (held by bg child); the
   join(2)×2 expiry returns b"".join(chunks) with nothing appended.

3. **Waiting-parent shape delay + orphan**:
   `bash -c "setsid sleep 8 >&1"` at 20s timeout → 8.02s response; at 6s timeout
   → 10.02s response (daemon lifetime up to declared timeout, then +4s join).
   The setsid'd daemon is in its own session (never in _live_pgroups), killpg
   cannot reach it; it survives channel EOF as ppid=1 orphan. Same-pgroup bg
   children of completed execs also survive channel EOF (pgid discarded at
   completion).

### Actual mitigation in this build
- B1 fix removes ghost-reader channel corruption (select-based drain, no orphan threads).
- No new mitigation for R5-P9 pipe-holding in this round; RX-3 should pursue
  process-tree / fd-cutoff (e.g. redirect child std fds via /dev/null or
  pidfd-based reaping, partial-read collection without blocking read).

### Pilot guidance
- Do not rely on stdout of commands that background children inheriting std fds.
- Do not use setsid-daemon patterns via remote_exec; prefer a proper service.
- Treat any exec that backgrounds as potentially leaking an orphan until RX-3.
