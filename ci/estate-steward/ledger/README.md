# Rulings ledger builder

Part `ledger` of the estate steward (design: hermes-estate
`docs/plans/ESTATE-REWORK-DESIGN-2026-11-26.md` §3.4 "Which rulings count", §7 M1a card 5).

`build_ledger.py` is a plain program with no AI in it. It builds
`ledger/rulings.jsonl`, the file the steward must cite a line from when it
answers a blocked question in the operator's place. A wrong line here becomes
a wrong decision later, so the builder refuses anything it cannot show to be
either a register row or his own quoted words. When in doubt it rejects, and
the reject is listed in the build report.

Python 3 standard library only (it shells out to `git` only for `--as-of`).

## Run

```
# live ledger: $HERMES_HOME/steward/ledger/rulings.jsonl + rulings-build-report.json
python3 build_ledger.py

# explicit inputs and outputs
python3 build_ledger.py --register ~/hermes-estate/docs/GOVERNANCE.md \
    --kanban-home ~/.hermes --out /some/dir/rulings.jsonl

# the ledger as it would have been at a past time (shadow replay of a blocked card)
python3 build_ledger.py --as-of 2026-11-20T14:00:00Z --out /some/dir/rulings-asof.jsonl

# tests
python3 -m unittest discover -s tests -v
```

Boards are found under `--kanban-home` (`kanban.db` is board `default`;
`kanban/boards/<slug>/kanban.db` are the others; folders starting with `_` are
skipped). `--board SLUG=DB` (repeatable) replaces discovery;
`--exclude-board SLUG` drops one.

Exit code 0: both files written. Exit code 2: nothing written (missing
register, unreadable database, `--as-of` without register history, or an
output path that is the register or a board database).

## What it reads and writes

- Reads: the register file (or its git history), and each board database
  opened read-only (`mode=ro` plus `PRAGMA query_only`). Only the
  `task_comments` table is read. Card bodies are never read.
- Writes: the ledger file and the build report, each by writing a temporary
  file in the same folder and renaming it over the old one. Nothing else.
- Two builds from the same inputs give the same ledger bytes.

## Ledger line

```
{"id", "text", "kind": "rule-row|operator-words", "source", "scope", "superseded_by",
 "scope_rule", "subject", ...}
```

The first six fields are the steward build contract v1. The builder adds
`scope_rule` (the rule that set the scope, as the card requires), `subject`
(what "the same subject" means for this line), `supersede_rule` on a
superseded line, and `register_scope` on rule rows.

| | rule-row | operator-words |
|---|---|---|
| `id` | `rr-G-01` | `ow-<board>-<card>-c<comment id>` |
| `text` | `<law name>: <statement cell>` | the quoted span only, nothing the stamping agent wrote around it |
| `source` | `{register, row, line_no, since, commit}` | `{board, card, comment_id, date, author, stamp}` |

A line whose `superseded_by` is not null must never be cited. A line with
scope `card:<id>` must never be cited on another card.

## Admission rules

### Rule rows

Every row `| **G-nn** | … |` of the table under `## 1.` of the register with
as many cells as the table's header gives one line. Columns are found by
header name (`Law…`, `Since`/`Date`, `Statement…`/`Ruling…`, `Scope`), because
the register had other layouts in the past and `--as-of` reads them; an old
layout without a Scope column gives `estate` (R-NOSCOPE). Rows of other sections (§1.a hashes, §5
aliases) are not rules and are ignored. A row with another cell count, a
repeated row number, or a token-shaped string is rejected.

- Scope cell starts with `fleet` → `estate` (R-FLEET).
- Scope cell is `lane:<slug>` and `<slug>` is a board → `board:<slug>` (R-LANE-BOARD).
- Anything else (`lane:public-filing`, `profiles: …`) → `estate`, marked
  R-NARROW, with the register's own Scope cell kept verbatim in
  `register_scope`: the row is estate law but binds only the seats it names.
  The contract has no scope value for "these seats"; a reader that cites an
  R-NARROW line must check `register_scope`.
- Statement starts with `RETIRED` → `superseded_by: "retired-in-register"`.

### The operator's words

A comment is admitted only if all of these hold:

1. It **opens** with an upper-case stamp: `OPERATOR DECISION`, `OPERATOR GO`,
   `OPERATOR RULING`, `OPERATOR HOLD` or `OPERATOR CHALLENGE` (markdown `**`,
   `#`, `>` before it is allowed). A stamp further down the comment is a
   relay or a mention (`stamp-not-leading`).
2. A double-quoted span (`"…"` or `“…”`) follows the stamp, with at most 300
   characters and no sentence or paragraph break between them
   (`no-verbatim-quote`, `quote-not-in-stamp-header`).
3. The text between stamp and quote (the header) presents the quote as his
   words: it contains the word `verbatim` and ends with `:`, `)`, a dash or
   `verbatim`; or it is nothing but an optional date, one parenthetical and a
   colon (`OPERATOR RULING (2026-11-02, direct chat): "…"`). Otherwise
   `quote-not-marked-verbatim`. This is what keeps out
   `…verbatim answer to "<the question>"): "Yes"`, where the first quote is
   the question, and `…replacing his earlier "<old words>"`.
4. The header holds none of the words that mark a request, a relay or a
   non-ruling (`needed`, `pending`, `question`, `asked`, `options`,
   `paraphrase`, `summary`, `not`, `no`, `if`, … ; `header-not-a-ruling`),
   nor a word that says the wording is not exact (`intent`, `meant`,
   `reading`, `interpretation`: a stamp `verbatim intent` is rejected).
5. The quote closes, is not empty and is at most 4000 characters. The closing
   mark is not directly followed by a letter or digit and does not directly
   follow white space, an opening bracket (`(`, `[`, `{`) or an equals sign
   (`quote-cut-by-inner-quote`: `"Do not "fix" this"`
   would otherwise be admitted as `Do not`, `"Approve "(option 2)" only
   if QA passes"` as `Approve` and `"Use path="/local/x" only"` as
   `Use path=`; an inner opening mark follows a space, a bracket or an equals
   sign, a real closing mark does not), and the span holds no other double quotation mark
   (`quote-marks-mixed`).
6. The whole comment holds no token-shaped string (`token-shaped-string`).
   Such a comment is counted with its source only: no excerpt and no quote
   reach the ledger or the report.
7. Its date is readable (`unreadable-comment-date`).

Only the first quoted span is taken. Single-quoted spans are not accepted
(an apostrophe would end them early and cut his words).

Scope of his words:

- `card:<id>` by default (S-CARD).
- A wide phrase in the quote (`fleet-wide`, `all boards`, `this board`, …) is
  **not** enough. It may be how far an action goes (`"Yes — enable fleet-wide
  for every worker"` answers a question about one plugin), a question, or a
  passing mention. A ruling noun next to a wide phrase is not enough either:
  `"See my answer on the gaudi board"` points somewhere else, and `"Ask
  whether this rule applies to all boards"` only talks about it. The scope
  widens only when one sentence of the quote **is** a statement of the
  ruling's reach, in one of three fixed forms, where N is
  `this|that|the|same|the same|my` +
  `rule|ruling|decision|policy|law|answer|instruction|order` (or
  `standing rule|order|instruction`), S is `same|the same` + one of those
  nouns (or `standing rule|order|instruction`) and W is a wide phrase:

  | form | example |
  |---|---|
  | N `applies\|holds\|goes\|stands` [`to\|for\|on\|across\|in`] W | `This rule applies to every board` |
  | S `for\|across` W | `Same rule for every card on this board` |
  | `apply` N `to\|on\|across` W | `Apply this ruling to all boards` |

  and all of these hold:

  - the form opens the sentence, after at most two short lead-in words
    (`Yes,` `Go,` `OK,` `Approved,` `Agreed,` `Confirmed,` `And` `So` `Also`);
  - nothing follows the wide phrase but the end of the sentence, `from now
    on` / `from here on` / `going forward` / `as of now` / `too` / `as well`,
    or a colon and the rule text (`Standing rule for all agents: ask first`);
  - the **whole quote** holds no question mark, no negation (`not`, `no`,
    `never`, `nothing`, `n't`, …) and no word of condition, exception or
    second thought (`if`, `unless`, `until`, `only`, `except`, `but`, `once`,
    `after`, `when`, `before`, `whether`, `provided`, `just`, `actually`,
    `excluding`, `apart`, `for now`, …). The whole quote is tested, not the
    sentence, because a full stop inside `e.g.` or a file name splits
    sentences.

  Any doubt stays card-only. This is strict on purpose: a real estate-wide
  ruling whose text holds a `not` or an `if` anywhere stays card-only and is
  only offered as a candidate; a person widens it by amending the register.
- W for `estate` (S-ESTATE): `fleet-wide`, `estate-wide`, `all boards`,
  `every board`, `the whole|entire estate|fleet`, `the estate|fleet`,
  `all|every profile(s)|agent(s)|seat(s)`.
- W for `board:<the card's own board>` (S-BOARD-THIS): `board-wide`,
  `the whole|entire board`, `every card on this board`, `this board`.
- W for `board:<slug>` (S-BOARD-NAMED): `the <slug> board` for a known board.
- Everything else that carries a wide phrase stays card-only: `S-NEG` when
  the quote holds a negation, `S-CARD-CANDIDATE` otherwise (the rule text
  says why: a question, a condition, or a sentence that is not itself a
  statement of reach). These lines are listed in the build report under
  `wider_scope_candidates` for a person to look at; the builder never widens
  them on its own. Every line that did widen is listed under
  `widened_scope_lines`, so both directions can be checked in one place.
- When a sentence widens, the whole quoted span gets that scope (the line is
  one span of his words).
- Words the stamping agent wrote outside the quote never widen the scope.

Superseded:

- The subject of his words on a card is that card (`card:<board>/<id>`). A
  line is live only when no later comment on the same card and board opens
  with a stamp. "Opens with a stamp" is read from the comment itself: any of
  the five kinds, in any letter case, whether or not that comment was
  admitted and whatever it was rejected for.
  - A later admitted line supersedes the earlier one (P-SAME-CARD);
    `superseded_by` is that line's id. This is named in preference to a
    comment in between that was not admitted.
  - Otherwise a later stamped comment that was not admitted supersedes it
    (P-SAME-CARD-STAMP); `superseded_by` is
    `not-admitted:<board>/<card>/c<comment id>` and `supersede_rule` gives
    the reason that comment was not admitted. He ruled again, the builder
    cannot take the new words, so the old ones can no longer be cited and
    the steward has to ask.
  - There is no exception for a later comment that repeats the line's words:
    seats quote his earlier words in order to replace them.
  - A later comment that carries a stamp further down (not at its start)
    cannot be told from a mention. It supersedes nothing; the line stays
    live and is listed in the report under
    `live_lines_with_later_stamp_mention` with the later comment ids.
  - A stamped comment whose date cannot be read counts as later than
    everything on its card. Under `--as-of` such a comment is not read at
    all (it cannot be shown to have existed at that time).
  This errs on the strict side: two rulings on different questions on one
  card leave only the later one citable, and a seat's acknowledgement that
  opens with the stamp words ("Operator GO received ...") takes a good line
  out of use.
- Rule rows are not superseded by words on cards, nor the reverse; a ruling
  that changes a rule reaches the ledger when the register row is amended.

## `--as-of <time>`

Builds the ledger from material that existed at that time (UTC ISO-8601, or
epoch seconds; a time without zone is read as UTC):

- comments with `created_at` at or before the time (so a line superseded
  only by a later ruling is live again);
- the register as of its newest git commit at or before the time. The path
  is resolved first, so a register reached through a symlink works. If the
  register has no git history (not in a work tree, or in one but never
  committed) the build stops rather than use the file on disk, which may
  carry later amendments. Only a register that has history, none of it at or
  before the time, gives a ledger without rule rows.

`--as-of` needs `--out`, so a past-time rebuild never replaces the live ledger.

## Build report

`<ledger name>-build-report.json` next to the ledger (`rulings-build-report.json`
for `rulings.jsonl`; `--report` overrides): inputs (register path, commit,
board databases), `as_of`, counts (`lines_by_kind`, `lines_by_scope`,
`lines_by_stamp`, `lines_superseded`, `lines_superseded_by`, `rejected_by_reason`),
`superseded_by_not_admitted_comment` (lines taken out of use by a later
stamped comment that was itself not admitted, with that comment's id and
reject reason), `live_lines_with_later_stamp_mention` (live lines followed
on their card by a comment with a stamp further down),
`wider_scope_candidates` (admitted card-only lines whose words carry a wide
phrase), `widened_scope_lines` (operator-words lines wider than their card)
and `rejected`, one entry per rejected candidate with its source and
reason. A rejected entry carries the first 160 characters of the comment so
a person can find it; long hex runs and long unbroken runs holding a digit
are replaced there by `<hex:N>` / `<run:N>`, so nothing key-shaped is copied
(a file hash is masked too; the source ids are what locate the comment).

Comment length has no limit, so every pattern that runs over a whole comment
takes time proportional to its length (a test builds 200,000-character
comments of several repeated units).

## Known limits

- The builder cannot prove that a quoted span is what he typed; it can only
  demand that the stamping seat presents it as his words. The distiller
  spot-check (30 lines against their sources) covers this.
- Short answers (`"1"`, `"Yes"`, `"Go"`) are admitted as his words; what they
  answer is in the source comment, not in the line.
- Strictness loses real rulings: stamped comments that give his choice
  without quotation marks, with single quotes, or after a restated question
  are rejected and listed.
- The header rules are a deny list. A stamping seat that puts the question,
  or the words being replaced, in the first quoted span under a header that
  passes (`(verbatim) on the prompt: "<question>" - "No"`) gets that span
  admitted. Refusing every stamp line with a second quoted span would close
  this but would drop about one admitted line in seven on the real boards
  (49 of 331 at the first build; in the 25 of them looked at, the first span
  was his words and the second a quoted explanation); it is left to the
  spot-check.
- A quotation mark inside his words is caught by what stands next to it: a
  letter or digit straight after the mark, or white space, an opening
  bracket or an equals sign straight before it. An inch mark followed by a
  space cannot be told from a closing mark: `"Use the 3.5" drives, never the
  2.5" ones"` is admitted as `Use the 3.5`.
- A live line may be followed on its card by a comment that carries a stamp
  further down. That comment may be a mention or a real later ruling; the
  builder cannot tell, keeps the line live and lists it in the report
  (`live_lines_with_later_stamp_mention`). A later ruling posted with no
  stamp at all is not seen in any way.
- Masking in report excerpts lets through the shapes the token check also
  lets through: a UUID-shaped value, hex shorter than 20, colon-separated
  hex, a long run of letters without a digit, short pieces joined by `/`.
  These are mostly ordinary ids.
- Anyone who can comment can stamp: the author of the stamping comment is
  recorded in `source.author` but not checked against a list of seats.
- Nothing supersedes across cards, so two live lines from different cards
  can disagree.
- Tapped choices are admitted as his words although an agent wrote the
  option text he picked.
