#!/bin/sh
# parser-registry-check.sh IMAGE [MODEL_FAMILY]
#
# Candidate-model pre-flight check (b): list the reasoning and tool-call
# parsers a vLLM image registers, BEFORE anyone writes "no parser exists for
# model X". Starts no server and does not import vllm (no GPU, a few seconds).
#
#   IMAGE         the exact image the candidate will be served from (use the
#                 @sha256 digest the card pins, not a moving tag)
#   MODEL_FAMILY  optional substring (e.g. inkling, qwen3, glm) to grep for
#
# Exit 0 when the image runs; read the lists. Paste the output (or the two
# "== registry" lines) on the card.
set -eu
if [ $# -lt 1 ]; then echo "usage: $0 IMAGE [MODEL_FAMILY]" >&2; exit 2; fi
IMG="$1"; FAM="${2:-}"
docker run --rm --entrypoint sh -e FAM="$FAM" -e IMG="$IMG" "$IMG" -c '
D=$(python3 -c "import importlib.util as u; print(u.find_spec(\"vllm\").submodule_search_locations[0])")
echo "image: $IMG"
echo "vllm package: $D"
python3 -c "import importlib.metadata as m; print(\"vllm version:\", m.version(\"vllm\"))" 2>/dev/null || true
DIRS=""
for d in "$D/reasoning" "$D/tool_parsers" "$D/entrypoints/openai/tool_parsers"; do
  [ -d "$d" ] && DIRS="$DIRS $d"
done
for d in $DIRS; do
  f="$d/__init__.py"
  [ -f "$f" ] || continue
  echo "== registry: $f"
  # lazy-registration tables map "name": ("module", "Class")
  grep -oE "^[[:space:]]*\"[A-Za-z0-9_.-]+\"[[:space:]]*:" "$f" | tr -d " \":" | sort -u | tr "\n" " "; echo
done
echo "== decorator registrations (older builds):"
grep -rhoE --include="*.py" "register_module\(\s*(\"[^\"]+\"|\[[^]]+\])" $DIRS 2>/dev/null | sort -u || true
if [ -n "$FAM" ]; then
  echo "== parser source files mentioning \"$FAM\":"
  hits=$(grep -rli --include="*.py" -- "$FAM" $DIRS 2>/dev/null || true)
  if [ -n "$hits" ]; then echo "$hits"; else echo "(none)"; fi
fi
'
