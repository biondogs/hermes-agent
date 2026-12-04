# alert-sink --selftest DRAFT (fleet change, not installed by this card)
# Adds: alert-sink.sh --selftest
# Checks both channels without messaging the operator:
#   tg: curl getMe with the token
#   gh: gh auth status + gh api repos/biondogs/hermes-estate (read)
# On failure, opens an incident on the OTHER channel via alert-sink.sh itself.
# Intended caller: daily canary cron at 09:00.
#
# --- patch to apply to ~/.hermes/scripts/alert-sink.sh ---
# Insert after the argument-parsing while loop, before ts():
#
# if [ "$1" = "--selftest" ]; then
#   SELFTEST=1; shift
#   # optional: --json to emit machine-readable result
# fi
# and add a selftest block before the main send logic:
#
# selftest() {
#   tg_ok=0; gh_ok=0; tg_err=""; gh_err=""
#   token=$(grep -m1 '^KANBAN_STREAM_BOT_TOKEN=' "$ENV_FILE" 2>/dev/null | cut -d= -f2-)
#   if [ -n "$token" ]; then
#     out=$(curl -fsS --max-time 15 "https://api.telegram.org/bot${token}/getMe" 2>&1) && case "$out" in *'"ok":true'*) tg_ok=1 ;; *) tg_err=$(printf '%s' "$out" | head -c 200) ;; esac
#   else tg_err="no token"; fi
#   if gh auth status >/dev/null 2>&1 && gh api "repos/$REPO" --jq .private >/dev/null 2>&1; then gh_ok=1; else gh_err="gh auth or repo read failed"; fi
#   ts=$(date '+%F %T %Z'); echo "{\"ts\":\"$ts\",\"tg_ok\":$tg_ok,\"gh_ok\":$gh_ok,\"tg_err\":\"$tg_err\",\"gh_err\":\"$gh_err\"}" >> "$HERMES_HOME/state/alert-sink-selftest.jsonl"
#   # also write latest for digest health line
#   printf '{"ts":%s,"tg_ok":%s,"gh_ok":%s,"checked_at":%s}\n' "$(date +%s)" "$tg_ok" "$gh_ok" "$(date +%s)" > "$HERMES_HOME/state/alert-sink-selftest.json"
#   if [ "$tg_ok" = 0 ] && [ "$gh_ok" = 1 ]; then
#     "$0" --tag alert-path-canary --channel gh --title "ALERT PATH TELEGRAM FAILED (canary)" --body "Telegram getMe failed at $ts: $tg_err"
#   elif [ "$gh_ok" = 0 ] && [ "$tg_ok" = 1 ]; then
#     "$0" --tag alert-path-canary --channel tg --title "ALERT PATH GITHUB FAILED (canary)" --body "GitHub check failed at $ts: $gh_err"
#   elif [ "$tg_ok" = 0 ] && [ "$gh_ok" = 0 ]; then
#     # both down: outside-check will notice via its own health; log only
#     log "alert-sink selftest: BOTH channels failed tg:$tg_err gh:$gh_err"
#   fi
#   [ "$tg_ok" = 1 ] && [ "$gh_ok" = 1 ]
# }
# if [ "${SELFTEST:-0}" = 1 ]; then selftest; exit 0; fi
#
# Tests (stubbed sinks) in twin: revoke fake TG token -> one GH incident, break GH -> TG incident.
