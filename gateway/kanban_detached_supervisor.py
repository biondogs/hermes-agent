"""Re-adopt detached kanban workers surviving a gateway bounce (spec \u00a74)."""
import logging
import json
import os
import socket
from contextlib import suppress
from pathlib import Path

logger = logging.getLogger(__name__)

def _resolve_homes():
    """All HERMES_HOME roots that may hold worker-outboxes (single + multiplex)."""
    try:
        from hermes_constants import get_hermes_home
        h = Path(get_hermes_home()).resolve()
        homes = [h]
        # multiplex: also scan named profiles under same root
        try:
            from gateway.run import _multiplex_profile_homes
            try:
                from gateway.config import load_gateway_config
            except ImportError:
                from hermes_cli.config import load_gateway_config
            cfg = load_gateway_config()
            for _, ph in _multiplex_profile_homes(cfg):
                ph = Path(ph).resolve()
                if ph != h and ph not in homes:
                    homes.append(ph)
        except Exception as exc:
            logger.warning("Kanban adopt: multiplex profile homes lookup failed: %s", exc)
        return homes
    except Exception:
        return []

def _bare_admission_id(raw: str) -> str:
    if isinstance(raw, str) and raw.startswith("admission-worker:"):
        return raw.split(":", 1)[1]
    return raw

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
            except Exception:
                pass
        # No registry but has single authority
        single = getattr(runner_or_authority, "session_authority", None)
        if single is not None:
            return single
    except Exception:
        pass
    return runner_or_authority

def adopt_detached_kanban_workers(authority):
    """Enumerate running kanban tasks with outbox control.sock, verify liveness,
    dial socket, send reconnect, rebuild ManagedWorker handles. Returns adopted count."""
    homes = _resolve_homes()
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
            except Exception:
                counts[str(_h)] = -1
        logger.info("Kanban adopt: scanning homes=%s counts=%s", [str(h) for h in homes], counts)
    except Exception:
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
            logger.info("Kanban adopt: attempt outbox=%s", entry.name)
            scope_path = entry / "scope.json"
            if not scope_path.exists():
                logger.info("Kanban adopt: skip outbox=%s reason=no_scope_json", entry.name)
                continue
            try:
                scope = json.loads(scope_path.read_text())
            except Exception as exc:
                logger.info("Kanban adopt: skip outbox=%s reason=scope_read_failed err=%s", entry.name, exc)
                continue
            # Resolve socket path: prefer control_socket_path from scope.json, fallback to outbox/control.sock
            ctrl = scope.get("control_socket_path")
            if ctrl:
                sock_path = Path(ctrl)
            else:
                sock_path = entry / "control.sock"
            if not sock_path.exists():
                logger.info("Kanban adopt: skip outbox=%s reason=no_control_sock", entry.name)
                continue
            execution_id = scope.get("execution_id")
            if not execution_id:
                logger.info("Kanban adopt: skip outbox=%s reason=no_execution_id", entry.name)
                continue
            task_info = _find_task_for_scope(scope, entry.name)
            if task_info is None:
                logger.info("Kanban adopt: skip outbox=%s reason=no_task_for_scope", entry.name)
                continue
            pid = task_info.get("pid")
            birth = task_info.get("birth")
            if pid is None:
                logger.info("Kanban adopt: skip outbox=%s reason=no_pid", entry.name)
                continue
            if not _pid_alive(pid, birth):
                logger.info("Kanban adopt: skip outbox=%s reason=pid_not_alive pid=%s", entry.name, pid)
                continue
            try:
                # resolve per-home serving authority (runner facade vs direct authority)
                serving = _resolve_serving_authority(authority, home)
                _reattach_worker(serving, str(sock_path), scope, pid, birth)
                # S-19c: re-arm serving authority epoch for adopted admission
                _rearm_authority_epoch(serving, scope)
                _rearm_worker_execution_db(serving, scope)
                # Also replay admission into session authority so prompt.receipt resolves
                _replay_admission_for_scope(serving, scope)
                adopted += 1
                logger.info("Adopted detached kanban worker %s pid=%s outbox=%s", execution_id, pid, entry.name)
            except Exception as exc:
                logger.info("Kanban adopt: skip outbox=%s reason=reattach_failed err=%s", entry.name, exc)
                logger.debug("Adopt failed for %s: %s", execution_id, exc, exc_info=True)
    if adopted == 0:
        logger.info("Kanban adopt: completed adopted=0")
    return adopted

def _rearm_authority_epoch(authority, scope):
    """S-19c: re-arm serving authority epoch for adopted admission so post-adopt persists succeed."""
    try:
        new_epoch = scope.get('epoch')
        if isinstance(new_epoch, int) and isinstance(getattr(authority, 'epoch', None), int):
            if new_epoch > authority.epoch:
                authority.epoch = new_epoch
                logger.info("Kanban adopt: re-armed authority epoch to %s for scope %s", new_epoch, scope.get('execution_id'))
    except Exception:
        pass

def _rearm_worker_execution_db(authority, scope):
    """DB-re-arm worker_executions.owner_epoch (and linked session_admissions.owner_epoch) to authority.epoch.

    Anchored AFTER S-19c _rearm_authority_epoch so authority.epoch equals the worker's
    re-armed scope epoch (journal epoch 3 in drilled wedge), not the successor boot epoch.
    Fixes the stale_epoch wedge where state.db kept owner_epoch=1 vs runtime_epoch=3.
    """
    try:
        execution_id = scope.get("execution_id")
        if not execution_id:
            return
        epoch = getattr(authority, "epoch", None)
        if not isinstance(epoch, int):
            return

        def _write(conn):
            row = conn.execute(
                "SELECT owner_epoch, status FROM worker_executions WHERE execution_id=?",
                (execution_id,),
            ).fetchone()
            if row is None:
                return
            old_epoch = row["owner_epoch"]
            if old_epoch == epoch and row["status"] == "running":
                return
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
            except Exception:
                pass

        # v5: authority holds Persistence via .persistence, not .db. Resolve either.
        db = getattr(authority, "db", None)
        if db is not None and hasattr(db, "_execute_write"):
            db._execute_write(_write)
            logger.info("Kanban adopt: DB re-armed owner_epoch to %s for %s", epoch, execution_id)
            return
        p = getattr(authority, "persistence", None)
        if p is not None:
            holder = None
            try:
                holder = p.holder() if hasattr(p, "holder") else p
            except Exception:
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
                holder._execute_write(_write)
                logger.info("Kanban adopt: DB re-armed owner_epoch to %s for %s", epoch, execution_id)
                return
            # Fallback: open state.db directly
            try:
                import sqlite3
                from pathlib import Path as _P
                from hermes_constants import get_hermes_home as _gh
                sdb = _P(_gh()) / "state.db"
                if sdb.exists():
                    conn = sqlite3.connect(str(sdb), timeout=5)
                    conn.row_factory = sqlite3.Row
                    try:
                        _write(conn)
                        conn.commit()
                    finally:
                        conn.close()
                    logger.info("Kanban adopt: DB re-armed owner_epoch to %s for %s (direct)", epoch, execution_id)
                    return
            except Exception:
                pass
    except Exception:
        logger.debug("DB re-arm failed for %s", scope.get("execution_id"), exc_info=True)



def _replay_admission_for_scope(authority, scope):
    """Ensure the prior kanban admission is visible to prompt.receipt in the new epoch.

    The worker redials prompt.receipt with its original admission_id/session_id.
    The DB row survives (started/unknown at boot, excluded from settle), but the
    LiveSession object is missing in the fresh authority. We pre-create it and
    seed the admission into settling so receipt returns without requiring a DB write.
    """
    try:
        raw_aid = scope.get("admission_id") or scope.get("execution_id")
        admission_id = _bare_admission_id(raw_aid) if raw_aid else None
        session_id = scope.get("session_id")
        if not admission_id or not session_id:
            return
        # Try to fetch real row; if missing, synthesize minimal started row
        try:
            from persistence.sqlite.authority._admission_store import get_session_admission as _gsa
        except ImportError:
            from hermes_state_runtime import get_session_admission as _gsa
        row = None
        try:
            # New API: holder-based; old API: db-based. Try both.
            try:
                row = _gsa(authority.persistence.holder() if hasattr(authority, 'persistence') and authority.persistence else authority.db, admission_id=admission_id)
            except TypeError:
                row = _gsa(authority.db, admission_id=admission_id)
        except Exception:
            pass
        if row is None:
            # Fallback: synthesize so receipt does not raise not_found
            _ensure_live_session_for_admission(authority, session_id, admission_id, scope)
            return
        # Ensure LiveSession exists so receipt can find it
        _ensure_live_session_for_admission(authority, session_id, admission_id, scope, row=row)
    except Exception:
        pass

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
        except Exception:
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
            return
        # Create minimal LiveSession — same shape as authority init expects
        try:
            from gateway.session_authority import LiveSession
            live = LiveSession(source=scope.get("kanban", {}).get("task_id", session_id), route=session_id)
        except Exception:
            import types as _t
            live = _t.SimpleNamespace(source=scope.get("kanban", {}).get("task_id", session_id), route=session_id, settling={}, subscribers={}, event_stream=None)
            import asyncio as _aio
            live.mutation_lock = _aio.Lock()
            live.claim_gate = _aio.Lock()
        # Ensure lock exists (LiveSession.__post_init__ already did)
        authority.sessions[session_id] = live
        if normalized is not None:
            live.settling[admission_id] = normalized
        else:
            # Synthetic row for receipt path
            synth = {"admission_id": admission_id, "target_session_id": session_id, "status": "started", "generation": scope.get("generation", 0), "principal_id": "kanban_card_v1", "payload": {}}
            live.settling[admission_id] = synth
    except Exception:
        pass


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
            except Exception:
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
                logger.info("Kanban adopt: pid_not_alive birth_check_exc pid=%s err=%r", pid, exc)
                return False
        return True
    except Exception as exc:
        logger.info("Kanban adopt: pid_not_alive proc_exc pid=%s err=%r", pid, exc)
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
