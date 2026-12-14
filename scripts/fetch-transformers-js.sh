#!/bin/sh
# Fetch ui/vendor/transformers-4.3.2/transformers.min.js from npm.
#
# Why this file isn't in git: GitHub's push protection flags a Mistral-style key
# pattern inside the minified bundle (a false positive — it's a 588 KB minified
# dependency, not a credential). Keeping it out of the repository keeps pushes
# clean; the build fetches it and checks the same SHA-256 the tests pin.
#
# Usage: sh scripts/fetch-transformers-js.sh          (skips if already right)
#        FORCE=1 sh scripts/fetch-transformers-js.sh  (always refetch)
set -eu

VERSION=4.3.2
WANT=8b5a3171f8876bab2b1820a7d65eb87628e3d30bb5ea85b9dd398e76eb34decb
DEST=ui/vendor/transformers-4.3.2/transformers.min.js

have() { [ -f "$DEST" ] && [ "$(sha256sum "$DEST" | cut -d' ' -f1)" = "$WANT" ]; }

if have && [ "${FORCE:-0}" != "1" ]; then
  echo "transformers.min.js already present and pinned"
  exit 0
fi

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
( cd "$tmp" && npm pack "@huggingface/transformers@$VERSION" >/dev/null 2>&1 ) \
  || ( cd "$tmp" && npm pack "@huggingface/transformers@$VERSION" )
tgz=$(ls "$tmp"/*.tgz | head -1)
tar -xzf "$tgz" -C "$tmp"
mkdir -p "$(dirname "$DEST")"
cp "$tmp/package/dist/transformers.min.js" "$DEST"

got=$(sha256sum "$DEST" | cut -d' ' -f1)
if [ "$got" != "$WANT" ]; then
  echo "checksum mismatch for $DEST" >&2
  echo "  want $WANT" >&2
  echo "  got  $got" >&2
  exit 1
fi
echo "fetched $DEST ($got)"
