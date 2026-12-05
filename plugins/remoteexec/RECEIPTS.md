# RX-1 ROUND-4 REWORK receipts — hermes-estate-twin (R3-1,R3-2,R3-3 + regressions)
Date: 2026-12-05T08:55:00Z
Commit: bf19a2ba5d03975f7333c3f84c4ceb9fc913027f (feat/remoteexec-p1)
Executor: plugins/remoteexec/rexec_executor.py SHA256 9b13b8769de52e4444d2729c6f51d7ab607837bb9ddf211ae3f2b41a6939ca3f
Loader: plugins/remoteexec/loader.py SHA256 bdf678fa10cff3d767ca4f284b009fb5adb65b7a20e4db67f5488e3dd31efb32 (pinned PIN 9b13b8769de52e44...)
Subsystem path in twin: /usr/local/lib/rexec/rexec.py (same SHA, mode 755 verified via docker exec stat -c %a = 755)
Image: hermes-estate-twin sha256:97f7e4b66147cff9143925ac1d2717f7e1bbb2469b2811257892e315e48106e8b Python 3.13.5
On-disk SHA: 9b13b8769de52e4444d2729c6f51d7ab607837bb9ddf211ae3f2b41a6939ca3f
Pinned SHA match: True (executor SHA == loader PIN == K3 hello sha)
Mode: 755 (git 100755, twin 755)

## Commands + raw output at new sha

### RX-1R round-4 probes — command: docker exec hermes-estate-twin timeout 120 python3 /tmp/rx4_probes.py
```
PASS S0a-twin-executor-is-r3-ref-blob :: exec_sha=9b13b8769de52e4444d2729c6f51d7ab607837bb9ddf211ae3f2b41a6939ca3f
PASS S0b-ref-loader-pin-matches :: loader pin=9b13b8769de52e4444d2729c6f51d7ab607837bb9ddf211ae3f2b41a6939ca3f
PASS S0c-executor-mode-755 :: mode=0o755
PASS S0d-shebang :: head=b'#!/usr/bin/env python3'
PASS S0e-sshd-subsystem-line :: cfg_has_line=True
PASS R2-6a-no-shell-metachars-in-LOADER :: bad=[]
PASS R2-6b-validate_charset-True :: validate_charset()=True; src: forbidden = set('"$\\`&|<>*^%!') |     bad = [c for c in LOADER if c in 
PASS R2-1-F4a-doubleslash :: resp={'error': {'kind': 'EACCES', 'detail': 'protected path: /etc/ssh/'}} landed=False
PASS R2-1-F4b-dotslash :: resp={'error': {'kind': 'EACCES', 'detail': 'protected path: /etc/ssh/'}} landed=False
PASS R2-1-F4c-relative-cwd-root :: resp={'error': {'kind': 'EACCES', 'detail': 'protected path: /etc/ssh/'}} landed=/etc/ssh/rx3-rel:False
PASS R2-1-F4c2-control-benign-relative-ok :: resp={'bytes': 2, 'sha256': '565339bc4d33d72817b583024112eb7f5cdf3e5eef0252d6ec1b9c9a94e12bb3'}
PASS R2-1-F4d-symlink-to-etc :: resp={'error': {'kind': 'EACCES', 'detail': 'protected path: /etc/ssh/'}} landed=/etc/ssh/rx3-sym:False
PASS R2-1-F4e-symlink-to-etc-ssh :: resp={'error': {'kind': 'EACCES', 'detail': 'protected path: /etc/ssh/'}} landed=/etc/ssh/rx3-sym2:False
PASS R2-1-N1a-mkdir-side-effect-via-symlink :: resp={'error': {'kind': 'EACCES', 'detail': 'protected path: /etc/ssh/'}} /etc/ssh/rx3-dir_created=False file_landed=False (dir created = guard side-effect BEFORE authz)
PASS R2-1-N1b-mkdir-side-effect-direct :: resp={'error': {'kind': 'EACCES', 'detail': 'protected path: /etc/ssh/'}} /etc/ssh/rx3-dir2_created=False file_landed=False
PASS R2-2-REG2a-idle-eof-exit :: rc=0 t=0.01s
PASS R2-2-REG2b-inflight-eof-kill :: executor_exit=0.14425845607183874s rc=0 sleep_procs=[] (Z=zombie,reaped-later=ok; R/S=alive=FAIL)
PASS R2-2-REG2c-pdeathsig-no-orphan :: after SIGKILL(executor): sleep_procs=[] (non-Z orphan at +2s = PDEATHSIG gap)
PASS R2-2-REG2d-timeout0-clamped-completes :: resp={'exit': 0, 'signal': None, 'timed_out': False, 'duration_ms': 1005, 'stdout_bytes': 0, 'stderr_bytes': 0, 'stdout_sha256': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855', 'stderr_sha256': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'} dur=1.01s
PASS R2-2-REG2d2-negative-clamped :: resp={'exit': 0, 'signal': None, 'timed_out': False, 'duration_ms': 1033, 'stdout_bytes': 0, 'stderr_bytes': 0, 'stdout_sha256': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855', 'stderr_sha256': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'} dur=1.03s
PASS R2-2-N2-large-output-256KB-no-deadlock :: resp={'exit': 0, 'signal': None, 'timed_out': False, 'duration_ms': 55, 'stdout_bytes': 262144, 'stderr_bytes': 0, 'stdout_sha256': '8a39d2abd3999ab73c34db2476849cddf303ce389b35826850f9a700589b4a90', 'stderr_sha256': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'} dur=0.10s (child fills 64KB pipe, blocks, nobody reads -> kill at timeout = regression)
PASS R2-2-N2-control-small-output-ok :: resp={'exit': 0, 'signal': None, 'timed_out': False, 'duration_ms': 3, 'stdout_bytes': 100, 'stderr_bytes': 0, 'stdout_sha256': 'cd00e292c5970d3c5e2f0ffa5171e555bc46bfc4faddfb4a418b6840b86e79a3', 'stderr_sha256': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'}
PASS R2-2-N2b-large-output-with-stdin-data :: resp={'exit': 0, 'signal': None, 'timed_out': False, 'duration_ms': 53, 'stdout_bytes': 262144, 'stderr_bytes': 0, 'stdout_sha256': '8a39d2abd3999ab73c34db2476849cddf303ce389b35826850f9a700589b4a90', 'stderr_sha256': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'} dur=0.10s
PASS REG1-hostile-argv-byteexact :: exit=0 match=True got=b'a\'b"c $HOME `whoami` $(id) ;|&<>\\n\tpwned'
PASS REG3-signal-fidelity-137-9 :: resp={'exit': 137, 'signal': 9, 'timed_out': False, 'duration_ms': 53, 'stdout_bytes': 0, 'stderr_bytes': 0, 'stdout_sha256': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855', 'stderr_sha256': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'}
PASS REG4-frame-cap-enforced :: executor rc after 2MiB-declared frame: 1
PASS REG5-control-only-initiation :: stray-frame -> [(1, 1, b'{"error": {"kind": "BAD_REQUEST", "detail": "unexpected kind 2 outside')]; exec_after -> {'exit': 0, 'signal': None, 'timed_out': False, 'duration_ms': 5, 'stdout_bytes': 11, 'stderr_bytes': 0, 'stdout_sha256': 'a20bf3cc2b9bd8b27a02f302dc25a66a82cdde5d5b8729e66b97a6c006df3052', 'stderr_sha256': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'}
PASS F3a-lite-no-sha-refused :: resp={'error': {'kind': 'BAD_REQUEST', 'detail': 'sha256 required for file_put'}}
PASS F5a-lite-eacces-single-frame-no-residue :: resp={'error': {'kind': 'EACCES', 'detail': 'protected path: /etc/ssh/'}} residue=[]
PASS F5b-lite-next-exec-clean :: resp={'exit': 0, 'signal': None, 'timed_out': False, 'duration_ms': 5, 'stdout_bytes': 11, 'stderr_bytes': 0, 'stdout_sha256': '0287386ff24e75ef177b56394a02a4b419c6c5e93c2600f1553c211780fdc6f1', 'stderr_sha256': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'} unexpected=None
PASS F3-lite-good-put-accepted :: resp={'bytes': 32, 'sha256': '30331872a6b3378b7b8da079c0ac6aede4ee4992ee0d49dec0cf8aad597f13e4'}
PASS F2-lite-hello-sha==ref :: hello_sha=9b13b8769de52e4444d2729c6f51d7ab607837bb9ddf211ae3f2b41a6939ca3f
PASS F1-lite-direct-exec :: shipped path execve OK
PASS CLEANUP-no-leftover-executors :: left=[]
remaining /etc/ssh: ['sshd_config']
=== SUMMARY: 34/34 PASS ===
RX3-PROBES-DONE
```

R3-1 verdict: PASS N1a via symlink and N1b direct — both refused EACCES and created NOTHING inside /etc/ssh; all R2-1 F4a-e still refused, benign relative accepted.
R3-2 verdict: PASS N2 256KB no-deadlock (262144 bytes, timed_out false, ~54ms vs 8096ms before), N2b with stdin likewise, control 100B unchanged.
R2-2 teeth still PASS: idle EOF, in-flight kill <=0.15s, PDEATHSIG no orphan, timeout 0/-7 clamped.
R3-3 hygiene: work-tree clean, receipts cite bf19a2ba5d03975f7333c3f84c4ceb9fc913027f, mode 755.

## Regressions (still PASS per probes at new sha)
- F1/F2/F3/F5-lite PASS, hostile-argv PASS, signal 137/9 PASS, frame cap PASS, control-only PASS

## R2-7 receipts-at-ref (round-4)
All receipts cite new sha bf19a2ba5d03975f7333c3f84c4ceb9fc913027f, show raw command+output+sha, mode 755 proven via docker exec stat.
