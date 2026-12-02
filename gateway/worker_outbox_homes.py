"""Shared helper: enumerate every HERMES_HOME that may hold worker-outboxes.

Consumers (boot-settle exclusion, adopt sweep, shutdown checkpoint) must agree on
the same set, or a live detached worker on a named profile is invisible to one
of them. The set is the launch root plus every multiplex-served profile home.
"""

import logging
from pathlib import Path

logger = logging.getLogger(__name__)


def all_worker_homes(config=None):
    """Return list[Path] of homes that may hold worker-outboxes."""
    from hermes_constants import get_hermes_home

    try:
        root = Path(get_hermes_home()).resolve()
    except Exception:
        return []
    homes = [root]
    if config is None:
        try:
            from gateway.config import load_gateway_config

            config = load_gateway_config()
        except ImportError:
            try:
                from hermes_cli.config import load_gateway_config  # type: ignore[no-redef]

                config = load_gateway_config()
            except Exception:
                return homes
        except Exception:
            return homes
    try:
        from gateway.run import _multiplex_profile_homes

        for _, ph in _multiplex_profile_homes(config):
            ph = Path(ph).resolve()
            if ph != root and ph not in homes:
                homes.append(ph)
    except Exception as exc:
        logger.warning("worker_outbox_homes: multiplex profile homes lookup failed: %s", exc)
    return homes


def control_socket_path_for_scope(scope, scope_file_parent):
    """Socket path for a scope: scope.json['control_socket_path'] with outbox fallback."""
    raw = scope.get("control_socket_path") if isinstance(scope, dict) else None
    if isinstance(raw, str) and raw:
        return Path(raw)
    return Path(scope_file_parent) / "control.sock"
