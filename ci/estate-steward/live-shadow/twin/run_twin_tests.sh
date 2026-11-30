#!/usr/bin/env bash
# M1A-LIVE-SHADOW-PKG (t_e9fd0702): rehearse INSTALL-LIVE-SHADOW.md inside the
# estate twin image. Run as a normal user on the host from the package's
# twin/ directory:
#
#     ./run_twin_tests.sh
#
# A throwaway container from the pinned image hermes-estate-twin:latest
# (isolated internal network, no published ports, fake token only). The
# container-side prep mirrors ci/estate-steward/profile/twin/install_twin.sh
# steps 1/5/6 (accounts, the steward home with the reviewed fa7f8169c7 plugin,
# the stub memory client) — the standing twin container has that state baked
# from the profile part's install; a fresh container needs it built.
# ~30-35 minutes (the idle-card leg waits the REAL 20-minute collector mark);
# the receipt lands under twin/receipts/.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
pkg="$here/.."
repo="$(cd "$pkg/../../.." && pwd)"
img=hermes-estate-twin:latest
img_id="$(docker image inspect -f '{{.Id}}' "$img")"
export IMG_ID="$img_id"

# hard preconditions
[[ "$img_id" == sha256:97f7e4b66147cff9143925ac1d2717f7e1bbb2469b2811257892e31548106e8b ]] \
  || { echo "FATAL: $img is $img_id, not the pinned twin image" >&2; exit 1; }
git -C "$repo" cat-file -e 553ff7a5f9b0f9869bc31e0b30420b830a5181b2 \
  || { echo "FATAL: runner pin missing" >&2; exit 1; }
git -C "$repo" cat-file -e fa7f8169c75559dbcc3b1ed389f369e264835b5c \
  || { echo "FATAL: tools pin missing" >&2; exit 1; }
base_live="$repo/.worktrees/t_3c9ccad8/ci/estate-steward/outside-check/tests/fixtures/gateway-deadman.live.py"
[[ -f "$base_live" ]] || base_live="$pkg/tests/fixtures/gateway-deadman.live.py"

stage="$(mktemp -d /tmp/lsp-stage-XXXXXX)"
trap 'rm -rf "$stage"' EXIT
mkdir -p "$stage/qa/assembly" "$stage/fixture" "$stage/parts"
cp -r "$pkg/." "$stage/pkg/"
find "$stage/pkg" -name __pycache__ -type d -prune -exec rm -r {} + 2>/dev/null || true
cp "$here"/rehearse_runbook.py "$here"/harness/{asm_lib.py,ticker.py,killdaemons.py,steps_mock_hold.py,fake_telegram.py} \
   "$stage/qa/assembly/"
git -C "$repo" show 553ff7a5f9b0f9869bc31e0b30420b830a5181b2:ci/estate-steward/runner/tests/twin/steps_mock.py \
  > "$stage/fixture/steps_mock.py"
cp "$base_live" "$stage/fixture/gateway-deadman.live.py"
git -C "$repo" show 553ff7a5f9b0f9869bc31e0b30420b830a5181b2:ci/estate-steward/runner/listener.py \
  > "$stage/fixture/listener.py"
# profile rendered twin home + stub memory client (estate-steward/profile branch)
git -C "$repo" archive estate-steward/profile ci/estate-steward/profile/rendered/twin ci/estate-steward/profile/twin/pylib \
  | tar -x -C "$stage/parts"
# reviewed tools plugin (fa7f8169c7) + its twin pylib
git -C "$repo" archive fa7f8169c75559dbcc3b1ed389f369e264835b5c ci/estate-steward/tools/plugin/steward-tools ci/estate-steward/tools/twin/pylib \
  | tar -x -C "$stage/parts"

set +e
# Throwaway container on the twin's INTERNAL network (internal=true: no egress,
# no published ports). Same host binds as the standing twin container (the twin
# shape lives in host-mounted dirs, not in the image): hermes-agent and
# hermes-home read-only — this rehearsal writes only under /tmp/lsp and
# /tmp/qa-lsp inside the container.
twin_root=/local/projects/software-co/ci/hermes-estate-twin/twin-root
docker run --rm --name "lsp-rehearse-$$" --network hermes-estate-twin-internal --entrypoint bash \
  -e IMG_ID="$img_id" ${LSP_SMOKE:+-e LSP_SMOKE=1} \
  -v "$stage:/in:ro" \
  -v "$twin_root/hermes-agent:/opt/twin/hermes-agent:ro" \
  -v "$twin_root/hermes-home:/opt/twin/hermes-home:ro" \
  "$img" -eu -c '
    echo "image-id=$IMG_ID"
    # ---- accounts (install_twin.sh step 1, idempotent)
    getent group estate >/dev/null || groupadd estate
    id hermes-steward >/dev/null 2>&1 || useradd -m -s /bin/bash hermes-steward
    usermod -aG estate hermes
    usermod -aG estate hermes-steward

    # ---- the steward home (install_twin.sh step 5, same bytes and modes)
    SR=/home/hermes-steward/.hermes
    mkdir -p "$SR/plugins" "$SR/hindsight"
    install -o hermes -g estate -m 0644 /in/parts/ci/estate-steward/profile/rendered/twin/config.yaml "$SR/config.yaml"
    printf "HERMES_KANBAN_HOME=/tmp/qa-lsp/estate\nHERMES_WRITE_SAFE_ROOT=/tmp/qa-lsp/estate/steward/out\n" > "$SR/.env"
    chown hermes:estate "$SR/.env"; chmod 0640 "$SR/.env"
    install -o hermes -g estate -m 0644 /in/parts/ci/estate-steward/profile/rendered/twin/hindsight/config.json "$SR/hindsight/config.json"
    cp -r /opt/twin/hermes-home/plugins/hindsight "$SR/plugins/hindsight"
    cp -r /in/parts/ci/estate-steward/tools/plugin/steward-tools "$SR/plugins/steward-tools"
    rm -rf "$SR/plugins/steward-tools/__pycache__"
    chown -R hermes:estate "$SR/plugins/hindsight" "$SR/plugins/steward-tools"
    chmod -R g-w "$SR/plugins/hindsight" "$SR/plugins/steward-tools"
    find "$SR/plugins" "$SR/hindsight" -type d -exec chmod 0750 {} +
    chgrp -R estate "$SR"
    chown hermes-steward:estate "$SR"
    chmod 2750 "$SR"

    # ---- stub memory client for the steward account (install_twin.sh step 6)
    install -d -m 1777 /opt/spike/logs
    su - hermes-steward -c "site=\$(python3 -c \"import site; print(site.getusersitepackages())\"); mkdir -p \"\$site\"; for n in hindsight_client hindsight_client_api; do cp -r /in/parts/ci/estate-steward/profile/twin/pylib/\$n \"\$site/\$n\"; done; echo stub-client: \$site"

    # ---- package + harness staging (QA assembly layout: SRC=/opt/qa-asm/src)
    mkdir -p /opt/qa-asm/src/qa/assembly /opt/qa-asm/src/twin-tools /opt/lsp/pkg \
             /tmp/lsp/installed /tmp/lsp /opt/qa-asm/src/runner/tests/twin
    cp -r /in/pkg/. /opt/lsp/pkg/
    cp -r /in/qa/assembly/. /opt/qa-asm/src/qa/assembly/
    cp /in/qa/assembly/fake_telegram.py /opt/qa-asm/src/twin-tools/fake_telegram.py
    cp /in/fixture/steps_mock.py /opt/qa-asm/src/runner/tests/twin/steps_mock.py
    cp /in/fixture/gateway-deadman.live.py /opt/lsp/pkg/tests/fixtures/gateway-deadman.live.py
    cp /in/fixture/listener.py /tmp/lsp/installed/listener.py
    rm -f /opt/lsp/pkg/tests/fixtures/.keep
    python3 -m py_compile /opt/lsp/pkg/tests/fixtures/gateway-deadman.live.py \
      /tmp/lsp/installed/listener.py /opt/qa-asm/src/qa/assembly/rehearse_runbook.py \
      /opt/lsp/pkg/stage/mode/steward-mode-write.py
    cd /tmp/lsp
    python3 /opt/qa-asm/src/qa/assembly/killdaemons.py || true
    python3 /opt/qa-asm/src/qa/assembly/rehearse_runbook.py
  ' 2>&1 | tee /tmp/lsp-run.log
rc=${PIPESTATUS[0]}
set -e
mkdir -p "$here/receipts"
stamp=$(date -u +%Y%m%dT%H%M%SZ)
cp /tmp/lsp-run.log "$here/receipts/lsp-twin-$stamp.log"
echo "receipt: $here/receipts/lsp-twin-$stamp.log  (rc=$rc)"
exit $rc
