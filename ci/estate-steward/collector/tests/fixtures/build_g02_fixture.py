"""Build tests/fixtures/g02_t_2d3eecf1.db from the live gargantua02 board.

ADR 0025 A2: the reproduction fixture is real data, exported read-only, so the
blocker-cleared detector is proven against the incident it was designed for
(G02-AIRGAP-PACKAGE-BUILD sat 43 h after its blocker cleared).

Window: 2026-12-01 18:00 ET .. 2026-12-03 18:00 ET. Content: the card, every
card linked to it, the parents of those, and the task_events / task_comments of
the card in the window. Nothing secret is expected on this card; the build
still refuses to write the fixture if a token shape shows up.

Run from ci/estate-steward/collector/tests/fixtures:
    python3 build_g02_fixture.py [source-db]
"""
import calendar
import os
import re
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_SRC = os.path.expanduser("~/.hermes/kanban/boards/gargantua02/kanban.db")
OUT = os.path.join(HERE, "g02_t_2d3eecf1.db")
CARD = "t_2d3eecf1"
# 2026-12-01 18:00 EST (UTC-5) .. 2026-12-03 18:00 EST, as UTC epoch
T0 = calendar.timegm(time.strptime("2026-12-01 23:00", "%Y-%m-%d %H:%M"))
T1 = calendar.timegm(time.strptime("2026-12-03 23:00", "%Y-%m-%d %H:%M"))
TABLES = ("tasks", "task_events", "task_comments", "task_links")
SECRET_RE = re.compile(r"(sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,}|xox[bap]-[A-Za-z0-9-]{10,}"
                       r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|AIza[0-9A-Za-z_-]{30,})")


def main(src):
    src = os.path.abspath(os.path.expanduser(src))
    if not os.path.exists(src):
        raise SystemExit("source board db not found: %s" % src)
    con = sqlite3.connect("file:%s?mode=ro" % src, uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only = ON")
    have = {r["name"] for r in con.execute("select name from sqlite_master where type='table'")}
    missing = [t for t in TABLES if t not in have]
    if missing:
        raise SystemExit("source is missing tables: %s" % missing)

    ids = {CARD}
    for _ in range(2):                                   # card -> links -> their parents
        ph = ",".join("?" * len(ids))
        for r in con.execute("select parent_id, child_id from task_links "
                             "where parent_id in (%s) or child_id in (%s)" % (ph, ph),
                             sorted(ids) * 2):
            ids.update([r["parent_id"], r["child_id"]])
    ph = ",".join("?" * len(ids))
    ids = sorted(ids)

    if os.path.exists(OUT):
        os.remove(OUT)
    out = sqlite3.connect(OUT)
    rows_written = {}
    for t in TABLES:
        ddl = con.execute("select sql from sqlite_master where type='table' and name=?", (t,)).fetchone()["sql"]
        out.execute(ddl)
        idx = [r["sql"] for r in con.execute(
            "select sql from sqlite_master where type='index' and tbl_name=? and sql is not null", (t,))]
        if t == "tasks":
            rows = con.execute("select * from tasks where id in (%s)" % ph, ids).fetchall()
        elif t == "task_links":
            rows = con.execute("select * from task_links where parent_id in (%s) or child_id in (%s)"
                               % (ph, ph), ids * 2).fetchall()
        else:
            rows = con.execute("select * from %s where task_id in (%s) "
                               "and created_at >= ? and created_at <= ?" % (t, ph),
                               ids + [T0, T1]).fetchall()
        for r in rows:
            for v in tuple(r):
                if isinstance(v, str) and SECRET_RE.search(v):
                    raise SystemExit("refusing to write the fixture: a token shape appears in %s" % t)
        cols = rows[0].keys() if rows else None
        if cols:
            out.executemany("insert into %s (%s) values (%s)" % (t, ",".join(cols),
                                                                 ",".join("?" * len(cols))),
                            [tuple(r) for r in rows])
        out.commit()
        rows_written[t] = len(rows)
    out.close()
    con.close()
    print("wrote %s: %s (window %s .. %s UTC, %d cards)"
          % (OUT, rows_written, time.strftime("%FT%TZ", time.gmtime(T0)),
             time.strftime("%FT%TZ", time.gmtime(T1)), len(ids)))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_SRC)
