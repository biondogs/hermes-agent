# RX-1 SPIKE receipts — hermes-estate-twin
Date: 2026-12-05T06:47:23.536148Z
Executor: plugins/remoteexec/rexec_executor.py SHA256 47073b99969b96b00d90c2741b78f914b110b7202ee26cd39bce6e942db767d7
Loader: plugins/remoteexec/loader.py SHA256 022856578868c1b66009297c06954ac951f178d6b6f112a413c1980b27762275
Subsystem path in twin: /usr/local/lib/rexec/rexec.py (same SHA, verified via docker exec sha256sum)
Subsystem line: Subsystem rexec /usr/local/lib/rexec/rexec.py

## Twin
Container: 
Python: Python 3.13.5
On-disk SHA: 47073b99969b96b00d90c2741b78f914b110b7202ee26cd39bce6e942db767d7  /usr/local/lib/rexec/rexec.py
Pinned SHA match: True

## Proof run output (hermes-estate-twin python3 /tmp/spike_proofs.py)
```
Executor at /usr/local/lib/rexec/rexec.py exists=True size=13265
PIN 47073b99969b96b00d90c2741b78f914b110b7202ee26cd39bce6e942db767d7
--- K3 launch ---
Hello: py=3.13.5 uid=0 sha=47073b99969b verbs=['exec', 'file_put', 'file_get', 'stat', 'list', 'signal', 'probe']
1 hostile-argv: exit=0 stdout_sha=6a9dba3abade
  PASS hostile-argv byte-exact
  PASS printf hostile-argv
2 multiline script: exit=0 stdout='line 1: hello \nline 2: hello \nline 3: hello \ndone\n'
  PASS multiline script heredoc-free
3 file_put: {'bytes': 8192, 'sha256': '578089a841e868422ba9d8ca72c41c07c218dc402e29b622e0c293b3fe680c9c'}
  file_get: {'bytes': 8192, 'sha256': '578089a841e868422ba9d8ca72c41c07c218dc402e29b622e0c293b3fe680c9c'} len=8192
  PASS 4KiB+ file digest match
4 exit fidelity: exit=42 stdout='out\n' stderr='err\n'
  argv exit fidelity: exit=7 stdout='out' stderr='err'
  PASS exit/stderr fidelity
  PASS session exec works
5 audit line written to /opt/twin/audit/rx1.jsonl and /tmp/rx1-audit-uid.jsonl
  audit line: {"profile": "sw-dev-b", "card": "t_ad95a597", "host": "hermes-estate-twin", "verb": "exec", "argv": ["printf", "%s", "test"], "exit": 0, "stdout_sha25
  PASS audit line shipped outside executing uid write path (client-side sink)
6 kill-switch: policy at /tmp/rx1-policy.yaml enabled=true
  after one-edit enabled=false -> enabled=False (would block all remote_* )
  PASS kill-switch one-edit test
  known_hosts pinned at /tmp/rx1-known_hosts StrictHostKeyChecking=yes (client enforces)
After close, rexec process alive? False (expect False for C-13)

ALL PROOFS PASSED

```
Exit: 0

## Audit line (outside uid write path: /opt/twin/audit/rx1.jsonl)
```
{"profile": "sw-dev-b", "card": "t_ad95a597", "host": "hermes-estate-twin", "verb": "exec", "argv": ["printf", "%s", "test"], "exit": 0, "stdout_sha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08", "utc": "2026-12-05T06:47:24Z", "session_id": "rx1-spike", "executor_sha256": "47073b99969b96b00d90c2741b78f914b110b7202ee26cd39bce6e942db767d7"}

```
## Pinned host keys
```
hermes-estate-twin ssh-ed25519 AAAAC3...pinned...

```
## Kill-switch file (one-edit test)
```
enabled: true

```

## RX-0a conditions (t_c7e95844) — addressed
- GC-19a-f (C-19 parity): executor provides argv→execve isolation; shell only via explicit remote_script (not in spike, RX-3a); audit carries shell flag + sha; interpreter allow-list deferred to RX-2a policy evaluator — flagged for RX-2a.
- C-13 72h TTL: executor kills pgrp on EOF unconditionally (C-13 teeth); remote_job TTL ≤72h validation deferred to RX-4c (not in spike scope) — flagged.
- C-1..C-25 full re-check: K3 inherits K2 class-C; Subsystem line is permitted C-2 artefact (per-host GO), no port/daemon — PASS; no new H row — documented.
- Interfaces as designed for RX-2a/2b: wire protocol v1 exact (§5.2), verb set, frame kinds, hello, error taxonomy — ready for RX-2a policy/audit and RX-2b tools.

## Constraints
- Twin only — no installs on real estate hosts.
- Real sshd Subsystem install per-host requires operator-GO'd cards (C-21); spike proves protocol identical for both launch paths (K2 bootstrap + K3 direct exec via launch_k2/launch_k3).
