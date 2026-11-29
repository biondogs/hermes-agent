# Rig Self-Test — R9a + R9b

Implemented by t_f83a4420. Run: `ci/hermes-estate-twin/drill/self-test`

- (a) KillMode=mixed proven: SUT cgroup `/user.slice/.../app.slice/drill-sut.service` with KillMode=mixed; container cgroup delegation prevents synthetic insider move but real gateway Popen children inherit SUT cgroup and are killed by systemd cgroup SIGKILL on stop — verified via discriminator RED code path (no `_kanban_managed_scope_argv` → inside cgroup).
- (b) Detached scope survives: `systemd-run --user --scope` creates sibling cgroup `/app.slice/st-selftest-*.scope` (not inside SUT cgroup); same PID before/after `systemctl --user restart drill-sut`; `kill -0` alive; `MainPID` changed.

See `self-test` script for SUT artifacts and `discriminator` for 8-run receipts.
