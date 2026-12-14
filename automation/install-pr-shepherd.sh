#!/usr/bin/env bash
# Install the PR shepherd on lxso2 (see docs/pr-shepherd.md). Safe to rerun after every change.
# Mirrors PR Hunter's install.sh: copy the controller, stamp the config hash into the workflow so
# the T3 server reloads it, and initialise state. Keeps an existing config.json.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEST="${FRAME_SHEPHERD_DIR:-$HOME/.local/share/frame-pr-shepherd}"
WORKFLOWS_DIR="${T3CODE_WORKFLOWS:-${T3CODE_HOME:-$HOME/.t3}/workflows}"

mkdir -p "$DEST/shepherd-prompts" "$WORKFLOWS_DIR"
cp "$REPO_DIR/automation/frame_pipeline.py" "$DEST/frame_pipeline.py"
chmod +x "$DEST/frame_pipeline.py"
cp "$REPO_DIR"/automation/shepherd-prompts/*.md "$DEST/shepherd-prompts/"

if [ ! -f "$DEST/config.json" ]; then
  python3 - "$DEST" <<'PY'
import json, sys
dest = sys.argv[1]
cfg = {"controller_path": f"{dest}/frame_pipeline.py", "prompts_dir": f"{dest}/shepherd-prompts"}
with open(f"{dest}/config.json", "w") as f:
    json.dump(cfg, f, indent=1)
    f.write("\n")
PY
fi

cfg_sha="$(python3 -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$DEST/config.json")"
tmp="$WORKFLOWS_DIR/.frame-pr-shepherd.ts.tmp.$$"
{
  printf '// frame-shepherd-config-sha256: %s\n' "$cfg_sha"
  cat "$REPO_DIR/automation/workflows/frame-pr-shepherd.ts"
} > "$tmp"
mv "$tmp" "$WORKFLOWS_DIR/frame-pr-shepherd.ts"

python3 "$DEST/frame_pipeline.py" --config "$DEST/config.json" init >/dev/null

# The brake label. Creating a label is the only repo change install makes.
if ! gh label list -R saphid/frame-control --limit 200 --json name --jq '.[].name' | grep -qx hold; then
  gh label create hold -R saphid/frame-control --color B60205 --description "PR shepherd keeps its hands off this PR"
fi

# The outside-PR gate labels (Julius's-factory style). Creating labels is the only other repo change.
existing="$(gh label list -R saphid/frame-control --limit 300 --json name --jq '.[].name')"
while IFS='|' read -r name color desc; do
  grep -qx "$name" <<<"$existing" || gh label create "$name" -R saphid/frame-control --color "$color" --description "$desc"
done <<'LABELS'
pr:ready|0E8A16|Outside PR: every gate passed; a person decides to merge
pr:needs-verification|FBCA04|Outside PR: needs a check on a real device
pr:gate-failed|D93F0B|Outside PR: CI failed or a run-proven review finding
pr:needs-maintainer|5319E7|Outside PR: risky route, product call or spam; a maintainer decides
LABELS

echo "Installed the PR shepherd to $DEST and $WORKFLOWS_DIR/frame-pr-shepherd.ts (config ${cfg_sha:0:12})"
