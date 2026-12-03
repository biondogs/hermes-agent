"""The collector's checks. Each one is a plain function ``run(ctx) -> result`` and is
run by the collector in a process of its own, with a time limit, so that one check
failing or hanging never stops the others.

``result`` is a dict: ``events`` (list, written to control/events.jsonl by the
parent), ``notes`` (list of short strings for the status file) and optionally
``problem`` (a string: the check ran but something it is responsible for failed).
``ctx.state`` is the check's own small state; it is saved only when the check
returns normally.
"""


class Ctx:
    def __init__(self, paths, cfg, now, state=None):
        self.paths = paths
        self.cfg = cfg
        self.now = float(now)
        self.state = state if state is not None else {}


def registry():
    from . import board_checks, control_checks, source_checks, stall_checks
    return {
        # the eight wake events of design 3.5
        "card-idle": board_checks.card_idle,
        "new-block": board_checks.new_block,
        "job-failed": source_checks.job_failed,
        "recurring-misfire": board_checks.recurring_misfire,
        "alert": source_checks.alert,
        "drift": source_checks.drift,
        "gateway-restart": source_checks.gateway_restart,
        "watchlist": source_checks.watchlist,
        "hourly": source_checks.hourly,
        # control state the design gives to the collector
        "veto-release": board_checks.veto_release,
        "decisions-copy": board_checks.decisions_copy,
        "demotion": control_checks.demotion,
        "scorecard": control_checks.scorecard,
        "card-stall": stall_checks.card_stall,
    }
