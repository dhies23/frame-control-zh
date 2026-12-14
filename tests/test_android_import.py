"""Local APK/OBB backups: inspect as a unit, verify the target, and finish setup."""
import sandbox  # noqa: F401
import io
import json
import shutil
import stat
import subprocess
import zipfile
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ui'))
import frame_android_import as backup
import server
from apk_fixtures import apk, manifest
from test_quest import apk_bytes

PKG = 'com.Armature.VR4'
META = {'package': PKG, 'label': PKG, 'version': '', 'version_code': 210,
        'instance': 2800000001, 'shortcut': 123, 'game_id': 456}


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.apk = self.root / 'VR4-Android-Shipping-arm64.apk'
        self.apk.write_bytes(apk({'AndroidManifest.xml': manifest(PKG, 0x7f010000, 0x7f010001, 26)}))
        self.obb = [self.root / f'{kind}.203.{PKG}.obb' for kind in ('main', 'patch')]
        for p in self.obb:
            p.write_bytes(b'game data')

    def test_desktop_apk_finds_matching_siblings_but_browser_requires_selection(self):
        (self.root / 'main.1.org.other.game.obb').write_bytes(b'other game')
        with patch.object(backup.android, 'ssh') as ssh:
            desktop = backup.inspect([str(self.apk)], discover=True)
            browser = backup.inspect([str(self.apk)])
            selected = backup.inspect([str(self.apk), *map(str, self.obb)])
        ssh.assert_not_called()
        self.assertEqual(desktop['obb'], self.obb)
        self.assertEqual(browser['obb'], [])
        self.assertEqual(backup.public(selected)['obb'][0]['name'], self.obb[0].name)
        self.assertEqual(backup.public(selected)['package'], PKG)
        self.assertNotIn(str(self.root), str(backup.public(selected)))

    def test_wrong_data_empty_data_duplicate_names_and_multiple_apks_fail_before_install(self):
        other = self.root / 'main.203.org.other.game.obb'
        other.write_bytes(b'other game')
        with self.assertRaisesRegex(backup.android.FrameError, 'does not belong'):
            backup.inspect([str(self.apk), str(other)])
        self.obb[0].write_bytes(b'')
        with self.assertRaisesRegex(backup.android.FrameError, 'nonempty'):
            backup.inspect([str(self.apk), str(self.obb[0])])
        second = self.root / 'another.apk'
        second.write_bytes(self.apk.read_bytes())
        with self.assertRaisesRegex(backup.android.FrameError, 'one game at a time'):
            backup.inspect([str(self.apk), str(second)])
        self.obb[0].write_bytes(b'data')
        folder = self.root / 'copy'
        folder.mkdir()
        duplicate = folder / self.obb[0].name
        duplicate.write_bytes(b'data')
        with self.assertRaisesRegex(backup.android.FrameError, 'unique names'):
            backup.inspect([str(self.apk), str(self.obb[0]), str(duplicate)])

    def test_supported_split_set_uses_manifest_base_and_existing_merge_path(self):
        base = self.root / 'not-named-base.apk'
        base.write_bytes(apk_bytes(PKG, split_required=True, version_code=210))
        split = self.root / 'arm64.apk'
        split.write_bytes(apk_bytes(PKG, split='config.arm64_v8a', version_code=210,
                                    files={'lib/arm64-v8a/libgame.so': b'game'}))
        plan = backup.inspect([str(split), str(base)])
        self.assertEqual(plan['apk'], base)
        self.assertEqual(plan['splits'], [split])
        self.assertEqual(backup.public(plan)['splits'], ['arm64.apk'])
        with patch.object(backup.quest, '_running', return_value=False), \
                patch.object(backup.android, 'read_meta', return_value=None), \
                patch.object(backup.android, 'headset_free_bytes', return_value=64 * 1024**3), \
                patch.object(backup.android, 'install', return_value=META) as install:
            backup.install(plan)
        self.assertEqual(install.call_args.kwargs['splits'], [str(split)])

    def test_split_mismatch_and_unsupported_resource_fail_before_frame_access(self):
        base = self.root / 'base.apk'
        base.write_bytes(apk_bytes(PKG, split_required=True, version_code=210))
        split = self.root / 'split.apk'
        with patch.object(backup.android, 'ssh') as ssh:
            split.write_bytes(apk_bytes(PKG, split='config.arm64_v8a', version_code=211,
                                        files={'lib/arm64-v8a/libgame.so': b'game'}))
            with self.assertRaisesRegex(backup.android.FrameError, 'version cannot be verified'):
                backup.inspect([str(base), str(split)])
            split.write_bytes(apk_bytes(PKG, split='config.xxhdpi', version_code=210,
                                        files={'res/drawable/icon.png': b'png'}))
            with self.assertRaisesRegex(backup.android.FrameError, 'screen-density or language resources'):
                backup.inspect([str(base), str(split)])
            split.write_bytes(apk_bytes(PKG, split='config.x86_64', version_code=210,
                                        files={'lib/x86_64/libgame.so': b'game'}))
            with self.assertRaisesRegex(backup.android.FrameError, 'another device'):
                backup.inspect([str(base), str(split)])
        ssh.assert_not_called()

    def test_obb_only_repairs_existing_game_and_requests_apk_when_not_installed(self):
        with patch.object(backup.android, 'read_meta', return_value=None):
            with self.assertRaisesRegex(backup.android.FrameError, 'Add its APK'):
                backup.inspect(list(map(str, self.obb)))
        with patch.object(backup.android, 'read_meta', return_value=META):
            plan = backup.inspect(list(map(str, self.obb)))
        self.assertIsNone(plan['apk'])
        self.assertEqual(plan['checked']['version_code'], 210)

    def test_apk_and_both_data_files_install_launch_verify_copy_close_in_order(self):
        plan = backup.inspect([str(self.apk), *map(str, self.obb)])
        order = []
        def added(pkg, checked, files, *args, **kwargs):
            order.append('copy-close')
            self.assertEqual(pkg, PKG)
            self.assertEqual(files, self.obb)
            return {'closed': True, 'message': 'copied', 'app': META, 'needs_game_data': False}
        with patch.object(backup.quest, '_running', side_effect=[False, False, True]), \
                patch.object(backup.android, 'read_meta', return_value=None), \
                patch.object(backup.android, 'headset_free_bytes', return_value=64 * 1024**3), \
                patch.object(backup.android, 'install', side_effect=lambda *a, **k: order.append('install') or META), \
                patch.object(backup.android, 'launch', side_effect=lambda *a: order.append('launch')), \
                patch.object(backup.quest, '_wait_ready', side_effect=lambda *a: order.append('ready')), \
                patch.object(backup.quest, '_check_android_package', side_effect=lambda *a: order.append('verify')), \
                patch.object(backup.quest, 'add_game_data', side_effect=added):
            result = backup.install(plan)
        self.assertEqual(order, ['install', 'launch', 'ready', 'verify', 'copy-close'])
        self.assertIn('2 game-data files', result['message'])
        self.assertIn('Ready to open', result['message'])

    def test_copy_failure_closes_game_and_keeps_retry_instruction(self):
        plan = backup.inspect([str(self.apk), *map(str, self.obb)])
        with patch.object(backup.quest, '_running', side_effect=[False, True]), \
                patch.object(backup.android, 'read_meta', return_value=None), \
                patch.object(backup.android, 'headset_free_bytes', return_value=64 * 1024**3), \
                patch.object(backup.android, 'install', return_value=META), \
                patch.object(backup.quest, '_wait_ready'), patch.object(backup.quest, '_check_android_package'), \
                patch.object(backup.quest, 'add_game_data', side_effect=backup.android.FrameError('transfer failed')), \
                patch.object(backup.quest, '_close', return_value=(True, None)) as close:
            with self.assertRaisesRegex(backup.android.FrameError, 'installed, but.*Import the same backup again'):
                backup.install(plan)
        close.assert_called_once_with(PKG)

    def test_changed_files_are_rejected_before_frame_access(self):
        plan = backup.inspect([str(self.apk), *map(str, self.obb)])
        self.obb[0].write_bytes(b'changed contents')
        with patch.object(backup.android, 'ssh') as ssh:
            with self.assertRaisesRegex(backup.android.FrameError, 'backup changed'):
                backup.install(plan)
        ssh.assert_not_called()

    def test_running_game_and_newer_installed_version_are_not_replaced(self):
        plan = backup.inspect([str(self.apk), *map(str, self.obb)])
        newer = {**META, 'version_code': plan['checked']['version_code'] + 1}
        for running, existing, message in [(True, None, 'Close'), (False, newer, 'newer')]:
            with self.subTest(running=running), \
                    patch.object(backup.quest, '_running', return_value=running), \
                    patch.object(backup.android, 'read_meta', return_value=existing), \
                    patch.object(backup.android, 'install') as install:
                with self.assertRaisesRegex(backup.android.FrameError, message):
                    backup.install(plan)
                install.assert_not_called()

    def test_apk_without_data_installs_without_launching(self):
        plan = backup.inspect([str(self.apk)])
        with patch.object(backup.quest, '_running', return_value=False), \
                patch.object(backup.android, 'read_meta', return_value=None), \
                patch.object(backup.android, 'headset_free_bytes', return_value=64 * 1024**3), \
                patch.object(backup.android, 'install', return_value=META), \
                patch.object(backup.android, 'launch') as launch:
            result = backup.install(plan)
        launch.assert_not_called()
        self.assertFalse(result['needs_game_data'])

    def test_path_rejects_control_characters(self):
        for bad in ('game\x00.apk', 'sub/line\nbreak.obb', 'tab\tname.apk', 'del\x7fname.apk'):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(backup.android.FrameError, 'unsafe path'):
                    backup._path(bad)

    def test_check_standalone_wraps_deflate_and_runtime_errors(self):
        import zlib
        for exc in (zlib.error('bad deflate'), RuntimeError('encrypted'), EOFError('short'),
                    UnicodeError('bad text')):
            with self.subTest(exc=type(exc).__name__), \
                    patch.object(backup.frame_apk, '_read', side_effect=exc):
                with self.assertRaisesRegex(backup.android.FrameError, 'Could not read APK manifest'):
                    backup._check_standalone(self.apk)

    def test_inspect_guards_invalid_path_entries_and_unreadable_directories(self):
        for bad in ([None], [123], [''], ['   ']):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(backup.android.FrameError, 'Choose'):
                    backup.inspect(bad)
        folder = self.root / 'unreadable'
        folder.mkdir()
        with patch.object(Path, 'iterdir', side_effect=PermissionError('denied')):
            with self.assertRaisesRegex(backup.android.FrameError, 'Could not read'):
                backup.inspect([str(folder)])
            with self.assertRaisesRegex(backup.android.FrameError, 'Could not read'):
                backup.inspect([str(self.apk)], discover=True)

    def test_public_uses_cached_signature_size_after_file_removed(self):
        plan = backup.inspect([str(self.apk), str(self.obb[0])])
        expected_size = self.obb[0].stat().st_size
        self.obb[0].unlink()
        view = backup.public(plan)
        self.assertEqual(view['obb'], [{'name': self.obb[0].name, 'size': expected_size}])

    def test_install_handles_vanished_file_between_is_file_and_stat(self):
        plan = backup.inspect([str(self.apk), str(self.obb[0])])
        with patch.object(Path, 'is_file', return_value=True), \
                patch.object(Path, 'stat', side_effect=FileNotFoundError('gone')), \
                patch.object(backup.android, 'ssh') as ssh:
            with self.assertRaisesRegex(backup.android.FrameError, 'backup changed'):
                backup.install(plan)
        ssh.assert_not_called()

    def test_inspect_wraps_nul_byte_and_unpack_wraps_non_path(self):
        with self.assertRaisesRegex(backup.android.FrameError, 'Could not read'):
            backup.inspect(['bad\x00path.apk'])
        with self.assertRaisesRegex(backup.android.FrameError, 'Could not read Android bundle'):
            backup.unpack_bundle(None, self.root)

    def test_obb_only_fallback_label_and_ctrl_c_closes_launched_game(self):
        with patch.object(backup.android, 'read_meta',
                          return_value={'package': PKG, 'version_code': 210, 'instance': 2800000001}):
            plan = backup.inspect(list(map(str, self.obb)))
        self.assertEqual(plan['checked']['label'], PKG)
        full = backup.inspect([str(self.apk), *map(str, self.obb)])
        with patch.object(backup.quest, '_running', side_effect=[False, False, True]), \
                patch.object(backup.android, 'read_meta', return_value=None), \
                patch.object(backup.android, 'headset_free_bytes', return_value=64 * 1024**3), \
                patch.object(backup.android, 'install', return_value=META), \
                patch.object(backup.android, 'launch'), \
                patch.object(backup.quest, '_wait_ready', side_effect=KeyboardInterrupt), \
                patch.object(backup.quest, '_close', return_value=(True, None)) as close:
            with self.assertRaises(KeyboardInterrupt):
                backup.install(full)
        close.assert_called_once_with(PKG)


class StagingTests(unittest.TestCase):
    setUp = BackupTests.setUp
    def tearDown(self):
        for entry in server._android_backups.values():
            server._discard_android_backup(entry)
        server._android_backups.clear()

    def test_uploaded_batch_is_inspected_together_and_cancel_removes_all_uploads(self):
        token = server.android_backup({'action': 'begin'})['token']
        for path in [self.apk, *self.obb]:
            class Request:
                headers = {'X-Filename': path.name, 'X-Mode': 'android-backup',
                           'X-Android-Backup': token, 'Content-Length': str(path.stat().st_size)}
                rfile = io.BytesIO(path.read_bytes())
            server.Handler.upload(Request())
        read = server.android_backup({'action': 'inspect', 'token': token})
        self.assertEqual(len(read['plan']['obb']), 2)
        folders = list(server._android_backups[token]['dirs'])
        server.android_backup({'action': 'discard', 'token': token})
        self.assertTrue(all(not Path(p).exists() for p in folders))
        self.assertTrue(self.apk.exists())

    def test_headset_change_refuses_import_and_pc_folder_is_left_to_title_importer(self):
        class Link:
            device = 'a'
            def active_device(self):
                return {'id': self.device}
        link = Link()
        with patch.object(server, 'LINK', link):
            read = server.android_backup({'action': 'inspect', 'paths': [str(self.apk)]})
            link.device = 'b'
            with self.assertRaisesRegex(server.Failure, 'headset changed'):
                server.android_backup({'action': 'install', 'token': read['token']})
        pc = self.root / 'pc'
        pc.mkdir()
        (pc / 'game.exe').write_bytes(b'program')
        self.assertEqual(server.android_backup({'action': 'inspect', 'paths': [str(pc)], 'probe': True}),
                         {'android': False})


class BundleTests(unittest.TestCase):
    setUp = BackupTests.setUp
    tearDown = StagingTests.tearDown
    def bundle(self, entries=None, suffix='.xapk'):
        path = self.root / ('backup' + suffix)
        path.write_bytes(apk(entries if entries is not None else {
            'backup/game.apk': self.apk.read_bytes(),
            f'backup/Android/obb/{PKG}/{self.obb[0].name}': b'game data',
            'backup/manifest.json': b'{"package_name":"untrusted.metadata"}',
        }))
        return path

    def test_all_explicit_extensions_use_current_preview_and_cancel_cleanup(self):
        for suffix in ('.xapk', '.apks', '.apkm'):
            with self.subTest(suffix=suffix):
                source = self.bundle(suffix=suffix)
                with patch.object(backup.android, 'ssh') as ssh:
                    read = server.android_backup({'action': 'inspect', 'paths': [str(source)]})
                ssh.assert_not_called()
                self.assertEqual(read['plan']['package'], PKG)
                self.assertEqual(read['plan']['obb'][0]['name'], self.obb[0].name)
                folders = list(server._android_backups[read['token']]['dirs'])
                server.android_backup({'action': 'discard', 'token': read['token']})
                self.assertTrue(all(not Path(p).exists() for p in folders))
                self.assertTrue(source.exists())

    def test_bundle_with_supported_split_uses_same_preview_and_cleanup(self):
        source = self.bundle({
            'base.apk': apk_bytes(PKG, split_required=True, version_code=210),
            'config.arm64.apk': apk_bytes(PKG, split='config.arm64_v8a', version_code=210,
                                          files={'lib/arm64-v8a/libgame.so': b'game'}),
        }, suffix='.apks')
        with patch.object(backup.android, 'ssh') as ssh:
            read = server.android_backup({'action': 'inspect', 'paths': [str(source)]})
        ssh.assert_not_called()
        self.assertEqual(read['plan']['apk'], 'base.apk')
        self.assertEqual(read['plan']['splits'], ['config.arm64.apk'])
        folders = list(server._android_backups[read['token']]['dirs'])
        server.android_backup({'action': 'discard', 'token': read['token']})
        self.assertTrue(all(not Path(p).exists() for p in folders))

    def test_browser_upload_bundle_is_staged_and_removed_with_extraction(self):
        source = self.bundle()
        token = server.android_backup({'action': 'begin'})['token']
        class Request:
            headers = {'X-Filename': source.name, 'X-Mode': 'android-backup',
                       'X-Android-Backup': token, 'Content-Length': str(source.stat().st_size)}
            rfile = io.BytesIO(source.read_bytes())
        server.Handler.upload(Request())
        read = server.android_backup({'action': 'inspect', 'token': token})
        self.assertEqual(read['plan']['package'], PKG)
        self.assertEqual(len(server._android_backups[token]['dirs']), 2)
        folders = list(server._android_backups[token]['dirs'])
        server.android_backup({'action': 'discard', 'token': token})
        self.assertTrue(all(not Path(p).exists() for p in folders))

    def test_reject_layouts_before_any_headset_access_and_cleanup_failed_stage(self):
        cases = [
            ({'base.apk': self.apk.read_bytes(), 'split.apk': self.apk.read_bytes()}, 'exactly one base'),
            ({'base.apk': self.apk.read_bytes(), f'Android/data/{PKG}/save': b'private'}, 'restore'),
            ({'base.apk': self.apk.read_bytes(), 'main.1.org.other.game.obb': b'wrong'}, 'does not belong'),
            ({'base.apk': self.apk.read_bytes(), '../outside.obb': b'bad'}, 'unsafe'),
            ({'base.apk': self.apk.read_bytes(), '/outside.obb': b'bad'}, 'unsafe'),
            ({'base.apk': self.apk.read_bytes(), 'CON.apk': b'bad'}, 'unsafe'),
            ({'base.apk': self.apk.read_bytes(), 'other.exe': b'bad'}, 'Unsupported'),
            ({'base.apk': self.apk.read_bytes(), 'BASE.apk': b'bad'}, 'duplicate'),
            ({'manifest.json': b'{}'}, 'base APK'),
        ]
        for entries, message in cases:
            with self.subTest(message=message), patch.object(backup.android, 'ssh') as ssh:
                source = self.bundle(entries)
                with self.assertRaisesRegex(server.Failure, message):
                    server.android_backup({'action': 'inspect', 'paths': [str(source)]})
                self.assertFalse(server._android_backups)
                ssh.assert_not_called()
                self.assertTrue(source.exists())

    def test_links_limits_bad_zip_and_mixed_selection_are_refused(self):
        source = self.bundle({'base.apk': self.apk.read_bytes()})
        link = zipfile.ZipInfo('link.apk')
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        with zipfile.ZipFile(source, 'a') as archive:
            archive.writestr(link, 'somewhere')
        destination = self.root / 'extract'
        destination.mkdir()
        with self.assertRaisesRegex(backup.android.FrameError, 'links'):
            backup.unpack_bundle(source, destination)
        self.assertEqual(list(destination.iterdir()), [])
        source = self.bundle()
        for limit, value, message in [('MAX_FILES', 1, 'too many'), ('MAX_BYTES', 1, 'size limit')]:
            with patch.object(backup, limit, value):
                with self.assertRaisesRegex(backup.android.FrameError, message):
                    backup.unpack_bundle(source, destination)
        with patch.object(backup.shutil, 'disk_usage', return_value=type('Disk', (), {'free': 0})()):
            with self.assertRaisesRegex(backup.android.FrameError, 'staging space'):
                backup.unpack_bundle(source, destination)
        with self.assertRaisesRegex(server.Failure, 'one complete'):
            server.android_backup({'action': 'inspect', 'paths': [str(source), str(self.apk)]})
        source.write_bytes(b'not a zip')
        with self.assertRaisesRegex(server.Failure, 'Could not read'):
            server.android_backup({'action': 'inspect', 'paths': [str(source)]})
        self.assertFalse(server._android_backups)

    def test_manifest_split_and_required_split_are_refused(self):
        from test_quest import axml
        for attrs in ({'split': 'config.arm64'}, {'split_required': True},
                      {'split_required': True, 'resmap': True}):
            data = axml(PKG, **attrs)
            if attrs.get('resmap'):
                # Strip the attribute name, retaining the Android resource ID.
                data = data.replace('isSplitRequired'.encode('utf-16-le'),
                                    ('x' * len('isSplitRequired')).encode('utf-16-le'))
            self.apk.write_bytes(apk({'AndroidManifest.xml': data}))
            with self.subTest(attrs=attrs):
                message = 'exactly one base' if attrs.get('split') else 'needs split APKs'
                with self.assertRaisesRegex(backup.android.FrameError, message):
                    backup.inspect([str(self.apk)])

    def test_bundle_install_uses_existing_queue_and_cleans_after_failure(self):
        source = self.bundle()
        read = server.android_backup({'action': 'inspect', 'paths': [str(source)]})
        entry = server._android_backups[read['token']]
        folders = list(entry['dirs'])
        def job(label, work, **kwargs):
            return work(lambda *args: None)
        with patch.object(server, 'ensure_master'), patch.object(server, 'start_job', side_effect=job), \
                patch.object(backup, 'install', side_effect=backup.android.FrameError('fixture install failure')) as install:
            with self.assertRaisesRegex(backup.android.FrameError, 'fixture install failure'):
                server.android_backup({'action': 'install', 'token': read['token']})
        install.assert_called_once_with(entry['plan'], 'auto', unittest.mock.ANY)
        self.assertFalse(server._android_backups)
        self.assertTrue(all(not Path(p).exists() for p in folders))
        self.assertTrue(source.exists())

    @unittest.skipUnless(shutil.which('node'), 'needs node')
    def test_actual_send_handler_routes_bundle_to_importer_and_pc_zip_to_titles(self):
        page = (Path(__file__).resolve().parents[1] / 'ui/index.html').read_text(encoding='utf-8')
        function = page[page.index('async function sendFilesOne('):page.index('$("androidBackupChoose").onclick')]
        script = r"""
const calls = [];
global.window = {connDevice:'fixture'};
global.$ = () => ({});
global.refresh = () => {};
global.toast = msg => {throw new Error(msg)};
global.TITLE_EXT = /\.(zip|exe)$/i;
global.importAndroidFiles = async files => calls.push(['android', files.map(f => f.name)]);
global.sideload = async file => calls.push(['title', file.name]);
global.act = () => {throw new Error('unexpected copy')};
(async () => {
  for (const name of ['game.xapk', 'game.apks', 'game.apkm', 'pc.zip']) {
    await sendFilesOne([{name, size:123}], new Set(), 'fixture');
  }
  await sendFilesOne([{name:'base.apk',size:123},{name:'split.apk',size:123}], new Set(), 'fixture');
  process.stdout.write(JSON.stringify(calls));
})().catch(e => {console.error(e); process.exitCode = 1});
"""
        result = subprocess.run(['node', '-e', function + script], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout), [
            ['android', ['game.xapk']], ['android', ['game.apks']],
            ['android', ['game.apkm']], ['title', 'pc.zip'],
            ['android', ['base.apk', 'split.apk']]])


def _manifest_reqs(package=PKG, *, min_sdk=26, version_code=210, split=None,
                   is_feature_split=False, split_required=False, required_split_types=None,
                   features=(), libraries=(), strip_resmap_names=False):
    """Build a binary AndroidManifest.xml with uses-feature, uses-library and split attributes."""
    import struct
    from apk_fixtures import pool
    import frame_apk

    resmap_defs = [
        ('name', 0x01010003),
        ('required', 0x0101028e),
        ('minSdkVersion', 0x0101020c),
        ('versionCode', 0x0101021b),
        ('label', 0x01010001),
        ('isFeatureSplit', 0x0101055b),
        ('isSplitRequired', 0x01010591),
        ('requiredSplitTypes', 0x0101064e),
    ]
    strings = [f'x{i}' if strip_resmap_names else k for i, (k, _) in enumerate(resmap_defs)]
    key_index = {k: i for i, (k, _) in enumerate(resmap_defs)}

    def idx(s):
        if s not in strings:
            strings.append(s)
        return strings.index(s)

    def attr_idx(k):
        return key_index[k] if k in key_index else idx(k)

    none = 0xffffffff

    def start(tag, attrs):
        body = struct.pack('<IIHHHHHH', none, idx(tag), 20, 20, len(attrs), 0, 0, 0)
        for name, dtype, value in attrs:
            raw = idx(value) if dtype == frame_apk.T_STRING else none
            data = idx(value) if dtype == frame_apk.T_STRING else value
            body += struct.pack('<IIIHBBI', none, attr_idx(name), raw, 8, 0, dtype, data)
        return struct.pack('<HHIII', 0x0102, 16, 16 + len(body), 1, none) + body

    def end(tag):
        return struct.pack('<HHIIIII', 0x0103, 16, 24, 1, none, none, idx(tag))

    mattrs = [('package', frame_apk.T_STRING, package), ('versionCode', frame_apk.T_INT_DEC, version_code)]
    if split:
        mattrs.append(('split', frame_apk.T_STRING, split))
    if is_feature_split:
        mattrs.append(('isFeatureSplit', frame_apk.T_INT_BOOL, 0xffffffff))
    if required_split_types:
        mattrs.append(('requiredSplitTypes', frame_apk.T_STRING, required_split_types))
    aattrs = [('label', frame_apk.T_STRING, 'Test VR App')]
    if split_required:
        aattrs.append(('isSplitRequired', frame_apk.T_INT_BOOL, 0xffffffff))

    body_chunks = start('manifest', mattrs)
    body_chunks += start('uses-sdk', [('minSdkVersion', frame_apk.T_INT_DEC, min_sdk)]) + end('uses-sdk')
    for fname, req in features:
        fattrs = [('name', frame_apk.T_STRING, fname)]
        if req is not None:
            fattrs.append(('required', frame_apk.T_INT_BOOL, 0xffffffff if req else 0))
        body_chunks += start('uses-feature', fattrs) + end('uses-feature')
    body_chunks += start('application', aattrs)
    for lname, req in libraries:
        lattrs = [('name', frame_apk.T_STRING, lname)]
        if req is not None:
            lattrs.append(('required', frame_apk.T_INT_BOOL, 0xffffffff if req else 0))
        body_chunks += start('uses-library', lattrs) + end('uses-library')
    body_chunks += end('application') + end('manifest')

    resmap_ids = [rid for _, rid in resmap_defs]
    resmap_chunk = (struct.pack('<HHI', 0x0180, 8, 8 + 4 * len(resmap_ids))
                    + struct.pack(f'<{len(resmap_ids)}I', *resmap_ids))
    chunks = pool(strings) + resmap_chunk + body_chunks
    return struct.pack('<HHI', 3, 8, 8 + len(chunks)) + chunks


class PreflightDiagnosticsTests(unittest.TestCase):
    setUp = BackupTests.setUp
    tearDown = StagingTests.tearDown

    def test_missing_base_apk_and_aab_give_actionable_diagnostics(self):
        split = self.root / 'config.arm64_v8a.apk'
        split.write_bytes(apk_bytes(PKG, split='config.arm64_v8a', version_code=210,
                                    files={'lib/arm64-v8a/libgame.so': b'arm64'}))
        with patch.object(backup.android, 'ssh') as ssh:
            with self.assertRaisesRegex(backup.android.FrameError, 'Missing base APK.*exactly one base'):
                backup.inspect([str(split)])
            # Direct install of lone split APK also refuses with missing-base guidance.
            with patch.object(backup.android, 'install_hooks', []):
                with self.assertRaisesRegex(backup.android.FrameError, 'split APK missing its base APK'):
                    backup.android.install(str(split))
            # Split-only .apkm / .zip bundle refuses before headset access.
            bundle = self.root / 'only-splits.apkm'
            bundle.write_bytes(apk({'config.arm64_v8a.apk': split.read_bytes()}))
            with self.assertRaisesRegex(server.Failure, 'Missing base APK'):
                server.android_backup({'action': 'inspect', 'paths': [str(bundle)]})
            # Android App Bundle (.aab) gives clear publishing-archive guidance.
            aab = self.root / 'game.aab'
            aab.write_bytes(b'PK\x03\x04aab')
            with self.assertRaisesRegex(backup.android.FrameError, r'Android App Bundle \(\.aab\)'):
                backup.inspect([str(aab)])
        ssh.assert_not_called()

    def test_abi_mismatch_across_standalone_and_split_bundles_fails_fast(self):
        with patch.object(backup.android, 'ssh') as ssh:
            # Standalone x86/armeabi-only APKs
            for abi in ('x86', 'x86_64', 'armeabi-v7a'):
                with self.subTest(standalone_abi=abi):
                    bad = self.root / f'{abi}.apk'
                    bad.write_bytes(apk_bytes(PKG, version_code=210, files={f'lib/{abi}/libgame.so': b'native'}))
                    with self.assertRaisesRegex(backup.android.FrameError,
                                                f'no arm64-v8a build \\({abi}\\).*arm64-v8a') as ctx:
                        backup.inspect([str(bad)])
                    self.assertEqual(ctx.exception.apk['package'], PKG)
            # Base without native libs + x86_64 split (no arm64-v8a anywhere)
            base = self.root / 'base.apk'
            base.write_bytes(apk_bytes(PKG, split_required=True, version_code=210))
            x86_split = self.root / 'config.x86_64.apk'
            x86_split.write_bytes(apk_bytes(PKG, split='config.x86_64', version_code=210,
                                            files={'lib/x86_64/libgame.so': b'x86'}))
            with self.assertRaisesRegex(backup.android.FrameError,
                                        r'another device \(x86_64\).*no arm64-v8a build.*arm64-v8a') as ctx:
                backup.inspect([str(base), str(x86_split)])
            self.assertEqual(ctx.exception.apk['package'], PKG)
            # Base with armeabi-v7a only + asset split -> combined ABIs still lack arm64-v8a
            base_32 = self.root / 'base32.apk'
            base_32.write_bytes(apk_bytes(PKG, split_required=True, version_code=210,
                                          files={'lib/armeabi-v7a/libgame.so': b'32bit'}))
            asset_split = self.root / 'assets.apk'
            asset_split.write_bytes(apk_bytes(PKG, split='install_time_assets', version_code=210,
                                              files={'assets/level.pak': b'data'}))
            with self.assertRaisesRegex(backup.android.FrameError, r'no arm64-v8a build \(armeabi-v7a\)'):
                backup.inspect([str(base_32), str(asset_split)])
            # Direct android.install(base, splits=[x86_split]) rejects before merge_splits/repack.
            with patch.object(backup.android, 'install_hooks', []), \
                    patch.object(backup.android, 'merge_splits') as merge:
                with self.assertRaisesRegex(backup.android.FrameError, r'no arm64-v8a build \(x86_64\)'):
                    backup.android.install(str(base), splits=[str(x86_split)])
                merge.assert_not_called()
        ssh.assert_not_called()

    def test_unsupported_features_libraries_and_required_split_types(self):
        with patch.object(backup.android, 'ssh') as ssh:
            # Required Wear OS / telephony / NFC features are blocked (even with stripped resmap names).
            for feat, desc in (('android.hardware.type.watch', 'Wear OS'),
                               ('android.hardware.telephony', 'cellular telephony'),
                               ('android.hardware.nfc', 'NFC')):
                for strip in (False, True):
                    with self.subTest(feature=feat, strip=strip):
                        p = self.root / 'feat.apk'
                        p.write_bytes(apk({'AndroidManifest.xml': _manifest_reqs(
                            features=[(feat, None)], strip_resmap_names=strip)}))
                        with self.assertRaisesRegex(backup.android.FrameError, desc):
                            backup.inspect([str(p)])
            # Optional features (required=false) and VR features are allowed.
            ok_apk = self.root / 'ok-features.apk'
            ok_apk.write_bytes(apk({'AndroidManifest.xml': _manifest_reqs(
                features=[('android.hardware.telephony', False),
                          ('android.hardware.vr.headtracking', True)],
                libraries=[('com.google.android.maps', False)],
                strip_resmap_names=True)}))
            plan = backup.inspect([str(ok_apk)])
            self.assertEqual(plan['checked']['package'], PKG)
            # Required vendor shared library missing from Lepton is blocked.
            lib_apk = self.root / 'maps-lib.apk'
            lib_apk.write_bytes(apk({'AndroidManifest.xml': _manifest_reqs(
                libraries=[('com.google.android.maps', True)], strip_resmap_names=True)}))
            with self.assertRaisesRegex(backup.android.FrameError, 'INSTALL_FAILED_MISSING_SHARED_LIBRARY'):
                backup.inspect([str(lib_apk)])
            # requiredSplitTypes on base APK without splits is refused with split guidance.
            req_split = self.root / 'req-split.apk'
            req_split.write_bytes(apk({'AndroidManifest.xml': _manifest_reqs(
                required_split_types='abi,density', strip_resmap_names=True)}))
            with self.assertRaisesRegex(backup.android.FrameError, 'needs split APKs'):
                backup.inspect([str(req_split)])
            with self.assertRaisesRegex(backup.android.FrameError, r'requires split APKs \(abi, density\)'):
                backup.android.check_installable(backup.android.apk_info(str(req_split)))
            # Feature split with stripped resmap ID is still refused with actionable guidance.
            feat_split = self.root / 'feature.apk'
            feat_split.write_bytes(apk({'AndroidManifest.xml': _manifest_reqs(
                split='feature_multiplayer', is_feature_split=True, strip_resmap_names=True),
                'lib/arm64-v8a/libmp.so': b'so'}))
            base = self.root / 'base.apk'
            base.write_bytes(apk_bytes(PKG, split_required=True, version_code=210))
            with self.assertRaisesRegex(backup.android.FrameError, 'feature split.*standalone or universal arm64-v8a'):
                backup.inspect([str(base), str(feat_split)])
        ssh.assert_not_called()

    def test_obb_malformed_names_folder_mismatches_and_nested_obb_folder_discovery(self):
        with patch.object(backup.android, 'ssh') as ssh:
            # Malformed OBB name alongside APK and standalone.
            bad_obb = self.root / 're4_game_data.obb'
            bad_obb.write_bytes(b'data')
            with self.assertRaisesRegex(backup.android.FrameError,
                                        r'Malformed OBB filename.*main\.<version>\.<package>\.obb'):
                backup.inspect([str(self.apk), str(bad_obb)])
            with self.assertRaisesRegex(backup.android.FrameError,
                                        r'Malformed OBB filename.*main\.<version>\.<package>\.obb'):
                backup.inspect([str(bad_obb)])
            # Package mismatch names both OBB package and APK package.
            other_obb = self.root / 'main.203.org.other.game.obb'
            other_obb.write_bytes(b'other')
            with self.assertRaisesRegex(backup.android.FrameError,
                                        f'for package org\\.other\\.game.*does not belong.*{PKG}'):
                backup.inspect([str(self.apk), str(other_obb)])
            # Folder layout: folder containing APK + Android/obb/<pkg>/main.<ver>.<pkg>.obb
            folder = self.root / 're4-backup'
            obb_dir = folder / 'Android' / 'obb' / PKG
            obb_dir.mkdir(parents=True)
            folder_apk = folder / 'game.apk'
            folder_apk.write_bytes(self.apk.read_bytes())
            nested_obb = obb_dir / f'main.203.{PKG}.obb'
            nested_obb.write_bytes(b'nested obb payload')
            plan = backup.inspect([str(folder)])
            self.assertEqual(plan['obb'], [nested_obb])
            # Desktop single-APK drop auto-discovers nested Android/obb/<pkg>/*.obb
            discovered = backup.inspect([str(folder_apk)], discover=True)
            self.assertEqual(discovered['obb'], [nested_obb])
            # Probe recognizes folder with nested OBBs as Android backup.
            probed = server.android_backup({'action': 'inspect', 'paths': [str(folder)], 'probe': True})
            self.assertTrue(probed['android'])
            self.assertEqual(len(probed['plan']['obb']), 1)
            server.android_backup({'action': 'discard', 'token': probed['token']})
            # OBB placed under wrong Android/obb/<wrong_pkg>/ folder is refused cleanly.
            wrong_folder = self.root / 'wrong-obb-folder'
            bad_dir = wrong_folder / 'Android' / 'obb' / 'org.wrong.pkg'
            bad_dir.mkdir(parents=True)
            (wrong_folder / 'game.apk').write_bytes(self.apk.read_bytes())
            (bad_dir / f'main.203.{PKG}.obb').write_bytes(b'misplaced')
            with self.assertRaisesRegex(backup.android.FrameError,
                                        f'inside folder org\\.wrong\\.pkg/.*does not match its package {PKG}'):
                backup.inspect([str(wrong_folder)])
            # Dotted user directory names (e.g. RE4.v2/) beside APK must NOT trigger a false folder mismatch.
            dotted = self.root / 'RE4.v2'
            dotted.mkdir()
            dotted_apk = dotted / 'game.apk'
            dotted_apk.write_bytes(self.apk.read_bytes())
            dotted_obb = dotted / f'main.203.{PKG}.obb'
            dotted_obb.write_bytes(b'ok in dotted folder')
            self.assertEqual(backup.inspect([str(dotted_apk), str(dotted_obb)])['obb'], [dotted_obb])
            self.assertEqual(backup.inspect([str(dotted)])['obb'], [dotted_obb])
            # Newer OBB version code than APK warns instead of silently failing at runtime.
            newer_obb = self.root / f'main.999.{PKG}.obb'
            newer_obb.write_bytes(b'newer obb')
            warned = backup.inspect([str(self.apk), str(newer_obb)])
            self.assertTrue(any('version code 999' in w and 'newer than' in w for w in warned['checked']['warnings']))
        ssh.assert_not_called()

    def test_zip_android_bundle_supported_while_pc_zip_stays_non_android(self):
        android_zip = self.root / 're4-bundle.zip'
        android_zip.write_bytes(apk({
            'base.apk': apk_bytes(PKG, split_required=True, version_code=210),
            'config.arm64.apk': apk_bytes(PKG, split='config.arm64_v8a', version_code=210,
                                          files={'lib/arm64-v8a/libgame.so': b'arm64'}),
            f'Android/obb/{PKG}/main.203.{PKG}.obb': b'obb bytes',
        }))
        pc_zip = self.root / 'pc-game.zip'
        pc_zip.write_bytes(apk({'game/Game.exe': b'MZ', 'game/data.pak': b'assets'}))
        with patch.object(backup.android, 'ssh') as ssh:
            self.assertTrue(backup.is_android_zip(android_zip))
            self.assertFalse(backup.is_android_zip(pc_zip))
            self.assertEqual(
                server.android_backup({'action': 'inspect', 'paths': [str(pc_zip)], 'probe': True}),
                {'android': False},
            )
            with self.assertRaisesRegex(server.Failure, 'not an Android APK/OBB bundle'):
                server.android_backup({'action': 'inspect', 'paths': [str(pc_zip)]})
            read = server.android_backup({'action': 'inspect', 'paths': [str(android_zip)]})
            self.assertEqual(read['plan']['package'], PKG)
            self.assertEqual(read['plan']['splits'], ['config.arm64.apk'])
            self.assertEqual(read['plan']['obb'][0]['name'], f'main.203.{PKG}.obb')
            self.assertGreater(read['plan']['required_bytes'], 0)
            folders = list(server._android_backups[read['token']]['dirs'])
            server.android_backup({'action': 'discard', 'token': read['token']})
            self.assertTrue(all(not Path(p).exists() for p in folders))
            # Malformed OBB inside a .zip bundle is rejected before extraction/headset access.
            bad_zip = self.root / 'bad-obb.zip'
            bad_zip.write_bytes(apk({
                'base.apk': self.apk.read_bytes(),
                f'Android/obb/{PKG}/wrong_name.obb': b'bad',
            }))
            with self.assertRaisesRegex(server.Failure, 'Malformed OBB filename'):
                server.android_backup({'action': 'inspect', 'paths': [str(bad_zip)]})
            # Browser upload of a .zip Android bundle is accepted, inspected and cleaned up.
            token = server.android_backup({'action': 'begin'})['token']
            class Request:
                headers = {'X-Filename': android_zip.name, 'X-Mode': 'android-backup',
                           'X-Android-Backup': token, 'Content-Length': str(android_zip.stat().st_size)}
                rfile = io.BytesIO(android_zip.read_bytes())
            server.Handler.upload(Request())
            uploaded = server.android_backup({'action': 'inspect', 'token': token})
            self.assertEqual(uploaded['plan']['package'], PKG)
            up_dirs = list(server._android_backups[token]['dirs'])
            server.android_backup({'action': 'discard', 'token': token})
            self.assertTrue(all(not Path(p).exists() for p in up_dirs))
        ssh.assert_not_called()

    def test_headset_free_space_preflight_blocks_insufficient_and_allows_sufficient_space(self):
        import frame_android_data
        import frame_telemetry

        # 1. df -Pk parsing in headset_free_bytes
        with patch.object(backup.android, 'ssh', return_value='1048576\n') as ssh:
            self.assertEqual(backup.android.headset_free_bytes(), 1048576 * 1024)
            self.assertIn('df -Pk', ssh.call_args.args[0])
        with patch.object(backup.android, 'ssh', return_value='0\n'):
            self.assertEqual(backup.android.headset_free_bytes(), 0)
        with patch.object(backup.android, 'ssh', return_value='/home/steamos\n'):
            self.assertIsNone(backup.android.headset_free_bytes())

        # 2. Headroom bounds: 256 MiB min, 15% ratio, 2 GiB max
        self.assertEqual(backup.android.headset_space_headroom(10 * 1024**2), 256 * 1024**2)
        self.assertEqual(backup.android.headset_space_headroom(4 * 1024**3), int(4 * 1024**3 * 0.15))
        self.assertEqual(backup.android.headset_space_headroom(20 * 1024**3), 2 * 1024**3)

        # 3. Exact boundary test for check_headset_space + telemetry categorization
        apk_sz, obb_sz = 1 * 1024**3, 3 * 1024**3
        needed = backup.android.headset_space_required(apk_bytes=apk_sz, obb_bytes=obb_sz)
        with self.assertRaises(backup.android.FrameError) as ctx:
            backup.android.check_headset_space(apk_bytes=apk_sz, obb_bytes=obb_sz,
                                               label='Resident Evil 4', free_bytes=needed - 1)
        msg = str(ctx.exception)
        self.assertIn('Not enough free space on the Frame', msg)
        self.assertIn('Resident Evil 4', msg)
        self.assertIn('headroom', msg)
        self.assertIn('Free up at least', msg)
        self.assertEqual(frame_telemetry.categorize(msg), ('frame_disk_full', None))
        ok = backup.android.check_headset_space(apk_bytes=apk_sz, obb_bytes=obb_sz,
                                                label='Resident Evil 4', free_bytes=needed)
        self.assertEqual(ok['required'], needed)
        self.assertEqual(ok['available'], needed)

        # 4. backup.install fails fast before android.install / launch / OBB copy when Frame is low on space
        plan = backup.inspect([str(self.apk), *map(str, self.obb)])
        needed_plan = plan['space']['required_bytes']
        with patch.object(backup.quest, '_running', return_value=False), \
                patch.object(backup.android, 'read_meta', return_value=None), \
                patch.object(backup.android, 'headset_free_bytes', return_value=needed_plan - 1), \
                patch.object(backup.android, 'install') as install_apk, \
                patch.object(backup.android, 'launch') as launch_app, \
                patch.object(backup.quest, 'add_game_data') as add_data:
            with self.assertRaisesRegex(backup.android.FrameError, 'Not enough free space on the Frame'):
                backup.install(plan)
        install_apk.assert_not_called()
        launch_app.assert_not_called()
        add_data.assert_not_called()

        # 5. OBB-only backup.install fails fast before launching or copying when Frame lacks space
        with patch.object(backup.android, 'read_meta', return_value=META):
            obb_plan = backup.inspect(list(map(str, self.obb)))
        with patch.object(backup.android, '_meta_or_fail', return_value=META), \
                patch.object(backup.android, 'headset_free_bytes', return_value=1024), \
                patch.object(backup.android, 'launch') as launch_app, \
                patch.object(backup.quest, 'add_game_data') as add_data:
            with self.assertRaisesRegex(backup.android.FrameError, 'Not enough free space on the Frame'):
                backup.install(obb_plan)
        launch_app.assert_not_called()
        add_data.assert_not_called()

        # 6. Direct android._install fails fast before artwork prep or _copy when Frame lacks space
        info = backup.android.apk_info(str(self.apk))
        with patch.object(backup.android, 'ssh', side_effect=['', '1\n']), \
                patch.object(backup.android.frame_artwork, 'prepare') as prep_art, \
                patch.object(backup.android, '_copy') as copy_file:
            with self.assertRaisesRegex(backup.android.FrameError, 'Not enough free space on the Frame'):
                backup.android._install(str(self.apk), info, PKG, True, None, 'test')
        prep_art.assert_not_called()
        copy_file.assert_not_called()

        # 7. Direct frame_android_data.install_obb fails fast before streaming when Frame lacks space
        with patch.object(backup.android, '_meta_or_fail', return_value=META), \
                patch.object(backup.android, 'ssh', side_effect=[f'lepton-steamlaunch-{META["instance"]}\n', '1\n']), \
                patch.object(frame_android_data, '_stream') as stream:
            with self.assertRaisesRegex(backup.android.FrameError, 'Not enough free space on the Frame'):
                frame_android_data.install_obb(PKG, [self.obb[0]])
        stream.assert_not_called()

        # 8. Mid-copy ENOSPC / INSTALL_FAILED_INSUFFICIENT_STORAGE errors produce actionable guidance
        err = subprocess.CalledProcessError(1, ['rsync'], stderr='rsync: write failed: No space left on device (28)')
        with patch.object(backup.android.frame_host, 'run_ssh', side_effect=err):
            with self.assertRaisesRegex(backup.android.FrameError, 'Not enough free space on the Frame'):
                backup.android._copy(str(self.apk), 'Applications/Android/x/app.apk.part')


if __name__ == '__main__':
    unittest.main()
