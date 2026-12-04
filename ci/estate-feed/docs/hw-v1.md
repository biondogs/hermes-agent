# hw-v1: hw command spec

## Verbs

| command | what it does |
|---|---|
| `hw list [--board <slug>]` | table: id, board, watched, state |
| `hw watch <id> --words "…" --where chat:msg` | watched=true + election |
| `hw unwatch <id> --words "…" --where chat:msg` | watched=false + election |
| `hw add <id> --environment <env> --address <addr> [--access ssh] [--kind server] [--note "…"]` | new entry, watched=false |
| `hw retire <id> --words "…" --where chat:msg` | status=retired, watched=false |

## Four enforced rules

1. Only you elect: watch/unwatch/retire refuse without verbatim words + chat:message ref.
2. hwpulse verifies ref against seat's chat history before first contact; unverifiable → no contact + one steward line.
   Production verification is JSON-only (`--chat-history <path>`, set in the systemd unit): the referenced message must
   exist AND be operator-origin. Plain-text histories satisfy only test fixtures, never production contact.
3. Locks: `lock: production|frozen` needs its gate recorded before watch is accepted.
4. `watched: true` only via `hw watch` with verified election; template stays all-false.
