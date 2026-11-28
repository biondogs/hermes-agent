#!/usr/bin/env python3
"""Rulings ledger builder (estate steward, M1a build card 5).

A plain program with no AI in it. It builds ``ledger/rulings.jsonl`` from

  (a) the rows of the rule register (hermes-estate ``docs/GOVERNANCE.md`` §1),
      one ledger line per row, and
  (b) the operator's own words quoted verbatim in stamped card comments
      (OPERATOR DECISION / GO / RULING / HOLD / CHALLENGE).

Nothing else is admitted: no paraphrase, no relayed summary, no card body.
Board databases are opened read-only.  The only files written are the ledger
(atomic replace) and a build report listing every rejected candidate and why.

Python 3 standard library only.  See README.md for the admission rules.
"""

import argparse
import datetime as _dt
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile

BUILDER_VERSION = "4"

STAMP_KINDS = ("DECISION", "GO", "RULING", "HOLD", "CHALLENGE")

# ----------------------------------------------------------------------------
# time helpers (all times UTC ISO-8601)
# ----------------------------------------------------------------------------


def parse_time(text):
    """Parse ``--as-of``: epoch seconds or ISO-8601 (naive = UTC). Returns epoch int."""
    text = str(text).strip()
    if re.fullmatch(r"\d{9,11}", text):
        return int(text)
    iso = text
    if iso.endswith(("Z", "z")):
        iso = iso[:-1] + "+00:00"
    try:
        when = _dt.datetime.fromisoformat(iso)
    except ValueError:
        raise ValueError("not a time: %r (use ISO-8601, e.g. 2026-11-20T14:00:00Z)" % text)
    if when.tzinfo is None:
        when = when.replace(tzinfo=_dt.timezone.utc)
    return int(when.timestamp())


def iso_utc(epoch):
    return _dt.datetime.fromtimestamp(int(epoch), _dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ----------------------------------------------------------------------------
# token-shaped strings: a comment carrying one is rejected, counted, not stored
# ----------------------------------------------------------------------------

_TOKEN_PATTERNS = [
    ("api-key-prefix", re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_\-]{16,}")),
    ("github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}")),
    ("github-pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}")),
    ("slack-token", re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}")),
    ("aws-key-id", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("hf-token", re.compile(r"\bhf_[A-Za-z0-9]{20,}")),
    ("telegram-bot-token", re.compile(r"\b\d{8,10}:[A-Za-z0-9_\-]{30,}")),
    ("jwt", re.compile(r"(?<![A-Za-z0-9_\-])eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.")),
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("bearer", re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{20,}")),
    ("url-credentials", re.compile(r"://[^\s/:@]{1,256}:[^\s/@]{1,256}@")),
    (
        "secret-assignment",
        re.compile(
            r"(?i)\b(?:password|passwd|secret|token|api[_\-]?key)\s*[=:]\s*[\"']?"
            r"(?=[A-Za-z0-9_\-+/=.]{0,64}\d)[A-Za-z0-9_\-+/=.]{16,}"
        ),
    ),
]
_GENERIC_RUN = re.compile(r"(?<![A-Za-z0-9_\-])[A-Za-z0-9_\-]{24,}(?![A-Za-z0-9_\-])")
_UNBROKEN = re.compile(r"[A-Za-z0-9]{24,}")
_LONG_HEX = re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{32,}(?![0-9A-Za-z])")
# Every pattern above runs over whole comments, whose length has no limit, so
# each must take time proportional to the length: a pattern either starts with
# a literal, or is anchored by a look-behind to the start of a run (one try
# per run), or has bounded repeats.  tests: test_long_comments_build_in_linear_time.


def _three_classes(run):
    return bool(re.search(r"[a-z]", run) and re.search(r"[A-Z]", run) and re.search(r"\d", run))


def _looks_random(run):
    """True for a long run that reads like key material, not like a file name.

    Hyphenated names with dates (``reply20-costbear-ask-v1-20261111T1924Z``)
    are common in comments and are not secrets; key material either has a long
    unbroken stretch mixing upper case, lower case and digits, or flips
    between those classes at nearly every character.
    """
    for piece in _UNBROKEN.findall(run):
        if _three_classes(piece):
            return True
    if len(run) >= 32 and _three_classes(run):
        bare = re.sub(r"[_\-]", "", run)
        kinds = ["l" if c.islower() else "u" if c.isupper() else "d" for c in bare]
        flips = sum(1 for a, b in zip(kinds, kinds[1:]) if a != b)
        if flips >= 0.4 * len(bare):
            return True
    return False


def token_shape(body, quote=None):
    """Return the name of the first token shape found, or None.

    ``body`` is the whole comment; ``quote`` (optional) is the quoted span,
    which is checked more strictly (a long hex run inside his quoted words is
    also refused; in the surrounding comment hex runs are file hashes).
    """
    for name, pattern in _TOKEN_PATTERNS:
        if pattern.search(body):
            return name
    for match in _GENERIC_RUN.finditer(body):
        if _looks_random(match.group(0)):
            return "long-mixed-string"
    if quote is not None and _LONG_HEX.search(quote):
        return "long-hex-in-quote"
    return None


# Excerpts in the build report exist only to help a person find the comment.
# Anything that could be key material is masked there, including shapes the
# token check lets through (a bare hex run is usually a file hash, but it can
# be a key).
_MASK_HEX = re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{20,}(?![0-9A-Za-z])")
# a whole run of key characters, tried once per run (the look-behind stops a
# second try inside the same run); what is inside is tested in Python
_MASK_RUN = re.compile(r"(?<![A-Za-z0-9+/=_\-])[A-Za-z0-9+/=_\-]{20,}")
_MASK_STRETCH = re.compile(r"[A-Za-z0-9]{20,}")


def mask_opaque(text):
    """Replace long hex runs and long unbroken runs holding a digit by a placeholder."""
    text = _MASK_HEX.sub(lambda m: "<hex:%d>" % len(m.group(0)), text)

    def run(match):
        value = match.group(0)
        if _MASK_STRETCH.search(value) and re.search(r"\d", value):
            return "<run:%d>" % len(value)
        return value

    return _MASK_RUN.sub(run, text)


# ----------------------------------------------------------------------------
# admission of the operator's words
# ----------------------------------------------------------------------------

# The stamp must open the comment (markdown emphasis / heading marks allowed).
_LEADING_STAMP = re.compile(r"\A[\s*_#>`]*OPERATOR[ \-](DECISION|GO|RULING|HOLD|CHALLENGE)\b")
_LEADING_STAMP_NOCASE = re.compile(r"(?i)\A[\s*_#>`]*operator[ \-](?:decision|go|ruling|hold|challenge)\b")
_ANY_STAMP = re.compile(r"OPERATOR[ \-](?:DECISION|GO|RULING|HOLD|CHALLENGE)\b")

_QUOTE_PAIRS = {'"': '"', "\u201c": "\u201d"}
MAX_HEADER = 300
MAX_QUOTE = 4000

# Words in the header (stamp .. opening quote) that mean the comment is a
# request, a relay or a status note rather than his ruling, or that the first
# quoted span is something other than his answer (the question he was asked).
_HEADER_DENY = re.compile(
    r"(?i)\b(?:needed|need|needs|required|requires|require|pending|awaiting|await|waiting|"
    r"requested|request|missing|absent|wanted|draft|drafted|proposed|proposal|template|example|"
    r"options|option list|question|asked|asks|ask|asking|not|no|never|without|if|would|should|"
    r"expired|void|voided|stale|withdrawn|revoked|paraphrase|paraphrased|paraphrasing|"
    r"(?<!decision-)summary|summarised|summarized|gist|roughly|in effect|in short|reminder|nudge|"
    r"intent|intended|intention|meant|means|meaning|reading|interpretation|interpreted)\b"
)
_HEADER_VERBATIM = re.compile(r"(?i)\bverbatim\b")
_HEADER_SENTENCE_BREAK = re.compile(r"[.!?][\s*_]+[A-Z(]|\n\s*\n")
# Without the word "verbatim", the header may hold only a date, one
# parenthetical and the colon:  OPERATOR RULING (2026-11-02, direct chat): "..."
_HEADER_BARE = re.compile(
    r"\A\s*(?:~?\d[\dT:\-. xZ~]*(?:\s[A-Z]{2,4})?)?\s*(?:\([^()\n]*\))?\s*:\Z")


def _header_ok(header):
    """Is the opening quote presented as his words? Returns a reject reason or None."""
    if len(header) > MAX_HEADER or _HEADER_SENTENCE_BREAK.search(header):
        return "quote-not-in-stamp-header", None
    denied = _HEADER_DENY.search(header)
    if denied:
        return "header-not-a-ruling", denied.group(0).lower()
    tail = re.sub(r"[\s*_>]+\Z", "", header)
    if _HEADER_VERBATIM.search(header):
        if tail.endswith((":", ")", "\u2014", "\u2013", "-")) or tail.lower().endswith("verbatim"):
            return None, None
        return "quote-not-marked-verbatim", None
    if _HEADER_BARE.match(tail):
        return None, None
    return "quote-not-marked-verbatim", None


def extract_operator_words(body):
    """Decide whether ``body`` is an admissible stamped comment.

    Returns ``(admitted, info)``.  When admitted, ``info`` has ``stamp`` and
    ``quote``.  When not, ``info`` has ``reason`` and ``candidate``.  A
    comment is a candidate when it opens with a stamp, or carries an
    upper-case stamp anywhere; a comment that merely talks about an
    "operator go" in running text is not a candidate and is only counted.
    """
    lead = _LEADING_STAMP.match(body)
    if not lead:
        if _LEADING_STAMP_NOCASE.match(body):
            return False, {"candidate": True, "reason": "stamp-not-uppercase"}
        if _ANY_STAMP.search(body):
            return False, {"candidate": True, "reason": "stamp-not-leading"}
        return False, {"candidate": False, "reason": "no-stamp"}
    stamp = "OPERATOR " + lead.group(1)
    rest = body[lead.end():]

    open_at = -1
    for index, char in enumerate(rest):
        if char in _QUOTE_PAIRS:
            open_at = index
            break
    if open_at < 0:
        return False, {"candidate": True, "reason": "no-verbatim-quote", "stamp": stamp}
    reason, detail = _header_ok(rest[:open_at])
    if reason:
        info = {"candidate": True, "reason": reason, "stamp": stamp}
        if detail:
            info["detail"] = detail
        return False, info

    closer = _QUOTE_PAIRS[rest[open_at]]
    close_at = rest.find(closer, open_at + 1)
    if close_at < 0:
        return False, {"candidate": True, "reason": "unterminated-quote", "stamp": stamp}
    raw = rest[open_at + 1:close_at]
    quote = raw.strip()
    # A quotation mark inside his words ends the span early ("Do not "fix"
    # this" would be admitted as "Do not").  A closing mark that runs straight
    # into a letter or digit is such an inner mark; so is one that follows
    # white space (an inner opening mark follows a space: "Approve "(option
    # 2)" only if QA passes"; a real closing mark does not); and so is any
    # other double quotation mark inside the span.  The fragment is not his
    # words.
    after = rest[close_at + 1:close_at + 2]
    # The same holds for a span that ends with an opening bracket or an equals
    # sign ("Approve it ("/opt" path)", "Use path="/local/x" only"): his words
    # do not stop there.
    if after.isalnum() or (raw and (raw[-1].isspace() or raw[-1] in "([{=")):
        return False, {"candidate": True, "reason": "quote-cut-by-inner-quote", "stamp": stamp}
    if any(mark in quote for mark in '"\u201c\u201d'):
        return False, {"candidate": True, "reason": "quote-marks-mixed", "stamp": stamp}
    if not quote:
        return False, {"candidate": True, "reason": "empty-quote", "stamp": stamp}
    if len(quote) > MAX_QUOTE:
        return False, {"candidate": True, "reason": "quote-too-long", "stamp": stamp}
    return True, {"stamp": stamp, "quote": quote}


# ----------------------------------------------------------------------------
# scope: card-only unless his quoted words themselves say wider
# ----------------------------------------------------------------------------

#
# A wide phrase in his words ("fleet-wide", "all boards") is not enough: it
# may be how far an action goes ("enable fleet-wide for every worker"), a
# question, or a passing mention.  A ruling noun next to a wide phrase is not
# enough either: "See my answer on the gaudi board" points somewhere else and
# "Ask whether this rule applies to all boards" only talks about it.  The
# scope widens only when one sentence of his words IS a statement of the
# ruling's reach, in one of three fixed forms (N = this|that|the|same|the
# same|my + rule|ruling|decision|policy|law|answer|instruction|order, or
# "standing rule|order|instruction"; W = a wide phrase):
#
#   N applies|holds|goes|stands [to|for|on|across|in] W   "This rule applies to every board"
#   S for|across W                                        "Same rule for every card on this board"
#   apply N to|on|across W                                "Apply this ruling to all boards"
#
# (S = same|the same + one of those nouns, or "standing rule|order|
# instruction"; "my answer on the gaudi board" is a pointer, so the verbless
# form takes neither "this|that|the|my" nor "on")
# and all of the following hold:
#   - the form opens the sentence, after at most two short lead-in words
#     ("Yes,", "Go,", "OK,", "And", "So");
#   - nothing follows the wide phrase but the end of the sentence, "from now
#     on" (and the like), or a colon and the rule text;
#   - the whole quote (not just that sentence: a full stop inside "e.g." or a
#     file name splits sentences) holds no question mark, no negation and no
#     condition, exception or second thought.
# Any doubt stays card-only.  Everything that carries a wide phrase without
# widening is listed in the build report as a wider-scope candidate, and every
# line that did widen is listed there too, for a person to look at.

_ESTATE_WIDE = (
    r"(?:estate[- ]wide|fleet[- ]wide|all (?:the )?boards|every board|"
    r"(?:the )?(?:whole|entire) (?:estate|fleet)|the (?:estate|fleet)|"
    r"all profiles|every profile|all agents|every agent|all seats|every seat)"
)
_ESTATE_MENTION = re.compile(
    r"(?i)\b(?:estate[- ]wide|fleet[- ]wide|all (?:the )?boards|every board|"
    r"across the (?:estate|fleet|boards)|(?:whole|entire) (?:estate|fleet)|"
    r"all profiles|every profile|all agents|every agent|all seats|every seat)\b"
)
_THIS_BOARD_WIDE = (
    r"(?:board[- ]wide|(?:the |this )?(?:whole|entire) board|"
    r"(?:every|all) cards? on (?:this|the) board|this board)"
)
_THIS_BOARD_MENTION = re.compile(
    r"(?i)\b(?:board[- ]wide|(?:whole|entire) board|"
    r"(?:every|all) cards? on (?:this|the) board|this board)\b"
)
_RULING_NOUN = (
    r"(?:(?:this|that|the\s+same|the|same|my)\s+(?:standing\s+)?"
    r"(?:rule|ruling|decision|policy|law|answer|instruction|order)|"
    r"standing\s+(?:rule|order|instruction))"
)
_SAME_NOUN = (
    r"(?:(?:the\s+)?same\s+(?:standing\s+)?"
    r"(?:rule|ruling|decision|policy|law|answer|instruction|order)|"
    r"standing\s+(?:rule|order|instruction))"
)
_SENTENCE = re.compile(r"[^.!?;\n]+[.!?;]?")
# These three are tested over the whole quote.
_QUOTE_NEGATION = re.compile(
    r"(?i)(?:\b(?:not|no|never|without|nothing|none|nor|neither|cannot)\b|n['\u2019]t\b)")
_QUOTE_CONDITION = re.compile(
    r"(?i)\b(?:if|unless|until|only|except|but|maybe|perhaps|once|after|when|before|whether|"
    r"provided|providing|assuming|while|whenever|just|actually|scratch|though|although|however|"
    r"excluded|excluding|exclude|excludes|apart|besides|minus|bar|barring|save|other\s+than|"
    r"unlike|instead|rather|wait|sorry|hmm|some|most|partly|partially|temporarily|"
    r"for\s+now|for\s+today|this\s+once|one[- ]off)\b")
_LEAD_IN = r"(?:(?:yes|yep|go|ok|okay|approved|agreed|confirmed|and|so|also)\s*[,:\u2014\u2013\-]?\s+){0,2}"
_REACH_TAIL = (r"(?:\s+(?:from\s+now\s+on|from\s+here\s+on|going\s+forward|as\s+of\s+now|too|as\s+well))?"
               r"\s*(?:[.!;]|:\s*\S.*)?")


def _reach(wide):
    """A whole sentence that states the reach of the ruling (three forms)."""
    return re.compile(
        r"(?is)\A\s*%(lead)s(?P<reach>"
        r"%(n)s\s+(?:also\s+|now\s+)?(?:applies|holds|goes|stands)\s+"
        r"(?:(?:to|for|on|across|in)\s+)?(?:the\s+)?%(w)s"
        r"|%(s)s\s+(?:for|across)\s+(?:the\s+)?%(w)s"
        r"|apply\s+%(n)s\s+(?:to|on|across)\s+(?:the\s+)?%(w)s"
        r")%(tail)s\s*\Z" % {"n": _RULING_NOUN, "s": _SAME_NOUN, "w": wide,
                               "lead": _LEAD_IN, "tail": _REACH_TAIL})


_REACH_ESTATE = _reach(_ESTATE_WIDE)
_REACH_THIS_BOARD = _reach(_THIS_BOARD_WIDE)


def decide_scope(quote, board, card, known_boards):
    """Return ``(scope, scope_rule)`` for an operator-words line.

    ``quote`` must be his quoted words only, never the stamping agent's text.
    A rule name starting ``S-CARD-CANDIDATE`` or ``S-NEG`` means the words
    carry a wide phrase that was not taken as a statement of reach.
    """
    card_scope = "card:%s" % card
    named = [(slug, r"(?:the\s+)?%s board" % re.escape(slug))
             for slug in sorted(known_boards, key=len, reverse=True)]
    mention, why = None, None
    if "?" in quote:
        blocked = "his words hold a question"
    elif _QUOTE_NEGATION.search(quote):
        blocked = "negated"
    elif _QUOTE_CONDITION.search(quote):
        blocked = "his words carry a condition, an exception or a second thought (%r)" % (
            _QUOTE_CONDITION.search(quote).group(0).lower())
    else:
        blocked = None
    for found in _SENTENCE.finditer(quote):
        sentence = found.group(0)
        tests = [("estate", "S-ESTATE", _REACH_ESTATE, _ESTATE_MENTION),
                 ("board:%s" % board, "S-BOARD-THIS", _REACH_THIS_BOARD, _THIS_BOARD_MENTION)]
        for slug, wide in named:
            tests.append(("board:%s" % slug, "S-BOARD-NAMED", _reach(wide),
                          re.compile(r"(?i)\b(?:on|for|across|to) %s\b" % wide)))
        for scope, rule, reach, seen in tests:
            hit = seen.search(sentence)
            if not hit:
                continue
            if blocked:
                reason = blocked
            else:
                stated = reach.match(sentence)
                if stated:
                    return scope, "%s: his quoted words state the reach of the ruling: %r" % (
                        rule, re.sub(r"\s+", " ", stated.group("reach")))
                reason = "it is not a statement of the ruling's reach"
            if mention is None:
                mention, why = hit.group(0), reason
    if mention is None:
        return card_scope, "S-CARD: default; his quoted words name no wider scope"
    if why == "negated":
        return card_scope, ("S-NEG: his quoted words say %r and also hold a negation; "
                            "kept card-only" % mention)
    return card_scope, ("S-CARD-CANDIDATE: his quoted words say %r but %s; kept card-only, "
                        "listed as a wider-scope candidate" % (mention, why))


# ----------------------------------------------------------------------------
# rule register
# ----------------------------------------------------------------------------

_ROW = re.compile(r"^\|\s*\*\*(G-\d+)\*\*\s*\|")
_HEAD = re.compile(r"^\|\s*Id\s*\|")


def _cells(raw):
    return [cell.strip() for cell in raw.strip().strip("|").split(" | ")]


def _columns(header_cells):
    """Map the columns the builder needs to their index, by header name.

    The register changed layout over time (6 columns, then 9, then 6 again
    under other names), and ``--as-of`` reads the old layouts.
    """
    found = {}
    for index, name in enumerate(header_cells):
        low = name.lower()
        if low.startswith("law"):
            found.setdefault("law", index)
        elif low in ("since", "date"):
            found.setdefault("since", index)
        elif low.startswith(("statement", "ruling")):
            found.setdefault("statement", index)
        elif low == "scope":
            found.setdefault("scope", index)
    return found


def parse_register(text, known_boards):
    """Parse the §1 registry table. Returns (lines, rejects)."""
    lines, rejects, seen = [], [], set()
    in_registry = False
    width, cols = None, None
    for number, raw in enumerate(text.splitlines(), 1):
        if raw.startswith("## "):
            in_registry = bool(re.match(r"^##\s+1\.\s", raw))
            continue
        if not in_registry:
            continue
        if _HEAD.match(raw):
            head = _cells(raw)
            width, cols = len(head), _columns(head)
            continue
        match = _ROW.match(raw)
        if not match:
            continue
        row = match.group(1)
        if cols is None or "law" not in cols or "statement" not in cols:
            rejects.append({"kind": "rule-row", "row": row, "line_no": number,
                            "reason": "register-layout-unknown"})
            continue
        cells = _cells(raw)
        if len(cells) != width:
            rejects.append({"kind": "rule-row", "row": row, "line_no": number,
                            "reason": "register-row-malformed",
                            "detail": "%d cells, header has %d" % (len(cells), width)})
            continue
        if row in seen:
            rejects.append({"kind": "rule-row", "row": row, "line_no": number,
                            "reason": "register-row-duplicate"})
            continue
        seen.add(row)
        law, statement = cells[cols["law"]], cells[cols["statement"]]
        since = cells[cols["since"]] if "since" in cols else None
        scope_cell = cells[cols["scope"]] if "scope" in cols else None
        if token_shape(raw):
            rejects.append({"kind": "rule-row", "row": row, "line_no": number,
                            "reason": "token-shaped-string"})
            continue
        if scope_cell is None:
            scope, rule = "estate", "R-NOSCOPE: the register of that date has no Scope column; rows are estate-level"
        elif re.match(r"(?i)^fleet\b", scope_cell):
            scope, rule = "estate", "R-FLEET: register Scope cell starts with 'fleet'"
        else:
            lane = re.match(r"^lane:([A-Za-z0-9._\-]+)(?:\s*\(|\s*$)", scope_cell)
            if lane and lane.group(1) in known_boards:
                scope = "board:%s" % lane.group(1)
                rule = "R-LANE-BOARD: register Scope cell is lane:%s, a board" % lane.group(1)
            else:
                scope = "estate"
                rule = ("R-NARROW: register Scope cell is neither 'fleet' nor one board; the row is "
                        "estate-level law that binds only the seats named in register_scope")
        retired = bool(re.match(r"^\W*RETIRED\b", statement))
        lines.append({
            "id": "rr-%s" % row,
            "text": "%s: %s" % (re.sub(r"\*\*", "", law), statement),
            "kind": "rule-row",
            "source": {"register": "docs/GOVERNANCE.md", "row": row, "line_no": number, "since": since},
            "scope": scope,
            "superseded_by": "retired-in-register" if retired else None,
            "scope_rule": rule,
            "register_scope": scope_cell,
            "subject": "rule:%s" % row,
        })
    lines.sort(key=lambda line: int(line["source"]["row"].split("-")[1]))
    return lines, rejects


def _git(repo, *args):
    done = subprocess.run(["git", "-C", repo] + list(args), capture_output=True, text=True)
    if done.returncode != 0:
        raise RuntimeError("git %s failed: %s" % (" ".join(args), done.stderr.strip()[:300]))
    return done.stdout


def load_register(path, as_of):
    """Return (text or None, provenance dict).

    Without ``as_of`` the file on disk is read.  With ``as_of`` the text is
    taken from the newest git commit of the file at or before that time; if
    the file has no git history the build fails closed (the file on disk may
    carry later amendments).
    """
    # resolve links first: git reports its top level resolved, and a path
    # reached through a symlink would otherwise look "outside the repository"
    path = os.path.realpath(path)
    folder = os.path.dirname(path)
    prov = {"path": path}
    top = None
    try:
        top = _git(folder, "rev-parse", "--show-toplevel").strip()
    except (RuntimeError, OSError):
        top = None
    if as_of is None:
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
        prov["method"] = "file-on-disk"
        if top:
            rel = os.path.relpath(path, top)
            try:
                prov["commit"] = _git(top, "log", "-1", "--format=%H", "--", rel).strip() or None
                prov["uncommitted_changes"] = bool(_git(top, "status", "--porcelain", "--", rel).strip())
            except RuntimeError:
                pass
        return text, prov
    if not top:
        raise RuntimeError(
            "--as-of needs the register's git history (%s is not in a git work tree); "
            "refusing to use the file on disk, which may hold later amendments" % path)
    rel = os.path.relpath(path, top)
    if not _git(top, "log", "-1", "--format=%H", "--", rel).strip():
        # in a work tree but never committed: there is no history to read, and
        # "no rule rows" would be a silent wrong answer
        raise RuntimeError(
            "--as-of needs the register's git history (%s has no commits in %s); "
            "refusing to use the file on disk, which may hold later amendments" % (rel, top))
    commit = _git(top, "log", "-1", "--before=%s" % iso_utc(as_of), "--format=%H %cI", "--", rel).strip()
    prov["method"] = "git-history"
    if not commit:
        prov["commit"] = None
        prov["note"] = "the register did not exist at that time; no rule rows"
        return None, prov
    sha, committed = commit.split(" ", 1)
    prov["commit"], prov["committed_at"] = sha, committed
    return _git(top, "show", "%s:%s" % (sha, rel)), prov


# ----------------------------------------------------------------------------
# boards (read-only)
# ----------------------------------------------------------------------------


def discover_boards(kanban_home):
    """Map board slug -> database path under a Hermes root."""
    boards, skipped = {}, []
    root_db = os.path.join(kanban_home, "kanban.db")
    if os.path.isfile(root_db):
        boards["default"] = root_db
    base = os.path.join(kanban_home, "kanban", "boards")
    if os.path.isdir(base):
        for slug in sorted(os.listdir(base)):
            db = os.path.join(base, slug, "kanban.db")
            if slug.startswith(("_", ".")) or not os.path.isfile(db):
                continue
            if slug in boards:
                skipped.append({"board": slug, "path": db, "reason": "slug-already-mapped"})
                continue
            boards[slug] = db
    return boards, skipped


def comment_time(value):
    """Epoch seconds of a comment's created_at, or None if unreadable.

    The column is an integer; a few rows written outside the kanban tools
    hold ``YYYY-MM-DD HH:MM:SS`` text (SQLite's CURRENT_TIMESTAMP, UTC).
    """
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip()
    if re.fullmatch(r"\d{9,11}(?:\.\d+)?", text):
        return int(float(text))
    try:
        return parse_time(text.replace(" ", "T", 1))
    except ValueError:
        return None


def read_comments(db_path, as_of):
    """Return [(comment_id, card, author, body, created_at or None)], read-only."""
    conn = sqlite3.connect("file:%s?mode=ro" % db_path, uri=True, timeout=15)
    try:
        conn.execute("PRAGMA query_only = ON")
        has = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_comments'").fetchone()
        if not has:
            return None
        # The time filter is applied in Python, not SQL: a few rows hold the
        # time as text, and SQLite orders every text value after every number.
        sql = "SELECT id, task_id, author, body, created_at FROM task_comments ORDER BY id"
        rows = []
        for cid, card, author, body, created in conn.execute(sql):
            if isinstance(body, bytes):
                body = body.decode("utf-8", "replace")
            when = comment_time(created)
            if as_of is not None and (when is None or when > as_of):
                continue
            rows.append((cid, card, author, body or "", when))
        return rows
    finally:
        conn.close()


# ----------------------------------------------------------------------------
# build
# ----------------------------------------------------------------------------


def _excerpt(body):
    # mask before cutting, so a cut can never leave the head of a key behind
    return mask_opaque(re.sub(r"\s+", " ", body))[:160]


def build(register_path, boards, as_of=None):
    """Build the ledger in memory. Returns (lines, report)."""
    known = set(boards)
    rejects, skipped_boards = [], []

    register_text, register_prov = load_register(register_path, as_of)
    rule_lines = []
    if register_text is not None:
        rule_lines, rule_rejects = parse_register(register_text, known)
        for line in rule_lines:
            line["source"]["commit"] = register_prov.get("commit")
        rejects.extend(rule_rejects)

    word_lines, scanned = [], 0
    # every comment that carries a stamp, per card: (board, card) -> events
    stamped = {}
    for slug in sorted(boards):
        rows = read_comments(boards[slug], as_of)
        if rows is None:
            skipped_boards.append({"board": slug, "path": boards[slug], "reason": "no-task_comments-table"})
            continue
        for cid, card, author, body, created in rows:
            scanned += 1
            admitted, info = extract_operator_words(body)
            if not admitted and not info["candidate"]:
                continue
            # Whether the comment opens with a stamp is read from the comment
            # itself (any letter case), never from the reason it is rejected
            # for below: a comment turned away for a token shape or a missing
            # date still shows that he ruled again on this card.  A comment
            # without a usable date cannot be placed in time, so it counts as
            # later than everything on its card.
            event = {"order": (created if created is not None else float("inf"), cid), "comment_id": cid,
                     "opens": bool(_LEADING_STAMP_NOCASE.match(body)), "line": None, "reason": None}
            stamped.setdefault((slug, card), []).append(event)
            where = {"kind": "operator-words", "board": slug, "card": card, "comment_id": cid,
                     "date": iso_utc(created) if created is not None else None, "author": author}
            if created is None:
                # no usable date: it cannot be placed in time, so it is never admitted
                event["reason"] = "unreadable-comment-date"
                rejects.append(dict(where, reason="unreadable-comment-date"))
                continue
            shape = token_shape(body, info.get("quote"))
            if shape:
                # never stored: no excerpt, no quote
                event["reason"] = "token-shaped-string"
                rejects.append(dict(where, reason="token-shaped-string", detail=shape))
                continue
            if not admitted:
                event["reason"] = info["reason"]
                entry = dict(where, reason=info["reason"], excerpt=_excerpt(body))
                if info.get("detail"):
                    entry["detail"] = info["detail"]
                rejects.append(entry)
                continue
            scope, rule = decide_scope(info["quote"], slug, card, known)
            event["line"] = len(word_lines)
            word_lines.append({
                "id": "ow-%s-%s-c%d" % (slug, card, cid),
                "text": info["quote"],
                "kind": "operator-words",
                "source": {"board": slug, "card": card, "comment_id": cid,
                           "date": iso_utc(created), "author": author, "stamp": info["stamp"]},
                "scope": scope,
                "superseded_by": None,
                "scope_rule": rule,
                "subject": "card:%s/%s" % (slug, card),
                "_order": (created, slug, cid),
            })

    # A later ruling on the same subject supersedes the earlier one.  The
    # subject of his words on a card is that card.  A line is live only when
    # no later comment on its card (same board) opens with a stamp:
    #   - a later admitted line replaces it (superseded_by = that line's id);
    #   - otherwise a later comment that opens with a stamp but was not
    #     admitted (no quotation marks, lower-case stamp, a token shape, ...)
    #     still shows that he ruled again; what he ruled is not in the ledger,
    #     so the earlier line can no longer be cited (superseded_by names the
    #     comment).  A later comment that repeats the line's words is no
    #     exception: seats quote his earlier words in order to replace them.
    # A later comment with the stamp further down cannot be told from a
    # mention; it supersedes nothing and the line is listed in the report.
    later_mention, by_comment = [], []
    for (slug, card), events in stamped.items():
        events.sort(key=lambda event: event["order"])
        next_line = next_opening = None
        mentions_after = []
        for event in reversed(events):
            if event["line"] is None:
                if event["opens"]:
                    next_opening = event
                else:
                    mentions_after.append(event["comment_id"])
                continue
            line = word_lines[event["line"]]
            if next_line is not None:
                line["superseded_by"] = next_line["id"]
                line["supersede_rule"] = "P-SAME-CARD: a later admitted ruling on the same card replaces it"
            elif next_opening is not None:
                line["superseded_by"] = "not-admitted:%s/%s/c%d" % (slug, card, next_opening["comment_id"])
                line["supersede_rule"] = (
                    "P-SAME-CARD-STAMP: a later comment on the same card opens with an operator stamp; "
                    "it was not admitted (%s), so what it rules is not in the ledger and this line "
                    "can no longer be cited" % next_opening["reason"])
                by_comment.append({"id": line["id"], "board": slug, "card": card,
                                   "by_comment_id": next_opening["comment_id"],
                                   "not_admitted_because": next_opening["reason"]})
            elif mentions_after:
                later_mention.append({"id": line["id"], "board": slug, "card": card,
                                      "later_comment_ids": sorted(mentions_after)})
            next_line = line
    word_lines.sort(key=lambda line: line["_order"])
    for line in word_lines:
        del line["_order"]
    later_mention.sort(key=lambda item: item["id"])
    by_comment.sort(key=lambda item: item["id"])

    def superseded_how(line):
        mark = line["superseded_by"]
        if mark == "retired-in-register":
            return mark
        return "later-stamped-comment-not-admitted" if mark.startswith("not-admitted:") else "later-admitted-line"

    lines = rule_lines + word_lines

    def tally(items, key):
        out = {}
        for item in items:
            out[key(item)] = out.get(key(item), 0) + 1
        return dict(sorted(out.items()))

    live = [line for line in lines if line["superseded_by"] is None]
    candidates = [
        {"id": line["id"], "board": line["source"]["board"], "card": line["source"]["card"],
         "comment_id": line["source"]["comment_id"], "scope": line["scope"], "scope_rule": line["scope_rule"]}
        for line in word_lines if line["scope_rule"].startswith(("S-CARD-CANDIDATE", "S-NEG"))]
    report = {
        "builder_version": BUILDER_VERSION,
        "built_at": iso_utc(_dt.datetime.now(_dt.timezone.utc).timestamp()),
        "as_of": iso_utc(as_of) if as_of is not None else None,
        "register": register_prov,
        "boards": {slug: boards[slug] for slug in sorted(boards)},
        "boards_skipped": skipped_boards,
        "comments_scanned": scanned,
        "lines_total": len(lines),
        "lines_by_kind": tally(lines, lambda l: l["kind"]),
        "lines_by_scope": tally(lines, lambda l: l["scope"].split(":")[0]),
        "lines_by_stamp": tally(word_lines, lambda l: l["source"]["stamp"]),
        "lines_superseded": len(lines) - len(live),
        "lines_superseded_by": tally([l for l in lines if l["superseded_by"] is not None], superseded_how),
        # lines taken out of use by a later stamped comment that was itself not admitted
        "superseded_by_not_admitted_comment": by_comment,
        # live lines followed on their card by a comment that carries a stamp
        # further down (a mention, or a ruling the builder cannot see): for a
        # person to check
        "live_lines_with_later_stamp_mention": later_mention,
        "live_lines_by_kind": tally(live, lambda l: l["kind"]),
        "live_lines_by_scope": tally(live, lambda l: l["scope"].split(":")[0]),
        # lines whose words carry a wide phrase that the builder did not take
        # as a statement of reach: card-only in the ledger, for a person to check
        "wider_scope_candidates": candidates,
        # operator-words lines the builder did widen beyond their card
        "widened_scope_lines": [
            {"id": line["id"], "board": line["source"]["board"], "card": line["source"]["card"],
             "comment_id": line["source"]["comment_id"], "scope": line["scope"], "scope_rule": line["scope_rule"]}
            for line in word_lines if not line["scope"].startswith("card:")],
        "rejected_total": len(rejects),
        "rejected_by_reason": tally(rejects, lambda r: r["reason"]),
        "rejected": rejects,
    }
    return lines, report


def atomic_write(path, text):
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    handle, temp = tempfile.mkstemp(prefix=".%s." % os.path.basename(path), suffix=".tmp", dir=folder)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        # mkstemp makes the file private; the steward reads the ledger, so
        # give it the ordinary permissions a plain open() would have given.
        umask = os.umask(0)
        os.umask(umask)
        os.chmod(temp, 0o666 & ~umask)
        os.replace(temp, path)
    except BaseException:
        if os.path.exists(temp):
            os.unlink(temp)
        raise


def render_ledger(lines):
    return "".join(json.dumps(line, ensure_ascii=False, sort_keys=False) + "\n" for line in lines)


def main(argv=None):
    home = os.path.expanduser("~")
    hermes_home = os.environ.get("HERMES_HOME") or os.path.join(home, ".hermes")
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--register", default=os.path.join(home, "hermes-estate", "docs", "GOVERNANCE.md"),
                        help="rule register file (default: ~/hermes-estate/docs/GOVERNANCE.md)")
    parser.add_argument("--kanban-home", default=os.path.join(home, ".hermes"),
                        help="Hermes root holding kanban.db and kanban/boards/<slug>/kanban.db")
    parser.add_argument("--board", action="append", default=[], metavar="SLUG=DB",
                        help="read this board database instead of discovering boards (repeatable)")
    parser.add_argument("--exclude-board", action="append", default=[], metavar="SLUG")
    parser.add_argument("--as-of", help="build with only material that existed at this time (UTC ISO-8601 or epoch)")
    parser.add_argument("--out", help="ledger file (default: $HERMES_HOME/steward/ledger/rulings.jsonl)")
    parser.add_argument("--report", help="build report file (default: next to the ledger, <ledger name>-build-report.json)")
    args = parser.parse_args(argv)

    as_of = None
    if args.as_of:
        try:
            as_of = parse_time(args.as_of)
        except ValueError as error:
            parser.error(str(error))
    if as_of is not None and not args.out:
        parser.error("--as-of needs --out: a past-time rebuild never replaces the live ledger by default")
    out = args.out or os.path.join(hermes_home, "steward", "ledger", "rulings.jsonl")
    stem = os.path.basename(out)
    stem = stem[:-len(".jsonl")] if stem.endswith(".jsonl") else stem
    report_path = args.report or os.path.join(os.path.dirname(os.path.abspath(out)), stem + "-build-report.json")

    discovery_skips = []
    if args.board:
        boards = {}
        for item in args.board:
            slug, _, path = item.partition("=")
            if not slug or not path:
                parser.error("--board wants SLUG=DB, got %r" % item)
            boards[slug] = path
    else:
        boards, discovery_skips = discover_boards(args.kanban_home)
    for slug in args.exclude_board:
        boards.pop(slug, None)
    if not boards:
        print("error: no board databases found", file=sys.stderr)
        return 2

    # an output path that is also an input would replace a board database or the register
    inputs = {os.path.realpath(args.register): "the register"}
    for slug, path in boards.items():
        for suffix in ("", "-wal", "-shm", "-journal"):
            inputs[os.path.realpath(path + suffix)] = "board database %s" % slug
    for label, target in (("--out", out), ("--report", report_path)):
        if os.path.realpath(target) in inputs:
            print("error: %s points at %s; refusing to replace an input" % (label, inputs[os.path.realpath(target)]),
                  file=sys.stderr)
            return 2
    if os.path.realpath(out) == os.path.realpath(report_path):
        print("error: --out and --report are the same file", file=sys.stderr)
        return 2

    try:
        lines, report = build(args.register, boards, as_of)
    except (OSError, RuntimeError, sqlite3.Error) as error:
        # fail closed: an incomplete ledger is never written
        print("error: %s" % error, file=sys.stderr)
        return 2
    report["boards_skipped"] = discovery_skips + report["boards_skipped"]
    report["ledger_path"] = os.path.abspath(out)

    atomic_write(out, render_ledger(lines))
    atomic_write(report_path, json.dumps(report, ensure_ascii=False, indent=1) + "\n")
    summary = {key: report[key] for key in (
        "as_of", "comments_scanned", "lines_total", "lines_by_kind", "lines_by_scope",
        "lines_superseded", "rejected_total", "rejected_by_reason")}
    summary["ledger"] = os.path.abspath(out)
    summary["report"] = os.path.abspath(report_path)
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
