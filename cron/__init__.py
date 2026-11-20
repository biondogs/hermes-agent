"""Cron job scheduling for Hermes Agent: scheduled tasks (cron expressions, intervals, one-shot),
self-scheduled reminders, isolated sessions. The gateway daemon (``hermes gateway [install]``) ticks
the scheduler every 60 seconds; a file lock prevents duplicate execution across processes.
"""

# The restart-safe external worker runs as ``-m cron.scheduler``, which executes this package
# first: boot PM dependencies before ``cron.jobs`` reaches a third-party import. A no-op
# unless ``_launch_external_cron_worker`` marked this process. See cron/worker_bootstrap.py.
from cron.worker_bootstrap import worker_bootstrap as _boot_external_worker

_boot_external_worker()

from cron.jobs import (
    create_job,
    get_job,
    list_jobs,
    remove_job,
    update_job,
    pause_job,
    resume_job,
    trigger_job,
    rearm_oneshot,
    JOBS_FILE,
)
import os as _os
import sys as _sys
# Avoid double-import of cron.scheduler when executed as `python -m cron.scheduler`:
# cron/__init__.py runs first (package init), and importing cron.scheduler here would
# preload it as `cron.scheduler` before runpy tries to exec it as __main__, triggering
# RuntimeWarning and leaving two copies in sys.modules (interpreter-state race that
# correlates with SIGBUS under concurrent boot pressure).
if _os.environ.get("_HERMES_CRON_WORKER_BOOT") or "cron.scheduler" in _sys.argv:
    tick = None  # lazy: external worker never uses tick; gateway imports cron.tick via direct import
else:
    from cron.scheduler import tick

__all__ = [
    "JOBS_FILE",
    "create_job",
    "get_job",
    "list_jobs",
    "pause_job",
    "rearm_oneshot",
    "remove_job",
    "resume_job",
    "tick",
    "trigger_job",
    "update_job",
]
