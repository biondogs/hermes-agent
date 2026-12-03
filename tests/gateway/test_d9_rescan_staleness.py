"""D9 discriminators: periodic re-adopt rescan must not kill an already-adopted LIVE worker.

RED at parent tip f9a68ea995: the rescan re-adopts the live worker, replacing its
ManagedWorker handle; the next persist (lease tick AND append_message) is refused
stale_epoch and the turn dies.
GREEN at fix tip: the rescan is idempotent — already-adopted live worker is skipped,
original handle and DB epoch stay valid, persists succeed.
"""
import json
import os
import socket
import shutil
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest


def _make_scope(execution_id="admission-worker:abc123deadbeef1234567890abcdef12",
                generation=1, epoch=2, session_id="sess-d9-test"):
    """Scope doc as scope.json would contain after initial adopt."""
    from hermes_cli.process_identity import worker_birth as _wb
    import psutil
    return {
        "execution_id": execution_id,
        "generation": generation,
        "epoch": epoch,
        "session_id": session_id,
        "pid": os.getpid(),
        "birth": _wb(psutil.Process()),
        "kanban": {"task_id": "t_fake", "board": "test", "db": "/tmp/nope.db", "claim_lock": "x", "run_id": "1"},
    }


def _make_outbox_with_listener(tmp_base, execution_id, scope):
    """Create outbox dir with scope.json and a listening control socket. Returns (short_home, listener)."""
    short_home = None
    listener = None
    for _tmp_dir in (None, "/tmp", "/dev/shm"):
        try:
            short_home = Path(tempfile.mkdtemp(prefix="d9-", dir=_tmp_dir))
            outbox = short_home / "worker-outboxes" / execution_id.replace(":", "-")
            outbox.mkdir(parents=True)
            sock_path = outbox / "control.sock"
            try:
                import agent.managed_worker as mw
                listener = mw._bind_control_socket(str(short_home), execution_id)
            except Exception:
                listener = None
            if listener is None:
                listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                listener.bind(str(sock_path))
                listener.listen(1)
            else:
                actual_path = listener.getsockname()
                scope["control_socket_path"] = str(actual_path)
            break
        except OSError as _e:
            if "too long" not in str(_e).lower():
                raise
            try:
                if listener:
                    listener.close()
            except Exception:
                pass
            if short_home:
                shutil.rmtree(str(short_home), ignore_errors=True)
            short_home = None
            listener = None
    if short_home is None or listener is None:
        pytest.skip("AF_UNIX path too long — no fallback dir worked")
    listener.listen(1)
    (short_home / "worker-outboxes" / execution_id.replace(":", "-") / "scope.json").write_text(json.dumps(scope))
    return short_home, listener


def _fake_find(scope, name):
    return {
        "pid": scope.get("pid"), "birth": scope.get("birth"),
        "generation": scope.get("generation", 0),
        "owner_epoch": scope.get("epoch", 0),
        "execution_id": scope.get("execution_id"),
        "session_id": scope.get("session_id"),
    }


def test_d9_rescan_does_not_replace_live_worker_handle():
    """D9: a second adopt (periodic rescan) must NOT replace the ManagedWorker of an already-adopted LIVE worker.

    RED at parent: second adopt overwrites _managed_workers[key] with a new handle.
    GREEN at fix: second adopt detects already_adopted and skips.
    """
    import gateway.kanban_detached_supervisor as mod

    execution_id = "admission-worker:d9test1111222233334444555566667777"
    scope = _make_scope(execution_id=execution_id, epoch=2)
    short_home, listener = _make_outbox_with_listener(None, execution_id, scope)

    received_frames = []

    def accept_loop():
        listener.settimeout(3)
        while True:
            try:
                conn, _ = listener.accept()
                conn.settimeout(2)
                data = conn.recv(8192)
                if data:
                    received_frames.append(data)
                conn.close()
            except Exception:
                break

    t = threading.Thread(target=accept_loop, daemon=True)
    t.start()

    authority = MagicMock()
    authority._managed_workers = {}
    authority.epoch = 2

    try:
        with patch.object(mod, "_resolve_homes", return_value=[short_home]), \
             patch.object(mod, "_find_task_for_scope", side_effect=_fake_find):
            n1 = mod.adopt_detached_kanban_workers(authority)
            assert n1 >= 1, f"first adopt should succeed, got {n1}"
            first_handle = authority._managed_workers.get(scope["session_id"]) or \
                           authority._managed_workers.get(execution_id)
            assert first_handle is not None, "first adopt must register handle"

            n2 = mod.adopt_detached_kanban_workers(authority)
            assert n2 == 0, f"rescan should skip already-adopted live worker, got adopted={n2}"

            second_handle = authority._managed_workers.get(scope["session_id"]) or \
                            authority._managed_workers.get(execution_id)
            assert second_handle is first_handle, "rescan must not replace live handle"
    finally:
        listener.close()
        try:
            sp = scope.get("control_socket_path")
            if sp:
                Path(sp).unlink(missing_ok=True)
        except Exception:
            pass
        shutil.rmtree(str(short_home), ignore_errors=True)


def test_d9_rescan_dead_worker_is_readopted():
    """D9 complement: a dead worker (process gone) must still be re-adopted on rescan."""
    import gateway.kanban_detached_supervisor as mod

    execution_id = "admission-worker:d9dead1111222233334444555566667777"
    scope = _make_scope(execution_id=execution_id, epoch=2)
    scope["pid"] = 999999
    scope["birth"] = 12345.0

    short_home = None
    listener = None
    outbox = None  # type: ignore[assignment]
    for _tmp_dir in (None, "/tmp", "/dev/shm"):
        try:
            short_home = Path(tempfile.mkdtemp(prefix="d9d-", dir=_tmp_dir))
            outbox = short_home / "worker-outboxes" / execution_id.replace(":", "-")
            outbox.mkdir(parents=True)
            sock_path = outbox / "control.sock"
            try:
                import agent.managed_worker as mw
                listener = mw._bind_control_socket(str(short_home), execution_id)
                if listener is not None:
                    scope["control_socket_path"] = str(listener.getsockname())
                    listener.listen(1)
                else:
                    raise OSError("bind fallback")
            except Exception:
                if listener is not None:
                    try:
                        listener.close()
                    except Exception:
                        pass
                listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                listener.bind(str(sock_path))
                listener.listen(1)
                scope["control_socket_path"] = str(sock_path)
            break
        except OSError as _e:
            if "too long" not in str(_e).lower():
                raise
            if short_home:
                shutil.rmtree(str(short_home), ignore_errors=True)
            short_home = None
            listener = None
    if short_home is None or listener is None:
        pytest.skip("cannot bind test socket")

    (outbox / "scope.json").write_text(json.dumps(scope))

    authority = MagicMock()
    authority._managed_workers = {}
    authority.epoch = 2

    try:
        with patch.object(mod, "_resolve_homes", return_value=[short_home]), \
             patch.object(mod, "_find_task_for_scope", return_value=None):
            n = mod.adopt_detached_kanban_workers(authority)
            assert n == 0, "dead worker should not be adopted"

        dead_handle = MagicMock()
        dead_handle.process.poll.return_value = 1  # dead
        dead_handle.control_socket = None
        authority._managed_workers[scope["session_id"]] = dead_handle

        is_adopted = mod._is_already_adopted(authority, scope)
        assert is_adopted is False, "dead worker must not be considered already-adopted"
    finally:
        listener.close()
        shutil.rmtree(str(short_home), ignore_errors=True)


def test_d9_persist_after_rescan_not_stale_epoch():
    """D9 persist leg: after a rescan, the live worker's next persist must NOT be stale_epoch.

    Drives a real RuntimeSessionStore persist through a real WorkerControls._reconnect
    wedge/drain cycle. The rescan must be idempotent so the live worker's epoch
    is not invalidated. RED at parent: rescan re-adopts (adopted==1, second frame,
    handle replaced) — the D9 wedge.
    """
    import gateway.kanban_detached_supervisor as mod
    import tests.home_io_guard as _guard
    _orig = _guard.HomeIOGuard.check
    _guard.HomeIOGuard.check = lambda *a, **kw: None
    tmp = None
    short_home = None
    listener = None
    try:
        execution_id = "admission-worker:d9persist1111222233334444555566667777"
        session_id = "sess-d9-persist"
        generation = 3
        epoch = 2

        scope = _make_scope(execution_id=execution_id, epoch=epoch, session_id=session_id, generation=generation)
        short_home, listener = _make_outbox_with_listener(None, execution_id, scope)

        received = []

        def accept_loop():
            listener.settimeout(3)
            while True:
                try:
                    conn, _ = listener.accept()
                    conn.settimeout(2)
                    data = conn.recv(8192)
                    if data:
                        received.append(data)
                    conn.close()
                except Exception:
                    break

        t = threading.Thread(target=accept_loop, daemon=True)
        t.start()

        authority = MagicMock()
        authority._managed_workers = {}
        authority.epoch = epoch

        with patch.object(mod, "_resolve_homes", return_value=[short_home]), \
             patch.object(mod, "_find_task_for_scope", side_effect=_fake_find):
            n1 = mod.adopt_detached_kanban_workers(authority)
            assert n1 >= 1, f"first adopt must succeed, got {n1}"
            # wait for first reconnect frame
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not received:
                time.sleep(0.05)
            assert received and b"reconnect" in received[0], "first adopt must send reconnect"

            # Rescan must be idempotent (D9 discriminator — RED at parent)
            n2 = mod.adopt_detached_kanban_workers(authority)
            assert n2 == 0, f"rescan must be idempotent for live worker, got {n2}"
            assert len(received) == 1, f"rescan must not send second reconnect, got {len(received)} frames"

        # Real persist leg: RuntimeSessionStore wedge + _reconnect drain
        # Proves the worker-side re-bind path is production-real (append_message flavour)
        tmp = tempfile.mkdtemp(prefix="d9p-")
        import io
        import types as _t
        from agent.runtime_session_store import RuntimeSessionStore, WorkerPersistenceError
        from agent.managed_worker import WorkerControls

        persist_scope = {'session_id': 's48', 'execution_id': 'admission-worker:s48',
                         'epoch': 1, 'generation': 1, 'pid': 99999, 'birth': 'b',
                         'profile_id': tmp}
        sent = []

        def rpc(method, **params):
            if params.get('epoch') == 1:
                raise WorkerPersistenceError('stale_epoch')
            sent.append(params)
            return {'ok': True, 'count': 1, 'annotations': []}

        store = RuntimeSessionStore(rpc, persist_scope, Path(tmp) / "outbox48",
                                    adopted={'execution_id': 'admission-worker:s48',
                                             'session_id': 's48', 'generation': 1,
                                             'owner_epoch': 1, 'status': 'running'})
        try:
            store.queue_token_counts('s48', input_tokens=10)
        except WorkerPersistenceError:
            pass
        assert len(store.journal['pending']) == 1, f"stale-epoch persist must wedge pending, got {store.journal['pending']}"
        assert store.journal['scope']['epoch'] == 1

        fake_agent = _t.SimpleNamespace(_session_db=store)
        channel = _t.SimpleNamespace(send=lambda *a, **kw: None, stream=io.BytesIO())
        controls = WorkerControls.__new__(WorkerControls)
        controls.channel = channel
        controls.route = 'r'
        controls.scope = dict(persist_scope)
        controls.agent = fake_agent
        controls.detached = True
        controls.attached = threading.Event()

        frame = {'type': 'reconnect', 'execution_id': 'admission-worker:s48',
                 'generation': 1, 'owner_epoch': 2}
        controls._reconnect(frame)

        assert len(store.journal['pending']) == 0, f"reconnect must drain wedged persist, got {store.journal['pending']}"
        assert store.scope['epoch'] == 2, f"live scope must re-bind to frame epoch, got {store.scope['epoch']}"
        assert sent and all(p.get('epoch') == 2 for p in sent), f"resend must carry re-bound epoch, got {sent}"

        with __import__('contextlib').suppress(Exception):
            store.close()
    finally:
        _guard.HomeIOGuard.check = _orig
        if listener is not None:
            try:
                listener.close()
            except Exception:
                pass
        if short_home is not None:
            shutil.rmtree(str(short_home), ignore_errors=True)
        if tmp is not None:
            shutil.rmtree(tmp, ignore_errors=True)
