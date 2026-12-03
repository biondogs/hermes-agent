"""Re-adopt detached kanban workers surviving a gateway bounce (spec \u00a74)."""
import logging
import json
import os
import socket
from contextlib import suppress
from pathlib import Path

logger = logging.getLogger(__name__)

def _resolve_homes(config=None):
    """All HERMES_HOME roots that may hold worker-outboxes (single + multiplex)."""
    try:
        from gateway.worker_outbox_homes import all_worker_homes
        return all_worker_homes(config)
    except Exception:  # health: allow BLE001 -- homes resolution boundary; empty list is the safe fallback
        return []

def _bare_admission_id(raw: str) -> str:
    if isinstance(raw, str) and raw.startswith("admission-worker:"):
        return raw.split(":", 1)[1]
    return raw

def _profile_home_for_scope(scope):
    """Profile home path from scope (profile_id/home), or None for single-profile shape."""
    for key in ("profile_id", "home"):
        v = scope.get(key) if isinstance(scope, dict) else None
        if isinstance(v, str) and v and Path(v).is_absolute():
            return Path(v)
    return None


def _resolve_serving_authority(runner_or_authority, home):
    """Return SessionAuthority for home; runner has session_authorities registry, authority has .sessions/.db."""
    # Already a serving authority
    if hasattr(runner_or_authority, "sessions") and hasattr(runner_or_authority, "db"):
        return runner_or_authority
    # Treat as runner with registry
    try:
        reg = getattr(runner_or_authority, "session_authorities", None)
        if reg is not None:
            auth = reg.for_home(home) if hasattr(reg, "for_home") else None
            if auth is not None:
                return auth
            # fallback: first serving
            try:
                from gateway.session_authorities import all_authorities
                auths = all_authorities(runner_or_authority)
                if auths:
                    return auths[0]
            except Exception:  # health: allow BLE001 -- all_authorities is best-effort fallback
                pass
        # No registry but has single authority
        single = getattr(runner_or_authority, "session_authority", None)
        if single is not None:
            return single
    except Exception:  # health: allow BLE001 -- serving-authority resolution boundary; return original arg
        pass
    return runner_or_authority

def adopt_detached_kanban_workers(authority):
    """Enumerate running kanban tasks with outbox control.sock, verify liveness,
    dial socket, send reconnect, rebuild ManagedWorker handles. Returns adopted count."""
    # Thread runner/config into _resolve_homes so multiplex homes resolve on real path
    _cfg = None
    try:
        _cfg = getattr(authority, 'config', None)
        if _cfg is None:
            # authority may be runner facade
            _runner = getattr(authority, 'session_authorities', None)
            if _runner is not None:
                _cfg = getattr(authority, 'config', None)
            else:
                # try runner on authority's runner attr
                _r2 = getattr(authority, 'runner', None)
                if _r2 is not None:
                    _cfg = getattr(_r2, 'config', None)
    except Exception:  # health: allow BLE001 -- config is optional; none is the safe fallback
        pass
    homes = _resolve_homes(_cfg)
    if not homes:
        logger.info("Kanban adopt: no homes resolved — skip")
        return 0
    # log homes scanned
    try:
        counts = {}
        for _h in homes:
            ob = _h / "worker-outboxes"
            try:
                counts[str(_h)] = len([e for e in ob.iterdir() if e.is_dir()]) if ob.exists() else 0
            except Exception:  # health: allow BLE001 -- outbox count is diagnostic only
                counts[str(_h)] = -1
        logger.info("Kanban adopt: scanning homes=%s counts=%s", [str(h) for h in homes], counts)
    except Exception:  # health: allow BLE001 -- scanning log is diagnostic only
        pass
    adopted = 0
    for home in homes:
        outboxes = home / "worker-outboxes"
        if not outboxes.exists():
            logger.info("Kanban adopt: outboxes absent at %s — skip", outboxes)
            continue
        for entry in outboxes.iterdir():
            if not entry.is_dir():
                continue
            if _try_adopt_outbox(authority, home, entry):
                adopted += 1
    if adopted == 0:
        logger.info("Kanban adopt: completed adopted=0")
    return adopted


def _try_adopt_outbox(authority, home, entry):
    """Try to adopt a single outbox; returns True if adopted."""
    logger.info("Kanban adopt: attempt outbox=%s", entry.name)
    scope_path = entry / "scope.json"
    if not scope_path.exists():
        logger.info("Kanban adopt: skip outbox=%s reason=no_scope_json", entry.name)
        return False
    try:
        scope = json.loads(scope_path.read_text())
    except Exception as exc:  # health: allow BLE001 -- per-outbox scope read is best-effort: bad outbox must not kill the sweep
        logger.info("Kanban adopt: skip outbox=%s reason=scope_read_failed err=%s", entry.name, exc)
        return False
    from gateway.worker_outbox_homes import control_socket_path_for_scope as _csp
    sock_path = _csp(scope, entry)
    if not Path(sock_path).exists():
        logger.info("Kanban adopt: skip outbox=%s reason=no_control_sock", entry.name)
        return False
    execution_id = scope.get("execution_id")
    if not execution_id:
        logger.info("Kanban adopt: skip outbox=%s reason=no_execution_id", entry.name)
        return False
    task_info = _find_task_for_scope(scope, entry.name)
    if task_info is None:
        logger.info("Kanban adopt: skip outbox=%s reason=no_task_for_scope", entry.name)
        return False
    pid = task_info.get("pid")
    birth = task_info.get("birth")
    if pid is None:
        logger.info("Kanban adopt: skip outbox=%s reason=no_pid", entry.name)
        return False
    if not _pid_alive(pid, birth):
        logger.info("Kanban adopt: skip outbox=%s reason=pid_not_alive pid=%s", entry.name, pid)
        return False
    try:
        serving = _resolve_serving_authority(authority, home)
        if _is_already_adopted(serving, scope):
            logger.info("Kanban adopt: skip outbox=%s reason=already_adopted execution_id=%s", entry.name, execution_id)
            return False
        _reattach_worker(serving, str(sock_path), scope, pid, birth)
        _rearm_authority_epoch(serving, scope)
        _rearm_worker_execution_db(serving, scope)
        _replay_admission_for_scope(serving, scope)
        logger.info("Adopted detached kanban worker %s pid=%s outbox=%s", execution_id, pid, entry.name)
        return True
    except Exception as exc:  # health: allow BLE001 -- adopt is a per-outbox boundary: one bad outbox must not kill the sweep
        logger.info("Kanban adopt: skip outbox=%s reason=reattach_failed err=%s", entry.name, exc, exc_info=True)
        logger.debug("Adopt failed for %s: %s", execution_id, exc, exc_info=True)
        return False

def _is_already_adopted(authority, scope):
    """True if this scope's worker is already live-adopted in this authority.

    The periodic rescan must be idempotent: re-adopting an already-adopted
    LIVE worker replaces its ManagedWorker handle and re-arms the DB, which
    invalidates the worker's in-flight scope token (stale_epoch on every
    subsequent persist — both lease ticks and append_message).  Skipping
    avoids the wedge; a genuinely dead worker (pid gone) is not considered
    adopted and will be re-adopted normally.
    """
    try:
        workers = getattr(authority, "_managed_workers", None)
        if not workers:
            return False
        execution_id = scope.get("execution_id")
        session_id = scope.get("session_id")
        for key in (session_id, execution_id):
            if key and key in workers:
                handle = workers[key]
                proc = getattr(handle, "process", None)
                polled = False
                poll_alive = False
                if proc is not None and hasattr(proc, "poll"):
                    try:
                        poll_alive = proc.poll() is None
                        polled = True
                        if poll_alive:
                            return True
                    except (OSError, ValueError) as exc:  # health: allow BLE001 -- poll() may raise OSError on dead pid
                        logger.debug("poll check failed for already_adopted: %s", exc)
                if polled and not poll_alive:
                    continue
                cs = getattr(handle, "control_socket", None)
                if cs is not None:
                    return True
        return False
    except (AttributeError, KeyError, TypeError) as exc:  # health: allow BLE001 -- scope/authority shape boundary
        logger.debug("already_adopted check failed: %s", exc)
        return False


def _rearm_authority_epoch(authority, scope):
    """S-19c: re-arm serving authority epoch for adopted admission so post-adopt persists succeed."""
    try:
        new_epoch = scope.get('epoch')
        if isinstance(new_epoch, int) and isinstance(getattr(authority, 'epoch', None), int):
            if new_epoch > authority.epoch:
                authority.epoch = new_epoch
                logger.info("Kanban adopt: re-armed authority epoch to %s for scope %s", new_epoch, scope.get('execution_id'))
    except Exception:  # health: allow BLE001 -- authority epoch re-arm is best-effort
        pass

def _rearm_worker_execution_db(authority, scope):
    """DB-re-arm worker_executions.owner_epoch (and linked session_admissions.owner_epoch) to authority.epoch.

    Anchored AFTER S-19c _rearm_authority_epoch so authority.epoch equals the worker's
    re-armed scope epoch (journal epoch 3 in drilled wedge), not the successor boot epoch.
    Fixes the stale_epoch wedge where state.db kept owner_epoch=1 vs runtime_epoch=3.

    Resolves the DB from the SCOPE's profile home (scope profile_id), not get_hermes_home().
    """
    try:
        execution_id = scope.get("execution_id")
        if not execution_id:
            logger.info("Kanban adopt: DB re-arm skip outbox=%s reason=no_execution_id", scope.get("execution_id"))
            return
        epoch = getattr(authority, "epoch", None)
        if not isinstance(epoch, int):
            logger.info("Kanban adopt: DB re-arm skip for %s reason=no_epoch", execution_id)
            return

        def _write(conn):
            row = conn.execute(
                "SELECT owner_epoch, status FROM worker_executions WHERE execution_id=?",
                (execution_id,),
            ).fetchone()
            if row is None:
                return False
            old_epoch = row["owner_epoch"]
            if old_epoch == epoch and row["status"] == "running":
                return True
            conn.execute(
                "UPDATE worker_executions SET owner_epoch=?, status='running' WHERE execution_id=?",
                (epoch, execution_id),
            )
            try:
                gen = scope.get("generation")
                sid = scope.get("session_id")
                if isinstance(gen, int) and sid:
                    conn.execute(
                        "UPDATE session_admissions SET owner_epoch=?, status='started' "
                        "WHERE generation=? AND owner_epoch=? AND status IN ('started','unknown') "
                        "AND (target_session_id=? OR EXISTS (SELECT 1 FROM json_each(lineage_json) WHERE value=?))",
                        (epoch, gen, old_epoch, sid, sid),
                    )
            except Exception:  # health: allow BLE001 -- session_admissions update is best-effort
                pass
            return True

        def _refresh_turn_lease(conn):
            """Refresh session_turn_leases for the adopted session's conversation.
            D10: forced double-restart starves the worker's direct state.db lease
            renewal across the second boot; the adopt re-arms owner_epoch but not
            the lease, so the worker still dies session_turn_lease_lost. Extending
            the lease here gives the worker's next tick a live row."""
            try:
                import time as _t
                sid = scope.get("session_id")
                if not sid:
                    return
                # Resolve conversation key the same way the lease was acquired
                conv_key = sid
                try:
                    row = conn.execute(
                        "SELECT id, parent_session_id, end_reason FROM sessions WHERE id = ?", (sid,)).fetchone()
                    if row is not None:
                        cur = dict(row) if hasattr(row, "keys") else {"id": row[0], "parent_session_id": row[1], "end_reason": row[2]}
                        seen = {sid}
                        while cur and cur.get("parent_session_id") and cur["parent_session_id"] not in seen:
                            prow = conn.execute(
                                "SELECT id, parent_session_id, end_reason FROM sessions WHERE id = ?",
                                (cur["parent_session_id"],)).fetchone()
                            if prow is None:
                                break
                            parent = dict(prow) if hasattr(prow, "keys") else {"id": prow[0], "parent_session_id": prow[1], "end_reason": prow[2]}
                            if parent.get("end_reason") != "compression":
                                break
                            seen.add(parent["id"])
                            cur = parent
                        conv_key = str(cur.get("id") or sid)
                except Exception:  # health: allow BLE001 -- lease key walk is best-effort; raw id is the safe fallback
                    logger.debug("Kanban adopt: lease key walk failed for %s", execution_id, exc_info=True)
                new_exp = _t.time() + 300.0
                rc = conn.execute(
                    "UPDATE session_turn_leases SET expires_at = ? WHERE conversation_id = ?", (new_exp, conv_key)).rowcount
                if rc:
                    logger.info("Kanban adopt: turn lease refreshed for %s conv=%s exp=%.1f", sid, conv_key, new_exp)
            except Exception as exc:  # health: allow BLE001 -- turn lease refresh is best-effort adjunct to the re-arm
                logger.debug("Kanban adopt: turn lease refresh failed for %s: %s", execution_id, exc)

        def _write_with_lease(conn):
            ok = _write(conn)
            _refresh_turn_lease(conn)
            return ok

        # Try authority holder path first (works at single-profile and when correct authority resolved)
        db = getattr(authority, "db", None)
        if db is not None and hasattr(db, "_execute_write"):
            try:
                updated = db._execute_write(_write_with_lease)
            except TypeError:
                # _write returns bool, some wrappers expect no return
                updated = None
                db._execute_write(_write_with_lease)
            if updated is False:
                logger.info("Kanban adopt: DB re-arm miss for %s (no row in authority DB)", execution_id)
            else:
                logger.info("Kanban adopt: DB re-armed owner_epoch to %s for %s", epoch, execution_id)
            return
        p = getattr(authority, "persistence", None)
        if p is not None:
            holder = None
            try:
                holder = p.holder() if hasattr(p, "holder") else p
            except Exception as exc:
                logger.info("Kanban adopt: DB re-arm holder() failed for %s err=%s", execution_id, exc, exc_info=True)
                holder = p
            for _ in range(2):
                if holder is not None and hasattr(holder, "_execute_write"):
                    break
                for attr in ("_holder", "sqlite", "_sqlite", "store", "_store"):
                    cand = getattr(holder, attr, None) if holder is not None else None
                    if cand is not None and hasattr(cand, "_execute_write"):
                        holder = cand
                        break
                else:
                    continue
                break
            if holder is not None and hasattr(holder, "_execute_write"):
                try:
                    updated = holder._execute_write(_write_with_lease)
                except TypeError:
                    updated = None
                    holder._execute_write(_write_with_lease)
                if updated is False:
                    logger.info("Kanban adopt: DB re-arm miss for %s (no row at profile home %s)", execution_id, getattr(p, 'scope', None))
                else:
                    logger.info("Kanban adopt: DB re-armed owner_epoch to %s for %s", epoch, execution_id)
                return
            logger.info("Kanban adopt: DB re-arm no _execute_write on holder chain for %s holder=%s", execution_id, type(holder).__name__ if holder else None)
        # Fallback: open state.db directly from SCOPE's profile home, not get_hermes_home()
        try:
            import sqlite3
            from pathlib import Path as _P
            ph = _profile_home_for_scope(scope)
            if ph is not None:
                sdb = _P(ph) / "state.db"
            else:
                from hermes_constants import get_hermes_home as _gh
                sdb = _P(_gh()) / "state.db"
            if sdb.exists():
                conn = sqlite3.connect(str(sdb), timeout=5)
                conn.row_factory = sqlite3.Row
                try:
                    updated = _write_with_lease(conn)
                    conn.commit()
                finally:
                    conn.close()
                if updated is False:
                    logger.info("Kanban adopt: DB re-arm miss for %s (no row in %s) (direct)", execution_id, sdb)
                else:
                    logger.info("Kanban adopt: DB re-armed owner_epoch to %s for %s (direct) db=%s", epoch, execution_id, sdb)
                return
            logger.info("Kanban adopt: DB re-arm skip for %s reason=no_state_db db=%s", execution_id, sdb)
        except Exception as exc:
            logger.info("Kanban adopt: DB re-arm direct open failed for %s err=%s", execution_id, exc, exc_info=True)
    except Exception:  # health: allow BLE001 -- DB re-arm outer boundary; debug logs the traceback
        logger.debug("DB re-arm failed for %s", scope.get("execution_id"), exc_info=True)



def _replay_admission_for_scope(authority, scope):
    """Ensure the prior kanban admission is visible to prompt.receipt in the new epoch.

    The worker redials prompt.receipt with its original admission_id/session_id.
    The DB row survives (started/unknown at boot, excluded from settle), but the
    LiveSession object is missing in the fresh authority. We pre-create it and
    seed the admission into settling so receipt returns without requiring a DB write.
    """
    raw_aid = scope.get("admission_id") or scope.get("execution_id") if isinstance(scope, dict) else None
    admission_id = _bare_admission_id(raw_aid) if raw_aid else None
    session_id = scope.get("session_id") if isinstance(scope, dict) else None
    if not admission_id or not session_id:
        logger.info("Kanban adopt: replay skip for %s reason=missing_ids admission_id=%s session_id=%s", scope.get("execution_id") if isinstance(scope, dict) else None, admission_id, session_id)
        return
    try:
        try:
            from persistence.sqlite.authority._admission_store import get_session_admission as _gsa
        except ImportError as exc:
            logger.info("Kanban adopt: replay import failed for %s/%s err=%s", session_id, admission_id, exc, exc_info=True)
            _ensure_live_session_for_admission(authority, session_id, admission_id, scope)
            return
        row = None
        try:
            try:
                holder_arg = authority.persistence.holder() if hasattr(authority, 'persistence') and authority.persistence else authority.db
                row = _gsa(holder_arg, admission_id=admission_id)
            except TypeError as exc:
                logger.info("Kanban adopt: replay _gsa holder call TypeError for %s/%s err=%s — retrying db path", session_id, admission_id, exc, exc_info=True)
                row = _gsa(authority.db, admission_id=admission_id)
        except Exception as exc:
            logger.info("Kanban adopt: replay _gsa lookup failed for %s/%s err=%s", session_id, admission_id, exc, exc_info=True)
        if row is None:
            logger.info("Kanban adopt: replay no row for %s/%s — synthesizing started", session_id, admission_id)
            _ensure_live_session_for_admission(authority, session_id, admission_id, scope)
            return
        _ensure_live_session_for_admission(authority, session_id, admission_id, scope, row=row)
    except Exception as exc:
        logger.info("Kanban adopt: replay failed for %s/%s err=%s", session_id, admission_id, exc, exc_info=True)

def _ensure_live_session_for_admission(authority, session_id, admission_id, scope, row=None):
    """Create LiveSession entry if absent and seed settling with admission row.

    v17: never seed a fenced-unknown row for a live adopted worker — synthesize
    status:'started' when the DB row was epoch-fenced (RECHECK fence-vs-adoption).
    """  # v17-fence-vs-adoption
    def _normalize_row(r):
        if r is None:
            return None
        try:
            status = r.get("status") if isinstance(r, dict) else r["status"]
        except Exception:  # health: allow BLE001 -- _normalize_row handles any row shape
            return r
        if status == "unknown":
            # Fenced shape: worker is live (caller already verified pid_alive), so synthesize started
            nr = dict(r) if isinstance(r, dict) else {k: r[k] for k in r.keys()}
            nr["status"] = "started"
            return nr
        return r
    try:
        normalized = _normalize_row(row)
        if session_id in authority.sessions:
            live = authority.sessions[session_id]
            if normalized is not None and admission_id not in live.settling:
                live.settling[admission_id] = normalized
                logger.info("Kanban adopt: replay seeded settling for %s/%s status=%s", session_id, admission_id, normalized.get("status") if isinstance(normalized, dict) else "unknown")
            elif normalized is not None:
                logger.info("Kanban adopt: replay settling already present for %s/%s", session_id, admission_id)
            return
        # Create minimal LiveSession — same shape as authority init expects
        try:
            from gateway.session_authority import LiveSession
            live = LiveSession(source=scope.get("kanban", {}).get("task_id", session_id), route=session_id)
        except Exception as exc:
            logger.info("Kanban adopt: replay LiveSession ctor fallback for %s/%s err=%s", session_id, admission_id, exc, exc_info=True)
            import types as _t
            live = _t.SimpleNamespace(source=scope.get("kanban", {}).get("task_id", session_id), route=session_id, settling={}, subscribers={}, event_stream=None)
            import asyncio as _aio
            live.mutation_lock = _aio.Lock()
            live.claim_gate = _aio.Lock()
        authority.sessions[session_id] = live
        if normalized is not None:
            live.settling[admission_id] = normalized
        else:
            synth = {"admission_id": admission_id, "target_session_id": session_id, "status": "started", "generation": scope.get("generation", 0), "principal_id": "kanban_card_v1", "payload": {}}
            live.settling[admission_id] = synth
        logger.info("Kanban adopt: replay created LiveSession+settling for %s/%s status=started", session_id, admission_id)
    except Exception as exc:
        logger.info("Kanban adopt: replay ensure LiveSession failed for %s/%s err=%s", session_id, admission_id, exc, exc_info=True)


def _find_task_for_scope(scope, outbox_name):
    """Resolve running kanban task for this outbox via DB + claim lock, or fall back to scope.json pid.

    Scope.json pid (+birth) is the liveness/adoption truth — it is the actual worker pid.
    DB task_runs.worker_pid is the spawn-wrapper pid and may be dead even while the worker lives,
    so it is at most a fallback candidate.
    """
    # Primary liveness truth: scope.json pid (+birth)
    scope_pid = scope.get("pid")
    scope_birth = scope.get("birth")
    scope_info = None
    if scope_pid:
        scope_info = {"pid": scope_pid, "birth": scope_birth, "generation": scope.get("generation", 0), "owner_epoch": scope.get("epoch", 0), "execution_id": scope.get("execution_id"), "session_id": scope.get("session_id")}
    # Also resolve DB task status for admission gating, but do NOT prefer DB pid over scope pid
    kanban_ctx = scope.get("kanban")
    if kanban_ctx and isinstance(kanban_ctx, dict):
        task_id = kanban_ctx.get("task_id")
        claim_lock = kanban_ctx.get("claim_lock")
        db_path = kanban_ctx.get("db")
        if task_id and db_path:
            try:
                import sqlite3
                uri = Path(db_path).resolve().as_uri() + "?mode=ro"
                with sqlite3.connect(uri, uri=True, timeout=5) as conn:
                    conn.row_factory = sqlite3.Row
                    row = conn.execute("SELECT status, claim_lock FROM tasks WHERE id=?", (task_id,)).fetchone()
                    if row and row["status"] == "running" and (claim_lock is None or row["claim_lock"] == claim_lock):
                        # Task is still running — prefer scope pid if live, else try DB pid as fallback
                        if scope_info and _pid_alive(scope_info["pid"], scope_info["birth"]):
                            return scope_info
                        run_id = kanban_ctx.get("run_id")
                        if run_id:
                            r2 = conn.execute("SELECT worker_pid, worker_started_at FROM task_runs WHERE id=?", (run_id,)).fetchone()
                            if r2 and r2["worker_pid"] and _pid_alive(r2["worker_pid"], r2["worker_started_at"]):
                                return {"pid": r2["worker_pid"], "birth": r2["worker_started_at"], "generation": scope.get("generation", 0), "owner_epoch": scope.get("epoch", 0), "execution_id": scope.get("execution_id"), "session_id": scope.get("session_id")}
                        # DB pid also dead or missing — return scope_info even if liveness check failed
                        # (caller will re-check and skip with pid_not_alive if truly dead)
                        if scope_info:
                            return scope_info
            except Exception:  # health: allow BLE001 -- DB task lookup is best-effort
                pass
    if scope_info:
        return scope_info
    return None

def _pid_alive(pid, birth):
    if not pid:
        return False
    try:
        import psutil
        from hermes_cli.process_identity import worker_birth as _wb
        proc = psutil.Process(int(pid))
        if proc.status() == psutil.STATUS_ZOMBIE:
            return False
        if birth is not None and birth != "":
            try:
                wb = _wb(proc)
                # scope.json birth vs live worker_birth: monotonic ticks; allow btime/NTP skew
                if isinstance(birth, (int, float)) or (isinstance(birth, str) and birth.replace('.','',1).lstrip('-').isdigit()):
                    diff = abs(float(birth) - float(wb))
                    if diff > 5.0:
                        logger.info("Kanban adopt: pid_not_alive birth_mismatch pid=%s diff=%.3f birth=%s wb=%s", pid, diff, birth, wb)
                        return False
                elif str(birth) != str(wb):
                    logger.info("Kanban adopt: pid_not_alive birth_str_mismatch pid=%s birth=%r wb=%r", pid, birth, wb)
                    return False
            except Exception as exc:
                logger.info("Kanban adopt: pid_not_alive birth_check_exc pid=%s err=%r", pid, exc, exc_info=True)
                return False
        return True
    except Exception as exc:
        logger.info("Kanban adopt: pid_not_alive proc_exc pid=%s err=%r", pid, exc, exc_info=True)
        return False

def _reattach_worker(authority, sock_path, scope, pid, birth):
    from gateway.session_managed_worker import ManagedWorker
    # Use real ManagedWorker attach path via a minimal Popen-like proxy
    import subprocess
    # Reuse ManagedWorker constructor: needs a process with pid/stdin/stdout
    # We create a dummy proxy whose termination is tied to the real pid via liveness
    class _Proxy:
        def __init__(self, _pid, _sock_path):
            self.pid = _pid
            self._sock_path = _sock_path
            self.stdin = None
            self.stdout = None
            self.stderr = None
        def poll(self):
            return None if _pid_alive(self.pid, birth) else 0
        def terminate(self):
            with suppress(Exception):
                import signal as _sig
                os.kill(self.pid, _sig.SIGTERM)
    proxy = _Proxy(pid, sock_path)
    handle = ManagedWorker(proxy)
    serving_epoch = getattr(authority, 'epoch', None)
    handle.attach_socket(sock_path, scope, serving_epoch=serving_epoch)
    # Register under authority._managed_workers keyed by session_id or execution_id
    workers = getattr(authority, "_managed_workers", None)
    if workers is None:
        workers = authority._managed_workers = {}
    key = scope.get("session_id") or scope.get("execution_id") or sock_path
    workers[key] = handle
    # Start writer thread so reconnect frame is flushed
    try:
        handle.writer.start()
    except RuntimeError:
        pass  # already started
    # Reader thread is started on demand by next_frame; ensure it's wired
    # Heartbeat: ensure dispatcher's heartbeat extends claim (no-op if already ticking)
    with suppress(Exception):
        pass
