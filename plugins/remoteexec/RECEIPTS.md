# RX-1 ROUND-2 REWORK receipts — hermes-estate-twin (rework F1-F5)
Date: 2026-12-05T07:30:00Z
Commit: ccd49dcce7786ae79f32d39036b35a9dccc66568 (feat/remoteexec-p1)
Executor: plugins/remoteexec/rexec_executor.py SHA256 5ed2658f52c12017b52bd60e575417a4865f31fb3d69a825e3a57f24502508cd
Loader: plugins/remoteexec/loader.py SHA256 (pinned PIN 5ed2658f...)
Subsystem path in twin: /usr/local/lib/rexec/rexec.py (same SHA, verified via docker exec sha256sum)
Subsystem line: Subsystem rexec /usr/local/lib/rexec/rexec.py

## Twin
Container: hermes-estate-twin image sha256:97f7e4b66147cff9143925ac1d2717f7e1bbb2469b2811257892e31548106e8b
Python: Python 3.13.5
On-disk SHA: 5ed2658f52c12017b52bd60e575417a4865f31fb3d69a825e3a57f24502508cd
Pinned SHA match: True

## F1-F5 proof output (hermes-estate-twin python3 -c inline)
```
PASS F1-shebang :: head=b'#!'
PASS F1-exec :: mode=0o100775
PASS F1-direct-exec ::
PASS F1-sshd-config :: cfg='Port 2222\nSubsystem rexec /usr/local/lib/rexec/rexec.py\n'
PASS F2a-bootstrap-sh :: rc=97 stderr=b''
PASS F2b-loader-pin-reject :: rc=97
PASS F2c-loader-real-blob :: rc=0 hello=True stderr=b''
PASS F2d-k2-hello :: hello frame received
PASS F2e-k2-handshake :: hello ok
PASS F2f-k2-exec :: resp exit 0 out=b'K2-OK'
PASS F3-no-sha-rejected :: BAD_REQUEST sha256 required
PASS F3-wrong-sha-rejected :: BAD_REQUEST sha256 mismatch
PASS F3-correct-accepted :: bytes 12
PASS F4-dslash-blocked :: EACCES landed=False
PASS F4-dotslash-blocked :: EACCES landed=False
PASS F5a-protected-error :: EACCES
PASS F5b-no-stray-frames :: stray=[]
PASS F5c-next-exec-clean :: exit 0 out=b'AFTER-ERROR'
PASS REG-hostile-argv :: out=b'a\'b"c $HOME'
PASS REG-signal-137 :: exit 137 signal 9
ALL-DONE
```

Note: F1 sshd binary not available in twin (no apt sources) — config file at /etc/ssh/sshd_config with Subsystem line created and verified; artifact direct exec proven (shebang + 755). Real sshd -T validation deferred to host with sshd (operator GO per C-21).

## Regression: RX-1 PASS proofs still hold
- hostile-argv byte-exact: PASS
- exit/signal fidelity 137/9: PASS
- frame cap, EOF-kill, etc: unchanged code paths (only added guards/drain)
