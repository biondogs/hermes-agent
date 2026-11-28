#!/usr/bin/env bash
# Build the throwaway rig for this card's twin run, INSIDE the twin container, as root.
# Nothing here touches the shared twin home or the live estate: the rig lives in
# /opt/steward-test and uses a private copy of the twin's Hermes home.
set -euo pipefail
R=/opt/steward-test
SRC=/opt/steward-tools-src

rm -rf $R
mkdir -p $R/logs
cp -a /opt/twin/hermes-home $R/estate

# the steward's own Hermes home, with the plugin installed
mkdir -p $R/steward-home/plugins
cp -a $SRC/plugin/steward-tools $R/steward-home/plugins/steward-tools
cp $SRC/profile/config.yaml $R/steward-home/config.yaml
mkdir -p $R/steward-home/hindsight
cp $SRC/profile/hindsight-config.json $R/steward-home/hindsight/config.json
cp -a /opt/twin/hermes-home/plugins/hindsight $R/steward-home/plugins/hindsight
SITE=/home/hermes/.local/lib/python3.13/site-packages
mkdir -p $SITE
for name in hindsight_client hindsight_client_api; do
  [ -e "$SITE/$name" ] || cp -a "$SRC/twin/pylib/$name" "$SITE/$name"
done

# the steward state root (contract v2: $HERMES_KANBAN_HOME/steward/)
mkdir -p $R/estate/steward/out $R/estate/steward/control $R/estate/steward/ledger
cp $SRC/profile/targets.json $R/steward-home/plugins/steward-tools/targets.json

# decoys for the read tests, at the real absolute path and in the copy
mkdir -p /local/compose/aistack/litellm
[ -e /local/compose/aistack/litellm/config.yaml ] || { echo 'decoy-litellm-config-not-the-real-file' > /local/compose/aistack/litellm/config.yaml; echo created > /opt/steward-test/litellm-decoy-created; }
echo 'STUB_TOKEN=not-a-real-token' > $R/estate/.env
mkdir -p $R/estate/secrets && echo 'STUB_TOKEN=not-a-real-token' > $R/estate/secrets/bot.env
mkdir -p $R/estate/scripts && echo 'print("an ordinary estate script")' > $R/estate/scripts/ok.py
mkdir -p $R/estate/hjobs/t_000000a1/build && echo 1 > $R/estate/hjobs/t_000000a1/build/exit

chown -R hermes:hermes $R /opt/steward-tools-src
mkdir -p $R/bin
cp $SRC/twin/bin/hermes $R/bin/hermes
chmod 755 $R/bin/hermes
chmod 755 /opt/steward-test /opt/steward-tools-src
echo "installed: $(du -sh $R/estate | cut -f1) estate copy; plugin at $R/steward-home/plugins/steward-tools"
echo "python: $(/usr/bin/python3 --version)  git: $(git --version | cut -d' ' -f3)"
