# hermes-upstream — STATUS

_Last rebuild: 20261205-203500 UTC · upstream `8d682397213fdec272d84c36e85a5fe7ca6051e1`_

| Field | Value |
|-------|-------|
| Upstream SHA | `8d682397213fdec272d84c36e85a5fe7ca6051e1` (`8d68239`) |
| Subject | 8d68239721 fix(desktop): label Desktop app vs agent versions clearly and deduplicate About & Updates (#164505) |
| Dated tag | `hermes-upstream:20261205-8d68239` |
| Result | **green** (pass) |
| Tests | 114 passed / 0 failed (total 114) |
| Fresh age | 0h (created 2026-12-05T15:35:41.682367286-05:00) |
| Fresh SHA | `unknown` |
| Drift | fresh sha unknown; upstream is 8d68239 |
| Keep | 7 dated images |

## Health

✅ fresh is green

- `hermes-upstream:fresh` — stable tag for CI (only updated on green).
- `hermes-upstream:last-green` — previous green (same as fresh after a green build).
- Dated tag `hermes-upstream:20261205-8d68239` always exists (even on red) for diagnosis.
- On failure, check `/local/projects/software-co-twin-harness/ci/hermes-upstream/status.json` and `docker logs` / build log above.

## Retention

Last 7 dated images kept; older pruned on each rebuild. `fresh`/`last-green` are never pruned.

## Manual trigger

```bash
./ci/hermes-upstream/rebuild.sh
# or
systemctl --user start hermes-upstream-rebuild.service
```
