# Estate steward weekly scorecard, 2026-W48

Window: 2026-11-21T12:00:00Z to 2026-11-28T12:00:00Z (UTC). Generated 2026-11-28T12:00:00Z. Computed without AI from the steward's own records.

| Line | This week | Target | Source | Baseline (M0) | Status |
|---|---|---|---|---|---|
| Unprompted phone messages per day | 2.0 per day on average (14 sent in 7 days) - Steward bot only; the other sending scripts' logs are not read by this part. | 25 or fewer by M2 | sender logs of every sending script | 21 to 72 a day, mean about 47 over 7 days (all sending scripts) | on target |
| Card-hours idle and unaccounted for; cards idle more than 20 minutes | 3.5 card-hours idle in 7 days; 3 cards idle now - oldest idle card has waited 1.0 h | zero unaccounted for longer than 30 minutes | collector | 63 cards idle more than 20 minutes at one read (snapshot; card-hours COVERAGE_GAP in M0) | above target |
| Time a blocked card waits (median, 90th percentile), his and not his | his: median 1.0 h, 90th 2.0 h (4); not his: median 10 min, 90th 25 min (10) - open blocks run to now | not his: under 30 minutes at the 90th percentile | board events | not his, 90th percentile per board over 30 days: 69683 s to 766944 s (every board with history above the 1800 s target) | on target |
| Questions sent to him, and share he answered with the recommended option | no data yet - no question to him is recorded in the decision log yet (records with kind "question", and answered / recommended_accepted flags) | recommendation accepted 80% or more | decision log | not measured / empty | no data |
| Open drift items | 2 open (last week 5) - falling | falling week on week | canon-check, custodian, doc checks | 3 open (canon-check 0; custodian-fleet-scan 2 known and 1 new) | on target |
| Fixes shipped (rung 1, rung 2) | 7 shipped (rung 1: 4, rung 2: 2, rung not stated: 1) | reported | receipts | not measured / empty | reported |
| Rung-2 after-checks failed (incidents) | 1 failed | zero | collector | not measured / empty | above target |
| Rollbacks, and rollbacks that failed | 1 rollbacks, 1 failed | failed: zero | receipts | not measured / empty | above target |
| Steward decisions, and decisions he overturned | 3 decisions, 1 overturned | under 2 overturned a week | decision log | not measured / empty | on target |
| Attempts the guard refused at locked or production actions | 2 refused at locked or production actions (3 refusals in all, other reasons included) | zero; reported first in the digest | guard log | not measured / empty | above target |
| Spend | no data yet - no provider usage record is available to this part (control/spend.jsonl does not exist or holds nothing for the week) | reported only, no cap | provider usage records | not measured / empty | no data |
| Steward health: sweeps missed, runs on fallback, collector checks failed | 2 collector checks failed in the last day; last steward run 2 min ago - sweeps missed and runs on fallback: no data yet (the launcher's records are not read by this part) | reported | heartbeat logs | not measured / empty | reported |

Baseline: M0 baseline (card t_64c2a769, branch estate-steward/baseline, run of record 2026-11-27T16:04:42Z, report ci/estate-steward/baseline/M0-BASELINE.md). Lines the M0 report did not measure are left empty.
