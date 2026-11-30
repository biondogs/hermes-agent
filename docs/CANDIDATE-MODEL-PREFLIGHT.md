# Candidate-model pre-flight: standing acceptance checks (software-co)

Status: **doc of record**, standing rule for this board from 2026-11-30.
Owner: kanban-board-architect (card t_7c82a724).
Source of record: re-review t_b801ff05, `AUDIT-INKLING-GH201-REREVIEW.md` §6
(board attachment `kanban/boards/software-co/attachments/t_b801ff05/`).

## 1. Scope: which cards carry these checks

Any card that compares a **challenger model against a served incumbent**, or
whose result can read "swap / don't swap", "ready / not ready", "fits / doesn't
fit" for a model that would replace one in service. That includes every card
in such a line, not just the last one:

- feasibility smoke, tuning, replay / quality comparison, review and re-review
  cards;
- a re-run after any change to the candidate's image, weights, serve command
  or the request bodies (the checks are re-done, not inherited).

A card that only serves a model with no incumbent comparison is out of scope,
but check (b) still applies the moment anyone writes "no parser exists".

## 2. The three pre-flight checks

All three run **before any quality run is scored**. (a) and (b) need no GPU
and take seconds; (c) needs the first 5-10 rows per effort level. Each check
posts its evidence on the card as a comment headed `PRE-FLIGHT (a|b|c):`.
Helpers live beside this doc in `docs/candidate-model-preflight/`.

### (a) Recipe / incumbent flag diff

Put the candidate's exact serve command beside **both**:

1. the model's published serve recipe (recipes.vllm.ai `/<org>/<model>`, or
   the model card / vendor blog when no recipe page exists), and
2. the incumbent's **actual** running flags (`docker inspect <container>`;
   never a remembered or documented command line).

```bash
docker inspect <incumbent-container> > incumbent-inspect.json   # on the incumbent's host
python3 docs/candidate-model-preflight/flag_diff.py \
  --recipe "<serve line copied from the recipe page>" \
  --incumbent @incumbent-inspect.json \
  --candidate "<the exact serve command this card runs>"
```

- **Pass:** no `BLOCKING` row (exit 0). A `BLOCKING` row is a parser-class flag
  (`--reasoning-parser`, `--tool-call-parser`, `--enable-auto-tool-choice`,
  `--chat-template`, `--tokenizer-mode`, parser plugins) set by the recipe or
  the incumbent but absent on the candidate.
- **A missing reasoning or tool parser is allowed only with a written
  justification on the card** (what was tested instead and why the result
  still means what the card claims). "To isolate the tool test" on a smoke is
  a valid reason for that smoke only; the next card re-runs (a) and may not
  inherit the omission.
- `MISSING` / `DIFF` rows (speculative decoding, batch limits, context,
  utilization) are not blockers, but a comparison card must say in its
  settings table which of them it changed on purpose.

### (b) Parser-registry check

Before any card, report or comment states that a reasoning or tool parser
"does not exist", "is TBD" or "is not available" for model X, list what the
exact image registers:

```bash
docs/candidate-model-preflight/parser-registry-check.sh <image>@sha256:<digest> <model-family>
```

It prints the reasoning-parser and tool-parser registries (`vllm/reasoning/__init__.py`,
`vllm/tool_parsers/__init__.py`, or the older `vllm/entrypoints/openai/tool_parsers/`)
without starting a server. **Pass:** the output is pasted on the card, and any
"no parser" claim names the image digest it was checked against. A parser
the registry lists must be used, or skipped under the (a) justification rule.

### (c) Effort-flat tripwire

On the first rows of the run (5-10 per reasoning-effort level is enough),
before scoring anything:

```bash
python3 docs/candidate-model-preflight/effort_flat_tripwire.py --kind <row-kind> \
  none=out_none.jsonl low=out_low.jsonl high=out_high.jsonl
```

- **TRIP (exit 3), stop the run:** completion-token p50 stays within 20% across
  effort levels (the effort setting is not reaching the model), or
  `reasoning_tokens` is 0 / absent on every row (reasoning is not being
  separated: check (a) and (b) again).
- On TRIP the card does not score or publish the run. It fixes the serve or
  the request and starts again, or blocks with the tripwire output.
- The 20% band is a default; a card may set another band only with a reason
  written before the run.

### Recommended, not required

A 5-sample smoke of the candidate against the incumbent before the full run.
Placeholder output (`"..."`, `"N/A"`, an echoed prompt example) on a model with
strong public scores points to the setup, not to the model (audit §6 item 4).

## 3. Card template section (paste into ACCEPTANCE CRITERIA)

Card authors (butler intake, orchestrators, the main assistant) paste this
block into every in-scope card, after the card's own criteria. Fill the
angle-bracket fields; leave nothing blank.

```text
PRE-FLIGHT (candidate-model card; software-co docs/CANDIDATE-MODEL-PREFLIGHT.md), all before any quality run is scored:
(a) FLAG DIFF: post the flag_diff.py table for the candidate serve vs the published recipe (<recipe URL>) AND the incumbent's actual flags (docker inspect <incumbent container> on <host>). Any BLOCKING row (missing reasoning/tool parser, auto tool choice, chat template, tokenizer mode) is added, or justified in writing on this card before the run.
(b) PARSER REGISTRY: post parser-registry-check.sh output for <image@sha256:digest> before writing that any parser "does not exist" or is "TBD".
(c) EFFORT-FLAT TRIPWIRE: run effort_flat_tripwire.py on the first 5-10 rows per effort level; on TRIP (p50 within 20% across levels, or reasoning_tokens 0 everywhere) stop, do not score, fix the serve/request or block with the output.
Each check is a card comment headed "PRE-FLIGHT (a):", "(b):", "(c):"; the handoff metadata carries preflight: {a: pass|justified, b: pass, c: pass}.
```

Expected handoff addition for in-scope cards:

```yaml
metadata:
  preflight:
    a_flag_diff: pass | justified(<comment id>)
    b_parser_registry: pass(<image digest>)
    c_effort_tripwire: pass(<p50 per level>) | n/a(<single effort level, why>)
```

A reviewer of an in-scope card treats a missing `PRE-FLIGHT` comment as a
missing proof item: the verdict cannot be WORKS / READY / SWAP without it.

## 4. Board specifics (software-co)

- Incumbent today: the memory-pipeline model served as container `main` on
  gh201 (`ssh gh201 docker inspect main`). Re-read it on every card; it changes
  on cutover.
- Pin the candidate image by digest (`vllm/vllm-openai@sha256:...`) in the
  card body; (b) runs against that digest, not a tag such as `nightly`.
- Live-host windows on gh201 still follow the existing operator-approved
  window process; the pre-flight checks (a) and (b) need no window (inspect is
  read-only; the registry check runs on any host with the image).
- Gate cards for these lines go to an independent reviewer (code/runs:
  `sw-reviewer`; text: `distiller`), never to the lane that ran the serve.

## 5. Where the checks are hooked

| Surface | What it carries | Reaches |
|---|---|---|
| This doc, §3 block | the paste-ready acceptance-criteria block | anyone writing a software-co card |
| Shared skill `kanban-orchestrator`, `references/evaluation-trials.md` ("Model / quant trial cards") | the three checks, board-neutral, with a pointer to the board doc | main assistant and orchestrators writing model-trial cards on any board |
| Shared skill `kanban-orchestrator`, `references/operator-targets.md` | pointer from the Inkling lesson to the checks | same |
| Shared skill `serving-llms-vllm` (troubleshooting) | parser-registry + effort-flat symptom line | worker lanes serving a candidate |
| `swco-butler` SOUL intake protocol | one intake-floor line naming the three checks | the butler's intake: **live** since 2026-11-30 15:43 EST (operator go in live chat 15:42, applied by the main assistant on card t_62af1520; record card t_2a7eacee). SOUL sha256 `79365b4b…87be` → `c7a1b0fc…b39f`; rollback copy `~/.hermes/profiles/default/receipts/t_62af1520/SOUL.md.pre`. The butler has no file tools: it pastes the line's inline checks (a)–(c) into the card; the worker reads the full §3 block from this doc on `master` (`git -C /local/projects/software-co show master:docs/CANDIDATE-MODEL-PREFLIGHT.md` when the main checkout is not on `master`) |

## 6. Back-test on the Inkling line (why these three)

Run 2026-11-30 against the original raw files (receipts:
`profiles/kanban-board-architect/receipts/t_7c82a724/tests/TEST-RUN.txt`):

| Check | Prior line (t_fab439cd, no parser) | Fair re-run (t_b801ff05, parser on) |
|---|---|---|
| (a) flag diff vs Inkling-2-Mini recipe | **BLOCKING** `--reasoning-parser` (exit 3) | no BLOCKING (exit 0) |
| (b) registry, image vllm 0.34.x | `inkling` listed as reasoning and tool parser | same |
| (c) tripwire, retain rows | p50 175 / 162 / 162 / 150 / 160 (none..high), spread 16.7%, reasoning tokens 0: **TRIP** | p50 852 / 694 / 1,951 (none/low/high), spread 181%: PASS |
| (c) on the first 5 rows per level | spread 8.6%, reasoning 0: **TRIP** | spread 211%: PASS |

Each check alone would have stopped the line before the 80-sample replay.
(The tripwire uses the plain median; the audit's table uses a floor-index
percentile, so its p50 figures differ by a few tokens.)

## 7. Origin

The Inkling-2-Mini line (smoke t_fc2e873d, tune t_f8694e12, replay t_fab439cd,
review t_2c03f0e0) ran to a NOT-READY verdict that was a setup fault: the
candidate was served without `--reasoning-parser inkling`, and each card
trusted the previous card's serve line. The re-review t_b801ff05 proved it
(50/50 valid retain, 0 placeholder or echo rows with the parser) and named
these checks as the cheapest catches.
