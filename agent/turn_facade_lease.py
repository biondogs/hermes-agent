"""Durable cross-process session turn lease for ``TurnFacadeMixin.run_conversation``.

One process at a time may load -> run -> flush a session shared through state.db (Desktop, CLI
resume, gateway, background delivery). ``admit_durable_turn_lease`` acquires the row lease (or
returns the early result the façade must hand back); ``DurableTurnLease`` owns the periodic
refresher, the turn-liveness watchdog wiring, and the lease-loss / stall interrupt plumbing. Both
timers run via the shared scheduler (``agent/periodic_scheduler.py``; timer thread orders,
bodies run on per-handle workers), not per-turn threads.
"""
import logging
import os
import pathlib
import threading
import time
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from agent.agent_init_session import agent_interface
from process_identity import holder_namespace_token

# Same logger name as the origin module so log records / caplog filters are unchanged.
logger = logging.getLogger("run_agent")

# ``tool_reason`` for a lost session turn lease: attributes the stop to the lease, not the user (#112647).
_REASON_LEASE_LOST = "session turn lease lost"

LEASE_TTL_SECONDS = 300.0
LEASE_WAIT_SECONDS = 1800.0
# SessionDB's default write patience: a renewal waits this long for the write lock, never past the authority.
_REFRESH_WRITE_PATIENCE_S = 20.0
# Headroom before expiry for one BEGIN IMMEDIATE blocked in the writer's 1s busy handler, plus jitter.
_REFRESH_EXPIRY_MARGIN_S = 2.0


def _extract_stale_epoch_target(exc):  # type: ignore[no-untyped-def]
    """Extract current_epoch from a stale_epoch refusal.

    Production wire carries it in error_data.current_epoch (message is bare
    ``stale_epoch``); legacy paths baked it into the message text.
    """
    try:
        data = getattr(exc, 'error_data', None)
        if isinstance(data, dict):
            cand = data.get('current_epoch', data.get('detail', ''))
            if isinstance(cand, int):
                return cand
            if isinstance(cand, str):
                import re as _re

                mm = _re.search(r'current_epoch\s*=\s*(\d+)', cand)
                if mm:
                    return int(mm.group(1))
    except Exception:  # health: allow BLE001 -- epoch extraction is best-effort; unparseable detail falls through to text parse
        logger.debug("stale_epoch epoch extraction from error_data failed", exc_info=True)
    try:
        import re as _re

        txt = str(exc) + " " + str(getattr(exc, 'detail', '') or '')
        m = _re.search(r'current_epoch\s*=\s*(\d+)', txt)
        if m:
            return int(m.group(1))
    except Exception:  # health: allow BLE001 -- text fallback is best-effort; unparseable text means no target
        logger.debug("stale_epoch epoch extraction from text failed", exc_info=True)
    return None


def _reconcile_stale_epoch(lease, target_epoch, started):  # type: ignore[no-untyped-def]
    """Adopt gateway current epoch and drain refused journal entry."""
    agent = getattr(lease, 'agent', None)
    store = getattr(agent, '_session_db', None) if agent is not None else None
    if store is None or not hasattr(store, 'adopt'):
        return False
    try:
        store.adopt(int(target_epoch))
    except Exception:  # health: allow BLE001 -- adopt is best-effort; failure falls through
        logger.debug("stale_epoch adopt failed", exc_info=True)
    try:
        if hasattr(store, 'retry_pending'):
            store.retry_pending()
            lease._authority_deadline = started + LEASE_TTL_SECONDS
            logger.info(
                "Session turn lease refresh stale_epoch reconciled to epoch %s: %s",
                target_epoch, lease._current_session_id(),
            )
            return True
    except Exception:  # health: allow BLE001 -- retry_pending is best-effort; failure falls through
        logger.debug("stale_epoch retry_pending failed", exc_info=True)
    logger.warning(
        "Session turn lease refresh stale_epoch -- adopted to epoch %s, retry pending: %s",
        target_epoch, lease._current_session_id(),
    )
    return False


class DurableTurnLease:
    """An admitted session turn lease plus the periodic timers that keep it alive and watch the turn.

    ``stop`` is shared by the refresher and the liveness watchdog; ``turn_active`` gates every
    interrupt so a late refresher miss can never hard-interrupt the NEXT turn. Both are read and
    written only under ``_lock``.
    """

    def __init__(self, agent, db, session_id: str, holder: str, *, expires_at: Optional[float] = None,
                 persistence=None) -> None:
        self.agent = agent
        self.db = db
        self.persistence = persistence  # the owner's interface handle; None when ``db`` is a client store
        self.session_id = session_id  # id at admission; release always targets this row
        self.holder = holder
        # Wall clock, same as the row's expires_at, never later than it: the row's committed expiry at
        # admission, then a timestamp taken BEFORE each successful renewal (the store stamps expiry
        # before its lock wait). Only a successful renewal moves it.
        self._authority_deadline = time.time() + LEASE_TTL_SECONDS if expires_at is None else expires_at
        self.stop = threading.Event()
        self.refresh_interval = float(getattr(agent, "_session_turn_lease_refresh_interval", 60.0))
        # r58: bound consecutive missing-row grace so a genuinely frozen row still dies
        self._consecutive_missing_row_graces = 0
        self._lock = threading.Lock()
        self.turn_active = False
        self.interrupt_message: Optional[str] = None
        self.watchdog = None  # TurnLivenessWatchdog when configured
        self.timer_handles: list = []  # periodic_scheduler handles, cancelled in join_threads

    def _current_session_id(self) -> str:
        return getattr(self.agent, "session_id", None) or self.session_id

    def build_threads(self) -> None:
        """Create (not schedule) the liveness watchdog when configured: lease renewal is NOT
        evidence of progress; a silently stalled turn would renew forever."""
        try:
            from hermes_cli.config import load_config_readonly

            liveness_config = load_config_readonly() or {}
        except Exception:
            liveness_config = {}
        from agent import turn_liveness

        timeout_s, poll_s = turn_liveness.resolve_turn_liveness_settings(liveness_config)
        if timeout_s is not None:
            self.watchdog = turn_liveness.TurnLivenessWatchdog(
                self.agent, session_id=self._current_session_id(), timeout_s=timeout_s,
                poll_s=poll_s, stop_event=self.stop,
                activity_lock=self.agent._liveness_activity_lock(),
                is_turn_active=self.is_turn_active, commit_abort=self.commit_liveness_abort,
                deactivate_turn=self.stop_refresher,
            )

    def start(self) -> None:
        with self._lock:
            self.turn_active = True
        # Stamp the activity clock at turn entry: `_last_activity_ts` persists across turns, so
        # without this the watchdog would measure idle from the PREVIOUS turn and abort a fresh one.
        self.agent._touch_activity("starting new turn")
        from hermes_cli.observability.shared_metrics_process import arm_turn
        arm_turn(self.agent)
        from agent.periodic_scheduler import schedule

        self.timer_handles.append(schedule(self.refresh_tick, self.refresh_interval))
        if self.watchdog is not None:
            self.timer_handles.append(self.watchdog.schedule())

    def stop_refresher(self) -> None:
        """Stop renewal and deactivate the turn. Also the watchdog's deactivate callback: a wedge the
        hard interrupt cannot unwind must not keep the lease alive forever; TTL expiry lets
        stale-turn cleanup reclaim the row."""
        with self._lock:
            self.turn_active = False
            self.stop.set()

    deactivate_after_liveness_abort = stop_refresher

    def join_threads(self, timeout: float = 1.0) -> None:
        """Cancel both timers; ``wait=timeout`` mirrors the old ``thread.join(timeout)`` so an
        in-flight tick finishes before ``clear_interrupt`` runs."""
        for handle in self.timer_handles:
            handle.cancel(wait=timeout)
        # The watchdog holds this lease's bound methods: drop it so the finished turn frees by refcount.
        self.timer_handles, self.watchdog = [], None

    def release(self) -> None:
        """Release the row and drop the agent's holder attrs (only if they still name this lease)."""
        agent = self.agent
        try:
            if self.persistence is not None:
                self.persistence.coordination.release_turn_lease(session_id=self.session_id, holder=self.holder)
            else:
                self.db.release_session_turn_lease(self.session_id, self.holder)
        except Exception:
            logger.error("Failed to release session turn lease: %s", self.session_id, exc_info=True)
        if getattr(agent, "_active_session_turn_lease_holder", None) == self.holder:
            agent._active_session_turn_lease_holder = None
            agent._active_session_turn_lease_ttl_seconds = None

    def is_turn_active(self) -> bool:
        with self._lock:
            return self.turn_active

    def _interrupt_turn(self, message: str) -> None:
        """Lease-loss interrupts fire UNCONDITIONALLY (no generation claim): a lost lease means
        this process no longer owns the session. Only the watchdog's stalls can be spuriously stale."""
        with self._lock:
            if self.stop.is_set() or not self.turn_active:
                return
            self.interrupt_message = message
            try:
                self.agent.interrupt(message, hard_cancel=True, tool_reason=_REASON_LEASE_LOST)
            except Exception:
                self.agent._interrupt_requested = True
                self.agent._interrupt_message = message
                self.agent._tool_interrupt_reason = _REASON_LEASE_LOST

    def commit_liveness_abort(self, snapshot, message: str) -> bool:
        """Commit point for the watchdog's stall observation.

        Revalidates the observed ``(generation, timestamp)`` under the SAME lock ``_touch_activity``
        uses, so a turn that resumed while the stall was logged is never hard-cancelled; the
        revalidated generation is consumed by ``interrupt(require_generation=...)`` with the first
        publication in ONE critical section. If ``interrupt`` raises, the abort declines FAIL-CLOSED.
        Returns False when stale or already winding down."""
        agent = self.agent
        with agent._liveness_activity_lock():
            current_generation = getattr(agent, "_turn_liveness_activity_generation", 0)
            if (current_generation, getattr(agent, "_last_activity_ts", None)) != (
                snapshot.generation, snapshot.activity_ts
            ):
                return False
        with self._lock:
            if self.stop.is_set() or not self.turn_active:
                return False
        try:
            published = agent.interrupt(
                message, hard_cancel=True, tool_reason="turn liveness watchdog",
                require_generation=current_generation,
            )
        except Exception:
            logger.debug("Turn liveness abort interrupt raised; declining the abort", exc_info=True)
            published = False
        if published is False:
            # Claim went stale between revalidation and the hammer: real progress landed.
            return False
        with self._lock:
            self.interrupt_message = message
        return True

    def clear_interrupt(self) -> None:
        """Clear only the interrupt admitted by this lease's refresher/watchdog. Run AFTER join."""
        message = self.interrupt_message
        if not message:
            return
        agent = self.agent
        from tools.interrupt import set_interrupt as _set_interrupt

        with getattr(agent, "_pending_redirect_lock", None) or nullcontext():
            if getattr(agent, "_interrupt_message", None) != message:
                return
            agent._interrupt_requested = False
            agent._interrupt_message = None
            getattr(agent, "_hard_interrupt_requested", threading.Event()).clear()
            agent._interrupt_thread_signal_pending = False
            if agent._execution_thread_id is not None:
                _set_interrupt(False, agent._execution_thread_id)

    def _read_authority_via_db(self, expires_at, did_read, read_contention, had_contention, _is_contended):  # type: ignore[no-untyped-def]
        """One attempt's db-reader leg. Returns (expires_at, did_read, read_contention, had_contention) or (\"__return__\", value) for early return."""
        db = getattr(self, 'db', None)
        reader = getattr(db, 'session_turn_lease_expires_at', None) if db is not None else None
        if callable(reader):
            try:
                expires_at = reader(self._current_session_id(), self.holder)
                did_read = True
            except Exception as exc:  # health: allow BLE001 -- DB re-read is best-effort; contention is retried
                if _is_contended(exc):
                    read_contention = True
                    had_contention = True
                else:
                    logger.debug("lease authority re-read via db reader failed", exc_info=True)
                    return ("__return__", None)
        elif db is not None and hasattr(db, '_read_one'):
            try:
                row = db._read_one("SELECT expires_at FROM session_turn_leases WHERE holder = ?", (self.holder,))
                if row is not None:
                    expires_at = float(row[0] if not hasattr(row, 'keys') else row['expires_at'])
                did_read = True
            except Exception as exc:  # health: allow BLE001 -- DB re-read is best-effort; contention is retried
                if _is_contended(exc):
                    read_contention = True
                    had_contention = True
                else:
                    logger.debug("lease authority re-read via _read_one failed", exc_info=True)
                    return ("__return__", None)
        elif not read_contention:
            self._consecutive_missing_row_graces = 0
            return ("__return__", False)
        return (expires_at, did_read, read_contention, had_contention)

    def _refresh_authority_from_db(self):  # type: ignore[no-untyped-def]  # tri-state: True=extended, False=not-extended, None=unknown(contention)
        """Re-read the committed expiry from the DB; if it is meaningfully later
        than our local deadline (e.g. gateway refreshed it during a second adopt
        inside the starvation window), adopt it. Returns True when the deadline
        was extended, False when the row was read and is not later, None when
        the read itself was lock-contended (unknown — the gateway may have
        extended the row but we could not see it). D10 r54: forced
        double-restart — the completer gateway's boot holds the profile-home
        state.db write lock (authority init + slow serial platform connects)
        across the second adopt's boot-transition window; both the turn's
        UPDATE and this authority re-read can hit StoreContention/SQLITE_BUSY.
        A blind single-attempt read that conflates contention with
        \"not extended\" kills the turn even though the row was extended."""
        # Boot-transition lock holder (N-R51.3): the completer gateway's boot
        # sequence on the canonical profile-home state.db — it writes
        # session_admissions/worker_executions/authority state and then
        # serially connects ~64 platform adapters (~4.3 s each), holding the
        # write lock intermittently across the whole boot window.
        from storage_errors import is_lock_contention as _is_contended  # local import: storage_errors is not importable at module top in some test shims
        had_contention = False
        read_attempts = 0
        max_read_attempts = 3
        while read_attempts < max_read_attempts:
            read_attempts += 1
            try:
                persistence = getattr(self, 'persistence', None)
                expires_at = None  # type: ignore[assignment]
                did_read = False
                read_contention = False
                if persistence is not None and hasattr(persistence, 'coordination'):
                    try:
                        expires_at = persistence.coordination.turn_lease_expires_at(
                            session_id=self._current_session_id(), holder=self.holder)
                        did_read = True
                    except Exception as exc:  # health: allow BLE001 -- DB re-read is best-effort; contention is retried, other failures fall through
                        if _is_contended(exc):
                            read_contention = True
                            had_contention = True
                        else:
                            logger.debug("lease authority re-read via coordination failed", exc_info=True)
                            # D10 r56 silent-never-lands: transient read failure where row is adopt-extended
                            # but the worker store view throws (e.g. stale handle after double-restart) — not lock
                            # contention, so is_lock_contention is False, but the state is unknown, not definitive miss
                            return None
                if not did_read:
                    _res = self._read_authority_via_db(expires_at, did_read, read_contention, had_contention, _is_contended)
                    if _res is not None and _res[0] == "__return__":
                        # helper signals an early return: (\"__return__\", value)
                        return _res[1]
                    expires_at, did_read, read_contention, had_contention = _res  # type: ignore[assignment]
                if read_contention:
                    # Boot writer still holds the lock — bounded retry, no storm
                    if read_attempts < max_read_attempts:
                        time.sleep(0.2 * read_attempts)
                        continue
                    logger.warning(
                        "lease authority re-read contended after %d attempts (boot writer holds state.db): %s",
                        read_attempts, self._current_session_id(),
                    )
                    return None
                # Definitive read — evaluate; a missing row (None) is
                # unknown, not a definitive miss (r57 D10 silent-never-lands:
                # real double-restart gateway re-arms conversation key A while
                # the worker's key walk resolves B → SELECT returns no row
                # with NO exception; misclassifying None as False kills the
                # turn even though the committed row IS extended under A).
                # r58: bound consecutive missing-row graces so a frozen row dies
                if isinstance(expires_at, (int, float)) and expires_at > self._authority_deadline + 1.0:
                    self._consecutive_missing_row_graces = 0
                    self._authority_deadline = float(expires_at) - _REFRESH_EXPIRY_MARGIN_S
                    logger.info("Session turn lease authority extended from DB: %s -> %.1f",
                                self._current_session_id(), self._authority_deadline)
                    return True
                if expires_at is None:
                    # r64 alt before missing-row grace: wrong DB file (root empty vs phome extended)
                    try:
                        _alt2 = self._r64_alt_expires_at()
                        if isinstance(_alt2, (int, float)) and _alt2 > self._authority_deadline + 1.0:
                            self._consecutive_missing_row_graces = 0
                            self._authority_deadline = float(_alt2) - _REFRESH_EXPIRY_MARGIN_S
                            logger.info("Session turn lease authority extended from ALT DB (was missing): %s -> %.1f", self._current_session_id(), self._authority_deadline)
                            return True
                    except Exception:  # health: allow BLE001 -- alt read is best-effort
                        logger.debug("lease authority alt re-read (missing) failed", exc_info=True)
                    # Real reader returned no row (key divergence) — one-tick grace, then death
                    if getattr(self, '_consecutive_missing_row_graces', 0) >= 1:
                        logger.warning(
                            "Session turn lease authority re-read still no row for %s/%s; deadline exhausted (%.1f): %s",
                            self._current_session_id(), self.holder, self._authority_deadline,
                            self._current_session_id(),
                        )
                        self._consecutive_missing_row_graces = 0
                        return False
                    self._consecutive_missing_row_graces = getattr(self, '_consecutive_missing_row_graces', 0) + 1
                    logger.warning(
                        "Session turn lease authority re-read found no row for %s/%s; "
                        "granting grace period (deadline %.1f): %s",
                        self._current_session_id(), self.holder, self._authority_deadline,
                        self._current_session_id(),
                    )
                    return None
                # r64: cross-home fallback — worker may read root state.db (0 rows) while gateway extended phome state.db
                # Try alternative profile-home DB directly via sqlite3 if primary read was not extended
                try:
                    _alt = self._r64_alt_expires_at()  # type: ignore[attr-defined]
                    if isinstance(_alt, (int, float)) and _alt > self._authority_deadline + 1.0:
                        self._consecutive_missing_row_graces = 0
                        self._authority_deadline = float(_alt) - _REFRESH_EXPIRY_MARGIN_S
                        logger.info("Session turn lease authority extended from ALT DB: %s -> %.1f", self._current_session_id(), self._authority_deadline)
                        return True
                except Exception:  # health: allow BLE001 -- alt read is best-effort
                    logger.debug("lease authority alt re-read failed", exc_info=True)
                self._consecutive_missing_row_graces = 0
                return False
            except Exception:  # health: allow BLE001 -- DB re-read is best-effort; failure falls through to stop
                logger.debug("lease authority re-read outer failed", exc_info=True)
                return False
        if had_contention:
            return None
        return False

    def _r64_alt_expires_at(self):  # type: ignore[no-untyped-def]
        """Fallback read from profile-home state.db when primary DB is wrong file (r64 mechanism)."""
        import sqlite3

        # F5c: bound cost — cache successful candidate path for 60s, negative for 5s
        now = time.time()
        cached_path = getattr(self, "_r64_alt_cached_path", None)
        cached_until = getattr(self, "_r64_alt_cached_until", 0)
        if cached_path is not None and now < cached_until:
            try:
                if pathlib.Path(cached_path).exists():
                    con = sqlite3.connect(f"file:{cached_path}?mode=ro", timeout=1.0, uri=True)
                    try:
                        cid = self._r64_alt_conversation_id(con)
                        if cid is not None:
                            cur = con.execute(
                                "SELECT expires_at FROM session_turn_leases WHERE conversation_id = ? AND holder = ?",
                                (cid, self.holder),
                            )
                            row = cur.fetchone()
                            if row is not None:
                                return float(row[0])
                    finally:
                        con.close()
            except Exception:
                logger.debug("lease authority alt re-read (cached) failed", exc_info=True)
        neg_until = getattr(self, "_r64_alt_neg_until", 0)
        if now < neg_until:
            return None

        candidates: list[str] = []
        primary_path: str | None = None
        try:
            sdb = getattr(getattr(self, "agent", None), "_session_db", None)
            if sdb is not None:
                for attr in ("db_path", "_db_path", "path"):
                    v = getattr(sdb, attr, None)
                    if isinstance(v, (str, pathlib.Path)):
                        primary_path = str(v)
                        break
                if primary_path is None:
                    coord = getattr(sdb, "coordination", None)
                    if coord is not None:
                        for attr in ("db_path", "_db_path"):
                            v = getattr(coord, attr, None)
                            if isinstance(v, (str, pathlib.Path)):
                                primary_path = str(v)
                                break
            if primary_path is None:
                db = getattr(self, "db", None)
                if db is not None:
                    for attr in ("db_path", "_db_path", "path"):
                        v = getattr(db, attr, None)
                        if isinstance(v, (str, pathlib.Path)):
                            primary_path = str(v)
                            break
        except Exception:
            logger.debug("lease alt: primary path resolve failed", exc_info=True)

        homes: list[str] = []
        try:
            import hermes_scope as _hs

            st = _hs.current_state()
            if st.home:
                homes.append(st.home)
            sc = st.scope
            if sc is not None:
                h2 = sc.home()
                if h2:
                    homes.append(h2)
        except Exception:
            logger.debug("lease alt: scope home resolve failed", exc_info=True)
        try:
            from hermes_constants import get_hermes_home as _gh

            homes.append(str(_gh()))
        except Exception:
            logger.debug("lease alt: get_hermes_home failed", exc_info=True)

        for h in homes:
            if h:
                candidates.append(str(pathlib.Path(h) / "state.db"))

        if primary_path:
            try:
                pp = pathlib.Path(primary_path).resolve()
                for root_candidate in (pp.parent, pp.parent.parent, pp.parent.parent.parent):
                    profiles_dir = root_candidate / "profiles"
                    if profiles_dir.is_dir():
                        try:
                            for child in profiles_dir.iterdir():
                                if child.is_dir():
                                    cand = child / "state.db"
                                    if cand.exists():
                                        candidates.append(str(cand))
                        except Exception:
                            logger.debug("lease alt: profiles scan failed for %s", profiles_dir, exc_info=True)
                        break
                try:
                    from hermes_constants import get_default_hermes_root

                    dr = get_default_hermes_root()
                    pd2 = dr / "profiles"
                    if pd2.is_dir():
                        for child in pd2.iterdir():
                            if child.is_dir():
                                cand = child / "state.db"
                                if cand.exists():
                                    c2 = str(cand)
                                    if c2 not in candidates:
                                        candidates.append(c2)
                except Exception:
                    pass
            except Exception:
                logger.debug("lease alt: profile discovery failed", exc_info=True)

        seen: set[str] = set()
        uniq: list[str] = []
        for c in candidates:
            if not c or c in seen:
                continue
            seen.add(c)
            if primary_path:
                try:
                    if pathlib.Path(c).resolve() == pathlib.Path(primary_path).resolve():
                        continue
                except Exception:
                    if c == primary_path:
                        continue
            uniq.append(c)

        for cand in uniq:
            try:
                if not pathlib.Path(cand).exists():
                    continue
                con = sqlite3.connect(f"file:{cand}?mode=ro", timeout=1.0, uri=True)
                try:
                    cid = self._r64_alt_conversation_id(con)
                    if cid is None:
                        continue
                    cur = con.execute(
                        "SELECT expires_at FROM session_turn_leases WHERE conversation_id = ? AND holder = ?",
                        (cid, self.holder),
                    )
                    row = cur.fetchone()
                    if row is not None:
                        self._r64_alt_cached_path = cand
                        self._r64_alt_cached_until = now + 60.0
                        return float(row[0])
                finally:
                    con.close()
            except Exception:
                logger.debug("lease alt: candidate %s read failed", cand, exc_info=True)
                continue
        self._r64_alt_neg_until = now + 5.0
        self._r64_alt_cached_path = None
        self._r64_alt_cached_until = 0
        return None

    def _r64_alt_conversation_id(self, conn):  # type: ignore[no-untyped-def]
        """Conversation key for alt probe — same walk as production (F5b, r51 lesson)."""
        try:
            from persistence.sqlite.conversation._store.compression import _session_turn_lease_key_on_raw_conn

            return _session_turn_lease_key_on_raw_conn(conn, self._current_session_id())
        except Exception:
            logger.debug("lease alt: conversation key walk failed", exc_info=True)
            return self._current_session_id() or None

    def _stop_on_exhausted_authority(self) -> bool:
        """State.db stayed locked until no renewal can land before the row expires: stop now.

        If the authority re-read was itself lock-contended (boot-transition
        writer — the completer gateway's profile-home state.db boot — still
        holds the write lock), we cannot know whether the gateway extended the
        row. Grant one bounded grace interval instead of killing the turn; the
        next tick will re-check. Without this, the turn dies at
        completer-adopt-T+7s even though the gateway already extended the lease
        in the same DB (r53 D10). Bounded: the grace is one refresh interval,
        not a storm; if contention persists beyond it the turn still dies.
        """
        result = self._refresh_authority_from_db()
        if result is True:
            return None  # type: ignore[return-value]  # deadline extended — retry next tick
        if result is None:
            # Read was contended — unknown whether gateway extended the row.
            # Grant one grace period (one tick) to outlive the boot window.
            self._authority_deadline = time.time() + self.refresh_interval + _REFRESH_EXPIRY_MARGIN_S
            logger.warning(
                "Session turn lease authority re-read contended (boot writer holds state.db); "
                "granting grace period to %s (deadline %.1f): %s",
                self.refresh_interval, self._authority_deadline, self._current_session_id(),
            )
            return None  # type: ignore[return-value]
        logger.warning("Session turn lease refresh stayed locked through its lifetime: %s", self._current_session_id())
        self._interrupt_turn("Session turn lease could not be refreshed; stopping to protect the transcript.")
        return False

    def refresh_tick(self):
        """One periodic renewal (every ``refresh_interval`` via the shared scheduler). A real
        miss (rowcount 0) or a non-lock error interrupts the turn. A SQLite lock is a missed
        tick only while the next attempt still lands before ``_authority_deadline``. Returning
        False stops the timer.

        Acquisition reclaims a row once ``expires_at <= now``, even if the old process is
        alive. Holder-qualified release does not block that path, so a run of lock errors
        must not keep this turn active up to and past the deadline. A successful renewal
        is the only thing that moves the deadline.

        The holder-qualified UPDATE fences a late refresher from a successor lease. The façade's
        finally sets ``stop`` before releasing, so a holder-fenced miss observed after stop is not
        a loss."""
        if self.stop.is_set():
            return False
        started = time.time()
        # The whole renewal must finish before the authority runs out: a renewal still waiting on the
        # write lock past expiry keeps this turn running while a successor reclaims the row. The
        # margin covers one BEGIN IMMEDIATE that blocks in SQLite's busy handler past the patience.
        patience = self._authority_deadline - _REFRESH_EXPIRY_MARGIN_S - started
        if patience <= 0:
            return self._stop_on_exhausted_authority()
        patience_s = min(_REFRESH_WRITE_PATIENCE_S, patience)
        try:
            persistence = getattr(self, 'persistence', None)
            if (
                persistence.coordination.refresh_turn_lease(
                    session_id=self._current_session_id(), holder=self.holder,
                    ttl_seconds=LEASE_TTL_SECONDS, patience_s=patience_s,
                )
                if persistence is not None else
                self.db.refresh_session_turn_lease(
                    self._current_session_id(), self.holder, ttl_seconds=LEASE_TTL_SECONDS, patience_s=patience_s,
                )
            ):
                self._authority_deadline = started + LEASE_TTL_SECONDS
                self._consecutive_missing_row_graces = 0
                return None
            if self.stop.is_set():
                return False
            logger.error(
                "Lost session turn lease while turn is active: %s", self._current_session_id()
            )
            self._interrupt_turn("Session turn lease lost; stopping to protect the transcript.")
        except Exception as exc:
            if self.stop.is_set():
                return False
            # Adopted-worker stale-epoch: successor gateway bumped the epoch and
            # adopted this live worker; the reconnect frame carries the new epoch.
            # Refresh the store epoch from the shared scope and retry once before
            # treating this as a lease loss.
            if 'stale_epoch' in str(exc):
                target = _extract_stale_epoch_target(exc)
                if target is not None:
                    try:
                        _reconcile_stale_epoch(self, target, started)
                    except Exception:  # health: allow BLE001 -- reconcile is best-effort; failure falls through
                        pass
                    return None
                logger.warning(
                    "Session turn lease refresh stale_epoch -- adopted worker epoch refresh attempted: %s",
                    self._current_session_id(), exc_info=True,
                )
                return None
            # Pending journal from the just-refused renew: don't hard-interrupt; next tick drains
            if 'pending_receipt' in str(exc):
                logger.warning(
                    "Session turn lease refresh deferred (pending receipt — will drain): %s",
                    self._current_session_id(),
                )
                return None
            from storage_errors import is_lock_contention
            if is_lock_contention(exc):
                # The scheduler will not try again until one interval from now. If that attempt
                # could not finish before the row expiry, stop before a successor can claim it.
                if time.time() + self.refresh_interval + _REFRESH_EXPIRY_MARGIN_S >= self._authority_deadline:
                    _recheck = self._refresh_authority_from_db()
                    if _recheck is True:
                        logger.warning(
                            "Session turn lease refresh hit a SQLite lock; will retry (deadline extended from DB): %s",
                            self._current_session_id(),
                        )
                        return None
                    if _recheck is None:
                        # Boot writer still holds state.db — authority re-read
                        # itself contended; grant grace directly instead of
                        # re-reading inside _stop_on_exhausted_authority.
                        self._authority_deadline = time.time() + self.refresh_interval + _REFRESH_EXPIRY_MARGIN_S
                        logger.warning(
                            "Session turn lease refresh hit a SQLite lock and authority re-read contended "
                            "(boot writer holds state.db); granting grace period (deadline %.1f): %s",
                            self._authority_deadline, self._current_session_id(),
                        )
                        return None
                    return self._stop_on_exhausted_authority()
                logger.warning(
                    "Session turn lease refresh hit a SQLite lock; will retry: %s",
                    self._current_session_id(),
                )
                return None
            logger.warning(
                "Failed to refresh session turn lease: %s", self._current_session_id(), exc_info=True,
            )
            self._interrupt_turn(
                "Session turn lease could not be refreshed; stopping to protect the transcript."
            )
        return False


@dataclass
class TurnLeaseAdmission:
    """Outcome of ``admit_durable_turn_lease``: exactly one of ``lease`` / ``early_result`` may be set."""

    lease: Optional[DurableTurnLease] = None
    early_result: Optional[dict[str, Any]] = None
    conversation_history: Optional[list[dict[str, Any]]] = None


def _committed_lease_expiry(db, store, session_id: str, holder: str, floor: float) -> float:
    """The admitted row's committed ``expires_at``; when unreadable, ``floor + TTL`` (taken before
    acquisition, so never later than the real expiry). Overstating it lets a successor reclaim the
    row while this turn still believes it holds the lease."""
    reader = None if store is not None else getattr(db, "session_turn_lease_expires_at", None)
    if store is not None or callable(reader):
        try:
            committed = (
                store.coordination.turn_lease_expires_at(session_id=session_id, holder=holder)
                if store is not None else reader(session_id, holder)
            )
            if isinstance(committed, (int, float)):
                return float(committed)
        except Exception:
            logger.debug("Could not read the admitted turn lease expiry; using the pre-acquire floor", exc_info=True)
    return floor + LEASE_TTL_SECONDS


def _durable_session_exists(db, store, session_id: str) -> Optional[bool]:
    """True / False when the row read answered; None when it failed and the state is unknown."""
    try:
        return (store.sessions.get(session_id) if store is not None else db.get_session(session_id)) is not None
    except Exception:
        # A locked / non-WAL read proves neither presence nor absence: the read returns None (it
        # does not raise) when the row is missing. See #84234.
        logger.warning(
            "Could not check durable session after turn lease admission; row state is unknown",
            exc_info=True,
        )
        return None


def admit_durable_turn_lease(
    agent, *, session_id: str, relay_turn_id: str, task_context: dict[str, Any],
    conversation_history: Optional[list[dict[str, Any]]],
) -> TurnLeaseAdmission:
    """Acquire the session turn lease (the row need not exist yet); build (not start) its threads.

    Mutates ``task_context["session_id"]`` and ``agent.session_id`` when the wait forced a resume-id
    reload. Returns an ``early_result`` (interrupted / timed out) instead of a lease when admission
    fails; the caller returns it verbatim."""
    db = getattr(agent, "_session_db", None)
    store = agent_interface(agent)  # None: ``db`` is a client store and takes the legacy calls
    admission = TurnLeaseAdmission(conversation_history=conversation_history)
    if db is None or not session_id:
        return admission
    # Check the concrete type: MagicMock-style shims accept any attribute without the protocol.
    if (
        getattr(agent, "_persist_disabled", False)
        or (store is None and not callable(getattr(type(db), "acquire_session_turn_lease", None)))
    ):
        return admission
    # A session id without a row still takes the lease: client-addressed ids (API server
    # X-Hermes-Session-Id, /v1/runs session_id, fingerprint-derived chat ids) are not
    # process-unique, and the first turn creates the row mid-turn, so a second writer would
    # otherwise find the row, take an unheld lease and interleave its turn into this one.
    # pidns stamp: see process_identity.holder_namespace_token.
    holder = (
        f"pid={os.getpid()}{holder_namespace_token()}:turn={relay_turn_id}"
        f":platform={task_context['platform'] or 'unknown'}"
    )
    reload_needed = announced = False

    def _on_contended() -> None:
        # A busy state.db, not a known holder: say nothing, but still reload after admission,
        # since the busy writer may have been the previous holder's final flush (one that fits
        # inside the write patience never gets here, before or after this signal existed).
        nonlocal reload_needed
        reload_needed = True

    def _on_wait(elapsed: float) -> None:
        nonlocal reload_needed, announced
        reload_needed = announced = True
        agent._emit_status(
            "⏳ Another Hermes process is using this session; "
            "waiting for it to finish before starting your turn..."
            if elapsed < 1.0 else
            f"⏳ Still waiting for the other Hermes process on this session ({int(elapsed)}s)..."
        )

    authority_floor = time.time()  # every acquisition attempt stamps its expiry after this instant
    wait = dict(
        ttl_seconds=LEASE_TTL_SECONDS, wait_seconds=LEASE_WAIT_SECONDS,
        on_wait=_on_wait, on_contended=_on_contended,
        should_abort=lambda: getattr(agent, "_interrupt_requested", False),
    )
    if store is not None:
        from persistence.authority.coordination import acquire_turn_lease_waiting

        acquired = acquire_turn_lease_waiting(store.coordination, session_id=session_id, holder=holder, **wait)
    else:
        acquired = db.acquire_session_turn_lease(session_id, holder, **wait)
    if not acquired:
        admission.early_result = _lease_not_acquired_result(agent, session_id, conversation_history,
                                                            waited=announced)
        return admission

    # Assign only after admission so the finally cannot release a holder that never owned the
    # row; persist paths read the agent attr so a late flush is fenced in the same transaction.
    lease = DurableTurnLease(
        agent, db, session_id, holder,
        expires_at=_committed_lease_expiry(db, store, session_id, holder, authority_floor), persistence=store,
    )
    agent._active_session_turn_lease_holder = holder
    agent._active_session_turn_lease_ttl_seconds = LEASE_TTL_SECONDS
    try:
        # Read the row only now: the previous holder may have created or deleted it while this
        # turn waited, so an answer from before admission can be stale either way.
        durable = _durable_session_exists(db, store, session_id)
        if durable and getattr(agent, "_session_db_reserved", False) is not True:
            # Row proven to exist — suppress the redundant create attempt. A missing row leaves
            # the flag alone: the flush heals a row deleted under a live agent (#123583). So does
            # an unknown one: the create is an upsert that never overwrites an existing row.
            # A child reserved only its identity for transcript readers. Its first turn must
            # still persist constructor config (including lineage) and the completed prompt.
            agent._session_db_created = True
        # Reload only a transcript that may exist: callers may seed a fresh id in memory before its
        # row is written, and reloading an absent row would erase that seed. An unknown row still
        # reads the transcript after a wait and adopts it only if it returns rows; that read
        # raising ends the turn.
        if reload_needed and durable is not False:
            if announced:
                agent._emit_status("Session is free; loading the latest transcript...")
            # The holder may have compressed/rotated the session while we waited: reload only
            # AFTER admission; an immediate acquisition skips this (needless prompt-cache miss).
            latest_session_id = (
                store.lineage.resolve_resume_target(session_id) if store is not None
                else db.resolve_resume_session_id(session_id)
            )
            if latest_session_id:
                agent.session_id = latest_session_id
                task_context["session_id"] = latest_session_id
            if store is not None:
                from persistence.conversation.messages import ConversationRequest

                reloaded = [m.as_openai_message() for m in store.messages.read_conversation(
                    agent.session_id, ConversationRequest(repair_alternation=True, include_row_ids=True))]
            else:
                reloaded = db.get_messages_as_conversation(
                    agent.session_id, repair_alternation=True, include_row_ids=True
                )
            # Decide on the stored rows alone: an unknown row that reloads nothing keeps the
            # caller's history, which already holds any carried input below.
            if durable or reloaded:
                # A follow-up that aborted an earlier wait carries that turn's never-persisted
                # input only in memory (see carry_unadmitted_user_message); the reload drops it.
                from agent.session_persistence import _PERSIST_AFTER_ADMISSION_INTERRUPT
                reloaded.extend(
                    m for m in (conversation_history or [])
                    if isinstance(m, dict) and m.get(_PERSIST_AFTER_ADMISSION_INTERRUPT)
                    and "_row_id" not in m
                )
                admission.conversation_history = reloaded
        lease.build_threads()
    except BaseException:
        # The façade never saw this lease; release here so an admitted row is not leaked.
        lease.release()
        raise
    admission.lease = lease
    return admission


def carry_unadmitted_user_message(
    early_result: dict[str, Any], user_message: Any, persist_user_message: Any, *,
    timestamp: Optional[float], display_kind: Optional[str], display_metadata: Optional[dict[str, Any]],
    platform_id: Optional[str],
) -> None:
    """A follow-up that interrupted the lease wait must not consume the accepted input: append it to
    the early result's history so the follow-up turn sees it and persists it (the flush honours
    ``_PERSIST_AFTER_ADMISSION_INTERRUPT`` because this turn never owned the lease). A hard stop
    (``/stop``) cancels the input instead."""
    hard_interrupted = early_result.pop("_hard_interrupted", False)
    if hard_interrupted or not early_result.get("interrupted") or user_message in (None, ""):
        return
    from agent.message_metadata import append_message
    from agent.session_persistence import _PERSIST_AFTER_ADMISSION_INTERRUPT

    durable_content = user_message
    if persist_user_message is not None and (
        not isinstance(user_message, list) or isinstance(persist_user_message, list)
    ):
        durable_content = persist_user_message
    deferred_user: dict[str, Any] = {
        "role": "user", "content": durable_content, _PERSIST_AFTER_ADMISSION_INTERRUPT: True,
    }
    if isinstance(user_message, str) and user_message != durable_content:
        deferred_user["api_content"] = user_message
    if display_kind:
        deferred_user["display_kind"] = display_kind
    if display_metadata:
        deferred_user["display_metadata"] = display_metadata
    if platform_id is not None:
        deferred_user["platform_message_id"] = platform_id
    append_message(early_result["messages"], deferred_user, timestamp=timestamp)


def _lease_not_acquired_result(agent, session_id: str, conversation_history, *, waited: bool) -> dict[str, Any]:
    """``waited``: another holder was seen (the user was told so), not merely an interrupt that
    landed before the first acquisition attempt, which no other process was involved in."""
    base = {"messages": list(conversation_history or []), "api_calls": 0, "completed": False}
    if getattr(agent, "_interrupt_requested", False):
        logger.info("session turn lease wait aborted by interrupt: %s", session_id)
        hard_event = getattr(agent, "_hard_interrupt_requested", None)
        hard_interrupted = bool(
            callable(getattr(hard_event, "is_set", None)) and hard_event.is_set()
        )
        result = {
            "final_response": (
                "Stopped waiting for another Hermes process on this session. "
                "Your message was not processed."
                if waited else
                "Stopped before this turn started. Your message was not processed."
            ),
            **base,
            "interrupted": True,
        }
        if hard_interrupted:
            result["_hard_interrupted"] = True
        if getattr(agent, "_interrupt_message", None):
            result["interrupt_message"] = agent._interrupt_message
        # The finalizer never runs on this early return; clear so a cached agent doesn't
        # fail-close the next turn.
        try:
            agent.clear_interrupt()
        except Exception:
            agent._interrupt_requested = False
            agent._interrupt_message = None
        return result
    # Fail closed like gateway TurnLeaseTimeoutError: surface a resend notice, not a bare TimeoutError.
    timeout_msg = (
        "⏳ Another Hermes process kept this session busy too long. Your message was not "
        "processed - wait for the other process to finish, then send it again."
    )
    logger.error("session turn lease wait timed out for %s", session_id)
    try:
        agent._emit_warning(timeout_msg)
    except Exception:
        logger.debug("Failed to emit session turn lease timeout warning", exc_info=True)
    # Stamped so Desktop/TUI show "session busy, send again" instead of code="unknown".
    return {
        "final_response": timeout_msg,
        **base,
        "failed": True,
        "error": f"session_turn_lease_timeout:{session_id}",
        "failure_reason": "session_busy",
        "failure_retryable": True,
    }
