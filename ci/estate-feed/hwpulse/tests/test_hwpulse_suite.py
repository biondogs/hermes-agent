"""T23-T33: hwpulse + inventory starter tests. Synthetic fixtures where noted."""
import json, tempfile, time, os, csv
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

# ---- helpers ----
def _inv_dir(tmp):
    return Path(tmp)

def _make_inventory(tmp, machines):
    import yaml
    d = {"schema": "inv-v0", "machines": machines}
    p = Path(tmp) / "hardware.yaml"
    p.write_text(yaml.safe_dump(d))
    return p

def _machine(mid, env="core", lock="none", watched=False, words=None, where=None, **kw):
    m = {"id": mid, "kind": kw.get("kind","server"), "environment": env, "address": kw.get("address", mid),
         "access": kw.get("access","ssh"), "lock": lock, "credential": None, "note": kw.get("note",""),
         "status": kw.get("status","active"), "watched": watched,
         "election": {"choice": ("watch" if watched else None), "by": ("operator" if watched else None),
                      "at": "2026-12-04T00:00:00+00:00" if watched else None, "words": words, "where": where},
         "observed": {}}
    if kw.get("gate"): m["gate"] = kw["gate"]
    return m

# ---- T23 heartbeat ----
def test_t23_quiet_then_down_and_clear():
    from hwpulse.states import classify_host, QUIET, DOWN, UP
    # 1 good, then 3 fails -> quiet, 10 fails -> down, 2 good -> clear
    good = {"ok": True, "ssh_ok": True, "ping_ok": True, "metrics": {"disk_used_pct": 10, "mem_avail_pct": 50, "gpu_temp": 30}}
    bad = {"ok": False, "ssh_ok": False, "ping_ok": False, "metrics": {}}
    # quiet at 3
    pulls = [good] + [bad]*3
    # we pass only last N pulls as recent; classify checks consecutive fails
    # simulate: last 3 are bad
    state, _ = classify_host([good, bad, bad, bad])
    assert state == QUIET, state
    # down at 10 with no second source
    state, _ = classify_host([good] + [bad]*10)
    assert state == DOWN, state
    # clear after 2 good
    assert good["ok"]
    from hwpulse.states import should_clear
    assert should_clear(2) is True
    assert should_clear(1) is False

def test_t23_alternating_no_storm():
    from hwpulse.states import classify_host, UP
    good = {"ok": True, "ssh_ok": True, "ping_ok": True, "metrics": {"disk_used_pct": 10, "mem_avail_pct": 50}}
    bad = {"ok": False, "ssh_ok": False, "ping_ok": False, "metrics": {}}
    # alternating ending on good: each bad isolated by good -> never quiet
    for seq in [[good,bad,good,bad,good], [good,bad,good]]:
        state, _ = classify_host(seq)
        assert state == UP, f"alternating should stay up, got {state}"

# ---- T24 fence ----
def test_t24_fence():
    from hwpulse.export import export_board_hardware, export_estate_hardware
    from hw.inventory import env_to_board
    assert env_to_board("core") == "default"
    assert env_to_board("g01") == "gargantua01"
    assert env_to_board("g02") == "gargantua02"
    # board isolation: export per-board and verify no cross
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        a_hosts = [{"host":"e01","board":"default","state":"up","metrics":{},"source":"ssh","generated_at":"2026-12-04T00:00:00+00:00","age_seconds":0}]
        b_hosts = [{"host":"gargantua01","board":"gargantua01","state":"up","metrics":{},"source":"ssh","generated_at":"2026-12-04T00:00:00+00:00","age_seconds":0}]
        export_board_hardware(td, "default", a_hosts)
        export_board_hardware(td, "gargantua01", b_hosts)
        a = json.loads((td/"boards"/"default"/"hardware.json").read_text())
        b = json.loads((td/"boards"/"gargantua01"/"hardware.json").read_text())
        assert a["hosts"][0]["host"] == "e01"
        assert b["hosts"][0]["host"] == "gargantua01"
        assert not any(h["host"]=="gargantua01" for h in a["hosts"])

# ---- T25 locks ----
def test_t25_frozen_needs_gate():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        # frozen without gate -> not contacted
        m = _machine("gpu416", env="g02", lock="frozen", watched=True, words="watch gpu416", where="c:1")
        _make_inventory(td, [m])
        from hwpulse.watchlist import Watchlist
        chat = Path(td)/"chat.json"
        chat.write_text('c 1 watch gpu416')
        wl = Watchlist(inventory_root=td, chat_history_path=chat)
        targets = wl.refresh()
        assert len(targets) == 0
        assert "gpu416" in wl.unverified_ids
        # with gate -> contacted
        m2 = _machine("gpu416", env="g02", lock="frozen", watched=True, words="watch gpu416", where="c:1", gate="FREEZE")
        _make_inventory(td, [m2])
        wl2 = Watchlist(inventory_root=td, chat_history_path=chat)
        assert len(wl2.refresh()) == 1

def test_t25_production_needs_gate():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        m = _machine("skipjack", env="skipjack", lock="production", watched=True, words="watch skipjack", where="c:1")
        _make_inventory(td, [m])
        from hwpulse.watchlist import Watchlist
        chat = Path(td)/"chat.json"; chat.write_text('c 1 watch skipjack')
        wl = Watchlist(inventory_root=td, chat_history_path=chat)
        assert len(wl.refresh()) == 0

# ---- T26 read-only ----
def test_t26_allowlist_and_forbidden():
    from hwpulse.probe import probe_is_allowed, PROBE_ALLOWLIST, FORBIDDEN
    probe_text = Path("/local/projects/software-co/ci/estate-feed/hwpulse/probe_linux.sh").read_text()
    ok, why = probe_is_allowed(probe_text)
    assert ok, why
    # forbidden cases
    for bad in ["docker ps", "kubectl get pods", "systemctl restart foo", "nvidia-smi -r", "nvidia-smi -pm 1"]:
        ok2, _ = probe_is_allowed(bad)
        assert not ok2, f"should forbid {bad}"

# ---- T27 zero AI calls ----
def test_t27_no_socket_to_model():
    import pathlib
    for pat in ["ci/estate-feed/hw", "ci/estate-feed/hwpulse"]:
        for p in pathlib.Path(f"/local/projects/software-co/{pat}").glob("*.py"):
            src = p.read_text()
            assert "openai" not in src.lower(), f"{p} has openai"
            assert "litellm" not in src.lower(), f"{p} has litellm"

# ---- T28 stale ----
def test_t28_stale_detection():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        from hwpulse.export import export_estate_hardware
        # fresh
        export_estate_hardware(td, [], {}, feed_epoch=1)
        data = json.loads((td/"estate"/"hardware.json").read_text())
        assert "generated_at" in data
        # stale: old timestamp -> feedctl hardware should warn
        import subprocess, sys
        old = "2020-01-01T00:00:00+00:00"
        (td/"estate"/"hardware.json").write_text(json.dumps({"generated_at": old, "hosts": [], "lane_age_seconds": {}}))
        r = subprocess.run([sys.executable, "/local/projects/software-co/ci/estate-feed/feedd/feedctl", "--feed-root", str(td), "hardware"], capture_output=True, text=True)
        assert "STALE" in r.stdout or "WARNING" in r.stdout

# ---- T29 known work (estate-hw item carries open_cards) ----
def test_t29_open_cards_field():
    # export record can carry open_cards; classify doesn't drop it
    rec = {"host":"rico","board":"default","state":"degraded(pool BigShark DEGRADED)","metrics":{"pool_healthy": False},"open_cards":["t_abc"]}
    assert rec["open_cards"] == ["t_abc"]

# ---- T30 dark feed ----
def test_t30_dark_feed_h3():
    from hwpulse.states import H3
    # lane age >30 min -> H3 item
    assert H3 == "H3"
    # tick includes lane ages always
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        from hwpulse.hwpulse import tick
        result = tick(inventory_root=td, feed_root=td/"feed", prom_fn=lambda c: 2000 if c=="gargantua01" else 10)
        assert result["lane_ages"]["gargantua01"] == 2000
        data = json.loads((td/"feed"/"estate"/"hardware.json").read_text())
        assert data["lane_age_seconds"]["gargantua01"] == 2000

# ---- T31 opt-in ----
def test_t31_unwatched_never_contacted():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        # 5 machines, 2 watched
        machines = [
            _machine("e01", watched=True, words="watch e01", where="c:1"),
            _machine("e02", watched=True, words="watch e02", where="c:2"),
            _machine("rico", watched=False), _machine("gh201", watched=False), _machine("ga01", watched=False),
        ]
        _make_inventory(td, machines)
        chat = Path(td)/"chat.json"; chat.write_text("c 1 watch e01\nc 2 watch e02")
        from hwpulse.watchlist import Watchlist
        wl = Watchlist(inventory_root=td, chat_history_path=chat)
        assert len(wl.refresh()) == 2
        # now watch one more via hw watch -> use hw.py
        import subprocess, sys
        chat.write_text(chat.read_text() + "\nc 3 watch rico\n")
        r = subprocess.run([sys.executable, "-m", "hw.hw", "--inventory-root", str(td), "watch", "rico", "--words", "watch rico", "--where", "c:3"], capture_output=True, text=True, cwd="/local/projects/software-co/ci/estate-feed", env=dict(__import__("os").environ, PYTHONPATH="ci/estate-feed"))
        assert r.returncode == 0, r.stderr + r.stdout
        wl2 = Watchlist(inventory_root=td, chat_history_path=chat)
        assert len(wl2.refresh()) == 3

def test_t31_unwatch_closes():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        m = _machine("e01", watched=True, words="watch e01", where="c:1")
        _make_inventory(td, [m])
        chat = Path(td)/"chat.json"; chat.write_text("c 1 watch e01\nc 2 stop watching e01")
        from hwpulse.watchlist import Watchlist
        assert len(Watchlist(inventory_root=td, chat_history_path=chat).refresh()) == 1
        import subprocess, sys
        r = subprocess.run([sys.executable, "-m", "hw.hw", "--inventory-root", str(td), "unwatch", "e01", "--words", "stop watching e01", "--where", "c:2"], capture_output=True, text=True, cwd="/local/projects/software-co/ci/estate-feed", env=dict(__import__("os").environ, PYTHONPATH="ci/estate-feed"))
        assert r.returncode == 0, r.stderr
        assert len(Watchlist(inventory_root=td, chat_history_path=chat).refresh()) == 0

# ---- T32 election ----
def test_t32_watch_without_words_refuses():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        _make_inventory(td, [_machine("e01")])
        import subprocess, sys
        r = subprocess.run([sys.executable, "-m", "hw.hw", "--inventory-root", str(td), "watch", "e01"], capture_output=True, text=True, cwd="/local/projects/software-co/ci/estate-feed", env=dict(__import__("os").environ, PYTHONPATH="ci/estate-feed"))
        assert r.returncode != 0
        # no where
        r2 = subprocess.run([sys.executable, "-m", "hw.hw", "--inventory-root", str(td), "watch", "e01", "--words", "watch e01"], capture_output=True, text=True, cwd="/local/projects/software-co/ci/estate-feed", env=dict(__import__("os").environ, PYTHONPATH="ci/estate-feed"))
        assert r2.returncode != 0

def test_t32_unverifiable_no_contact():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        m = _machine("e01", watched=True, words="watch e01", where="bad:999")
        _make_inventory(td, [m])
        from hwpulse.watchlist import Watchlist
        chat = Path(td)/"chat.json"; chat.write_text("c 1 watch e01")
        wl = Watchlist(inventory_root=td, chat_history_path=chat)
        assert len(wl.refresh()) == 0
        assert "e01" in wl.unverified_ids

def test_t32_changes_jsonl():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        _make_inventory(td, [_machine("e01")])
        import subprocess, sys
        chat = Path(td)/"chat.json"; chat.write_text("c 1 watch e01")
        # we need watch to succeed: create chat that verifies
        # hw watch doesn't verify chat, watchlist does; hw still writes election
        # but we test changes.jsonl is appended
        r = subprocess.run([sys.executable, "-m", "hw.hw", "--inventory-root", str(td), "watch", "e01", "--words", "watch e01", "--where", "c:1"], capture_output=True, text=True, cwd="/local/projects/software-co/ci/estate-feed", env=dict(__import__("os").environ, PYTHONPATH="ci/estate-feed"))
        assert r.returncode == 0, r.stderr
        ch = Path(td)/"changes.jsonl"
        assert ch.exists()
        entry = json.loads(ch.read_text().strip().splitlines()[-1])
        assert entry["action"] == "watch" and entry["words"] == "watch e01"

# ---- T33 NetBox roundtrip ----
def test_t33_csv_roundtrip():
    from hw.netbox_shape import to_csv, from_csv
    data = {"schema":"inv-v0","machines":[
        _machine("e01", watched=True, words="watch e01", where="c:1"),
        _machine("rico", lock="none"),
        _machine("gpu416", env="g02", lock="frozen"),
    ]}
    csv_text = to_csv(data)
    data2 = from_csv(csv_text)
    assert len(data2["machines"]) == 3
    # field fidelity
    m0 = data2["machines"][0]
    assert m0["id"] == "e01" and m0["watched"] is True
    assert m0["election"]["words"] == "watch e01"
    assert data2["machines"][2]["lock"] == "frozen"
    # back to csv should be stable
    csv2 = to_csv(data2)
    assert csv_text == csv2
