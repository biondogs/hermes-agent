# estate-steward digest

Part of the estate rework (design `hermes-estate/docs/plans/ESTATE-REWORK-DESIGN-2026-11-26.md`,
sha256 `e796777844783d3821a17c1356b22e3a44004dfc761d185a606b12902a03ad31`; card t_438aa736).
Plain Python 3 standard library, **no AI, no model call**. Computes one daily message and one weekly
scorecard from the steward's own records. State root (contract v2): `$HERMES_KANBAN_HOME/steward/`.

    digest.py daily [--now ISO] [--force]    file today's digest and queue it for the sender
    digest.py text                           print what the digest would say (no files)
    scorecard.py weekly [--baseline F] [--reports DIR]

## Daily digest (§3.5)

Order: 1 refused attempts and failed after-checks; 2 what was fixed, decided and ordered
(shadow mode: what would have been done, and a banner saying nothing was acted on);
3 the operator's queue; 4 the idle count; 5 "laptop partly visible". An empty day is a short
"Nothing needed today" message. Card ids, decision ids and rule numbers are stripped
(`common.plain`); a card is named by its title.

| Section | Read from |
|---|---|
| refused attempts | `out/guard.jsonl` (last 24 h; refusals for a paused/lower mode are listed apart) |
| failed after-checks, undo failures | `out/receipts.jsonl` (`after_check` failed, `undo_failed`), `control/incidents.jsonl` |
| fixed / ordered | `out/receipts.jsonl` (`rung` 1 = fixed, `rung` 2 = ordered) and `control/veto.jsonl` (released / vetoed counts) |
| decided | `ledger/decisions.jsonl` (`kind: decision`) |
| would have done (shadow) | `out/shadow.jsonl` |
| operator's queue | blocked cards on the boards (opened read-only) whose block asks a human (`needs_operator`/`needs_input`) or that the collector labelled production/filing; falls back to the collector's `new-block` events |
| idle count | `control/scorecard.json` `inputs.idle` (the collector's) |

**Sending.** This part never talks to Telegram. It writes the notice `out/notify/digest-<UTC date>.json`
(kind `digest`, not urgent) and the runner's `sender.py sweep` sends it (held over the night,
recorded in `control/sender.jsonl`). One digest per day: an id already queued, sent or accepted is
never queued again. The full text is always filed at `out/digests/<date>.md`. When it does not fit one
Telegram message the lists shrink step by step and the message ends in one line pointing at that file.

## Weekly scorecard (§3.6)

All 12 lines of the table, each with source and target, status (`on target`, `above target`,
`below target`, `reported`, `no data`, `no comparison yet`) and the M0 baseline when `baseline.json`
has one. Written to `control/scorecard.json` (the collector's `inputs` key is kept; this part adds
`week`, `lines`, `history`), and rendered to `out/reports/scorecard-<ISO week>.md` and one
self-contained dark-theme `.html`. A line with no data says `no data yet` and why; it never shows
an invented number.

Assumed record shapes (nothing in the contract fixes them): questions to the operator are lines in
`ledger/decisions.jsonl` with `kind: "question"`, `answered`, `recommended_accepted`; spend is
`control/spend.jsonl` with `cost_usd`; both lines say "no data yet" until such records exist.
Steward-bot sends are read from `control/sender.jsonl`; the other sending scripts' logs are not read
here (the M0 baseline holds those). Sweeps missed and runs on fallback have no source file this
part may read yet and say so.

Receipts: the tools part's `what` strings (`steward_card_unstick board/card: unblock`, ...) are turned
into plain phrases (tool name, card ids and home paths dropped). A receipt ending
`(INCOMPLETE: stopped after N of M steps)` is a half-done change: it is shown in section 1 as
"stopped partway" and is not counted as fixed (digest or scorecard). Real receipts carry no `rung`
field, so with real tools output everything lists under "Fixed" and "ordered" stays 0; the
announced/released line still reports orders (known gap, `rung` is an assumed shape).

## Tests

    python3 -m unittest discover -s tests -t .          # unit, hermetic (60 tests)
    tests/twin/run_twin_tests.sh                         # unit + end-to-end on the twin, via the runner's real sender.py and the fake Telegram

`systemd/` holds sample units (not installed by this card).
