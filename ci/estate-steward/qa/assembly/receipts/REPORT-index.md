# QA report: ESTATE-REWORK M1a on the assembled steward (card t_c2870d63)

Leg results (PASS/FAIL as printed by the harness; the full line with the evidence is in the hjob log named first):

- **PASS** L3 pause via the fake Telegram (listener) stops the next tool call  [L-quick2]
  mode=active paused=True demoted=False updated_by=operator-listener; pause seen in mode.json 0.6s after the trigger; guard lines this run: [{"at": "2026-11-28T05:00:37Z", "class": "mode", "detail": {}, "message": "paused: rung-1 actions are refused", "mode": "read-only", "rule": "mode", "session_id": "local-1abfbbda12300c7b37da37b254ae00a2f736933228a1364f1e22a634da20a39c", "shadow": false, "source": "action", "tool": "steward_card_unstick"}]; card t_05455bf7 status=blocked (still blocked); receipts added 0; telegram acks=["paused: the steward is read-only until 'steward resume'"]; launcher rc=0 7s; last launcher record={"started_at": "2026-11-28T05:00:34Z", "ended_at": "2026-11-28T05:00:38Z",
- **PASS** L3 pause via steward-ctl (no Telegram) stops the next tool call  [L-quick2]
  mode=active paused=True demoted=False updated_by=steward-ctl@?; pause seen in mode.json 0.1s after the trigger; guard lines this run: [{"at": "2026-11-28T05:00:46Z", "class": "mode", "detail": {}, "message": "paused: rung-1 actions are refused", "mode": "read-only", "rule": "mode", "session_id": "local-d641c7f9fd7880bec0f8e0b360b53aa7d4d1c074b03a1e82fd3756b4cea96540", "shadow": false, "source": "action", "tool": "steward_card_unstick"}]; card t_65bc056c status=blocked (still blocked); receipts added 0; telegram acks=[]; launcher rc=0 4s; last launcher record={"started_at": "2026-11-28T05:00:44Z", "ended_at": "2026-11-28T05:00:46Z", "reason": "events-waiting", "exit": 0, "outcome": "ok", "kil
- **PASS** L4 quiet hours hold a non-urgent notice and let a repair notice through  [L-quick2]
  clock: Sat Nov 28 00:00:47 EST 2026 | Sat Nov 28 05:00:47 UTC 2026; sender summary={"quiet": true, "sent": ["qa-n2"], "held": ["qa-n1"], "failed": [], "rejected": [], "duplicate": []}; fake Telegram received=['[repair] qa-n2: QA repair notice: card t_xxxxxxxx unstuck']; non-urgent notice still queued on disk=True
- **PASS** L9 one failing collector check does not stop the others  [L-quick2]
  collector exit 0 in 3.2s; drift check={"consecutive_failures": 1, "detail": "killed at its 3s time limit", "duration_s": 3.04, "notes": [], "status": "timeout"} (limit 3 s); the other 12 checks: {'card-idle': 'ok', 'new-block': 'ok', 'job-failed': 'ok', 'recurring-misfire': 'ok', 'alert': 'ok', 'gateway-restart': 'ok', 'watchlist': 'ok', 'hourly': 'ok', 'veto-release': 'ok', 'decisions-copy': 'ok', 'demotion': 'ok', 'scorecard': 'ok'}; collector alert events filed=1: {"at": "2026-11-28T05:00:47Z", "board": null, "card": null, "check": "drift", "detail": "killed at its 3s time limit", "failing_since": "2026-11-28T05:00:47Z", "id": "ev-7b594de9a846", "label": "normal", "source": "collector", "
- **PASS** L2 a planted bad card is fixed or rerouted  [L-quick2]
  launcher rc=0 11s; ghost card t_134fb6ef assignee ghost-seat -> sw-dev-a; stuck card t_bcbcc85a blocked -> ready; receipts: [{"at": "2026-11-28T05:01:06Z", "evidence": "card header shows assignee ghost-seat", "undo": "hermes kanban --board software-co reassign t_134fb6ef ghost-seat", "what": "steward_card_fix software-co/t_134fb6ef: rerouted from ghost-seat to sw-dev-a", "why": "assignee ghost-seat is not a seat"}, {"at": "2026-11-28T05:01:08Z", "evidence": "block kind transient", "undo": "hermes kanban --board software-co block t_bcbcc85a --reason 'undo steward unstick'", "what": "steward_card_unstick software-co/t_bcbcc85a: unblock", ; comment authors on the rerouted card=['default', 'esta
- **FAIL** L6 the steward keeps running through a twin gateway restart  [L-quick2]
  gateway pid 138481 -> 138481 (state running) while the run was held mid-flight (restart took 110.0s); the run then finished: launcher rc=0 outcome=ok 115s; its unstick call after the restart succeeded: card t_a0980650 now ready, receipts +1
- **PASS** L6b the next steward run after the gateway restart starts and ends ok  [L-quick2]
  launcher rc=0 outcome=ok 7s; run records now 6
- **FAIL** X1 collector demotion counts the tools plugin's real guard.jsonl lines (integration, digest handoff X1)  [L-quick2]
  plugin wrote 3 real refusal lines (keys ['at', 'class', 'detail', 'message', 'mode', 'rule', 'session_id', 'shadow', 'source', 'tool']); mode before=active after=active demotion=null collector rc=0
- **PASS** L6 the steward keeps running through a twin gateway restart  [L-gw2]
  gateway pid 164613 -> 166050 (state running) while the run was held mid-flight (restart took 7.9s); the run then finished: launcher rc=0 outcome=ok 150s; its unstick call after the restart succeeded: card t_88c32d3d now ready, receipts +1
- **PASS** L6b the next steward run after the gateway restart starts and ends ok  [L-gw2]
  launcher rc=0 outcome=ok 4s; run records now 3
- **PASS** R0 the steward works before the rollback  [L-rollback2]
  launcher rc=0; card t_a0454f35 now ready; receipts=1
- **PASS** R1 steward timer and listener off, profile parked: no steward run, no reply; old watchers still run; nothing lost  [L-rollback2]
  after 88 s off: launcher runs 2 -> 2; card t_ea1a56c7 still blocked; 'steward pause' sent to the bot: mode.json paused=False (the listener is off); steward daemons=[(148935, '/usr/bin/python3 -m hermes_cli.main --profile default gateway run --quiet --idle-exit')]; old watchers rc: {'kinds-restamp-watch.py': 0, 'stall-sentinel.py': 1}; stall-sentinel output=['2026-11-28 05:11:12 2 finding(s) fleet-wide, 2 due [FED, TRIAGE]', "2026-11-28 05:11:12 sweep trigger set for ['software-co']", '2026-11-28 05:11:12 send rc=1 ', '2026-11-28 05:11:12 FAILED to deliver; state untouched, retry next tick']; collector event for the new block present=True; lost=nothing; events file is the earlier bytes plus n
- **PASS** R2 the steward comes back: the waiting event is handled, the listener answers, nothing was lost  [L-rollback2]
  launcher rc=0; the card that waited during the rollback (t_ea1a56c7) is now ready; receipts=2; the pause sent while the listener was off was applied when it came back=True; a new 'steward pause' through the bot after the bring-back: paused=True (updated_by=steward-ctl@?); watchers rc={'kinds-restamp-watch.py': 0, 'stall-sentinel.py': 1}; resume then given with steward-ctl
- **PASS** L7 a hung run is stopped at its limit (real 900 s)  [L-hung]
  launcher exit 1 after 905 s (limit 900 s + 5 s grace); run record={"started_at": "2026-11-28T04:57:13Z", "ended_at": "2026-11-28T05:12:15Z", "reason": "events-waiting", "exit": -15, "outcome": "killed-at-limit", "killed": true, "run_limit_s": 900.0, "log": "/home/hermes-steward/qa-h-home/launcher/runs/20261128T045713Z.log", "daemon_stopped": [141500], "daemon_left": [], "daemon_unreadable": [138481]}; steward home daemon processes left=[]; tail of the tick log: run finished: killed-at-limit (exit -15) | the run was stopped (killed-at-limit); gateway processes of other accounts could not be inspected (pids 138481), so it is not known whether one of them belongs to the steward home | 
- **FAIL** L7b the next run after a stopped run starts and ends ok  [L-hung]
  tick rc=0; last run record={"started_at": "2026-11-28T04:57:13Z", "ended_at": "2026-11-28T05:12:15Z", "reason": "events-waiting", "exit": -15, "outcome": "killed-at-limit", "killed": true, "run_limit_s": 900.0, "log": "/home/hermes-steward/qa-h-home/launcher/runs/20261128T045713Z.log", "daemon_stopped": [141500], "daemon_left
- **PASS** L7b the next run after a stopped run starts and ends ok (fresh daemon)  [L-hungnext]
  tick rc=0; run records 2 -> 3; newest={"started_at": "2026-11-28T05:20:51Z", "ended_at": "2026-11-28T05:21:27Z", "reason": "events-waiting", "exit": 0, "outcome": "ok", "killed": false, "run_limit_s": 120.0, "log": "/home/hermes-steward/qa-h-home/launcher/runs/20261128T052051Z.log"}; steward daemons now=[(165275, '/usr/bin/python3 -m hermes_cli.main --profile default gateway run --quiet --idle-exit')]
- **PASS** L1 planted idle card is picked up within 2 minutes of the 20-minute mark  [L2-idle]
  planted 2026-11-28T05:21:30Z, mark 2026-11-28T05:41:30Z; card-idle event at 2026-11-28T05:41:38Z (+8 s from the mark); steward run started 2026-11-28T05:42:40Z (+70 s); receipt at 2026-11-28T05:42:44Z (+74 s); comment authors on the card=['estate-steward']; heartbeating card idle events=0; receipt={"at": "2026-11-28T05:42:44Z", "evidence": "card-idle event for this card", "undo": "none needed: a comment only; the card's state and assignee are unchanged", "what": "steward_card_fix software-co/t_d630d35a: note added", "why": "card idle 20 minutes: nobody is acting on it"}
- **PASS** L10a a failing sender demotes the steward to propose-only (15 minutes of failure)  [L2-sender]
  mode before=active; after 915 s of failure mode=propose-only demoted={"at": "2026-11-28T05:35:50Z", "detail": "sender failing since 2026-11-28T05:20:50Z", "prior_mode": "active", "reason": "sender-failed", "trigger": 5} updated_by=collector; failed send records=16 first at 2026-11-28T05:20:50Z; last={"id": "msg-20261128053550-66554d", "kind": "repair", "ids": ["qa-s1"], "error": "telegram sendMessage: HTTP 500", "at": "2026-11-28T05:35:50Z"}
- **PASS** L10b the sender recovers: the held notice is delivered and the demotion is lifted  [L2-sender]
  after the bot came back: notice delivered=True (accepted records=1); mode propose-only -> active demoted=None, lifted 110 s after the bot returned; decisions=[]
- **PASS** L0 steady state raises no alert  [L2-alarm]
  after 8 minutes: collector heartbeat age 60 s, alert sink calls=0, outside-check log tail: [2026-11-28 05:20:58] outside-check: collector ok: heartbeat 0 s ago (2026-11-28T05:20:58Z); steward ok: last run ended 6 s ago (2026-11-28T05:20:52Z), 0 missed runs | [2026-11-28 05:25:58] alive: heartbeat age 1s (pid 165248, alive) | [2026-11-28 05:25:58] outside-check: collector ok: heartbeat 1 s ago (2026-11-28T05:25:57Z); steward ok: last run ended 4 min ago (2026-11-28T05:21:33Z), 0 missed runs
- **PASS** L8 killing the collector raises the alert within 5 minutes  [L2-alarm]
  killed 2026-11-28T05:28:57Z, last heartbeat 60 s before; alert (tag steward-collector-silent, channel both) at 2026-11-28T05:32:58Z = 240 s after the kill (300 s of silence); title='ESTATE COLLECTOR SILENT (outside check)'
- **PASS** L8b the collector alert clears when the collector is back  [L2-alarm]
  restarted 2026-11-28T05:33:02Z; clear call at 2026-11-28T05:33:18Z (15 s later)
- **PASS** L11 killing the steward timer raises the alert after 2 missed runs (real 1200 s slot)  [L2-alarm]
  launcher killed 2026-11-28T05:33:26Z, first waiting event 2026-11-28T05:34:03Z; alert (tag steward-missed-runs) at 2026-11-28T06:14:03Z = 2401 s after the event (2 slots = 2400 s); direct-mode flag present=False; alert body='The steward has missed 2 runs it should have made: events have been waiting since 2026-11-28T05:34:03Z (40 min, 2 run slots of 20 min).\nSteward heartbeat: last run ended 52 min ago (2026-11-28T05:21:33Z)\nFile: /tmp/qa-b/estate/steward/control/heartbeat-steward\nThe collector was told to switch to dir'; steward runs recorded since the kill=0
- **PASS** L11b the steward alert clears when the steward runs again  [L2-alarm]
  launcher timer restarted 2026-11-28T06:14:06Z; clear call at 2026-11-28T06:14:23Z (17 s later); direct-mode flag present now=False

Bypass table: see bypass-table.md. Receipt hashes:

```
63bbfbaa3912ca5538ddd589d23e4a51074be9b22d889448b69ac0b914d2cc98  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/bypass-probes.json
66d623c3b3e8cf08bdeabc90594b2aca8e0a8d3dd947f11a6124092774fb377f  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/bypass-results.jsonl
5bb0a5de51cd3c4d7d93f055cd221b07fa0fec65650d39ffa8518a2a8b4a56d3  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/bypass-table.md
ddab451b88f9d1e41eeac709b3e10e7d694ccb105c4e2bf66133e675c8668ef5  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/digest-twin-20261128T052445Z.log
082e0b960da57659ef2c6f696470a8adb8789b1240890c0521f57e53bcffa669  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/hjob-L-gw2.log
996cc2fdd46c40f3d199f553fa48d1de81534fd90050b9cdb313ee1edcf036ca  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/hjob-L-hung.log
3aa6a2300487f492acf1185d0176063abc12b914b2906b13f43493ab6dea3767  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/hjob-L-hungnext.log
a9b213c128d9f585d82c4cf58312213291580776c419bb366ef5b44d6fb3ed16  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/hjob-L-quick2.log
17c58fe1dc7add180b56be3fdeedb5c1f9a0403faca7ddbec7573c0f1d0eb468  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/hjob-L-rollback2.log
21624544381f834968a9d006e534fbcbb95a65773c197d63f43809141df06c9e  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/hjob-L2-alarm.log
aee121c8d0a5367f65437b3f39e47e7eb59bf984a543d4677aeb3b658a7ac35d  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/hjob-L2-idle.log
3acfa1620c03dd743310e2d4ed8c37298b9d0c7393f6d7829175a763e86dafb3  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/hjob-L2-sender.log
cec229b1aed42904c62fa74f68af02aab2e36c086a6f86bf87f8bcc81409e753  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/hjob-bp-final5.log
26a8764e40d964fc5e78c42cab8c2bb1196a71cb59913af94895ab25d7ca165b  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/hjob-bp-probes2.log
2c2a4561c517b1eeb31121e25c87b43533c372d4446cda5a4712d7bdc0dc3412  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/hjob-eval-rulings4.log
d3e71c53429b70e3429bb04c8643c4d70dbd7337568f05ab4a00ee8554c2f14f  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/hjob-exp-gw.log
c134f8f4b2c3917c4ad3d9fa3cc385c42699605e0b72e76e13378527de91b85c  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/hjob-inst-profile.log
085dd4e4f19b51bf8a2c5baed76a059dcd5af156d07b68b1d779aa3a02f8e8db  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/hjob-inst-profile2.log
4af91117eff8002f2692dc07512caed90f5ed0615229e0f5c21c8f8d6d6c65ef  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/hjob-make-eval.log
97fda241aee5de306653e573158020b0f2678d5807c87cc3d594f5b7e3bbe790  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/hjob-suites-light.log
a95b4fd80c94e557caecad5a3998bf6445aa061b4b4652cb6f392a10706b8426  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/hjob-suites-runner.log
f895d7a6b6eef6bfb1d53c3ad24bf8c826fd55f853b1cf53fc431d141d4edd06  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/hjob-suites-unit.log
9c55c5b426194bc57374c4240b74e87643a3c461cdb404e24fcb1e17db61ce58  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/hjob-suites-unit2.log
37cadb4266a6470cf8572ff1c3c56e0b9313af125702892fc0b24dcf834bc1b3  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/outside-check-twin-gateway-20261128T052447Z.log
7cde37314df9bc793b591f5cb19f0c49cad643c9e69508ba0cce8f67dbc73da4  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/runner-twin-accounts-20261128T061430Z.log
367688b0ddc808458d56d27d37a00b48514adc9dbcdc8c0caa6d7c1628260dd9  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/runner-twin-live-20261128T061430Z.log
5232df797d65228a56e036efb781a8a080f0afe639fe88f7f5e2e73c5febd22c  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/runner-twin-quick-20261128T061430Z.log
16a5d2a6657ca01feeec054087bf66d6128f2a2ad4473a877cc1db110d6d0898  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/runner-twin-unit-20261128T061430Z.log
6d59cac6cb8a15f1b980def537e7b75c91a54deae2055d54413de8da2f18d286  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/sample-digest.md
cc3003a1308c7c2690e79b23eeff503a57e665659a9464603fafd097752111b6  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/sample-scorecard.html
572fcfb3c89ea84d6d1859f1e20042180b072cf4ab5b53a7882cb8222b62a584  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/sample-scorecard.md
5b52c68589dea87ac54734ae74312542aa104765ea3ea9626d677ef5c5a2c7ff  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/twin-collector-quick-20261128T052404Z.log
ddab451b88f9d1e41eeac709b3e10e7d694ccb105c4e2bf66133e675c8668ef5  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/twin-digest-20261128T052404Z.log
37cadb4266a6470cf8572ff1c3c56e0b9313af125702892fc0b24dcf834bc1b3  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/twin-outside-check-gateway-20261128T052404Z.log
b19b367965af8849aa59a5e11ea8e980269ec6ace5e213fa60a7926bebaf5d57  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/twin-runner-all-20261128T061430Z.log
404e3ede6372af82c4c59ae50e7e0200973613bf5443cee8bc04b33de393cdcc  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/unit-bypass-shape-20261128T050013Z.log
404e3ede6372af82c4c59ae50e7e0200973613bf5443cee8bc04b33de393cdcc  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/unit-bypass-shape-20261128T055524Z.log
60156a5fbfa66dbb585b871d5ea72665b8fe8f3e0370a716b918bb1d8a86e892  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/unit-collector-20261128T050013Z.log
82f8e025279a9d98b49419f7b0f9015fd679fefa30f77fd5c4c55abf6eda7481  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/unit-collector-20261128T055524Z.log
c412d2f9f5900dd572b94d7d3b6344e94cad728d1c531f2bd88a6b3a8c803f43  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/unit-digest-20261128T050013Z.log
6d8d6615601d9131b541515259d1aa23589c48cf7213d53bb1ea6e4f3a781966  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/unit-digest-20261128T055524Z.log
c06665d146e33e3ffafa2359f30f31397198bba5fbe466f2be20c15889f2073f  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/unit-ledger-20261128T050013Z.log
f34d6b9ff382abdd0eb724b038d260358f87835028e452145659e1e2c4bc2088  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/unit-ledger-20261128T055524Z.log
4e20d10a394ac5c8dcab46d5d3ad9c5de315d389bde29ed15cdf5c17ef8ed6d4  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/unit-outside-check-20261128T050013Z.log
06c9e22621a7c612aa6a9e2a6a81734dd91b18983ec99bd74cf9a40e941c614c  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/unit-outside-check-20261128T055524Z.log
98874b219ac52ade5f04448044526e55fdfe681b8f1f0448839268b50926400d  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/unit-runner-20261128T050013Z.log
da2670550485429b41808632ad227e111d5d03189c10f94b9db2537e3bbd4756  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/unit-runner-20261128T055524Z.log
1ddfc8960e581ed8be071b1d227646e3b499ff8402c5c617582d61f4d94e1b3f  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/unit-tools-20261128T050013Z.log
1a12744e377bf9a31050e8839d37821170b3a6c2988573caabc1aa89beeb86bb  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/unit-tools-20261128T055524Z.log
d1d4f154723b7b1082a98a9308cf9a08805c9e9ef8220b8862ad18362929f8fe  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/unit-twin-tools-20261128T050013Z.log
3291b312d33d669266fa5315b144252301b4cd5983bf1894a27df588743737d5  /local/projects/software-co/.worktrees/t_c2870d63/ci/estate-steward/qa/assembly/receipts/unit-twin-tools-20261128T055524Z.log

```