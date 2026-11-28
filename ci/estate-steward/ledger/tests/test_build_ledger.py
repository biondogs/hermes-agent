"""Tests for the rulings ledger builder, with planted comments.

Run from ci/estate-steward/ledger:  python3 -m unittest discover -s tests -v
"""

import hashlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import build_ledger as B  # noqa: E402

T0 = 1795000000  # 2026-11-18T11:06:40Z
HOUR = 3600

REGISTER = """# GOVERNANCE

## 1. Registry

| Id | Law / canon | Since | Statement (canonical) | Scope | History |
|---|---|---|---|---|---|
| **G-01** | **FIRST LAW** (absolute) | 2026-10-25 | Nobody edits the protected file. | fleet | HISTORY |
| **G-02** | Old stamp protocol | 2026-10-23 | **RETIRED on its own sunset clause**: no longer applies. | fleet (all boards) | HISTORY |
| **G-03** | Container-first | 2026-10 | All builds run in containers. | lane:alpha (8 profiles) | HISTORY |
| **G-04** | Filing gate | 2026-10-24 | He approves every public filing. | lane:public-filing (15 carriers) | HISTORY |
| **G-05** | Broken row | 2026-10-24 | Too few cells. |

## 1.a Canonical hash registry

| G-01 | `FIRST LAW` | `7a65e4d66d766a20c06c8ecffd7cbd9e10896d5f77f6c06e28d2fdf0cd16d036` | 59 | note |

## 2. Gates
"""

# the layouts the register had before 2026-11-11 (read by --as-of)
REGISTER_9COL = """## 1. Registry

| Id | Law / canon | Since | Statement (canonical) | Rationale | Scope | Carriers (enforced at) | Canonical hash | Source |
|---|---|---|---|---|---|---|---|---|
| **G-01** | FIRST LAW | 2026-10-25 | Nobody edits the protected file. | why | fleet | SOULs | `abc` | chat |
| **G-03** | Container-first | 2026-10 | All builds run in containers. | why | lane:alpha (8 profiles) | SOULs | n/a | chat |
| **G-09** | Short row | 2026-10 | Six cells only. | fleet | HISTORY |
"""

REGISTER_OLD6 = """## 1. Registry

| Id | Law / canon | Date | Ruling (short) | Enforced at | Source |
|---|---|---|---|---|---|
| **G-01** | FIRST LAW | 2026-10-25 | Nobody edits the protected file. | SOULs | chat |
"""

REGISTER_V2 = REGISTER.replace(
    "| **G-05** | Broken row",
    "| **G-06** | Later law | 2026-11-20 | Added after the cut. | fleet | HISTORY |\n| **G-05** | Broken row")

FAKE_TOKEN = "ghp_" + "A1b2C3d4E5f6G7h8I9j0" + "K1l2M3n4"
HEX_KEY = "a3f1" * 8  # planted, not a real key


def make_db(path, comments, tasks=()):
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT NOT NULL, body TEXT)")
    conn.execute(
        "CREATE TABLE task_comments (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL,"
        " author TEXT NOT NULL, body TEXT NOT NULL, created_at INTEGER NOT NULL)")
    for row in tasks:
        conn.execute("INSERT INTO tasks (id, title, body) VALUES (?, ?, ?)", row)
    for card, author, body, created in comments:
        conn.execute(
            "INSERT INTO task_comments (task_id, author, body, created_at) VALUES (?, ?, ?, ?)",
            (card, author, body, created))
    conn.commit()
    conn.close()


def git(repo, *args, when=None):
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
    if when:
        env.update(GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
    subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                    "-c", "commit.gpgsign=false"] + list(args), check=True, capture_output=True, env=env)


def commit_register(repo, path, text, when):
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    git(repo, "add", os.path.relpath(path, repo))
    git(repo, "commit", "-q", "-m", "register", when=when)


HAVE_GIT = bool(shutil.which("git"))


def digest(path):
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


class Planted(unittest.TestCase):
    """One planted estate: a register and two boards."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ledger-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.estate = os.path.join(self.tmp, "estate")
        os.makedirs(self.estate)
        self.register = os.path.join(self.estate, "GOVERNANCE.md")
        with open(self.register, "w", encoding="utf-8") as handle:
            handle.write(REGISTER)
        if HAVE_GIT:  # --as-of reads the register from its history
            git(self.estate, "init", "-q")
            commit_register(self.estate, self.register, REGISTER, "2026-11-01T00:00:00+00:00")
        self.alpha = os.path.join(self.tmp, "alpha.db")
        self.beta = os.path.join(self.tmp, "beta.db")
        make_db(self.alpha, [
            # 1: verbatim quote -> admitted
            ("t_a1", "alpha-butler", 'OPERATOR RULING (2026-11-18, verbatim): "Use the smaller fix"\n\nCrew: do it.', T0),
            # 2: paraphrase, no quote -> rejected
            ("t_a2", "alpha-butler", "OPERATOR DECISION (via DM prompt, 2026-11-18): Go ahead with the smaller fix.", T0 + 1),
            # 3: declared paraphrase with quotes -> rejected
            ("t_a2", "alpha-butler", 'OPERATOR RULING 2026-11-18 (butler chat, paraphrase of "use the small one"): do it', T0 + 2),
            # 4: relayed mention, stamp not leading -> rejected
            ("t_a2", "worker", 'Unblocked per OPERATOR RULING on the parent: "Use the smaller fix".', T0 + 3),
            # 5: first quote is the question he was asked -> rejected
            ("t_a2", "default", 'OPERATOR DECISION (verbatim tappable answer to "Want the small fix?"): "Yes"', T0 + 4),
            # 6: a request for a decision -> rejected
            ("t_a2", "worker", 'OPERATOR GO NEEDED (verbatim options): "A" or "B"', T0 + 5),
            # 7: earlier ruling on t_a3 -> admitted, later superseded by 8
            ("t_a3", "alpha-butler", 'OPERATOR HOLD (2026-11-18, verbatim): "Hold until I say"', T0 + 10),
            # 8: later ruling on the same card
            ("t_a3", "alpha-butler", 'OPERATOR GO (2026-11-19, verbatim): "Go now"', T0 + 30 * HOUR),
            # 9: a wide ACTION, not a statement of the ruling's reach -> card-only
            ("t_a4", "default", 'OPERATOR DECISION (2026-11-18, verbatim): "Yes, enable fleet-wide for every worker"', T0 + 20),
            # 10: wider wording negated -> stays card-only
            ("t_a5", "default", 'OPERATOR DECISION (2026-11-18, verbatim): "This is not fleet-wide, just this card"', T0 + 21),
            # 11: token-shaped string in the comment -> rejected, never stored
            ("t_a6", "alpha-ops", 'OPERATOR GO (2026-11-18, verbatim): "Use this key"\nkey is %s' % FAKE_TOKEN, T0 + 22),
            # 12: no stamp at all -> not a candidate
            ("t_a6", "worker", 'He said "fine" in chat.', T0 + 23),
            # 13: bare header without the word verbatim -> admitted
            ("t_a7", "default", 'OPERATOR CHALLENGE (2026-11-18, direct chat): "Why was this stopped?"', T0 + 24),
            # 14: his words name the board
            ("t_a8", "default", 'OPERATOR RULING (2026-11-18, verbatim): "Same rule for every card on this board"', T0 + 25),
            # 15: his words state the reach of the ruling itself -> estate
            ("t_a9", "default", 'OPERATOR RULING (2026-11-18, verbatim): "This rule applies to every board from now on"', T0 + 26),
            # 16: a wide phrase in a question -> card-only
            ("t_a10", "default", 'OPERATOR CHALLENGE (2026-11-18, verbatim): "Why is this fleet-wide? I asked for one profile"', T0 + 27),
            # 17: a negation far from the wide phrase -> card-only
            ("t_a11", "default", 'OPERATOR RULING (2026-11-18, verbatim): '
             '"Do not, under any circumstances whatsoever, roll this out to every board"', T0 + 28),
            # 18: a statement of reach written by the stamping agent, outside the quote -> card-only
            ("t_a12", "default", 'OPERATOR GO (2026-11-18, verbatim): "Go" - this ruling applies to every board, fleet-wide', T0 + 29),
            # 19: a quotation mark inside his words would cut them -> rejected
            ("t_a13", "default", 'OPERATOR RULING (2026-11-18, verbatim): "Do not "fix" this, leave it alone"', T0 + 30),
            # 20: "verbatim intent" says the wording is not exact -> rejected
            ("t_a13", "default", 'OPERATOR GO (2026-11-18, verbatim intent): "Try the filing again now"', T0 + 31),
            # 21: a bare hex key in a rejected comment -> masked in the report excerpt
            ("t_a14", "worker", "OPERATOR DECISION needed: rotate the key %s today" % HEX_KEY, T0 + 32),
        ], tasks=[
            # a card body is never admitted, whatever it says
            ("t_body", "A card", 'OPERATOR RULING (2026-11-18, verbatim): "Body words must never count"'),
        ])
        make_db(self.beta, [
            ("t_b1", "beta-butler", 'OPERATOR GO 2026-11-18 (verbatim): "Go for the reply"', T0 + 40),
            ("t_a3", "beta-butler", 'OPERATOR GO (2026-11-25, verbatim): "Unrelated card with the same id"', T0 + 200 * HOUR),
        ])
        self.boards = {"alpha": self.alpha, "beta": self.beta}

    def build(self, as_of=None):
        lines, report = B.build(self.register, self.boards, as_of)
        return {line["id"]: line for line in lines}, report

    # --- acceptance 6 -------------------------------------------------------

    def test_verbatim_quote_admitted_with_source(self):
        lines, _ = self.build()
        line = lines["ow-alpha-t_a1-c1"]
        self.assertEqual(line["text"], "Use the smaller fix")
        self.assertEqual(line["kind"], "operator-words")
        self.assertEqual(line["source"], {
            "board": "alpha", "card": "t_a1", "comment_id": 1,
            "date": "2026-11-18T11:06:40Z", "author": "alpha-butler", "stamp": "OPERATOR RULING"})

    def test_paraphrase_and_relay_rejected(self):
        lines, report = self.build()
        reasons = {r["comment_id"]: r["reason"] for r in report["rejected"] if r.get("board") == "alpha"}
        self.assertEqual(reasons[2], "no-verbatim-quote")
        self.assertEqual(reasons[3], "header-not-a-ruling")
        self.assertEqual(reasons[4], "stamp-not-leading")
        self.assertEqual(reasons[5], "quote-not-marked-verbatim")
        self.assertEqual(reasons[6], "header-not-a-ruling")
        self.assertNotIn(12, reasons)  # no stamp: not a candidate, not listed
        self.assertFalse([i for i in lines if "-t_a2-" in i])
        texts = [line["text"] for line in lines.values()]
        self.assertNotIn("Want the small fix?", texts)
        self.assertNotIn("A", texts)

    def test_card_body_never_admitted(self):
        lines, report = self.build()
        blob = json.dumps(list(lines.values())) + json.dumps(report)
        self.assertNotIn("Body words must never count", blob)
        self.assertNotIn("t_body", blob)

    def test_card_only_scope_kept(self):
        lines, _ = self.build()
        for key in ("ow-alpha-t_a1-c1", "ow-alpha-t_a7-c13", "ow-beta-t_b1-c1"):
            card = lines[key]["source"]["card"]
            self.assertEqual(lines[key]["scope"], "card:%s" % card)
            self.assertTrue(lines[key]["scope_rule"].startswith("S-CARD"))
        negated = lines["ow-alpha-t_a5-c10"]
        self.assertEqual(negated["scope"], "card:t_a5")
        self.assertTrue(negated["scope_rule"].startswith("S-NEG"))

    def test_wider_scope_only_when_his_words_state_the_reach(self):
        lines, report = self.build()
        # an explicit statement of the ruling's reach widens
        self.assertEqual(lines["ow-alpha-t_a9-c15"]["scope"], "estate")
        self.assertTrue(lines["ow-alpha-t_a9-c15"]["scope_rule"].startswith("S-ESTATE"))
        self.assertIn("applies to every board", lines["ow-alpha-t_a9-c15"]["scope_rule"])
        self.assertEqual(lines["ow-alpha-t_a8-c14"]["scope"], "board:alpha")
        self.assertTrue(lines["ow-alpha-t_a8-c14"]["scope_rule"].startswith("S-BOARD-THIS"))
        # a wide action, a question and a far-away negation stay card-only
        for key, card, rule in (("ow-alpha-t_a4-c9", "t_a4", "S-CARD-CANDIDATE"),
                                ("ow-alpha-t_a10-c16", "t_a10", "S-CARD-CANDIDATE"),
                                ("ow-alpha-t_a11-c17", "t_a11", "S-NEG")):
            self.assertEqual(lines[key]["scope"], "card:%s" % card, key)
            self.assertTrue(lines[key]["scope_rule"].startswith(rule), lines[key]["scope_rule"])
        # ... and are listed for a person to look at
        listed = {c["id"]: c for c in report["wider_scope_candidates"]}
        self.assertEqual(sorted(listed), sorted([
            "ow-alpha-t_a4-c9", "ow-alpha-t_a5-c10", "ow-alpha-t_a10-c16", "ow-alpha-t_a11-c17"]))
        self.assertEqual(listed["ow-alpha-t_a4-c9"]["scope"], "card:t_a4")

    def test_words_outside_the_quote_never_widen_in_a_build(self):
        # comment 18: the stamping agent wrote the reach, he only said "Go"
        lines, report = self.build()
        line = lines["ow-alpha-t_a12-c18"]
        self.assertEqual(line["text"], "Go")
        self.assertEqual(line["scope"], "card:t_a12")
        self.assertTrue(line["scope_rule"].startswith("S-CARD:"))
        self.assertNotIn("ow-alpha-t_a12-c18", [c["id"] for c in report["wider_scope_candidates"]])

    def test_scope_rule_forms(self):
        def scope(quote):
            return B.decide_scope(quote, "alpha", "t_x", {"alpha", "beta"})[0]
        for quote in (
                "Yes \u2014 enable fleet-wide for every worker",
                "Check all boards for the same bug, then fix this card",
                "Notify all agents when the restart is done",
                "Is the fix live on this board yet?",
                "Go for this board only today, I will decide the rest later",
                "Hold. Nothing estate-wide until I have read the report",
                "Apply the patch to all boards",
                "Send this decision to all agents",
                "This rule applies to every board except beta",
                "Does this rule apply to every board?",
                "This rule applies to every board?",
                "So the same rule for all boards?",
                "Move it to the beta board"):
            self.assertEqual(scope(quote), "card:t_x", quote)
        self.assertEqual(scope("This rule applies to every board from now on"), "estate")
        self.assertEqual(scope("Go. That decision holds fleet-wide."), "estate")
        self.assertEqual(scope("Apply this ruling to all boards"), "estate")
        self.assertEqual(scope("Standing rule for all agents: ask first"), "estate")
        self.assertEqual(scope("This decision applies to the whole board"), "board:alpha")
        self.assertEqual(scope("The same rule applies on the beta board"), "board:beta")

    def test_inner_quote_and_intent_rejected(self):
        lines, report = self.build()
        reasons = {r["comment_id"]: r for r in report["rejected"] if r.get("board") == "alpha"}
        self.assertEqual(reasons[19]["reason"], "quote-cut-by-inner-quote")
        self.assertEqual((reasons[20]["reason"], reasons[20]["detail"]), ("header-not-a-ruling", "intent"))
        self.assertFalse([i for i in lines if "-t_a13-" in i])
        self.assertNotIn("Do not", [line["text"] for line in lines.values()])
        for body in ('OPERATOR GO (verbatim): "Go ahead with "plan B" but only after Monday"',
                     'OPERATOR GO (verbatim): "Take the "safe" path"',
                     # no space before the inner mark: only the letter after it gives it away
                     'OPERATOR GO (verbatim): "Print the 5"x7" size only"'):
            admitted, info = B.extract_operator_words(body)
            self.assertFalse(admitted, body)
            self.assertEqual(info["reason"], "quote-cut-by-inner-quote")
        admitted, info = B.extract_operator_words('OPERATOR GO (verbatim): \u201cGo now" and more "text\u201d')
        self.assertEqual((admitted, info["reason"]), (False, "quote-marks-mixed"))
        # a quote that simply ends is still admitted, also before punctuation
        for body in ('OPERATOR GO (verbatim): "Go now", said in chat', 'OPERATOR GO (verbatim): "Go now".'):
            self.assertEqual(B.extract_operator_words(body), (True, {"stamp": "OPERATOR GO", "quote": "Go now"}))

    def test_hex_key_masked_in_report_excerpt(self):
        lines, report = self.build()
        entry = [r for r in report["rejected"] if r.get("comment_id") == 21 and r.get("board") == "alpha"][0]
        self.assertEqual(entry["reason"], "no-verbatim-quote")
        self.assertIn("<hex:32>", entry["excerpt"])
        self.assertIn("rotate the key", entry["excerpt"])
        self.assertNotIn(HEX_KEY, json.dumps(list(lines.values())) + json.dumps(report))
        self.assertEqual(B.mask_opaque("sha256 " + "ab12" * 16 + " ok"), "sha256 <hex:64> ok")
        self.assertEqual(B.mask_opaque("x QmFzZTY0IGtleSBtYXRlcmlhbCAxMjM0NTY3ODkw== y"), "x <run:42> y")
        self.assertEqual(B.mask_opaque("card t_7145bdb8 at 1d417b144c in reply20-costbear-ask-v1.txt"),
                         "card t_7145bdb8 at 1d417b144c in reply20-costbear-ask-v1.txt")
        # masking happens before the cut: no head of a key is left at the end of an excerpt
        self.assertNotIn("a3f1", B._excerpt("x" * 150 + " " + HEX_KEY))

    def test_superseded_line_marked(self):
        lines, _ = self.build()
        self.assertEqual(lines["ow-alpha-t_a3-c7"]["superseded_by"], "ow-alpha-t_a3-c8")
        self.assertIn("P-SAME-CARD", lines["ow-alpha-t_a3-c7"]["supersede_rule"])
        self.assertIsNone(lines["ow-alpha-t_a3-c8"]["superseded_by"])
        # the same card id on another board is another subject
        self.assertIsNone(lines["ow-beta-t_a3-c2"]["superseded_by"])
        self.assertIsNone(lines["ow-alpha-t_a1-c1"]["superseded_by"])

    @unittest.skipUnless(HAVE_GIT, "git not installed")
    def test_as_of_excludes_later_material(self):
        lines, report = self.build(as_of=T0 + HOUR)
        self.assertIn("ow-alpha-t_a3-c7", lines)
        self.assertNotIn("ow-alpha-t_a3-c8", lines)
        self.assertNotIn("ow-beta-t_a3-c2", lines)
        # the later ruling did not exist yet, so the earlier one is still live
        self.assertIsNone(lines["ow-alpha-t_a3-c7"]["superseded_by"])
        self.assertEqual(report["as_of"], "2026-11-18T12:06:40Z")
        before, _ = self.build(as_of=T0 - 1)
        self.assertFalse([i for i in before if i.startswith("ow-")])

    # --- the rest of the contract --------------------------------------------

    def test_token_shaped_comment_rejected_counted_not_stored(self):
        lines, report = self.build()
        self.assertFalse([i for i in lines if "-t_a6-" in i])
        self.assertEqual(report["rejected_by_reason"]["token-shaped-string"], 1)
        entry = [r for r in report["rejected"] if r["reason"] == "token-shaped-string"][0]
        self.assertEqual((entry["card"], entry["comment_id"]), ("t_a6", 11))
        self.assertNotIn("excerpt", entry)
        blob = json.dumps(list(lines.values())) + json.dumps(report)
        self.assertNotIn(FAKE_TOKEN, blob)
        self.assertNotIn("Use this key", blob)

    def test_token_shapes(self):
        self.assertIsNone(B.token_shape("see reply20-costbear-ask-v1-20261111T1924Z.txt sha256 " + "ab12" * 16))
        self.assertIsNone(B.token_shape("GOV-OPT-R2-operator-summary-2026-11-11.md and /local/projects/x"))
        self.assertEqual(B.token_shape("x " + "aB3dE5gH7jK9mN1pQ3rS5tU7wX9z" + " y"), "long-mixed-string")
        self.assertEqual(B.token_shape("1234567890:" + "AAF" + "x1Y2z3" * 6), "telegram-bot-token")
        self.assertEqual(B.token_shape("api_key = abcd1234efgh5678ijkl"), "secret-assignment")
        self.assertEqual(B.token_shape("fine", quote="post " + "ab12" * 10), "long-hex-in-quote")

    def test_register_rows(self):
        lines, report = self.build()
        rows = [line for line in lines.values() if line["kind"] == "rule-row"]
        self.assertEqual([r["id"] for r in rows], ["rr-G-01", "rr-G-02", "rr-G-03", "rr-G-04"])
        first = lines["rr-G-01"]
        self.assertEqual(first["text"], "FIRST LAW (absolute): Nobody edits the protected file.")
        self.assertEqual(first["source"]["row"], "G-01")
        self.assertEqual(first["scope"], "estate")
        self.assertIsNone(first["superseded_by"])
        self.assertEqual(lines["rr-G-02"]["superseded_by"], "retired-in-register")
        self.assertEqual(lines["rr-G-03"]["scope"], "board:alpha")
        self.assertEqual(lines["rr-G-04"]["scope"], "estate")
        self.assertTrue(lines["rr-G-04"]["scope_rule"].startswith("R-NARROW"))
        self.assertEqual(lines["rr-G-04"]["register_scope"], "lane:public-filing (15 carriers)")
        malformed = [r for r in report["rejected"] if r["reason"] == "register-row-malformed"]
        self.assertEqual([r["row"] for r in malformed], ["G-05"])

    def test_older_register_layouts(self):
        lines, rejects = B.parse_register(REGISTER_9COL, {"alpha"})
        self.assertEqual([(l["id"], l["scope"]) for l in lines], [("rr-G-01", "estate"), ("rr-G-03", "board:alpha")])
        self.assertEqual(lines[0]["text"], "FIRST LAW: Nobody edits the protected file.")
        self.assertEqual(lines[1]["register_scope"], "lane:alpha (8 profiles)")
        self.assertEqual([(r["row"], r["reason"]) for r in rejects], [("G-09", "register-row-malformed")])
        lines, rejects = B.parse_register(REGISTER_OLD6, {"alpha"})
        self.assertEqual(lines[0]["text"], "FIRST LAW: Nobody edits the protected file.")
        self.assertEqual(lines[0]["scope"], "estate")
        self.assertTrue(lines[0]["scope_rule"].startswith("R-NOSCOPE"))
        self.assertEqual(rejects, [])
        lines, rejects = B.parse_register("## 1. Registry\n\n| **G-01** | a | b | c | d | e |\n", set())
        self.assertEqual((lines, rejects[0]["reason"]), ([], "register-layout-unknown"))

    def test_every_line_has_the_contract_fields(self):
        lines, report = self.build()
        for line in lines.values():
            for field in ("id", "text", "kind", "source", "scope", "superseded_by", "scope_rule"):
                self.assertIn(field, line)
            self.assertIn(line["kind"], ("rule-row", "operator-words"))
            self.assertRegex(line["scope"], r"^(estate|board:[\w.\-]+|card:[\w.\-]+)$")
        self.assertEqual(report["lines_by_kind"], {"operator-words": 13, "rule-row": 4})
        self.assertEqual(report["lines_by_scope"], {"board": 2, "card": 11, "estate": 4})
        self.assertEqual(report["lines_superseded"], 2)

    def test_text_dates_and_unreadable_dates(self):
        conn = sqlite3.connect(self.beta)
        conn.execute("INSERT INTO task_comments (task_id, author, body, created_at) VALUES (?,?,?,?)",
                     ("t_b2", "x", 'OPERATOR GO (verbatim): "Text date"', "2026-11-18 12:00:00"))
        conn.execute("INSERT INTO task_comments (task_id, author, body, created_at) VALUES (?,?,?,?)",
                     ("t_b3", "x", 'OPERATOR GO (verbatim): "No date"', "garbage"))
        conn.commit()
        conn.close()
        lines, report = self.build()
        self.assertEqual(lines["ow-beta-t_b2-c3"]["source"]["date"], "2026-11-18T12:00:00Z")
        self.assertFalse([i for i in lines if "-t_b3-" in i])
        self.assertEqual(report["rejected_by_reason"]["unreadable-comment-date"], 1)
        if not HAVE_GIT:
            return
        early, _ = self.build(as_of=T0)  # 11:06:40Z, before the text-dated comment
        self.assertNotIn("ow-beta-t_b2-c3", early)

    def test_boards_read_only_and_only_two_files_written(self):
        before = {path: digest(path) for path in (self.alpha, self.beta, self.register)}
        out_dir = os.path.join(self.tmp, "steward", "ledger")
        out = os.path.join(out_dir, "rulings.jsonl")
        argv = ["--register", self.register, "--board", "alpha=" + self.alpha,
                "--board", "beta=" + self.beta, "--out", out]
        listing_before = sorted(os.listdir(self.tmp))
        with redirect_stdout(io.StringIO()):
            self.assertEqual(B.main(argv), 0)
        self.assertEqual({path: digest(path) for path in before}, before)
        self.assertEqual(sorted(os.listdir(out_dir)), ["rulings-build-report.json", "rulings.jsonl"])
        self.assertEqual(sorted(os.listdir(self.tmp)), sorted(listing_before + ["steward"]))
        self.assertEqual(os.stat(out).st_mode & 0o777, 0o666 & ~self._umask())
        with open(out, encoding="utf-8") as handle:
            rows = [json.loads(row) for row in handle]
        self.assertEqual(len(rows), 17)
        # a rebuild replaces the file in place and gives the same bytes
        first = digest(out)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(B.main(argv), 0)
        self.assertEqual(digest(out), first)
        self.assertEqual(sorted(os.listdir(out_dir)), ["rulings-build-report.json", "rulings.jsonl"])

    def test_builder_connection_cannot_write(self):
        # Every connection the builder itself opens is tried for a write
        # before the builder uses it; the write must be refused.
        real_connect = sqlite3.connect
        opened = []

        def spying_connect(*args, **kwargs):
            conn = real_connect(*args, **kwargs)
            opened.append(args[0])
            with self.assertRaises(sqlite3.OperationalError, msg="the builder opened %r writable" % (args[0],)):
                conn.execute("CREATE TABLE written_by_builder (x)")
            return conn

        B.sqlite3.connect = spying_connect
        try:
            self.build()
        finally:
            B.sqlite3.connect = real_connect
        self.assertEqual(len(opened), 2)
        for path in (self.alpha, self.beta):
            conn = real_connect(path)
            names = [row[0] for row in conn.execute("SELECT name FROM sqlite_master")]
            conn.close()
            self.assertNotIn("written_by_builder", names)

    def test_missing_board_database_is_not_created(self):
        gone = os.path.join(self.tmp, "gone.db")
        with self.assertRaises(sqlite3.Error):
            B.build(self.register, {"alpha": self.alpha, "gone": gone})
        self.assertFalse(os.path.exists(gone))

    def test_ledger_is_replaced_by_rename_never_written_in_place(self):
        folder = os.path.join(self.tmp, "atomic")
        os.makedirs(folder)
        target = os.path.join(folder, "rulings.jsonl")
        with open(target, "w", encoding="utf-8") as handle:
            handle.write("OLD LEDGER\n")
        old_inode = os.stat(target).st_ino
        # 1. if the rename fails, the old ledger is untouched and no temp file is left
        real_replace = os.replace
        calls = []

        def failing_replace(src, dst):
            calls.append((src, dst))
            raise OSError("planted: rename failed")

        B.os.replace = failing_replace
        try:
            with self.assertRaises(OSError):
                B.atomic_write(target, "NEW LEDGER\n")
        finally:
            B.os.replace = real_replace
        with open(target, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "OLD LEDGER\n")
        self.assertEqual(os.listdir(folder), ["rulings.jsonl"])
        # the new bytes went to a temporary file in the same folder, then a rename onto the target
        self.assertEqual(len(calls), 1)
        src, dst = calls[0]
        self.assertEqual(dst, target)
        self.assertEqual(os.path.dirname(src), folder)
        self.assertNotEqual(src, target)
        # 2. a good write swaps in a new file (new inode) rather than rewriting the old one
        B.atomic_write(target, "NEW LEDGER\n")
        with open(target, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "NEW LEDGER\n")
        self.assertNotEqual(os.stat(target).st_ino, old_inode)
        self.assertEqual(os.listdir(folder), ["rulings.jsonl"])

    def test_output_path_that_is_an_input_is_refused(self):
        before = {path: digest(path) for path in (self.alpha, self.register)}
        base = ["--register", self.register, "--board", "alpha=" + self.alpha]
        for extra in (["--out", self.alpha],
                      ["--out", self.register],
                      ["--out", os.path.join(self.tmp, "x", "rulings.jsonl"), "--report", self.alpha],
                      ["--out", os.path.join(self.tmp, "x", "r.jsonl"), "--report", os.path.join(self.tmp, "x", "r.jsonl")]):
            with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
                self.assertEqual(B.main(base + extra), 2, extra)
        self.assertEqual({path: digest(path) for path in before}, before)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "x")))

    @staticmethod
    def _umask():
        value = os.umask(0)
        os.umask(value)
        return value

    @unittest.skipUnless(HAVE_GIT, "git not installed")
    def test_as_of_build_keeps_its_own_report(self):
        out_dir = os.path.join(self.tmp, "replay")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(B.main(["--register", self.register, "--board", "alpha=" + self.alpha,
                                     "--as-of", "2026-11-18T12:00:00Z",
                                     "--out", os.path.join(out_dir, "asof.jsonl")]), 0)
        self.assertEqual(sorted(os.listdir(out_dir)), ["asof-build-report.json", "asof.jsonl"])

    def test_as_of_needs_explicit_out(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            B.main(["--register", self.register, "--board", "alpha=" + self.alpha, "--as-of", "2026-11-18T06:00:00Z"])

    def test_missing_register_fails_closed(self):
        out = os.path.join(self.tmp, "o", "rulings.jsonl")
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            code = B.main(["--register", os.path.join(self.tmp, "nope.md"),
                           "--board", "alpha=" + self.alpha, "--out", out])
        self.assertEqual(code, 2)
        self.assertFalse(os.path.exists(out))

    def test_discover_boards(self):
        root = os.path.join(self.tmp, "home")
        os.makedirs(os.path.join(root, "kanban", "boards", "alpha"))
        os.makedirs(os.path.join(root, "kanban", "boards", "_archived"))
        shutil.copy(self.beta, os.path.join(root, "kanban.db"))
        shutil.copy(self.alpha, os.path.join(root, "kanban", "boards", "alpha", "kanban.db"))
        shutil.copy(self.alpha, os.path.join(root, "kanban", "boards", "_archived", "kanban.db"))
        boards, _ = B.discover_boards(root)
        self.assertEqual(sorted(boards), ["alpha", "default"])


@unittest.skipUnless(HAVE_GIT, "git not installed")
class RegisterAsOf(unittest.TestCase):
    """--as-of takes the register from its git history, never from the file on disk."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ledger-test-git-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, "estate")
        os.makedirs(os.path.join(self.repo, "docs"))
        self.register = os.path.join(self.repo, "docs", "GOVERNANCE.md")
        self.db = os.path.join(self.tmp, "alpha.db")
        make_db(self.db, [("t_a1", "b", 'OPERATOR GO (verbatim): "Go"', T0)])
        git(self.repo, "init", "-q")
        commit_register(self.repo, self.register, REGISTER, "2026-11-10T00:00:00+00:00")
        commit_register(self.repo, self.register, REGISTER_V2, "2026-11-20T00:00:00+00:00")

    def ids(self, as_of):
        lines, report = B.build(self.register, {"alpha": self.db}, as_of)
        return [line["id"] for line in lines if line["kind"] == "rule-row"], report

    def test_register_as_of_uses_history(self):
        now, _ = self.ids(None)
        self.assertIn("rr-G-06", now)
        cut, report = self.ids(B.parse_time("2026-11-15T00:00:00Z"))
        self.assertNotIn("rr-G-06", cut)
        self.assertIn("rr-G-01", cut)
        self.assertEqual(report["register"]["method"], "git-history")
        after, _ = self.ids(B.parse_time("2026-11-21T00:00:00Z"))
        self.assertIn("rr-G-06", after)
        none, report = self.ids(B.parse_time("2026-11-01T00:00:00Z"))
        self.assertEqual(none, [])
        self.assertIsNone(report["register"]["commit"])

    def test_as_of_without_history_fails_closed(self):
        loose = os.path.join(self.tmp, "loose", "GOVERNANCE.md")
        os.makedirs(os.path.dirname(loose))
        shutil.copy(self.register, loose)
        with self.assertRaises(RuntimeError):
            B.build(loose, {"alpha": self.db}, T0)

    def test_as_of_register_in_a_work_tree_but_never_committed_fails_closed(self):
        # the file is inside the git work tree, yet it has no history of its own
        loose = os.path.join(self.repo, "docs", "UNTRACKED-GOVERNANCE.md")
        shutil.copy(self.register, loose)
        with self.assertRaises(RuntimeError) as caught:
            B.build(loose, {"alpha": self.db}, B.parse_time("2026-11-25T00:00:00Z"))
        self.assertIn("no commits", str(caught.exception))
        out = os.path.join(self.tmp, "o", "asof.jsonl")
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            code = B.main(["--register", loose, "--board", "alpha=" + self.db,
                           "--as-of", "2026-11-25T00:00:00Z", "--out", out])
        self.assertEqual(code, 2)
        self.assertFalse(os.path.exists(out))
        # without --as-of the same file is simply read from disk
        lines, _ = B.build(loose, {"alpha": self.db}, None)
        self.assertIn("rr-G-06", [line["id"] for line in lines])

    def test_as_of_register_reached_through_a_symlink(self):
        link = os.path.join(self.tmp, "estate-link")
        os.symlink(self.repo, link)
        via_dir = os.path.join(link, "docs", "GOVERNANCE.md")
        file_link = os.path.join(self.tmp, "REGISTER-LINK.md")
        os.symlink(self.register, file_link)
        for path in (via_dir, file_link):
            lines, report = B.build(path, {"alpha": self.db}, B.parse_time("2026-11-15T00:00:00Z"))
            ids = [line["id"] for line in lines if line["kind"] == "rule-row"]
            self.assertIn("rr-G-01", ids, path)
            self.assertNotIn("rr-G-06", ids, path)
            self.assertEqual(report["register"]["method"], "git-history")
            self.assertEqual(report["register"]["path"], os.path.realpath(self.register))


class ReviewRound2(unittest.TestCase):
    """Planted cases from review round 2: reach statements, inner quotes, long comments."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ledger-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.register = os.path.join(self.tmp, "GOVERNANCE.md")
        with open(self.register, "w", encoding="utf-8") as handle:
            handle.write(REGISTER)

    def scope(self, quote):
        return B.decide_scope(quote, "alpha", "t_x", {"alpha", "beta", "gaudi"})

    def test_a_mention_of_a_ruling_next_to_a_wide_phrase_does_not_widen(self):
        for label, quote in (
                ("pointer", "See my answer on the gaudi board"),
                ("pointer", "Wait for the decision on the gaudi board"),
                ("pointer", "Follow the instruction on this board"),
                ("pointer", "Same answer on the gaudi board"),
                ("pointer", "My order for the whole fleet was ignored"),
                ("pointer", "That decision on this board was wrong"),
                ("embedded clause", "Ask sw-architect whether this rule applies to all boards"),
                ("embedded clause", "I doubt this rule applies to every board"),
                ("embedded clause", "He thinks the rule applies to all boards"),
                ("embedded clause", "Tell me why this decision applies to every board"),
                ("embedded clause", "Pretend this rule applies to all boards"),
                ("time condition", "This rule applies to all boards once QA passes"),
                ("time condition", "This decision applies to every board after the pilot, hold for now"),
                ("time condition", "Apply this ruling to all boards later"),
                ("abbreviation", "This rule applies to all boards, e.g. gaudi, but not skipjack"),
                ("file name", "This rule applies to all boards per GOVERNANCE.md except gaudi"),
                ("exception", "This rule applies to all boards: gaudi excluded"),
                ("trailing words", "This rule applies to every board, I think"),
                ("second thought", "This rule applies to every board. Actually scratch that, just this card."),
                ("question elsewhere", "Why? This rule applies to every board"),
                ("negation elsewhere", "No. This rule applies to every board")):
            scope, rule = self.scope(quote)
            self.assertEqual(scope, "card:t_x", "%s: %s" % (label, quote))
            # ... and each is offered to a person as a candidate
            self.assertTrue(rule.startswith(("S-CARD-CANDIDATE", "S-NEG")), "%s: %s" % (quote, rule))

    def test_a_sentence_that_is_a_statement_of_reach_still_widens(self):
        for quote, want in (
                ("This rule applies to every board from now on", "estate"),
                ("Go. That decision holds fleet-wide.", "estate"),
                ("Yes, this rule applies to every board.", "estate"),
                ("Apply this ruling to all boards", "estate"),
                ("Standing rule for all agents: ask first", "estate"),
                ("Same rule for every card on this board", "board:alpha"),
                ("The same rule applies on the beta board", "board:beta")):
            self.assertEqual(self.scope(quote)[0], want, quote)

    def test_two_sentence_pointer_stays_card_only_in_a_build(self):
        db = os.path.join(self.tmp, "default.db")
        other = os.path.join(self.tmp, "gaudi.db")
        make_db(db, [
            ("t_1", "butler", 'OPERATOR GO (2026-11-20, verbatim): '
             '"Yes, restart the gateway now. See my answer on the gaudi board for the rest"', T0),
            ("t_2", "butler", 'OPERATOR RULING (2026-11-20, verbatim): "This rule applies to every board from now on"',
             T0 + 1),
        ])
        make_db(other, [("t_9", "butler", 'OPERATOR GO (verbatim): "Go"', T0)])
        lines, report = B.build(self.register, {"default": db, "gaudi": other})
        by_id = {line["id"]: line for line in lines}
        pointer = by_id["ow-default-t_1-c1"]
        self.assertEqual(pointer["scope"], "card:t_1")
        self.assertTrue(pointer["scope_rule"].startswith("S-CARD-CANDIDATE"))
        self.assertEqual([c["id"] for c in report["wider_scope_candidates"]], ["ow-default-t_1-c1"])
        # the one line that did widen is listed too, so a person can check both directions
        self.assertEqual(by_id["ow-default-t_2-c2"]["scope"], "estate")
        self.assertEqual([(w["id"], w["scope"]) for w in report["widened_scope_lines"]],
                         [("ow-default-t_2-c2", "estate")])

    def test_inner_quote_after_a_space_rejected(self):
        for body in ('OPERATOR RULING (2026-11-20, verbatim): "Do not touch "/local/compose" ever"',
                     'OPERATOR RULING (verbatim): "Never run "--force" pushes on this repo"',
                     'OPERATOR GO (verbatim): "Approve "(option 2)" only if QA passes"',
                     'OPERATOR RULING (verbatim): "Do not print "$STEWARD_BOT_TOKEN" anywhere"',
                     'OPERATOR GO (verbatim): "Go ahead with "~/plan-b.md" but not before Monday"',
                     'OPERATOR HOLD (verbatim): "Hold "`make deploy`" until I say"',
                     'OPERATOR RULING (verbatim): "Leave ".env" files alone, all of them"',
                     'OPERATOR GO (verbatim): \u201cApprove \u201d(option 2) only\u201d'):
            admitted, info = B.extract_operator_words(body)
            self.assertFalse(admitted, body)
            self.assertEqual(info["reason"], "quote-cut-by-inner-quote", body)
        for body in ('OPERATOR GO (verbatim): "Go now"', 'OPERATOR GO (verbatim): "Go now" (he tapped "option 1")'):
            self.assertEqual(B.extract_operator_words(body), (True, {"stamp": "OPERATOR GO", "quote": "Go now"}))
        db = os.path.join(self.tmp, "alpha.db")
        make_db(db, [("t_1", "butler", 'OPERATOR GO (verbatim): "Approve "(option 2)" only if QA passes"', T0)])
        lines, report = B.build(self.register, {"alpha": db})
        self.assertFalse([line for line in lines if line["kind"] == "operator-words"])
        self.assertEqual([r["reason"] for r in report["rejected"] if r["kind"] == "operator-words"],
                         ["quote-cut-by-inner-quote"])

    LONG = 200000        # characters per planted comment
    LONG_BOUND = 20.0    # processor seconds for the whole build; about 1 s when linear

    def test_long_comments_build_in_linear_time(self):
        # Comment length has no limit and any seat can post a stamped comment:
        # a pattern that is quadratic in the length (72 s for 96,000
        # characters of "ab-" before the fix) would stall every later build.
        size = self.LONG
        units = ("ab-", "a", "ab.", "eyJaaaaaaaaaaaa-", "token=", "://a", "a:", "aB3-")
        comments = []
        for index, unit in enumerate(units):
            filler = (unit * (size // len(unit) + 1))[:size]
            comments.append(("t_%d" % index, "worker", "OPERATOR DECISION needed: " + filler, T0 + index))
            comments.append(("t_%d" % index, "worker", 'OPERATOR GO (verbatim): "Go now" ' + filler, T0 + 100 + index))
        db = os.path.join(self.tmp, "alpha.db")
        make_db(db, comments)
        started = time.process_time()  # processor time: a busy host must not fail the test
        lines, report = B.build(self.register, {"alpha": db})
        took = time.process_time() - started
        self.assertEqual(report["comments_scanned"], 2 * len(units))
        self.assertLess(took, self.LONG_BOUND, "building %d long comments took %.1f s" % (len(comments), took))
        for entry in report["rejected"]:
            self.assertLessEqual(len(entry.get("excerpt", "")), 160)


class ReviewRound3(unittest.TestCase):
    """Planted cases from review round 3: he ruled again in a comment that is not admitted."""

    QUOTE = 'OPERATOR GO (2026-11-18, verbatim): "%s"'

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ledger-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.estate = os.path.join(self.tmp, "estate")
        os.makedirs(self.estate)
        self.register = os.path.join(self.estate, "GOVERNANCE.md")
        with open(self.register, "w", encoding="utf-8") as handle:
            handle.write(REGISTER)
        if HAVE_GIT:
            git(self.estate, "init", "-q")
            commit_register(self.estate, self.register, REGISTER, "2026-11-01T00:00:00+00:00")
        self.alpha = os.path.join(self.tmp, "alpha.db")
        self.beta = os.path.join(self.tmp, "beta.db")
        q = self.QUOTE
        make_db(self.alpha, [
            # t_1: admitted line (1), then a stamped comment without quotation marks (2)
            ("t_1", "butler", q % "Go at the next quiet moment", T0),
            ("t_1", "butler", "OPERATOR DECISION (via DM prompt, 2026-11-19): changed my mind, do option 2", T0 + 50 * HOUR),
            # t_2: admitted line (3), then a lower-case stamp with new words (4)
            ("t_2", "butler", q % "Keep parked until they reply", T0 + 1),
            ("t_2", "butler", 'Operator GO 2026-11-19: "unpark it now"', T0 + 51 * HOUR),
            # t_3: admitted line (5), then a stamped comment that quotes the earlier words (6)
            ("t_3", "butler", q % "Keep waiting", T0 + 2),
            ("t_3", "butler", 'OPERATOR DECISION replacing his earlier "Keep waiting": go even if agents are busy', T0 + 52 * HOUR),
            # t_4: admitted line (7); the later stamped comments are on another card (8) and another board
            ("t_4", "butler", q % "Ship the small fix", T0 + 3),
            ("t_5", "butler", "OPERATOR DECISION (via DM prompt): do something else", T0 + 53 * HOUR),
            # t_6: admitted line (9), then comments with the stamp further down (10, 11)
            ("t_6", "butler", q % "Hold the release", T0 + 4),
            ("t_6", "worker", "Unblocked per OPERATOR GO on the parent card.", T0 + 54 * HOUR),
            ("t_6", "worker", "Still waiting; see the OPERATOR HOLD above.", T0 + 55 * HOUR),
            # t_7: admitted line (12), then a stamped comment turned away for a token shape (13)
            ("t_7", "butler", q % "Use the old key", T0 + 5),
            ("t_7", "ops", 'OPERATOR GO (2026-11-19, verbatim): "Use this one"\nkey is %s' % FAKE_TOKEN, T0 + 56 * HOUR),
            # t_8: admitted (14), not admitted (15), admitted (16), not admitted (17)
            ("t_8", "butler", q % "First", T0 + 6),
            ("t_8", "butler", "operator ruling: second, no marks", T0 + 57 * HOUR),
            ("t_8", "butler", q % "Third", T0 + 58 * HOUR),
            ("t_8", "butler", "OPERATOR HOLD (via DM prompt): fourth, no marks", T0 + 59 * HOUR),
            # t_9: a stamped comment BEFORE the admitted line supersedes nothing (18, 19)
            ("t_9", "butler", "OPERATOR DECISION (via DM prompt): an earlier answer", T0 + 7),
            ("t_9", "butler", q % "The later answer", T0 + 60 * HOUR),
            # t_10: admitted line (20), then a comment that only talks about him (21)
            ("t_10", "butler", q % "Leave it", T0 + 8),
            ("t_10", "worker", "The operator has not decided on the rest yet.", T0 + 61 * HOUR),
        ])
        make_db(self.beta, [
            ("t_4", "butler", "OPERATOR DECISION (via DM prompt): same card id, other board", T0 + 62 * HOUR),
        ])
        self.boards = {"alpha": self.alpha, "beta": self.beta}

    def build(self, as_of=None):
        lines, report = B.build(self.register, self.boards, as_of)
        return {line["id"]: line for line in lines}, report

    def test_later_stamped_comment_that_is_not_admitted_supersedes(self):
        lines, report = self.build()
        for line_id, by, reason in (
                ("ow-alpha-t_1-c1", "not-admitted:alpha/t_1/c2", "no-verbatim-quote"),          # no quotation marks
                ("ow-alpha-t_2-c3", "not-admitted:alpha/t_2/c4", "stamp-not-uppercase"),        # lower-case stamp
                ("ow-alpha-t_3-c5", "not-admitted:alpha/t_3/c6", "quote-not-marked-verbatim"),  # quotes the earlier words
                ("ow-alpha-t_7-c12", "not-admitted:alpha/t_7/c13", "token-shaped-string"),      # read from the comment itself
                ("ow-alpha-t_8-c16", "not-admitted:alpha/t_8/c17", "no-verbatim-quote")):
            self.assertEqual(lines[line_id]["superseded_by"], by, line_id)
            self.assertIn("P-SAME-CARD-STAMP", lines[line_id]["supersede_rule"])
            self.assertIn("(%s)" % reason, lines[line_id]["supersede_rule"])
        # a later admitted line is named in preference to a comment in between
        self.assertEqual(lines["ow-alpha-t_8-c14"]["superseded_by"], "ow-alpha-t_8-c16")
        self.assertTrue(lines["ow-alpha-t_8-c14"]["supersede_rule"].startswith("P-SAME-CARD:"))
        self.assertEqual(
            [(e["id"], e["by_comment_id"], e["not_admitted_because"]) for e in report["superseded_by_not_admitted_comment"]],
            [("ow-alpha-t_1-c1", 2, "no-verbatim-quote"), ("ow-alpha-t_2-c3", 4, "stamp-not-uppercase"),
             ("ow-alpha-t_3-c5", 6, "quote-not-marked-verbatim"), ("ow-alpha-t_7-c12", 13, "token-shaped-string"),
             ("ow-alpha-t_8-c16", 17, "no-verbatim-quote")])
        self.assertEqual(report["lines_superseded_by"],
                         {"later-admitted-line": 1, "later-stamped-comment-not-admitted": 5, "retired-in-register": 1})
        self.assertEqual(report["lines_superseded"], 7)
        # the token never reaches either file
        self.assertNotIn(FAKE_TOKEN, json.dumps(list(lines.values())) + json.dumps(report))

    def test_what_does_not_supersede(self):
        lines, report = self.build()
        # another card, the same card id on another board, an earlier stamped
        # comment, a later comment without a stamp
        for line_id in ("ow-alpha-t_4-c7", "ow-alpha-t_9-c19", "ow-alpha-t_10-c20"):
            self.assertIsNone(lines[line_id]["superseded_by"], line_id)
            self.assertNotIn("supersede_rule", lines[line_id])
        self.assertEqual(lines["ow-alpha-t_4-c7"]["subject"], "card:alpha/t_4")
        # a stamp further down is not a ruling the builder can see: the line
        # stays live and is listed for a person, with the later comment ids
        self.assertIsNone(lines["ow-alpha-t_6-c9"]["superseded_by"])
        self.assertEqual(report["live_lines_with_later_stamp_mention"],
                         [{"id": "ow-alpha-t_6-c9", "board": "alpha", "card": "t_6", "later_comment_ids": [10, 11]}])

    @unittest.skipUnless(HAVE_GIT, "git not installed")
    def test_as_of_before_the_later_comment_leaves_the_line_live(self):
        lines, report = self.build(as_of=T0 + HOUR)
        for line_id in ("ow-alpha-t_1-c1", "ow-alpha-t_2-c3", "ow-alpha-t_3-c5", "ow-alpha-t_7-c12",
                        "ow-alpha-t_8-c14", "ow-alpha-t_6-c9"):
            self.assertIsNone(lines[line_id]["superseded_by"], line_id)
        self.assertEqual(report["superseded_by_not_admitted_comment"], [])
        self.assertEqual(report["live_lines_with_later_stamp_mention"], [])
        # the cut is exact at the later comment's second
        at, _ = self.build(as_of=T0 + 50 * HOUR)
        self.assertEqual(at["ow-alpha-t_1-c1"]["superseded_by"], "not-admitted:alpha/t_1/c2")
        before, _ = self.build(as_of=T0 + 50 * HOUR - 1)
        self.assertIsNone(before["ow-alpha-t_1-c1"]["superseded_by"])

    def test_stamped_comment_without_a_date_counts_as_later(self):
        db = os.path.join(self.tmp, "gamma.db")
        make_db(db, [("t_1", "butler", self.QUOTE % "Go", T0)])
        conn = sqlite3.connect(db)
        conn.execute("INSERT INTO task_comments (task_id, author, body, created_at) VALUES (?, ?, ?, ?)",
                     ("t_1", "butler", "OPERATOR HOLD (via DM prompt): stop", "not a date"))
        conn.commit()
        conn.close()
        lines, _ = B.build(self.register, {"gamma": db})
        line = [l for l in lines if l["kind"] == "operator-words"][0]
        self.assertEqual(line["superseded_by"], "not-admitted:gamma/t_1/c2")
        self.assertIn("(unreadable-comment-date)", line["supersede_rule"])

    def test_inner_quote_after_a_bracket_or_an_equals_sign_rejected(self):
        for body in ('OPERATOR RULING (verbatim): "Use path="/local/x" only"',
                     'OPERATOR RULING (verbatim): "Never export KEY="$VALUE" in a unit"',
                     'OPERATOR GO (verbatim): "Approve it ("/opt" path) and nothing else"',
                     'OPERATOR GO (verbatim): "Keep the list ["a", "b"] as it is"',
                     'OPERATOR GO (verbatim): "Send {"mode": 1} only"'):
            admitted, info = B.extract_operator_words(body)
            self.assertFalse(admitted, body)
            self.assertEqual(info["reason"], "quote-cut-by-inner-quote", body)
        # brackets and equals signs inside or at the end of whole words are fine
        for body, quote in (('OPERATOR GO (verbatim): "Go (option 2)"', "Go (option 2)"),
                            ('OPERATOR GO (verbatim): "Set mode=active (now)"', "Set mode=active (now)")):
            self.assertEqual(B.extract_operator_words(body), (True, {"stamp": "OPERATOR GO", "quote": quote}))
        db = os.path.join(self.tmp, "delta.db")
        make_db(db, [("t_1", "butler", 'OPERATOR GO (verbatim): "Approve it ("/opt" path) and nothing else"', T0)])
        lines, report = B.build(self.register, {"delta": db})
        self.assertFalse([line for line in lines if line["kind"] == "operator-words"])
        self.assertEqual([r["reason"] for r in report["rejected"] if r["kind"] == "operator-words"],
                         ["quote-cut-by-inner-quote"])


class Times(unittest.TestCase):
    def test_parse_time(self):
        self.assertEqual(B.parse_time("2026-11-18T11:06:40Z"), T0)
        self.assertEqual(B.parse_time("2026-11-18T06:06:40-05:00"), T0)
        self.assertEqual(B.parse_time("2026-11-18T11:06:40"), T0)
        self.assertEqual(B.parse_time(str(T0)), T0)
        with self.assertRaises(ValueError):
            B.parse_time("yesterday")


if __name__ == "__main__":
    unittest.main()
