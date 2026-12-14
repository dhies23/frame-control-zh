#!/usr/bin/env bash
# Deploy site/ to framecontrol.fun (Cloudflare Pages project frame-control):
# a preview deployment first, scripts/check-site.py against it, then production
# and the same checks on https://framecontrol.fun. See docs/releasing.md
# ("Website").
#
# Usage: scripts/deploy-site.sh [--preview-only] [--allow-unmerged]
#   --preview-only    stop after the preview deployment and its checks
#   --allow-unmerged  let production ship site files that differ from origin/main
#
# The Cloudflare API token (Account > Cloudflare Pages > Edit, one account) is
# read from 1Password at run time through op-agent: locally where
# /usr/local/bin/op-agent exists (lxso1), otherwise over `ssh lxso1`. It lives
# only in this shell's memory and wrangler's environment, never in argv, a
# file or the output. FRAME_SITE_TOKEN_REF overrides the op:// reference.
set -euo pipefail

project=frame-control
account_id=9803821a7c6a638a2e69b8ffe8286cb5
production_url=https://framecontrol.fun
preview_branch=preview
wrangler_version=4.173.1
token_ref=${FRAME_SITE_TOKEN_REF:-op://Agents/jlgid4o22tfulo6ichsclgiqpm/credential}

preview_only="" allow_unmerged=""
for arg in "$@"; do
  case $arg in
    --preview-only) preview_only=1 ;;
    --allow-unmerged) allow_unmerged=1 ;;
    *) echo "usage: $0 [--preview-only] [--allow-unmerged]" >&2; exit 2 ;;
  esac
done

repo=$(CDPATH= cd "$(dirname "$0")/.." && pwd -P)
cd "$repo"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

step() { printf '\n== %s\n' "$*"; }

# What wrangler uploads: static files, Functions, their imports, the config.
deployed_paths=(site/public site/functions site/lib site/wrangler.toml)

step "checkout"
if [ -n "$(git status --porcelain --ignored -- "${deployed_paths[@]}")" ]; then
  echo "site/ has uncommitted or ignored files that would be deployed; remove them first" >&2
  exit 1
fi
sha=$(git rev-parse HEAD)
git fetch -q origin main
echo "HEAD $sha ($(git log -1 --format=%s))"
if git diff --quiet origin/main HEAD -- "${deployed_paths[@]}"; then
  echo "deployed site files match origin/main ($(git rev-parse --short origin/main))"
elif [ -n "$preview_only$allow_unmerged" ]; then
  echo "deployed site files differ from origin/main (allowed)"
else
  echo "deployed site files differ from origin/main; merge first, or pass --preview-only or --allow-unmerged" >&2
  exit 1
fi

step "tests (the site is static; nothing to build)"
node --test --test-reporter=tap site/test/*.test.mjs >"$tmp/tests.log" 2>&1 || { cat "$tmp/tests.log" >&2; exit 1; }
grep -E '^# (tests|pass|fail)' "$tmp/tests.log"
node --check site/public/js/site.js
node --check site/public/js/feedback.js

step "what production lacks (differences from this checkout; informational)"
python3 scripts/check-site.py "$production_url" --local site/public --skip-downloads | grep -E '^(FAIL|PASSED|FAILED)' || true

step "token"
read_token() {
  if [ -x /usr/local/bin/op-agent ]; then
    /usr/local/bin/op-agent read "$token_ref"
  else
    ssh -n -o BatchMode=yes lxso1 "/usr/local/bin/op-agent read '$token_ref'"
  fi
}
token=$(read_token) || { echo "could not read the Cloudflare token from 1Password ($token_ref)" >&2; exit 1; }
[ -n "$token" ] || { echo "empty Cloudflare token from $token_ref" >&2; exit 1; }
echo "read from 1Password ($token_ref)"

# deploy BRANCH EXPECTED_ENVIRONMENT: deploys site/public and prints the
# deployment's own URL. Wrangler writes its result to an ND-JSON output file.
deploy() {
  local out="$tmp/wrangler-$1.ndjson"
  (cd site && CLOUDFLARE_API_TOKEN="$token" CLOUDFLARE_ACCOUNT_ID="$account_id" \
    WRANGLER_SEND_METRICS=false WRANGLER_HIDE_BANNER=true WRANGLER_OUTPUT_FILE_PATH="$out" \
    npx --yes "wrangler@$wrangler_version" pages deploy \
      --project-name "$project" --branch "$1" \
      --commit-hash "$sha" --commit-message "$(git log -1 --format=%s "$sha")" \
      --commit-dirty=false) >&2
  python3 - "$out" "$2" <<'EOF'
import json, sys
path, want = sys.argv[1], sys.argv[2]
d = [e for e in map(json.loads, open(path)) if e.get("type") == "pages-deploy-detailed"]
if not d:
    sys.exit("wrangler wrote no pages-deploy-detailed entry")
d = d[-1]
if d.get("environment") != want:
    sys.exit(f"deployed to environment {d.get('environment')!r}, expected {want!r}")
print(d["url"])
EOF
}

# check URL: runs the checks, retrying while the deployment propagates.
check() {
  local i
  for i in 1 2 3 4; do
    if python3 scripts/check-site.py "$1" --local site/public; then return 0; fi
    [ "$i" = 4 ] || { echo "retrying in 15s ($i/3)"; sleep 15; }
  done
  return 1
}

step "preview deploy (branch $preview_branch)"
preview_url=$(deploy "$preview_branch" preview)
echo "preview: $preview_url"

step "preview checks"
check "$preview_url" || { echo "preview checks failed; production not deployed" >&2; exit 1; }

if [ -n "$preview_only" ]; then
  echo; echo "preview only: $preview_url passed; production not deployed"
  exit 0
fi

step "production deploy (branch main)"
deploy main production >/dev/null

step "production checks"
check "$production_url" || { echo "production checks FAILED after deploy; roll back in the Pages dashboard (Deployments > Rollback) or redeploy a good commit" >&2; exit 1; }
echo; echo "deployed $sha to $production_url (preview $preview_url)"
