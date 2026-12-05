"""Loader + pin generation. Loader is the fixed bootstrap string per §5.2/6.2.

The loader is charset-restricted to [A-Za-z0-9 ._,:;=()'[]+-] (no " $ \\ ` !).
It reads "<decimal length>\\n<executor bytes>" from stdin, checks sha256 == PIN,
then execs the blob. K3 (Subsystem) does not use the loader — it execs the
executor file directly — but the pin is still the same hash.

This file generates the loader constant; never hand-edit the constant.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

EXECUTOR_SHA256 = "5ed2658f52c12017b52bd60e575417a4865f31fb3d69a825e3a57f24502508cd"

try:
    _EXECUTOR_PATH = Path(__file__).with_name("rexec_executor.py")
    if _EXECUTOR_PATH.exists():
        _cs = hashlib.sha256(_EXECUTOR_PATH.read_bytes()).hexdigest()
        if not EXECUTOR_SHA256:
            EXECUTOR_SHA256 = _cs
except Exception:
    pass

# Restricted charset: [A-Za-z0-9 ._,:;=()'[]+-] — no " $ \\ ` ! & | < > * ^ % { }
# Use readline() to avoid char-by-char loop that needs mutable state across exec.
LOADER = (
    "import hashlib,sys;"
    "l=sys.stdin.buffer.readline().strip();"
    "n=int(l) if l else 0;"
    "b=sys.stdin.buffer.read(n);"
    "h=hashlib.sha256(b).hexdigest();"
    "p='" + EXECUTOR_SHA256 + "';"
    "sys.exit(97) if h not in [p] else None;"
    "exec(compile(b,'rexec','exec'))"
)

BOOTSTRAP = f'python3 -I -S -c "{LOADER}"'
SUBSYSTEM_LINE = "Subsystem rexec /usr/local/lib/rexec/rexec.py"
ALLOWED = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789 ._,:;=()'[]+-")

def validate_charset() -> bool:
    # Shell-dangerous chars that must not appear
    forbidden = set('" $\\`&|<>*^%!')
    bad = [c for c in LOADER if c in forbidden]
    return len(bad) == 0

def executor_path() -> Path:
    return Path(__file__).with_name("rexec_executor.py")

def current_pin() -> str:
    return hashlib.sha256(executor_path().read_bytes()).hexdigest()
