# Twin Drill Rig (BUILDING)

Standing container `hermes-estate-twin-drill` — real systemd PID 1 + systemd --user + hjob
for gateway/worker restart drills. Lives in `ci/hermes-estate-twin/drill/` on its own
external network `hermes-estate-twin-internal`.

## Quick start

```sh
cd /local/projects/software-co-twin-harness/ci/hermes-estate-twin/drill
docker compose -p hermes-estate-twin-drill up -d --build
docker exec hermes-estate-twin-drill ps -p 1 -o comm=  # -> systemd
```

Requires twin project up (network + mock-model). A twin `make down` removes the shared network.

## Verbs (docker exec into standing container, never per-drill compose)

- `drill-up --ref <rev>` — isolated checkout into /var/lib/drill/<run>, render unit, start gateway, create throwaway card
- `drill-restart --path forced|stop-start|usr1|crash`
- `drill-verify` — emits `=== DRILL-RECEIPT v1 ===`
- `drill-down <run>` — stop units, rm run dir, container stays up

## Status

BUILDING — full docs and STATUS.md are docs card's job.
Placeholder self-test will be filled by self-test card.
