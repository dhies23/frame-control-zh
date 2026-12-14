#!/usr/bin/env python3
"""Withdraw a bad published release so no copy is offered it and copies running it
offer the rollback (docs/releasing.md, "Release health and withdrawal").

    scripts/withdraw-release.py v0.4.68 [--rollback-to v0.4.67] [--reason "installs fail"]
    scripts/withdraw-release.py v0.4.68 --execute --confirm v0.4.68

Without --execute it is a dry run: it reads the releases and prints what it would do,
and changes nothing. With --execute (and --confirm repeating the tag) it:

1. makes the rollback release GitHub's latest, if the withdrawn one is latest now, so
   copies on older versions stop being offered it (they read latest/download/update.json);
2. replaces the withdrawn release's update.json with the same manifest plus
   "withdrawn": true and "rollback_to": "<version>", which copies running it read at
   each update check (app/updater.js withdrawal()) to show the rollback banner. The new
   one is uploaded as update-withdrawn.json and checked, then swapped in; running this
   again after a failure finishes the job;
3. puts a "> **WITHDRAWN" notice first in its release notes, which the app's release
   list and scripts/publish-release.sh both recognise.

Nothing is deleted: the installers stay, so anyone can still download them by hand.
The original update.json and notes are saved in --backup-dir first. This script never
runs by itself: scripts/release-health.py only suggests it, and whether a release is
withdrawn is the maintainer's decision.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time

REPO = 'saphid/frame-control'
VERSION_RE = re.compile(r'\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?')
NOTICE = '> **WITHDRAWN'
# The new update.json is uploaded under this name first, then the old one is deleted and this
# renamed, so a failure part-way never leaves the release without a manifest to finish from.
STAGED = 'update-withdrawn.json'


def version_key(v):
    m = re.fullmatch(r'(\d+)\.(\d+)\.(\d+)(?:-(.+))?', v)
    return (int(m[1]), int(m[2]), int(m[3]), 0 if m[4] else 1, m[4] or '') if m else (-1,)


def tag_version(tag):
    v = str(tag or '').strip()
    v = v[1:] if v[:1] in 'vV' else v
    return v if VERSION_RE.fullmatch(v) else None


def withdrawn(release):
    return (release.get('body') or '').lstrip().startswith(NOTICE)


class Gh:
    """The few GitHub REST calls this needs, through `gh api`."""

    def __init__(self, repo=REPO):
        self.repo = repo

    def _api(self, *args, data=None):
        r = subprocess.run(['gh', 'api', *args], input=data, capture_output=True, check=False)
        if r.returncode:
            raise SystemExit(f"gh api {' '.join(args[:3])} failed: {r.stderr.decode('utf-8', 'replace').strip()}")
        return r.stdout

    def releases(self):
        out = self._api('--paginate', f'repos/{self.repo}/releases?per_page=100', '--jq', '.[]')
        return [json.loads(line) for line in out.decode().splitlines() if line.strip()]

    def latest_tag(self):
        return json.loads(self._api(f'repos/{self.repo}/releases/latest')).get('tag_name')

    def asset_bytes(self, asset_id):
        return self._api('-H', 'Accept: application/octet-stream', f'repos/{self.repo}/releases/assets/{asset_id}')

    def delete_asset(self, asset_id):
        self._api('-X', 'DELETE', f'repos/{self.repo}/releases/assets/{asset_id}')

    def rename_asset(self, asset_id, name):
        return json.loads(self._api('-X', 'PATCH', f'repos/{self.repo}/releases/assets/{asset_id}', '-f', f'name={name}'))

    def upload_asset(self, release_id, name, body):
        return json.loads(self._api('-X', 'POST', '-H', 'Content-Type: application/json', '--input', '-',
                                    f'https://uploads.github.com/repos/{self.repo}/releases/{release_id}/assets?name={name}',
                                    data=body))

    def patch_release(self, release_id, **fields):
        args = []
        for k, v in fields.items():
            args += ['-F' if isinstance(v, bool) else '-f', f'{k}={str(v).lower() if isinstance(v, bool) else v}']
        return json.loads(self._api('-X', 'PATCH', f'repos/{self.repo}/releases/{release_id}', *args))


def asset(release, name):
    hits = [a for a in release.get('assets') or [] if a.get('name') == name]
    return hits[0] if len(hits) == 1 else None


def plan(gh, tag, rollback_to=None, reason=None):
    """What withdrawing tag would change, checked against the live releases. Read-only."""
    version = tag_version(tag)
    if not version:
        raise SystemExit(f'not a release tag: {tag!r}')
    releases = gh.releases()
    by_tag = {r.get('tag_name'): r for r in releases}
    bad = by_tag.get(f'v{version}')
    if not bad or bad.get('draft') or bad.get('prerelease'):
        raise SystemExit(f'v{version} is not a published release; nothing to withdraw')
    current, staged = asset(bad, 'update.json'), asset(bad, STAGED)
    if not current and not staged:
        raise SystemExit(f'v{version} has no update.json to mark withdrawn')
    # A run that stopped after deleting update.json left the staged one: finish from it.
    manifest = json.loads(gh.asset_bytes((current or staged)['id']))
    if not isinstance(manifest, dict) or tag_version(manifest.get('version')) != version:
        raise SystemExit(f"v{version}'s update.json is for {manifest.get('version') if isinstance(manifest, dict) else '?'}")
    if current and not staged and manifest.get('withdrawn') is True and withdrawn(bad):
        raise SystemExit(f"v{version} is already withdrawn (rollback_to {manifest.get('rollback_to')}); "
                         'a finished withdrawal is not changed by running this again')

    def usable(r):
        v = tag_version(r.get('tag_name'))
        return (v and not r.get('draft') and not r.get('prerelease') and not withdrawn(r)
                and version_key(v) < version_key(version))

    def installable(r):
        """Why the app couldn't roll back to r (app/updater.js releaseFor), or None."""
        v = tag_version(r['tag_name'])
        for name in ('update.json', 'SHA256SUMS'):
            if not asset(r, name):
                return f'v{v} has no {name}'
        try:
            m = json.loads(gh.asset_bytes(asset(r, 'update.json')['id']))
        except ValueError:
            return f"v{v}'s update.json isn't JSON"
        if not isinstance(m, dict) or tag_version(m.get('version')) != v:
            return f"v{v}'s update.json is for another version"
        if m.get('withdrawn') is True:
            return f"v{v}'s update.json says it was withdrawn"
        return None
    if rollback_to:
        target = tag_version(rollback_to)
        good = by_tag.get(f'v{target}') if target else None
        if not good or not usable(good):
            raise SystemExit(f'{rollback_to} must be a published, not withdrawn release older than v{version}')
        why = installable(good)
        if why:
            raise SystemExit(f'{why}, so the app could not roll back to it')
    else:
        older = sorted((r for r in releases if usable(r)), key=lambda r: version_key(tag_version(r['tag_name'])))
        good, skipped = None, []
        for r in reversed(older):  # newest first; skip ones the app couldn't install
            why = installable(r)
            if not why:
                good = r
                break
            skipped.append(why)
        if not good:
            raise SystemExit(f'no release older than v{version} the app could roll back to'
                             + (f" ({'; '.join(skipped)})" if skipped else ''))
        target = tag_version(good['tag_name'])
        for why in skipped:
            print(f'skipped: {why}', file=sys.stderr)

    new_manifest = dict(manifest, withdrawn=True, rollback_to=target)
    why = f': {reason.strip()}' if reason and reason.strip() else ''
    notice = (f"{NOTICE}{why}** This release was withdrawn. Frame Control offers a rollback to "
              f"[v{target}](https://github.com/{REPO}/releases/tag/v{target}); see "
              f"[Rolling back](https://github.com/{REPO}/blob/main/docs/rollback.md).")
    body = bad.get('body') or ''
    latest = gh.latest_tag()
    # The bad release is latest, or an earlier run for another target already moved latest to
    # an older release: either way latest becomes this run's target.
    latest_v = tag_version(latest)
    move_latest = latest == f'v{version}' or bool(
        latest_v and version_key(latest_v) < version_key(version) and latest_v != target)
    return {
        'version': version, 'rollback_to': target, 'release_id': bad['id'], 'rollback_release_id': good['id'],
        'latest_now': latest, 'make_rollback_latest': move_latest,
        'manifest_asset_id': current['id'] if current else None,
        'staged_asset_id': staged['id'] if staged else None,
        # The staged manifest is already the withdrawn one: only the rename is left.
        'staged_ready': bool(staged and not current and manifest.get('withdrawn') is True
                             and manifest.get('rollback_to') == target),
        'manifest_before': manifest, 'manifest_after': new_manifest,
        'notes_before': body, 'notes_after': body if withdrawn(bad) else f'{notice}\n\n{body}'.rstrip() + '\n',
    }


def manifest_bytes(m):
    return (json.dumps(m, indent=1) + '\n').encode()


def describe(p):
    lines = [f"withdraw v{p['version']}, rolling back to v{p['rollback_to']}"]
    if p['make_rollback_latest']:
        lines.append(f"  1. make v{p['rollback_to']} GitHub's latest release (now {p['latest_now']})")
    else:
        lines.append(f"  1. leave latest as {p['latest_now']} (v{p['version']} isn't latest)")
    if p['staged_ready']:
        lines.append(f"  2. finish an earlier run: rename {STAGED} (asset {p['staged_asset_id']}) to update.json:")
    else:
        lines.append(f"  2. replace v{p['version']}'s update.json (asset {p['manifest_asset_id']}) with:")
    lines += ['     ' + line for line in manifest_bytes(p['manifest_after']).decode().splitlines()]
    if p['notes_after'] != p['notes_before']:
        lines.append(f"  3. put this first in v{p['version']}'s notes:")
        lines.append('     ' + p['notes_after'].split('\n', 1)[0])
    else:
        lines.append(f"  3. v{p['version']}'s notes already start with the notice")
    return '\n'.join(lines)


def execute(gh, p, backup_dir):
    """Applies the plan; saves what it replaces first. Order: stop new offers, then tell the
    copies already running it, then the notes."""
    os.makedirs(backup_dir, exist_ok=True)
    stem = os.path.join(backup_dir, f"v{p['version']}-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}")
    with open(stem + '-update.json', 'wb') as f:
        f.write(manifest_bytes(p['manifest_before']))
    with open(stem + '-notes.md', 'w', encoding='utf-8') as f:
        f.write(p['notes_before'])
    if p['make_rollback_latest']:
        gh.patch_release(p['rollback_release_id'], make_latest='true')
        print(f"made v{p['rollback_to']} the latest release")
    body = manifest_bytes(p['manifest_after'])

    def uploaded(name):
        up = gh.upload_asset(p['release_id'], name, body)
        digest = 'sha256:' + hashlib.sha256(body).hexdigest()
        if up.get('name') != name or up.get('size') != len(body) or up.get('digest') not in (None, digest):
            raise SystemExit(f'the uploaded {name} differs from what was sent; run this again to retry')
        if gh.asset_bytes(up['id']) != body:
            raise SystemExit(f'reading {name} back gave other bytes; run this again to retry')
        return up['id']

    if not p['manifest_asset_id'] and p['staged_asset_id'] and not p['staged_ready']:
        # An earlier run left only its staged manifest, for another rollback target. update.json
        # is free: upload straight to it, and drop the staged one only once that is in place,
        # so the release always has a manifest to finish from.
        uploaded('update.json')
        gh.delete_asset(p['staged_asset_id'])
        staged_id = None
    elif p['staged_ready']:
        staged_id = p['staged_asset_id']
    else:
        if p['staged_asset_id']:  # left by an earlier run that stopped before deleting update.json
            gh.delete_asset(p['staged_asset_id'])
        staged_id = uploaded(STAGED)
    if staged_id:
        if gh.asset_bytes(staged_id) != body:
            raise SystemExit(f'reading {STAGED} back gave other bytes; run this again to retry')
        if p['manifest_asset_id']:
            gh.delete_asset(p['manifest_asset_id'])
        renamed = gh.rename_asset(staged_id, 'update.json')
        if renamed.get('name') != 'update.json':
            raise SystemExit(f'renaming {STAGED} to update.json failed; run this again to finish')
    print(f"marked v{p['version']}'s update.json withdrawn, rollback_to {p['rollback_to']}")
    if p['notes_after'] != p['notes_before']:
        gh.patch_release(p['release_id'], body=p['notes_after'])
        print(f"added the WITHDRAWN notice to v{p['version']}'s notes")
    print(f'saved the originals as {stem}-update.json and {stem}-notes.md')


def main(argv=None, gh=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('tag', help='the release to withdraw, e.g. v0.4.68')
    ap.add_argument('--rollback-to', help='the release to roll back to (default: newest older published one)')
    ap.add_argument('--reason', help='a short public reason for the notes, e.g. "installs fail on Windows"')
    ap.add_argument('--execute', action='store_true', help='make the changes (default: dry run)')
    ap.add_argument('--confirm', help='with --execute: the same tag again')
    ap.add_argument('--backup-dir', default='withdrawn-release-backups')
    ap.add_argument('--json', action='store_true', help='print the plan as JSON (dry run)')
    args = ap.parse_args(argv)
    gh = gh or Gh()
    p = plan(gh, args.tag, args.rollback_to, args.reason)
    if not args.execute:
        print(json.dumps(p, indent=1) if args.json else describe(p))
        if not args.json:
            print(f"dry run: nothing changed. To do it: {sys.argv[0] if argv is None else 'withdraw-release.py'} "
                  f"{args.tag} --rollback-to v{p['rollback_to']} --execute --confirm {args.tag}")
        return 0
    if args.confirm != args.tag:
        raise SystemExit(f'--execute needs --confirm {args.tag}')
    print(describe(p))
    execute(gh, p, args.backup_dir)
    return 0


if __name__ == '__main__':
    sys.exit(main())
