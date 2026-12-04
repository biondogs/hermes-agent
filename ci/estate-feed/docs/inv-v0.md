# inv-v0: estate hardware inventory starter schema

File: `~/.hermes/inventory/hardware.yaml` (instance data, never in image).
Change log: `~/.hermes/inventory/changes.jsonl` (append-only, one JSON per line).

## Top-level

```yaml
schema: inv-v0
machines:
  - id: e01
    kind: server        # server | nas | laptop | bmc
    environment: core   # g01 | g02 | gaudi | skipjack | skipjack-prototype | core | home | external
    address: e01        # ssh alias / hostname
    access: ssh         # local | ssh | hub:<cluster> | winssh | redfish
    lock: none          # none | prototype | production | frozen
    credential: null    # vw://... ref only, never a value
    note: "R770, 1x L4"
    status: active      # active | retired
    watched: false      # operator-only, only via hw watch/unwatch
    election:           # filled on watch/unwatch
      choice: null      # watch | unwatch | retire
      by: null          # operator
      at: null          # ISO8601
      words: null       # verbatim
      where: null       # chat:message ref
    observed: {}        # identity facts written by hwpulse (15-min)
```

## Environment → board map (fixed)

| environment | board |
|---|---|
| core, home, external | default (main) |
| g01 | gargantua01 |
| g02 | gargantua02 |
| gaudi | gaudi |
| skipjack | skipjack |
| skipjack-prototype | skipjack-prototype |

Steward sees all.

## changes.jsonl

One JSON per line: `{"at","action","id","by","words","where"}`.

## M4 NetBox mapping

- `id` → device name
- `watched` + `election` → custom fields
- `environment`, `lock` → tags
