#!/usr/bin/env python3
"""Estate-steward collector (design 3.5 to 3.7; card t_29569475).

A plain program with no AI in it. An operating-system timer runs it every minute.
It reads the estate (board databases read-only, job records, alerts, drift
checkers, the gateway's boot identity, the watchlist), writes wake events and
control state under ``$HERMES_KANBAN_HOME/steward/``, and holds the logic for
idle, veto-window release and automatic demotion.

  collector.py                     one run: every due check, each in its own process
  collector.py --loop 5            the same, every minute for 5 minutes (no systemd: tests)
  collector.py --only a,b          one run of the named checks only
  collector.py --check NAME        run one check and print its result (used by the run)
  collector.py list                the checks
  collector.py status              the last run's status file
  collector.py direct-mode on|off|status [--reason TEXT]
                                   steward down: send events to the phone, do not queue

It never writes ``steward/out/``, never writes a board database (board changes go
through the kanban command line) and never adds a card comment.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from steward_collector import common, runner  # noqa: E402
from steward_collector.checks import registry  # noqa: E402


def main(argv=None):
    # DB wall law (t_9a198935): the collector opens every board DB read-only,
    # but a WAL-mode read still creates -wal/-shm owned by the OPENER; at
    # umask 022 those files strand the board against the primary user
    # (incident 2026-11-28 14:12). 002 + the setgid dirs (db-share-recipe.sh)
    # keep every such file group-writable for the estate group.
    os.umask(0o002)
    ap = argparse.ArgumentParser(description="estate-steward collector (no AI)")
    ap.add_argument("command", nargs="?", default="run", choices=["run", "list", "status", "direct-mode"])
    ap.add_argument("arg", nargs="?")
    ap.add_argument("--check", help="run one check and print its result as JSON")
    ap.add_argument("--only", help="comma-separated checks to run now")
    ap.add_argument("--reason", default="")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--loop", type=float, metavar="MINUTES",
                    help="run every minute for MINUTES instead of once (no systemd: the timer is the production driver)")
    args = ap.parse_args(argv)

    if args.check:
        return runner.run_check_child(args.check)
    if args.command == "list":
        print("\n".join(registry()))
        return 0
    paths = common.Paths()
    if args.command == "status":
        print(json.dumps(common.read_json(paths.status, {}), indent=1, sort_keys=True))
        return 0
    if args.command == "direct-mode":
        if args.arg in ("on", "off"):
            runner.set_direct_mode(paths, args.arg == "on", args.reason)
        elif args.arg not in (None, "status"):
            ap.error("direct-mode takes on, off or status")
        print(json.dumps({"direct_mode": runner.direct_mode(paths),
                          "flag": common.read_json(paths.direct_flag)}, sort_keys=True))
        return 0
    only = [n.strip() for n in args.only.split(",") if n.strip()] if args.only else None
    if only:
        unknown = [n for n in only if n not in registry()]
        if unknown:
            ap.error("unknown check(s): %s" % ", ".join(unknown))
    script = os.path.abspath(__file__)
    if args.loop:
        runner.run_loop(script, args.loop)
        return 0
    status = runner.run_once(script, only)
    if not args.quiet:
        if status.get("skipped"):
            print("collector: skipped: %s" % status["skipped"])
        else:
            print("collector %s: ran %d checks in %ss, %d events%s%s" % (
                status["at"], len(status["checks_run"]), status["duration_s"], status["events_written"],
                ", direct mode" if status["direct_mode"] else "",
                ", FAILING: %s" % ", ".join(
                    "%s (%s)" % (n, status["checks"][n]["status"]) for n in status["failing"])
                if status["failing"] else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
