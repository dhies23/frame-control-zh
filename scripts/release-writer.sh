#!/bin/sh

writer_python=python3
if [ "${RUNNER_OS:-}" = Windows ]; then writer_python=python; fi

writer_git() {
  GIT_TERMINAL_PROMPT=0 git -C "$writer_checkout" -c credential.helper= \
    -c 'credential.helper=!gh auth git-credential' "$@"
}

writer_close() {
  rm -rf "$tmp"
  if [ "$writer_pending" = true ]; then
    echo "Unconfirmed release write; keep $writer_ref at $writer_owner until reconciled (docs/releasing.md)" >&2
    exit 1
  fi
  writer_git push --no-follow-tags --force-with-lease="$writer_ref:$writer_owner" \
    "$writer_remote" ":$writer_ref" || exit 1
}

writer_begin() {
  writer_checkout=$1
  writer_remote="https://github.com/$2.git"
  writer_ref="refs/heads/release-writer/$3"
  retries=$4
  writer_pending=false
  printf '%s\n' "$3" | grep -Eq '^v[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$' || exit 1
  writer_git check-ref-format "$writer_ref"
  nonce=$("$writer_python" -c 'import uuid; print(uuid.uuid4())')
  writer_owner=$(writer_git -c user.name=release-writer -c user.email=release-writer@example.invalid \
    commit-tree 'HEAD^{tree}' -p HEAD -m "Release writer $3 run ${GITHUB_RUN_ID:-local} $nonce")
  while ! writer_git push --porcelain --no-follow-tags --force-with-lease="$writer_ref:" \
      "$writer_remote" "$writer_owner:$writer_ref" > "$tmp/acquire"; do
    current=$(writer_git ls-remote --refs "$writer_remote" "$writer_ref")
    if [ "$retries" -le 0 ] || [ "${current%%[[:space:]]*}" = "$writer_owner" ]; then
      echo "Cannot acquire $writer_ref; check writer ownership before retrying: $current" >&2
      exit 1
    fi
    echo "Waiting for release writer: ${current:-retrying $writer_ref}" >&2
    retries=$((retries - 1))
    sleep 5
  done
  grep -q '^\*' "$tmp/acquire" || { echo "Unconfirmed creation of $writer_ref" >&2; exit 1; }
  trap writer_close EXIT
  echo "Holding $writer_ref at $writer_owner" >&2
}

writer_mutate() {
  writer_pending=true
  gh "$@" || exit 1
  writer_pending=false
}

workflow_draft() {
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  tag=$GITHUB_REF_NAME
  writer_begin . "$GH_REPO" "$tag" "$1"
  read_draft . "$GH_REPO" "$2"
}

read_draft() {
  gh api --paginate "repos/$2/releases?per_page=100" --jq '.[]' > "$tmp/releases"
  id=$("$writer_python" "$1/scripts/release-checksums.py" --tag "$tag" --draft-id "$3" < "$tmp/releases")
  if [ -n "$id" ]; then
    gh api "repos/$2/releases/$id" --jq '.' > "$tmp/release.json"
    checked=$("$writer_python" "$1/scripts/release-checksums.py" --tag "$tag" --draft-id required < "$tmp/release.json")
    [ "$checked" = "$id" ] || { echo 'release id changed' >&2; exit 1; }
  fi
}
