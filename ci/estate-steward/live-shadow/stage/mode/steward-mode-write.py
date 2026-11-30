#!/usr/bin/env python3
"""steward-mode-write — write the ADR-0023 live-shadow line, or restore the seed,
under the collector's mode lock. One argv, never hand-edited JSON (card
t_e9fd0702, INSTALL-LIVE-SHADOW step 6 / rollback step 1).

    steward-mode-write.py live-shadow --backup-out <file>   # install step
    steward-mode-write.py restore --from <file>             # rollback step
    steward-mode-write.py status                            # read, print, sha256

Why a program and not an editor: the write must land under control/mode.json.lock
— the SAME lock runner_common._ModeLock (the collector's path) holds — so a
concurrent collector demotion can never be overwritten by a lost update. The
install step also backs the current bytes up (under the same lock, so the backup
is the bytes the switch actually held) and refuses to proceed on a malformed
mode file: the operator repairs that by hand, this script never guesses.

* live-shadow writes exactly the ADR-0023 line
  {"mode": "active", "shadow": true, "paused": false, "demoted": null,
   "updated_by": "m1a-live-shadow", "updated_at": "<UTC ISO>"}
  (ADR docs/adr/0023-estate-steward-live-shadow-mode.md: mode=active only gets
  rung-1 calls past the guard's mode gate so they are recorded as would-do
  lines; shadow=true is what keeps every action off.)
* restore writes back the exact bytes of --from (the seed bytes), after parsing
  and validating them, so a rollback returns mode.json byte-identical to the
  pre-install file. It refuses a file that does not parse as a strict contract
  mode line, and refuses anything with shadow=false or mode=active (this script
  goes DOWN the ladder only; going up is `live-shadow`, leaving shadow is the
  operator's separate rung-1 yes and is never this script's job).

State root: $HERMES_KANBAN_HOME/steward/ (contract v2). The runner code it
imports is the installed, reviewed one (no logic of its own about the mode file
beyond what the ADR says). Standard library only.
"""
import argparse
import hashlib
import json
import os
import sys

RUNNER_DIR = os.environ.get("STEWARD_RUNNER_DIR", "/opt/estate-steward/runner")
sys.path.insert(0, RUNNER_DIR)
import runner_common as rc  # noqa: E402

UPDATED_BY = "m1a-live-shadow"
ADR_LINE = {"mode": "active", "shadow": True, "paused": False, "demoted": None,
            "updated_by": UPDATED_BY, "updated_at": None}


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _print_mode(text, label):
    print("%s: sha256=%s" % (label, _sha(text)))
    print(text.rstrip("\n"))


def _backup(raw_bytes, out_path):
    d = os.path.dirname(os.path.abspath(out_path))
    os.makedirs(d, exist_ok=True)
    tmp = out_path + ".tmp-%d" % os.getpid()
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(raw_bytes)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, out_path)
    print("backup: %s (%d bytes, sha256=%s)"
          % (out_path, len(raw_bytes), hashlib.sha256(raw_bytes).hexdigest()))


def cmd_live_shadow(paths, args):
    with rc._ModeLock(paths):
        try:
            raw_bytes = open(paths.mode, "rb").read()
        except OSError as exc:
            raise SystemExit("mode file unreadable (%s); the collector owns that "
                             "file — repair it before installing, this script "
                             "will not guess a new one" % exc)
        try:
            rc.validate_mode(json.loads(raw_bytes.decode()))
        except (ValueError, UnicodeDecodeError) as exc:
            raise SystemExit("mode file is not a strict contract line (%s); "
                             "refusing to overwrite it" % exc)
        _backup(raw_bytes, args.backup_out)
        line = dict(ADR_LINE)
        line["updated_at"] = rc.now_iso()
        rc.validate_mode(line)
        rc.atomic_write(paths.mode, json.dumps(line) + "\n")
        print("wrote the ADR-0023 live-shadow line (updated_by=%s) under %s"
              % (UPDATED_BY, paths.mode_lock))
        _print_mode(open(paths.mode).read(), "now")


def cmd_restore(paths, args):
    raw_bytes = open(args.from_path, "rb").read()
    text = raw_bytes.decode()
    raw = json.loads(text)                      # refuses a file that does not parse
    rc.validate_mode(raw)
    if raw.get("shadow") is not True or raw.get("mode") == "active":
        raise SystemExit("refusing to restore: %s is not a shadow-on line; this "
                         "script goes down the ladder only" % args.from_path)
    with rc._ModeLock(paths):
        rc.atomic_write(paths.mode, text)       # byte-exact text under the lock
        back = open(paths.mode, "rb").read()
    if back != raw_bytes:
        raise SystemExit("restore did NOT land byte-exact (%d vs %d bytes)"
                         % (len(back), len(raw_bytes)))
    print("restored the seed line byte-exact under %s" % paths.mode_lock)
    _print_mode(text, "now")


def cmd_status(paths, args):
    _print_mode(open(paths.mode).read(), paths.mode)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="steward-mode-write",
                                 description="write the ADR-0023 live-shadow mode "
                                 "line, or restore the seed, under the mode lock")
    ap.add_argument("command", choices=("live-shadow", "restore", "status"))
    ap.add_argument("--backup-out", help="live-shadow: where to keep the previous bytes")
    ap.add_argument("--from", dest="from_path", help="restore: file holding the seed bytes")
    args = ap.parse_args(argv)
    if args.command == "live-shadow" and not args.backup_out:
        ap.error("live-shadow needs --backup-out (the undo line is 'restore --from <that file>')")
    if args.command == "restore" and not args.from_path:
        ap.error("restore needs --from <backup file>")
    paths = rc.Paths()
    {"live-shadow": cmd_live_shadow, "restore": cmd_restore,
     "status": cmd_status}[args.command](paths, args)


if __name__ == "__main__":
    main()
