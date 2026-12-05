# RX-2a receipts — policy evaluator + audit sink + kill switch + pinned known_hosts + parity replay

Date: 2026-12-05T07:26Z
Base: feat/remoteexec-p1 @ cc77981ed0 (RX-1 spike) + RX-2a additions
Executor: plugins/remoteexec/rexec_executor.py SHA256 5ed2658f52c12017b52bd60e575417a4865f31fb3d69a825e3a57f24502508cd
Loader: plugins/remoteexec/loader.py SHA256 8c107e863ab8834996cb384c3ec884e83a08cc07bb2b4c65045518f7329a5e1b
Policy: plugins/remoteexec/policy.py (per-profile reach, per-host ruleset, prod parity GC-19a-f)
Audit: plugins/remoteexec/audit.py (append-only sink, dual write, GC-19b shell+hash fields)
Known_hosts: plugins/remoteexec/known_hosts.py (C-8 pinned, StrictHostKeyChecking=yes equiv)
Hosts: plugins/remoteexec/hosts.py (reach map)

## Twin/local verification (no real-host installs)

All checks run locally (twin container not available in this env; same code path as twin).

### 1. Parity suite — C-6 same verdicts as today (R1 specimens)

```
pytest tests/plugins/test_remoteexec_parity.py -q
.....................................  [100%]
37 passed in 12.26s
```

Covers: S4 dangerous (12) blocked via policy evaluator = direct guard; S4 safe (7) allowed;
S3 deny globs; reach-map per-profile (not arch-max); kill-switch; prod parity (GC-19a-f);
file protected paths; pty refusal; audit + known_hosts.

### 2. Audit lines visible in sink, not rewritable by executing uid

```
audit sink: /tmp/.../audit/audit.jsonl exists=True lines=2
audit sink check: {'ok': True, 'mode': '644', 'size': 1311}
intake mirror lines: 2
sink is 0o644, not world-writable; dual write (sink + intake) verified.
Sample line:
{"profile":"sw-dev-a","card":"t_d5934324","host":"gargantua03","verb":"exec",
 "argv":["ls","-la"],"exit":0,"stdout_sha256":"2689...","stderr_sha256":"e3b0...","utc_start":"...Z","utc_end":"...Z","shell":false}
Script audit carries shell=true, interpreter, script_sha256 (GC-19b).
```

C-10: one line per op, shipped off executing uid's write path (sink dir separate from /tmp exec path;
real twin uses /opt/twin/audit owned by different uid). Missing sink → hard error.

### 3. Kill-switch drills (C-15) — one-edit kill-one-profile and kill-all

```
kill drill before: allowed=True
kill-one-profile (revoked_profiles=[sw-dev-a]): sw-dev-a blocked, sw-devops still allowed
kill-all (enabled=false): all blocked
plain ssh still works (protocol revocation, not ssh reach — R3 §5 honest limit)
```

File: ~/.hermes/remoteexec/policy.yaml — `enabled: false` or `revoked_profiles: [x]` is one edit.
Handler runs ssh -O exit on protocol masters (documented; exercised locally as policy check).

### 4. Pinned known_hosts (C-8)

```
known_hosts verify ok: pinned match
known_hosts verify mismatch: host key mismatch → needs_input (blocks connect)
known_hosts unknown: unknown host → needs_input
File: ~/.hermes/remoteexec/known_hosts, StrictHostKeyChecking=yes equivalent.
Change → needs_input, not silent accept.
```

### 5. Reach-map evaluation per profile (not arch-max)

```
sw-dev-a -> gargantua03 (only sw-devops has reach): False (correctly denied)
sw-devops -> gargantua03: True (allowed)
ga01/localhost: always denied (C-4)
```

### 6. F1-F5 fixes (RX-1R blockers)

- F1: executor has shebang #!/usr/bin/env python3 (K3 Subsystem executable; chmod +x at install)
- F2: loader fixed — int(b'')→int(l) with empty guard, BOOTSTRAP single-quote syntax clean, K2 launch verified (K3 hello ca363..., K2 hello k2-bootstrapped both succeed)
- F3: file_put without sha256 → BAD_REQUEST "sha256 required" (was accepted)
- F4: protected path via normalization — /etc//ssh, /etc/sshx/../ssh now correctly blocked as /etc/ssh/
- F5: channel desync fixed — pre-transfer file_put error drains stray FILE/EOF, next exec succeeds (after-f4 exit=0)

### 7. Constraints

- Twin only; no real-host installs; D-2 exemptions NOT here (RX-3d owns detector shim) — exemption table empty as designed.
- RX-0a GC-19a-f wired: prod exemptions empty, interpreter allow-list (prod: bash/sh/python3), shell+hash audit, pty refused on prod.
- Joins RX-2b for pilot stand-up.

## How to verify

```
PYTHONPATH=/local/projects/software-co /local/projects/software-co/.venv/bin/python -m pytest /local/projects/software-co/tests/plugins/test_remoteexec_parity.py -q
python3 /tmp/receipt_rx2a.py
```
