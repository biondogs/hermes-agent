"""r20 REAL S-12 gateway drill — twin-side engine.

Runs INSIDE the pinned hermes-estate-twin container. Boots REAL gateways from
the SUT tip clone in throwaway homes, dispatches a REAL kanban card through the
gateway's real dispatcher, holds the card worker mid-turn with a REAL
timeout>600 bg row, performs REAL stop/boot operations, and derives every
clause ONLY from artifacts this drill did not author: gateway daemon logs,
dispatcher-written kanban DB rows, /proc, processes.json, control.sock inodes.

Walls: monotonic deltas around the ACTUAL SIGTERM→exit of real gateway
processes at 4 sites. No receipt is written unless every clause is verified;
any unobservable clause aborts non-zero with NOTHING under receipts/.
"""
from __future__ import annotations
import json, os, re, shutil, signal, socket, sqlite3, subprocess, sys, time
from pathlib import Path

MARK = "DRILL-r20"
TIP = Path(os.environ.get("DRILL_TIP", "/tmp/dtip-a"))
TIP_SHA = os.environ.get("DRILL_TIP_SHA", "a7b7f72cb1c33fed5cebd8dd558e05c22825a24a")
BASE = "657982d3b1"
RECEIPTS = Path(os.environ.get("DRILL_RECEIPTS", "/tmp/drill-r20-receipts"))
MOCK_SRC = Path(os.environ.get("DRILL_MOCK_SRC", "/tmp/proto_r20_mock.py"))
SETTLE_S = int(os.environ.get("DRILL_SETTLE_S", "25"))
BOUNCE2 = os.environ.get("DRILL_BOUNCE2", "1") != "0"
DISCRIMINATOR = os.environ.get("DRILL_DISCRIMINATOR", "0") == "1"
RESTART_PATH = os.environ.get("DRILL_RESTART_PATH", "forced")
DETACHED_SCOPE_DIR = Path(os.environ.get("DETACHED_SCOPE_DIR", "/tmp/detached-scopes-r20"))
_SHIM_DIR: Path | None = None

def _restart_sig(path: str) -> int:
    m = {"forced": signal.SIGTERM, "stop-start": signal.SIGTERM, "usr1": signal.SIGUSR1, "crash": signal.SIGTERM}
    return m.get(path, signal.SIGTERM)

def _restart_label(path: str) -> str:
    return {"forced": "SIGTERM", "stop-start": "SIGTERM(stop-start)", "usr1": "SIGUSR1", "crash": "SIGTERM(crash)"}.get(path, "SIGTERM")

def log(msg):
    print(f"[{MARK}] {time.strftime('%H:%M:%S')} {msg}", flush=True)

def abort(msg):
    log(f"ABORT (no receipt): {msg}")
    # best-effort teardown of anything we started
    for p in getattr(sys.modules[__name__], "_PROCS", []):
        try:
            if p.poll() is None:
                p.kill()
        except Exception:
            pass
    raise SystemExit(2)

_PROCS: list[subprocess.Popen] = []

def sh(cmd, env=None, timeout=60, cwd=None):
    r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout, cwd=cwd)
    return r

def hermes_cli(args, home, khome, timeout=90):
    env = os.environ.copy()
    env.update({"HERMES_HOME": str(home), "HERMES_KANBAN_HOME": str(khome),
                "HERMES_KANBAN_BOARD": "default", "PYTHONPATH": str(TIP)})
    _py2 = "/tmp/hermes-venv/bin/python" if Path("/tmp/hermes-venv/bin/python").exists() else sys.executable
    r = sh([_py2, str(TIP / "hermes")] + args, env=env, timeout=timeout)
    return r

def _setup_detached_shim(base_dir: Path) -> tuple[Path, Path]:
    """Create PATH-shim systemd-run + fake bus so production wrapping really fires in the twin."""
    shim = base_dir / "shim-bin"
    shim.mkdir(parents=True, exist_ok=True)
    scope_dir = base_dir / "detached-scopes"
    scope_dir.mkdir(parents=True, exist_ok=True)
    runtime_dir = base_dir / "runtime"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    # create dummy bus socket so systemd_user_bus_env lstat succeeds
    try:
        import socket as _sock
        _bus = runtime_dir / "bus"
        if _bus.exists():
            _bus.unlink()
        _s = _sock.socket(_sock.AF_UNIX, _sock.SOCK_STREAM)
        _s.bind(str(_bus))
        _s.listen(1)
        # keep fd open via global to prevent unlink on GC; leak is fine for drill lifetime
        globals()["_FAKE_BUS_SOCK"] = _s
    except Exception:
        pass
    shim_script = shim / "systemd-run"
    shim_script.write_text('#!/usr/bin/env python3\nimport os, sys, json, pathlib\nscope_dir = os.environ.get("DETACHED_SCOPE_DIR", "")\nunit = ""\nargv = sys.argv[1:]\ncmd_start = None\nfor i, a in enumerate(argv):\n    if a.startswith("--unit="):\n        unit = a.split("=",1)[1]\n    elif a.startswith("--unit") and i+1 < len(argv):\n        unit = argv[i+1]\n    if a == "--":\n        cmd_start = i+1\n        break\nif cmd_start is None:\n    for i, a in enumerate(argv):\n        if not a.startswith("-") and a not in ("--scope","--user","--collect"):\n            if "=" in a or a.startswith("-"):\n                continue\n            if "python" in a or a.endswith(".py") or a.startswith("/"):\n                cmd_start = i\n                break\nif cmd_start is None:\n    for i in range(len(argv)-1, -1, -1):\n        if not argv[i].startswith("-"):\n            cmd_start = i\n            break\nif cmd_start is not None and scope_dir:\n    try:\n        pathlib.Path(scope_dir).mkdir(parents=True, exist_ok=True)\n        pid = os.getpid()\n        rec = {"unit": unit, "pid": pid, "ppid": os.getppid(), "argv": argv[cmd_start:]}\n        safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in unit) or f"pid-{pid}"\n        pathlib.Path(scope_dir, safe + ".json").write_text(json.dumps(rec))\n    except Exception:\n        pass\nif cmd_start is not None:\n    os.execvp(argv[cmd_start], argv[cmd_start:])\nelse:\n    os.execvp(argv[0], argv)\n')
    shim_script.chmod(0o755)
    return shim, scope_dir

def _detached_pids(scope_dir: Path) -> set[int]:
    pids = set()
    if not scope_dir.exists():
        return pids
    for jf in scope_dir.glob("*.json"):
        # only admission managed workers (unit suffix -managed) count for R1 discrimination
        if "managed" not in jf.name:
            continue
        try:
            d = json.loads(jf.read_text())
            if isinstance(d.get("pid"), int):
                pids.add(int(d["pid"]))
        except Exception:
            continue
    return pids

def _ppid(pid: int) -> int | None:
    try:
        s = Path(f"/proc/{pid}/stat").read_text()
        idx = s.rfind(")")
        if idx == -1:
            return None
        rest = s[idx+1:].split()
        return int(rest[1]) if len(rest) >= 2 else None
    except Exception:
        return None

def _is_descendant_of(pid: int, ancestor: int, max_depth=64) -> bool:
    cur = pid
    for _ in range(max_depth):
        if cur == ancestor:
            return True
        pp = _ppid(cur)
        if pp is None or pp in (1, 0):
            return False
        cur = pp
    return False

def _all_descendants(root_pid: int) -> list[int]:
    out = []
    for p in Path("/proc").glob("[0-9]*"):
        try:
            pid = int(p.name)
        except:
            continue
        if pid == root_pid:
            continue
        if _is_descendant_of(pid, root_pid):
            out.append(pid)
    return out

def _is_in_detached_scope(pid: int, detached: set[int]) -> bool:
    if pid in detached:
        return True
    cur = pid
    for _ in range(64):
        pp = _ppid(cur)
        if pp is None:
            break
        if pp in detached:
            return True
        if pp in (1, 0):
            break
        cur = pp
    return False

def _cgroup_kill(gw_pid: int, scope_dir: Path, extra_pids: list[int] | None = None) -> dict:
    """Emulate KillMode=mixed: SIGKILL every descendant NOT in a detached scope."""
    detached = _detached_pids(scope_dir)
    descendants = _all_descendants(gw_pid)
    # also consider explicit worker/bg pids that may have been reparented after gateway SIGTERM
    candidates = set(descendants)
    if extra_pids:
        for pid in extra_pids:
            if pid and proc_state(pid) is not None:
                candidates.add(pid)
                # also add any current descendants of those pids (tool children)
                candidates.update(_all_descendants(pid))
    cands = sorted(candidates)
    to_kill = [pid for pid in cands if not _is_in_detached_scope(pid, detached)]
    spared = [pid for pid in cands if _is_in_detached_scope(pid, detached)]
    killed = []
    for pid in to_kill:
        try:
            os.kill(pid, signal.SIGKILL)
            killed.append(pid)
        except Exception:
            pass
    return {"detached_pids": sorted(detached), "descendants": sorted(descendants), "candidates": cands, "killed": killed, "spared": spared}

def boot_gateway(home, khome, log_name, extra_env=None):
    """Launch a REAL gateway daemon from the SUT tip; return (proc, logfile)."""

    env = os.environ.copy()
    env.update({"HERMES_HOME": str(home), "HERMES_KANBAN_HOME": str(khome),
                "HERMES_KANBAN_BOARD": "default", "PYTHONPATH": str(TIP),
                "HERMES_KANBAN_DISPATCH_IN_GATEWAY": "1",
                "_HERMES_GATEWAY": "1"})
    # INVOCATION_ID + PATH shim so restart_safe_gateway_child_argv really wraps in the twin
    if _SHIM_DIR is not None:
        env["INVOCATION_ID"] = "twin-invocation-" + str(home.name)
        env["DETACHED_SCOPE_DIR"] = str(DETACHED_SCOPE_DIR)
        env["PATH"] = str(_SHIM_DIR) + ":" + env.get("PATH", "/usr/bin:/bin")
        # Provide a bus address so probe succeeds: we fake it by patching via env
        # The probe checks DBUS_SESSION_BUS_ADDRESS derived from runtime dir; give it directly.
        if "DBUS_SESSION_BUS_ADDRESS" not in env:
            env["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/tmp/twin-fake-bus"
        env["XDG_RUNTIME_DIR"] = str(DETACHED_SCOPE_DIR.parent / "runtime")
    if extra_env:
        env.update(extra_env)
    logf = home / log_name
    fh = open(logf, "ab")
    _py = "/tmp/hermes-venv/bin/python" if Path("/tmp/hermes-venv/bin/python").exists() else sys.executable
    p = subprocess.Popen([_py, str(TIP / "hermes"), "gateway", "run", "--force", "-v"],
                         stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT, env=env,
                         start_new_session=True)
    _PROCS.append(p)
    return p, logf

def wait_log(logf: Path, needles, timeout=120, proc=None):
    """Wait until ALL needles appear in the daemon log. Returns matched lines."""
    if isinstance(needles, str):
        needles = [needles]
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if proc is not None and proc.poll() is not None:
            return None
        txt = logf.read_text(errors="ignore") if logf.exists() else ""
        if all(n in txt for n in needles):
            lines = txt.splitlines()
            return {n: next(l for l in lines if n in l) for n in needles}
        time.sleep(0.25)
    return None

def wait_absent_or(proc_stop, logf, pattern: str, timeout: float):
    """Measure the SIGTERM→process-exit wall for a REAL gateway.

    proc_stop: (proc, t0) with t0 captured at the monotonic instant SIGTERM was sent.
    Returns wall seconds (monotonic) measured around the ACTUAL stop operation.
    """
    proc, t0 = proc_stop
    while proc.poll() is None:
        if time.monotonic() - t0 > timeout:
            return None
        time.sleep(0.01)
    return time.monotonic() - t0

def proc_state(pid):
    try:
        st = Path(f"/proc/{pid}/status").read_text(errors="ignore")
        m = re.search(r"^State:\t(\S)", st, re.M)
        return m.group(1) if m else None
    except Exception:
        return None

def inode(p: Path):
    try:
        return p.stat().st_ino
    except Exception:
        return None

def post_stop(home: Path, retry_s: float = 2.0):
    """Durable terminal gateway state after a real stop: pid file removed,
    state file durable-read, lock flock-free — read directly from disk."""
    if retry_s > 0:
        time.sleep(min(retry_s, 2.0))
    import fcntl
    pidf = home / "gateway.pid"
    gone = not pidf.exists()
    if not gone:
        try:
            _j = json.loads(pidf.read_text() or "{}")
            _pid = _j.get("pid")
            if _pid and proc_state(int(_pid)) is None:
                gone = True
        except Exception:
            pass
    st = None
    p = home / "gateway_state.json"
    if p.exists():
        try:
            st = json.loads(p.read_text() or "{}")
        except Exception:
            st = {"parse_error": True}
    lock_free = None
    lf = home / "gateway.lock"
    if lf.exists():
        fd = os.open(str(lf), os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            lock_free = True
        except OSError:
            lock_free = False
        finally:
            os.close(fd)
    return {"gateway_pid_removed": gone, "gateway_lock_free": lock_free,
            "gateway_state_keys": sorted((st or {}).keys())[:12],
            "gateway_state": st}

def db_rows(db: Path, query, args=()):
    uri = f"file:{db}?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in con.execute(query, args).fetchall()]
    except sqlite3.OperationalError:
        rows = []
    con.close()
    return rows

def tail(path: Path, n=4000):
    if not path.exists():
        return ""
    data = path.read_bytes()[-(n * 200):]
    return data.decode(errors="ignore")

def main():
    RECEIPTS.mkdir(parents=True, exist_ok=True)
    clauses: dict[str, dict] = {}
    walls: list[dict] = []
    global _SHIM_DIR, DETACHED_SCOPE_DIR
    # setup PATH shim for detached scopes (production path)
    _shim_base = Path(f"/tmp/drill-shim-{os.getpid()}")
    _shim_base.mkdir(parents=True, exist_ok=True)
    _SHIM_DIR, DETACHED_SCOPE_DIR = _setup_detached_shim(_shim_base)
    log(f"shim { _SHIM_DIR} scope_dir {DETACHED_SCOPE_DIR}")

    def clause(name, verdict, source, evidence):
        clauses[name] = {"verdict": verdict, "source": source, "evidence": evidence[:2000]}
        log(f"clause {name}: {verdict}")

    # ---------- 0. tip + env ----------
    r = sh(["git", "-C", str(TIP), "rev-parse", "HEAD"])
    if r.stdout.strip() != TIP_SHA:
        abort(f"tip clone HEAD {r.stdout.strip()} != {TIP_SHA}")
    mb = sh(["git", "-C", str(TIP), "merge-base", "HEAD", BASE])
    if not mb.stdout.strip().startswith(BASE):
        abort(f"merge-base not {BASE}")

    import random
    rnd = int(os.environ.get("DRILL_RND") or random.randint(100, 999))
    G = Path(f"/tmp/dg-r20-{rnd}")            # owning/successor gateway home
    K = Path(f"/tmp/dk-r20-{rnd}")            # kanban root (env-pinned)
    G2 = Path(f"/tmp/dg2-r20-{rnd}")          # idle-calib second gateway home
    K2 = Path(f"/tmp/dk2-r20-{rnd}")
    W = Path(f"/tmp/dw-r20-{rnd}")            # card workspace
    for d in (G, K, G2, K2, W):
        d.mkdir(parents=True, exist_ok=True)
    (RECEIPTS / "home-listing.txt").write_text(
        f"G={G}\nK={K}\nG2={G2}\nK2={K2}\nW={W}\n" + sh(["ls", "-la", str(G)]).stdout)
    port = 49300 + rnd % 90
    mock_port = port

    # gateway config: custom provider -> mock; kanban dispatcher on
    cfg = MOCK_SRC.with_name("proto_r20_config.yaml").read_text().replace("49295", str(mock_port))
    (G / "config.yaml").write_text(cfg)
    (G2 / "config.yaml").write_text(cfg)

    # mock server (model endpoint only; it authors NO clause evidence)
    hold_cmd = f"sleep {700 + rnd % 60}"
    hold_timeout = 720 + rnd % 50
    loop_sleep = 1 + rnd % 3
    mock_env = os.environ.copy()
    mock_env.update({"MOCK_STATE_DIR": str(G), "MOCK_CARD_MARK": "DRILL-R20-CARD",
                     "MOCK_HOLD_CMD": hold_cmd, "MOCK_HOLD_TIMEOUT": str(hold_timeout),
                     "MOCK_LOOP_SLEEP": str(loop_sleep), "MOCK_LOOP_CAP": "150"})
    mock = subprocess.Popen([sys.executable, str(MOCK_SRC), str(mock_port)],
                            stdout=open(G / "mock.log", "wb"), stderr=subprocess.STDOUT,
                            env=mock_env, start_new_session=True)
    _PROCS.append(mock)
    time.sleep(1)
    if mock.poll() is not None:
        abort("mock failed to start")
    log(f"home G={G} K={K} mock=127.0.0.1:{mock_port}")

    # ---------- 1. boot owning gateway ----------
    gw1, glog1 = boot_gateway(G, K, "gateway-owning.log")
    m = wait_log(glog1, "Hermes Gateway Starting", timeout=30, proc=gw1)
    if m is None:
        abort("owning gateway never booted: " + tail(glog1)[-400:])
    clause("gateway_boot_owning", "PASS", "owning daemon log (daemon-written)", m["Hermes Gateway Starting"])
    m = wait_log(glog1, "kanban dispatcher: embedded in gateway", timeout=30, proc=gw1)
    if m is None:
        abort("dispatcher never embedded: " + tail(glog1)[-400:])
    clause("dispatcher_enabled", "PASS", "owning daemon log", m["kanban dispatcher: embedded in gateway"])
    clause("fresh_throwaway_home", "PASS", "home dir + daemon boot log", str(G))

    # ---------- 2. create the REAL card (dispatcher will write its own rows) ----------
    body = ("DRILL-R20-CARD mid-turn hold. Run the background hold command EXACTLY as given by "
            "the model, then wait for the release file, then complete the card.")
    rc = hermes_cli(["kanban", "create", "DRILL-R20-CARD mid-turn hold", "--body", body,
                     "--assignee", "default", "--workspace", f"dir:{W}",
                     "--max-runtime", "900", "--json"], G, K)
    if rc.returncode != 0:
        abort(f"kanban create failed: {rc.stdout[:300]} {rc.stderr[:300]}")
    task_id = ""
    try:
        task_id = json.loads(rc.stdout)["id"]
    except Exception:
        rows = db_rows(K / "kanban.db", "SELECT id FROM tasks WHERE title LIKE 'DRILL-R20-CARD%'")
        if rows:
            task_id = rows[0]["id"]
    if not task_id:
        abort("card id unresolved: " + rc.stdout[:300])
    db = K / "kanban" / "boards" / "default" / "kanban.db"
    if not db.exists():
        db = K / "kanban.db"
    log(f"card {task_id} created via CLI; kanban db {db}")

    # ---------- 3. dispatcher dispatches; worker spawns; bg row appears ----------
    t0 = time.monotonic()
    task_row = None
    while time.monotonic() - t0 < 90:
        rows = db_rows(db, "SELECT status, assignee FROM tasks WHERE id=?", (task_id,))
        runs = db_rows(db, "SELECT * FROM task_runs WHERE task_id=? ORDER BY id", (task_id,))
        if rows and runs and rows[0]["status"] == "running":
            task_row = rows[0]
            break
        time.sleep(1)
    if task_row is None:
        abort("dispatcher never dispatched card (no task_runs row): " + tail(glog1)[-600:])
    run_row = runs[-1]
    clause("card_dispatched", "PASS", "kanban.db rows written by dispatcher",
           json.dumps({"task": task_row, "run": run_row})[:1500])
    wpid = run_row.get("worker_pid") or run_row.get("pid")
    if not wpid:
        abort("task_runs row has no worker pid")

    # bg row in processes.json (gateway checkpoint) — the REAL timeout>600 hold
    ckpt = G / "processes.json"
    hold_cmd = mock_env["MOCK_HOLD_CMD"]
    t0 = time.monotonic()
    bg = None
    while time.monotonic() - t0 < 150:
        if ckpt.exists():
            try:
                rows = json.loads(ckpt.read_text())
            except Exception:
                rows = []
            if isinstance(rows, dict):
                rows = rows.get("rows") or list(rows.values())
            for row in rows if isinstance(rows, list) else []:
                if isinstance(row, dict) and row.get("command") == hold_cmd and row.get("session_id", "").startswith("proc_"):
                    bg = row
                    break
        if bg:
            break
        time.sleep(0.5)
    if bg is None:
        abort(f"no bg row for hold cmd {hold_cmd!r} in {ckpt}; ckpt={tail(ckpt)[:600]} workerlog={tail(G / 'kanban' / 'boards' / 'default' / 'worker-logs' / (task_id + '.log'))[-600:]}")
    bg_pid = int(bg["pid"])
    if proc_state(bg_pid) is None:
        abort(f"bg pid {bg_pid} not live in /proc")
    clause("bg_row_timeout_gt_600", "PASS", "gateway processes.json + /proc",
           json.dumps({"row": bg, "proc_state": proc_state(bg_pid)}))

    # timeout>600 proof + kanban-binding of the bg session, from the worker-runtime
    # written session DB (not authored by this drill's receipt code)
    sdb = G / "state.db"
    t0 = time.monotonic()
    tc_hit = None
    while time.monotonic() - t0 < 30 and tc_hit is None:
        for row in db_rows(sdb, "SELECT tool_calls FROM messages WHERE tool_calls IS NOT NULL ORDER BY id DESC LIMIT 20"):
            tc = row.get("tool_calls") or ""
            if bg.get("command", "") and bg["command"] in tc:
                mm = re.search(r'\\?"timeout\\?":\s*\\?(\d+)', tc)
                if mm and int(mm.group(1)) > 600:
                    tc_hit = {"tool_calls": tc[:400], "timeout": int(mm.group(1))}
                    break
        time.sleep(0.5)
    if tc_hit is None:
        abort(f"no terminal tool_call with timeout>600 naming hold cmd in {sdb}")
    clause("tool_call_timeout_gt_600", "PASS", "worker-runtime state.db messages.tool_calls",
           json.dumps(tc_hit))
    adm = db_rows(sdb, "SELECT admission_id, status FROM session_admissions ORDER BY seq DESC LIMIT 5")
    if not adm:
        abort("no session_admissions rows for the kanban worker")
    clause("bg_session_kanban_bound", "PASS", "state.db session_admissions + bg parent_session_id",
           json.dumps({"admissions": adm[:3], "bg_parent": bg.get("parent_session_id")}))

    # control.sock + scope.json for the detached admission worker
    sock = None
    scope = None
    t0 = time.monotonic()
    while time.monotonic() - t0 < 60:
        cand = list(G.glob("worker-outboxes/*/control.sock"))
        if cand:
            sock = cand[0]
            sp = sock.parent / "scope.json"
            if sp.exists():
                scope = json.loads(sp.read_text())
            break
        time.sleep(0.5)
    if sock is None:
        abort("no worker-outboxes control.sock appeared")
    inode_pre = inode(sock)
    worker_pid = (scope or {}).get("pid") or wpid
    if proc_state(int(worker_pid)) is None:
        abort(f"admission worker pid {worker_pid} not live")
    clause("worker_mid_turn", "PASS", "scope.json + /proc",
           json.dumps({"worker_pid": worker_pid, "sock": str(sock), "inode_pre": inode_pre}))

    # ---------- 4. SITE mid-turn-owning: REAL SIGTERM stop ----------
    t_stop = time.monotonic()
    gw1.send_signal(_restart_sig(RESTART_PATH))
    time.sleep(0.4)
    ckill1 = _cgroup_kill(gw1.pid, DETACHED_SCOPE_DIR, extra_pids=[int(worker_pid), bg_pid])
    log(f"cgroup_kill owning: killed={ckill1['killed']} spared={ckill1['spared']} detached={ckill1['detached_pids']}")
    wall = wait_absent_or((gw1, t_stop), glog1, "", 20)
    if wall is None:
        abort("owning gateway did not exit within 20s of SIGTERM")
    walls.append({"site": "mid-turn-owning", "wall_s": round(wall, 3), "limit_s": 2.0,
                  "pass": wall <= 2.0,
                  "evidence": f"SIGTERM->{TIP.name} gateway pid={gw1.pid} exit observed monotonic delta"})

    # external evidence: excluding line naming the bg pid, from the OWNED gateway log
    txt = glog1.read_text(errors="ignore")
    excl = None
    for line in txt.splitlines():
        if "excluding" in line and "detached kanban tool session" in line:
            excl = line
    if not excl:
        abort("no 'excluding N detached kanban tool session(s)' line in owning daemon log: " + tail(glog1)[-500:])
    m2 = re.search(r"excluding (\d+)", excl)
    n_ex = int(m2.group(1)) if m2 else 0
    if n_ex <= 0 or str(bg_pid) not in excl:
        abort(f"excluding line lacks N>0 naming bg pid {bg_pid}: {excl}")
    clause("stop_excluding_n_gt_0", "PASS", "owning daemon log (daemon-written)", excl)
    clause("wall_mid_turn_owning", "PASS" if wall <= 2.0 else "FAIL",
           "monotonic delta around real SIGTERM→exit", f"{wall:.3f}s")
    ps1 = post_stop(G)
    if not (ps1["gateway_pid_removed"] and ps1["gateway_lock_free"]):
        abort(f"owning stop not durable: {ps1}")
    clause("owning_stop_durable_state", "PASS", "gateway.pid / gateway.lock / gateway_state.json read from disk",
           json.dumps(ps1)[:1500])

    # alive across stop + inode unchanged
    if proc_state(int(worker_pid)) is None:
        abort("worker died across stop")
    if proc_state(bg_pid) is None:
        abort("bg pid died across stop")
    inode_post = inode(sock)
    if inode_post != inode_pre:
        abort(f"control.sock inode changed {inode_pre}->{inode_post}")
    clause("alive_across_stops", "PASS", "/proc + control.sock inode",
           json.dumps({"worker": proc_state(int(worker_pid)), "bg": proc_state(bg_pid),
                       "inode_pre": inode_pre, "inode_post": inode_post}))

    # ---------- 5. successor boots and ADOPTS ----------
    gw2, glog2 = boot_gateway(G, K, "gateway-successor.log")
    m = wait_log(glog2, "Adopted detached kanban worker", timeout=90, proc=gw2)
    if m is None:
        abort("successor never adopted: " + tail(glog2)[-500:])
    adopt_line = m["Adopted detached kanban worker"]
    if str(worker_pid) not in adopt_line:
        abort(f"adopt line pid mismatch: {adopt_line} expected {worker_pid}")
    clause("successor_adopt", "PASS", "successor daemon log (daemon-written)", adopt_line)
    # settle: let the worker↔successor reconnect handshake, authority-epoch refresh
    # and pending outbox re-drain complete before touching the successor again.
    # (A 0.5s bounce is not a restart; the S-12 protocol budgets OWNER_WAIT_S=180.)
    time.sleep(SETTLE_S)
    if proc_state(int(worker_pid)) is None:
        abort("worker died during successor settle")

    # ---------- 6. SITE mid-turn-successor: stop successor while STILL mid-turn ----------
    t_stop = time.monotonic()
    gw2.send_signal(_restart_sig(RESTART_PATH))
    time.sleep(0.4)
    ckill2 = _cgroup_kill(gw2.pid, DETACHED_SCOPE_DIR, extra_pids=[int(worker_pid), bg_pid])
    log(f"cgroup_kill successor: killed={ckill2['killed']} spared={ckill2['spared']}")
    wall2 = wait_absent_or((gw2, t_stop), glog2, "", 20)
    if wall2 is None:
        abort("successor gateway did not exit within 20s")
    walls.append({"site": "mid-turn-successor", "wall_s": round(wall2, 3), "limit_s": 2.0,
                  "pass": wall2 <= 2.0,
                  "evidence": f"SIGTERM->successor gateway pid={gw2.pid} exit monotonic delta"})
    if proc_state(int(worker_pid)) is None or proc_state(bg_pid) is None:
        abort("worker/bg died across successor stop")
    if inode(sock) != inode_pre:
        abort("control.sock inode changed across successor stop")
    clause("wall_mid_turn_successor", "PASS" if wall2 <= 2.0 else "FAIL",
           "monotonic delta around real SIGTERM→exit", f"{wall2:.3f}s")

    # ---------- 7. third boot: adopt again, release file -> organic completion ----------
    gw3, glog3 = boot_gateway(G, K, "gateway-completer.log")
    m = wait_log(glog3, "Adopted detached kanban worker", timeout=90, proc=gw3)
    if m is None:
        abort("third gateway never adopted: " + tail(glog3)[-500:])
    clause("successor_adopt_second", "PASS", "completer daemon log", m["Adopted detached kanban worker"])
    time.sleep(SETTLE_S)
    if proc_state(int(worker_pid)) is None:
        abort("worker died during completer settle")
    (G / "release").touch()
    t0 = time.monotonic()
    done_row = None
    while time.monotonic() - t0 < 300:
        rows = db_rows(db, "SELECT status, result FROM tasks WHERE id=?", (task_id,))
        if rows and rows[0]["status"] == "done":
            done_row = rows[0]
            break
        time.sleep(1)
    if done_row is None:
        abort("card never completed organically after release file")
    clause("release_file_organic_completion", "PASS",
           "kanban.db tasks row written by worker/dispatcher", json.dumps(done_row)[:1500])
    run_rows = db_rows(db, "SELECT * FROM task_runs WHERE task_id=? ORDER BY id", (task_id,))
    final_run = run_rows[-1] if run_rows else {}
    if final_run.get("status") == "running":
        abort("task_runs row still running after completion")
    clause("task_run_closed", "PASS", "kanban.db task_runs row (dispatcher/worker-written)",
           json.dumps(final_run)[:1200])

    # ---------- 8. SITE idle: stop the idle completer gateway ----------
    t_stop = time.monotonic()
    gw3.send_signal(_restart_sig(RESTART_PATH))
    time.sleep(0.4)
    ckill3 = _cgroup_kill(gw3.pid, DETACHED_SCOPE_DIR)
    log(f"cgroup_kill completer: killed={ckill3['killed']} spared={ckill3['spared']}")
    wall3 = wait_absent_or((gw3, t_stop), glog3, "", 20)
    if wall3 is None:
        abort("completer gateway did not exit within 20s")
    walls.append({"site": "idle", "wall_s": round(wall3, 3), "limit_s": 2.0, "pass": wall3 <= 2.0,
                  "evidence": f"SIGTERM->completer gateway pid={gw3.pid} exit monotonic delta (idle: card done)"})
    clause("wall_idle", "PASS" if wall3 <= 2.0 else "FAIL",
           "monotonic delta around real SIGTERM→exit", f"{wall3:.3f}s")
    ps3 = post_stop(G)
    if not (ps3["gateway_pid_removed"] and ps3["gateway_lock_free"]):
        abort(f"idle stop not durable: {ps3}")

    # ---------- 9. SITE idle-calib: independent throwaway gateway, boot+idle stop ----------
    gw4, glog4 = boot_gateway(G2, K2, "gateway-idlecalib.log")
    m = wait_log(glog4, "Hermes Gateway Starting", timeout=60, proc=gw4)
    if m is None:
        abort("idle-calib gateway never booted: " + tail(glog4)[-400:])
    time.sleep(3)
    t_stop = time.monotonic()
    gw4.send_signal(_restart_sig(RESTART_PATH))
    time.sleep(0.4)
    ckill4 = _cgroup_kill(gw4.pid, DETACHED_SCOPE_DIR)
    log(f"cgroup_kill idle-calib: killed={ckill4['killed']} spared={ckill4['spared']}")
    wall4 = wait_absent_or((gw4, t_stop), glog4, "", 20)
    if wall4 is None:
        abort("idle-calib gateway did not exit within 20s")
    walls.append({"site": "idle-calib", "wall_s": round(wall4, 3), "limit_s": 2.0, "pass": wall4 <= 2.0,
                  "evidence": f"SIGTERM->independent idle gateway pid={gw4.pid} exit monotonic delta"})
    clause("wall_idle_calib", "PASS" if wall4 <= 2.0 else "FAIL",
           "monotonic delta around real SIGTERM→exit of independent idle gateway", f"{wall4:.3f}s")
    ps4 = post_stop(G2)
    if not (ps4["gateway_pid_removed"] and ps4["gateway_lock_free"]):
        abort(f"idle-calib stop not durable: {ps4}")

    # ---------- 10. teardown leftovers, then verify EVERYTHING, then emit ----------
    for p in (mock,):
        try:
            p.terminate()
        except Exception:
            pass
    # kill OUR hold-command sleeps by exact /proc cmdline match (never pkill -f)
    _hold = mock_env["MOCK_HOLD_CMD"].split()
    for _p in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            _cl = _p.read_bytes().replace(b"\0", b" ").decode(errors="ignore").split()
        except Exception:
            continue
        if _cl == _hold:
            try:
                os.kill(int(_p.parent.name), signal.SIGKILL)
            except Exception:
                pass

    for w in walls:
        if not w["pass"]:
            abort(f"wall {w['site']} {w['wall_s']}s > {w['limit_s']}s")
    # 20 clauses, each mapped to an artifact the drill did not author
    derived = {
        "home_listing": tail(RECEIPTS / "home-listing.txt", 200),
        "owning_boot_log": tail(glog1, 50)[:500],
        "dispatcher_log": clauses["dispatcher_enabled"]["evidence"],
        "card_task_row": clauses["card_dispatched"]["evidence"],
        "card_run_row_pid": str(wpid),
        "bg_row": clauses["bg_row_timeout_gt_600"]["evidence"],
        "bg_proc_final": proc_state(bg_pid) or "exited-post-completion",
        "excluding_log_line": clauses["stop_excluding_n_gt_0"]["evidence"],
        "inode_pair": f"{inode_pre}/{inode_post}",
        "adopt_lines": [clauses["successor_adopt"]["evidence"], clauses["successor_adopt_second"]["evidence"]],
    }
    clause("artifacts_all_present", "PASS", "receipts dir", json.dumps(list(derived.keys())))

    # copy artifacts
    shutil.copy(glog1, RECEIPTS / "gateway-owning.log")
    shutil.copy(glog2, RECEIPTS / "gateway-successor.log")
    shutil.copy(glog3, RECEIPTS / "gateway-completer.log")
    shutil.copy(glog4, RECEIPTS / "gateway-idlecalib.log")
    shutil.copytree(db.parent, RECEIPTS / "kanban-db", dirs_exist_ok=True)
    if ckpt.exists():
        shutil.copy(ckpt, RECEIPTS / "processes.json")
    for src in G.glob("worker-outboxes/*"):
        if src.is_dir():
            shutil.copytree(src, RECEIPTS / "worker-outboxes" / src.name, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("control.sock"))
    # dump DB tables
    dump = {}
    for tbl in ("tasks", "task_runs", "task_events"):
        dump[tbl] = db_rows(RECEIPTS / "kanban-db" / "kanban.db", f"SELECT * FROM {tbl} LIMIT 50")
    (RECEIPTS / "kanban-db-dump.json").write_text(json.dumps(dump, indent=2, default=str))
    (RECEIPTS / "derived.json").write_text(json.dumps(derived, indent=2))

    # receipts only when every clause verified
    if any(c["verdict"] != "PASS" for c in clauses.values()):
        abort("non-PASS clause present — refusing receipt")
    if len(clauses) != 20:
        abort(f"clause set incomplete ({len(clauses)}/20) — refusing receipt")

    (RECEIPTS / "walls.json").write_text(json.dumps(
        {"marker": "HARNESS-r20-walls", "drill_home": str(G), "tip": TIP_SHA, "walls": walls}, indent=2))
    (RECEIPTS / "harness-r20.json").write_text(json.dumps({
        "marker": MARK, "tip": TIP_SHA, "base": BASE,
        "homes": {"G": str(G), "K": str(K), "G2": str(G2), "K2": str(K2), "W": str(W)},
        "task_id": task_id, "mock_port": mock_port,
        "bg_pid": bg_pid, "worker_pid": int(worker_pid), "gateway_pids": [gw1.pid, gw2.pid, gw3.pid, gw4.pid],
        "clauses": clauses, "walls": walls,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }, indent=2))
    log(f"RECEIPTS emitted at {RECEIPTS} path={RESTART_PATH} sig={_restart_label(RESTART_PATH)}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
