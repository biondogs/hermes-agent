#!/usr/bin/env python3
"""Stop the gateway daemon(s) of one Hermes home. Run it AS THE ACCOUNT THAT OWNS the daemon: the twin's root has no
CAP_SYS_PTRACE, so it cannot read another account's /proc/<pid>/environ.   killdaemons.py <hermes home> [list]
Card t_c2870d63 (QA). Standard library only."""
import os
import signal
import sys
import time

home = sys.argv[1]
list_only = len(sys.argv) > 2 and sys.argv[2] == "list"
found = []
for pid in filter(str.isdigit, os.listdir("/proc")):
    if int(pid) == os.getpid():
        continue
    try:
        env = open("/proc/%s/environ" % pid, "rb").read().split(b"\0")
        cmd = open("/proc/%s/cmdline" % pid, "rb").read().replace(b"\0", b" ").decode(errors="replace")
    except OSError:
        continue
    if ("HERMES_HOME=%s" % home).encode() in env and "hermes_cli.main" in cmd:
        found.append((int(pid), cmd.strip()[:110]))
if list_only:
    for pid, cmd in found:
        print(pid, cmd)
    sys.exit(0)
for pid, _c in found:
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
time.sleep(2)
for pid, _c in found:
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass
print("stopped %d process(es) of %s" % (len(found), home))
