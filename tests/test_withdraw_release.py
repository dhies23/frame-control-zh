"""scripts/withdraw-release.py against an in-memory GitHub: the dry run changes nothing,
the target and checks are right, and --execute does exactly the planned changes, which
the desktop app's updater then reads as a withdrawal.

Run: python3 -m unittest discover -s tests
"""
import copy
import hashlib
import importlib.util
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location('withdraw_release', ROOT / 'scripts' / 'withdraw-release.py')
wr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wr)

INSTALLER = {'name': 'Frame-Control-Setup-x64.exe', 'size': 3, 'digest': 'sha256:' + 'a' * 64}


def release(rid, version, *, draft=False, prerelease=False, body='Notes', assets=('update.json', 'SHA256SUMS')):
    return {'id': rid, 'tag_name': f'v{version}', 'draft': draft, 'prerelease': prerelease, 'body': body,
            'assets': [{'id': rid * 10 + i, 'name': n} for i, n in enumerate(assets)]}


class FakeGh:
    """GitHub's releases in memory. Records every change."""

    def __init__(self, releases, latest):
        self.rels = copy.deepcopy(releases)
        self.latest = latest
        self.calls = []
        self.blobs = {}
        for r in self.rels:
            for a in r['assets']:
                if a['name'] == 'update.json':
                    v = r['tag_name'][1:]
                    self.blobs[a['id']] = json.dumps({'version': v, 'page': f'https://x/v{v}', 'notes': 'n',
                                                      'assets': [INSTALLER]}).encode()

    def releases(self):
        return copy.deepcopy(self.rels)

    def latest_tag(self):
        return self.latest

    def asset_bytes(self, asset_id):
        return self.blobs[asset_id]

    def delete_asset(self, asset_id):
        self.calls.append(('delete', asset_id))
        for r in self.rels:
            r['assets'] = [a for a in r['assets'] if a['id'] != asset_id]
        self.blobs.pop(asset_id)

    def rename_asset(self, asset_id, name):
        self.calls.append(('rename', asset_id, name))
        for r in self.rels:
            for a in r['assets']:
                if a['id'] == asset_id:
                    a['name'] = name
                    return dict(a)
        raise SystemExit('no such asset')

    def upload_asset(self, release_id, name, body):
        self.calls.append(('upload', release_id, name))
        new_id = 9000 + len(self.calls)
        self.blobs[new_id] = body
        next(r for r in self.rels if r['id'] == release_id)['assets'].append({'id': new_id, 'name': name})
        return {'id': new_id, 'name': name, 'size': len(body), 'digest': 'sha256:' + hashlib.sha256(body).hexdigest()}

    def patch_release(self, release_id, **fields):
        self.calls.append(('patch', release_id, fields))
        r = next(r for r in self.rels if r['id'] == release_id)
        if 'body' in fields:
            r['body'] = fields['body']
        if fields.get('make_latest') == 'true':
            self.latest = r['tag_name']
        return r


def world(latest='v0.4.68'):
    return FakeGh([release(8, '0.4.68'), release(7, '0.4.67', draft=True),
                   release(6, '0.4.66', prerelease=True),
                   release(5, '0.4.65', body='> **WITHDRAWN:** broken\n\nNotes'),
                   release(4, '0.4.64'), release(3, '0.4.62'), release(9, '0.4.69', draft=True)], latest)


def run(gh, *args):
    out = io.StringIO()
    with redirect_stdout(out):
        code = wr.main(list(args), gh=gh)
    return code, out.getvalue()


class DryRun(unittest.TestCase):
    def test_changes_nothing_and_shows_the_plan(self):
        gh = world()
        code, out = run(gh, 'v0.4.68', '--reason', 'installs fail on Windows')
        self.assertEqual(code, 0)
        self.assertEqual(gh.calls, [])
        self.assertIn('withdraw v0.4.68, rolling back to v0.4.64', out)
        self.assertIn("make v0.4.64 GitHub's latest release (now v0.4.68)", out)
        self.assertIn('"withdrawn": true', out)
        self.assertIn('"rollback_to": "0.4.64"', out)
        self.assertIn('> **WITHDRAWN: installs fail on Windows**', out)
        self.assertIn('dry run: nothing changed', out)

    def test_json_plan_for_the_release_train(self):
        code, out = run(world(), 'v0.4.68', '--json')
        p = json.loads(out)
        self.assertEqual((p['version'], p['rollback_to'], p['make_rollback_latest']), ('0.4.68', '0.4.64', True))
        self.assertTrue(p['notes_after'].startswith('> **WITHDRAWN** This release was withdrawn.'))

    def test_the_rollback_target_skips_drafts_prereleases_withdrawn_and_newer(self):
        p = wr.plan(world(), 'v0.4.68')
        self.assertEqual(p['rollback_to'], '0.4.64')
        self.assertEqual(wr.plan(world(), 'v0.4.68', 'v0.4.62')['rollback_to'], '0.4.62')
        for bad in ('v0.4.65', 'v0.4.66', 'v0.4.67', 'v0.4.69', 'v0.4.68', 'v9.9.9', 'latest'):
            with self.assertRaises(SystemExit, msg=bad):
                wr.plan(world(), 'v0.4.68', bad)

    def test_only_a_published_release_with_a_manifest_can_be_withdrawn(self):
        for tag in ('v0.4.67', 'v0.4.69', 'v0.4.66', 'v1.0.0', 'nonsense'):
            with self.assertRaises(SystemExit, msg=tag):
                wr.plan(world(), tag)
        gh = FakeGh([release(8, '0.4.68', assets=('SHA256SUMS',)), release(4, '0.4.64')], 'v0.4.68')
        with self.assertRaisesRegex(SystemExit, 'no update.json'):
            wr.plan(gh, 'v0.4.68')

    def test_targets_whose_update_json_the_app_would_refuse_are_skipped(self):
        for change in ({'withdrawn': True, 'rollback_to': '0.4.62'}, {'version': '0.4.63'}):
            gh = world()
            mid = next(a['id'] for a in next(r for r in gh.rels if r['id'] == 4)['assets'] if a['name'] == 'update.json')
            gh.blobs[mid] = json.dumps(dict(json.loads(gh.blobs[mid]), **change)).encode()
            self.assertEqual(wr.plan(gh, 'v0.4.68')['rollback_to'], '0.4.62', change)
            with self.assertRaises(SystemExit):
                wr.plan(gh, 'v0.4.68', 'v0.4.64')

    def test_the_rollback_release_must_be_installable_by_the_app(self):
        gh = FakeGh([release(8, '0.4.68'), release(4, '0.4.64', assets=('update.json',))], 'v0.4.68')
        with self.assertRaisesRegex(SystemExit, 'no SHA256SUMS'):
            wr.plan(gh, 'v0.4.68')

    def test_latest_is_left_alone_when_the_bad_release_isnt_latest(self):
        p = wr.plan(world(latest='v0.4.70'), 'v0.4.68')
        self.assertFalse(p['make_rollback_latest'])


class Execute(unittest.TestCase):
    def setUp(self):
        self.backups = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.backups)

    def test_needs_the_tag_confirmed(self):
        gh = world()
        for extra in ([], ['--confirm', 'v0.4.67']):
            with self.assertRaises(SystemExit):
                run(gh, 'v0.4.68', '--execute', '--backup-dir', self.backups, *extra)
        self.assertEqual(gh.calls, [])

    def test_does_the_planned_changes_in_order_and_keeps_the_originals(self):
        gh = world()
        code, out = run(gh, 'v0.4.68', '--execute', '--confirm', 'v0.4.68', '--backup-dir', self.backups)
        self.assertEqual(code, 0)
        self.assertEqual([c[0] for c in gh.calls], ['patch', 'upload', 'delete', 'rename', 'patch'])
        self.assertEqual(gh.calls[1][2], 'update-withdrawn.json', 'uploaded under a staging name first')
        self.assertEqual(gh.calls[0], ('patch', 4, {'make_latest': 'true'}))
        self.assertEqual(gh.latest, 'v0.4.64')
        bad = next(r for r in gh.rels if r['id'] == 8)
        manifest = json.loads(gh.blobs[next(a['id'] for a in bad['assets'] if a['name'] == 'update.json')])
        self.assertEqual((manifest['withdrawn'], manifest['rollback_to'], manifest['version']), (True, '0.4.64', '0.4.68'))
        self.assertEqual(manifest['assets'], [INSTALLER], 'the installers stay listed')
        self.assertTrue(bad['body'].startswith('> **WITHDRAWN'))
        self.assertTrue(bad['body'].rstrip().endswith('Notes'))
        saved = sorted(p.name for p in Path(self.backups).iterdir())
        self.assertEqual(len(saved), 2)
        self.assertEqual(json.loads((Path(self.backups) / saved[1]).read_text())['version'], '0.4.68')
        # A second run finds it already withdrawn.
        with self.assertRaisesRegex(SystemExit, 'already withdrawn'):
            wr.plan(gh, 'v0.4.68')

    def test_a_failed_upload_or_rename_is_finished_by_running_it_again(self):
        for fail in ('upload', 'rename'):
            gh = world()
            original = getattr(gh, f'{fail}_asset')

            def broken(*a, **k):
                raise SystemExit('gh api failed: HTTP 502')
            setattr(gh, f'{fail}_asset', broken)
            with self.assertRaises(SystemExit):
                run(gh, 'v0.4.68', '--execute', '--confirm', 'v0.4.68', '--backup-dir', self.backups)
            names = [a['name'] for a in next(r for r in gh.rels if r['id'] == 8)['assets']]
            self.assertTrue({'update.json', 'update-withdrawn.json'} & set(names), (fail, names))
            setattr(gh, f'{fail}_asset', original)
            run(gh, 'v0.4.68', '--execute', '--confirm', 'v0.4.68', '--backup-dir', self.backups)
            bad = next(r for r in gh.rels if r['id'] == 8)
            names = [a['name'] for a in bad['assets']]
            self.assertEqual(names.count('update.json'), 1, (fail, names))
            self.assertNotIn('update-withdrawn.json', names)
            m = json.loads(gh.blobs[next(a['id'] for a in bad['assets'] if a['name'] == 'update.json')])
            self.assertEqual((m['withdrawn'], m['rollback_to']), (True, '0.4.64'), fail)
            self.assertTrue(bad['body'].startswith('> **WITHDRAWN'))

    def test_a_rerun_for_another_target_never_leaves_the_release_without_a_manifest(self):
        gh = world()
        orig_rename, orig_upload = gh.rename_asset, gh.upload_asset

        def fail(*a, **k):
            raise SystemExit('gh api failed: HTTP 502')
        gh.rename_asset = fail  # run 1: update.json deleted, rename fails: only the staged one left
        with self.assertRaises(SystemExit):
            run(gh, 'v0.4.68', '--rollback-to', 'v0.4.62', '--execute', '--confirm', 'v0.4.68', '--backup-dir', self.backups)
        gh.rename_asset, gh.upload_asset = orig_rename, fail  # run 2: another target, upload fails
        with self.assertRaises(SystemExit):
            run(gh, 'v0.4.68', '--execute', '--confirm', 'v0.4.68', '--backup-dir', self.backups)
        names = [a['name'] for a in next(r for r in gh.rels if r['id'] == 8)['assets']]
        self.assertTrue({'update.json', 'update-withdrawn.json'} & set(names), names)
        gh.upload_asset = orig_upload  # run 3 finishes
        run(gh, 'v0.4.68', '--execute', '--confirm', 'v0.4.68', '--backup-dir', self.backups)
        bad = next(r for r in gh.rels if r['id'] == 8)
        names = [a['name'] for a in bad['assets']]
        self.assertEqual(sorted(names), ['SHA256SUMS', 'update.json'])
        m = json.loads(gh.blobs[next(a['id'] for a in bad['assets'] if a['name'] == 'update.json')])
        self.assertEqual((m['withdrawn'], m['rollback_to']), (True, '0.4.64'))

    def test_a_rerun_for_another_target_moves_latest_to_it_too(self):
        gh = world()
        orig = gh.rename_asset

        def fail(*a, **k):
            raise SystemExit('gh api failed: HTTP 502')
        gh.rename_asset = fail
        with self.assertRaises(SystemExit):
            run(gh, 'v0.4.68', '--rollback-to', 'v0.4.62', '--execute', '--confirm', 'v0.4.68', '--backup-dir', self.backups)
        self.assertEqual(gh.latest, 'v0.4.62')
        gh.rename_asset = orig
        run(gh, 'v0.4.68', '--execute', '--confirm', 'v0.4.68', '--backup-dir', self.backups)
        self.assertEqual(gh.latest, 'v0.4.64')
        # A newer release that is latest is never moved back.
        self.assertFalse(wr.plan(world(latest='v0.4.70'), 'v0.4.68')['make_rollback_latest'])

    @unittest.skipUnless(shutil.which('node'), 'needs node')
    def test_the_desktop_app_reads_the_new_manifest_as_withdrawn(self):
        gh = world()
        run(gh, 'v0.4.68', '--execute', '--confirm', 'v0.4.68', '--backup-dir', self.backups)
        bad = next(r for r in gh.rels if r['id'] == 8)
        manifest = gh.blobs[next(a['id'] for a in bad['assets'] if a['name'] == 'update.json')]
        js = ("const u = require(process.argv[1]); let d = ''; process.stdin.on('data', c => d += c);"
              "process.stdin.on('end', () => { const r = u.fromManifest(JSON.parse(d));"
              "console.log(JSON.stringify([r.version, r.withdrawn, r.rollbackTo])); });")
        out = subprocess.run(['node', '-e', js, str(ROOT / 'app' / 'updater.js')], input=manifest,
                             capture_output=True, check=True).stdout
        self.assertEqual(json.loads(out), ['0.4.68', True, '0.4.64'])


if __name__ == '__main__':
    unittest.main()
