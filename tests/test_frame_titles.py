"""frame_titles without a headset: executable headers, launch targets, zips, runtimes."""
import sandbox  # noqa: F401  (first: keeps tests off real data and services)
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'ui'))
import frame_titles  # noqa: E402
from frame_titles import FrameError  # noqa: E402


class DevkitNames(unittest.TestCase):
    def test_holo_script_is_preferred_with_vendored_steamos_fallback(self):
        command = frame_titles.devkit_script('prepare-upload', '--gameid MyGame')
        self.assertLess(command.index('holo-prepare-upload'), command.index('steamos-prepare-upload'))
        self.assertIn('[ -f ~/devkit-utils/holo-prepare-upload ]', command)
        with self.assertRaises(ValueError):
            frame_titles.devkit_script('unknown')


def elf(machine, e_type=3, interp=True, pad=0):
    """A 64-bit little-endian ELF header plus one program header (PT_INTERP or PT_LOAD)."""
    ident = b'\x7fELF' + bytes([2, 1, 1]) + b'\0' * 9
    header = ident + struct.pack('<HHIQQQIHHHHHH', e_type, machine, 1, 0, 64, 0, 0, 64, 56, 1, 0, 0, 0)
    phdr = struct.pack('<IIQQQQQQ', 3 if interp else 1, 4, 0, 0, 0, 0, 0, 0)
    return header + phdr + b'\0' * pad


def pe(machine, dll=False, pad=0):
    """An MZ stub pointing at a PE signature and COFF header."""
    mz = b'MZ' + b'\0' * 0x3A + struct.pack('<I', 0x40)
    coff = b'PE\0\0' + struct.pack('<HHIIIHH', machine, 1, 0, 0, 0, 0xF0, 0x2022 if dll else 0x0022)
    return mz + coff + b'\0' * pad


class Classify(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)

    def check(self, data, name='f'):
        p = os.path.join(self.dir, name)
        with open(p, 'wb') as f:
            f.write(data)
        return frame_titles.classify(p)

    def test_elf_machines(self):
        self.assertEqual(self.check(elf(0xB7)), {'format': 'elf', 'arch': 'arm64', 'exe': True})
        self.assertEqual(self.check(elf(0x3E))['arch'], 'x86_64')
        self.assertEqual(self.check(elf(0x3E, e_type=2, interp=False))['exe'], True)   # ET_EXEC
        self.assertTrue(self.check(elf(0x3E, e_type=2, interp=False))['static'])
        self.assertFalse(self.check(elf(0x3E, e_type=2, interp=True))['static'])

    def test_truncated_static_elf_table_is_not_assumed_safe_for_direct_fex(self):
        self.assertFalse(self.check(elf(0x3E, e_type=2, interp=False)[:64])['static'])

    def test_shared_library_is_not_a_program(self):
        self.assertFalse(self.check(elf(0xB7, interp=False))['exe'])

    def test_pe_machines(self):
        self.assertEqual(self.check(pe(0x8664)), {'format': 'pe', 'arch': 'x86_64', 'exe': True})
        self.assertEqual(self.check(pe(0xAA64))['arch'], 'arm64')
        self.assertEqual(self.check(pe(0x14C))['arch'], 'x86')
        self.assertFalse(self.check(pe(0x8664, dll=True))['exe'])

    def test_lying_headers_are_not_programs(self):
        bad = bytearray(elf(0xB7))
        struct.pack_into('<HH', bad, 54, 1, 1)         # one-byte program header entries
        self.assertFalse(self.check(bytes(bad))['exe'])
        self.assertIsNone(self.check(b'MZ' + b'\0' * 0x3A + struct.pack('<I', 0xFFFFFFF0)))

    def test_scripts_and_data(self):
        self.assertEqual(self.check(b'#!/bin/sh\necho hi\n')['format'], 'script')
        self.assertIsNone(self.check(b'MZ-not-really'))
        self.assertIsNone(self.check(b'just text'))


class Targets(unittest.TestCase):
    def tree(self, files):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        for rel, data in files.items():
            p = os.path.join(root, *rel.split('/'))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, 'wb') as f:
                f.write(data)
        return root

    def plan(self, files, name):
        return frame_titles.inspect(self.tree(files), name)

    def test_unity_windows_build(self):
        # UnityCrashHandler64.exe is bigger than the game's own exe; the name decides.
        p = self.plan({'MyGame/MyGame.exe': pe(0x8664, pad=600),
                       'MyGame/UnityCrashHandler64.exe': pe(0x8664, pad=5000),
                       'MyGame/UnityPlayer.dll': pe(0x8664, dll=True, pad=9000),
                       'MyGame/MyGame_Data/Plugins/x86_64/steam_api64.dll': pe(0x8664, dll=True)}, 'MyGame')
        self.assertEqual(p['target'], 'MyGame.exe')
        self.assertEqual(p['runtime'], 'proton-experimental')
        self.assertEqual(p['runtimes'], ['proton-experimental', 'proton-stable'])
        crash = next(c for c in p['candidates'] if c['path'] == 'UnityCrashHandler64.exe')
        self.assertTrue(crash['skip'])
        self.assertNotIn('UnityPlayer.dll', [c['path'] for c in p['candidates']])

    def test_unreal_prefers_top_level_bootstrap(self):
        p = self.plan({'Game.exe': pe(0x8664, pad=200),
                       'Game/Binaries/Win64/Game-Win64-Shipping.exe': pe(0x8664, pad=9000),
                       'Engine/Extras/Redist/en-us/UEPrereqSetup_x64.exe': pe(0x8664, pad=9000)}, 'Game')
        self.assertEqual(p['target'], 'Game.exe')

    def test_installers_lose_to_the_game(self):
        p = self.plan({'setup.exe': pe(0x8664, pad=9000), 'unins000.exe': pe(0x14C, pad=9000),
                       '_CommonRedist/vc_redist.x64.exe': pe(0x8664, pad=9000),
                       'Tool.exe': pe(0x8664)}, 'Something')
        self.assertEqual(p['target'], 'Tool.exe')

    def test_arm64_linux_build(self):
        p = self.plan({'game.arm64': elf(0xB7, pad=100), 'lib/libfoo.so': elf(0xB7, interp=False, pad=900)}, 'game')
        self.assertEqual((p['target'], p['runtime']), ('game.arm64', 'SteamLinuxRuntime_4-arm64'))
        self.assertEqual(p['runtimes'], ['SteamLinuxRuntime_4-arm64'])

    def test_x86_64_linux_build_warns_it_may_not_start(self):
        p = self.plan({'game.x86_64': elf(0x3E)}, 'game')
        self.assertEqual(p['runtime'], 'SteamLinuxRuntime_4')
        self.assertIn("won't start", p['note'])

    def test_static_x86_64_linux_build_uses_native_fex_launcher(self):
        p = self.plan({'game.x86_64': elf(0x3E, e_type=2, interp=False)}, 'game')
        self.assertEqual(p['runtime'], 'SteamLinuxRuntime_4-arm64')
        self.assertTrue(p['static'])
        self.assertIn('static', p['note'].lower())

    def test_script_beside_static_x86_binary_keeps_old_runtime(self):
        p = self.plan({'run.sh': b'#!/bin/sh\nexec bin/game\n',
                       'bin/game': elf(0x3E, e_type=2, interp=False)}, 'game')
        self.assertEqual(p['target'], 'run.sh')
        self.assertEqual(p['runtime'], 'SteamLinuxRuntime_4')

    def test_native_arm64_beats_x86_64(self):
        p = self.plan({'game.x86_64': elf(0x3E, pad=900), 'game.arm64': elf(0xB7)}, 'game')
        self.assertEqual(p['target'], 'game.arm64')

    def test_top_level_script_beats_nested_binary(self):
        p = self.plan({'run.sh': b'#!/bin/sh\nexec bin/game\n', 'bin/game': elf(0xB7)}, 'game')
        self.assertEqual(p['target'], 'run.sh')
        self.assertEqual(p['runtime'], 'SteamLinuxRuntime_4-arm64')

    def test_binary_beside_script_wins(self):
        p = self.plan({'start.sh': b'#!/bin/sh\n', 'game': elf(0x3E)}, 'game')
        self.assertEqual(p['target'], 'game')

    def test_other_architectures_are_refused(self):
        with self.assertRaisesRegex(FrameError, 'x86 Linux'):
            self.plan({'game': elf(0x03)}, 'game')
        with self.assertRaisesRegex(FrameError, 'no Linux or Windows program'):
            self.plan({'readme.txt': b'hello'}, 'game')

    def test_runtime_override_and_exe_choice(self):
        p = self.plan({'A.exe': pe(0x8664), 'B.exe': pe(0x8664)}, 'A')
        frame_titles._choose(p, 'B.exe', 'proton-stable')
        self.assertEqual((p['target'], p['runtime']), ('B.exe', 'proton-stable'))
        with self.assertRaises(FrameError):
            frame_titles._choose(p, 'A.exe', 'SteamLinuxRuntime_4-arm64')
        with self.assertRaises(FrameError):
            frame_titles._choose(p, '../outside.exe')

    def test_exe_path_from_above_the_unwrapped_folder(self):
        # A manifest names the program as it is in the archive: Game/B.exe, not B.exe.
        p = self.plan({'Game/A.exe': pe(0x8664), 'Game/B.exe': pe(0x8664)}, 'Game')
        self.assertEqual(p['unwrapped'], 'Game')
        frame_titles._choose(p, 'Game/B.exe')
        self.assertEqual(p['target'], 'B.exe')
        frame_titles._choose(p, 'Game\\A.exe')
        self.assertEqual(p['target'], 'A.exe')
        with self.assertRaises(FrameError):
            frame_titles._choose(p, 'Game/../../outside.exe')

    def test_root_relative_path_wins_over_archive_prefix(self):
        # Game/Game/A.exe and Game/A.exe: 'Game/A.exe' is a real path under the root Game/.
        p = self.plan({'Game/Game/A.exe': pe(0x8664), 'Game/A.exe': pe(0x8664)}, 'Game')
        self.assertEqual(p['unwrapped'], 'Game')
        frame_titles._choose(p, 'Game/A.exe')
        self.assertEqual(p['target'], 'Game/A.exe')

    @unittest.skipIf(os.name == 'nt', 'needs symlinks')
    def test_prefix_is_taken_before_staging(self):
        # A folder with a link is staged into a temporary copy; the prefix still names
        # the folders stepped into in the original.
        d = self.tree({'Game/A.exe': pe(0x8664)})
        os.symlink('A.exe', os.path.join(d, 'Game', 'link.exe'))
        p = frame_titles.inspect(d, 'Game')
        try:
            self.assertEqual(p['unwrapped'], 'Game')
            self.assertTrue(p['work'])
        finally:
            frame_titles.discard(p)


class Zips(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)

    def zip(self, members, name='Cool Game-v1.2-win64.zip'):
        p = os.path.join(self.dir, name)
        with zipfile.ZipFile(p, 'w') as z:
            for n, data in members.items():
                z.writestr(n, data)
        return p

    def test_wrapper_folder_and_name(self):
        plan = frame_titles.inspect(self.zip({'Cool Game/Cool Game.exe': pe(0x8664),
                                              '__MACOSX/Cool Game/._Cool Game.exe': b'x'}))
        try:
            self.assertEqual(plan['name'], 'Cool Game')
            self.assertEqual(plan['id'], 'Cool_Game')
            self.assertEqual(plan['target'], 'Cool Game.exe')
            self.assertTrue(os.path.isfile(os.path.join(plan['root'], 'Cool Game.exe')))
        finally:
            frame_titles.discard(plan)
        self.assertFalse(os.path.exists(plan['work']))

    def test_zip_slip_is_refused(self):
        for bad in ('../evil.exe', 'ok/../../evil.exe', '/abs/evil.exe', 'C:/evil.exe', '..\\evil.exe'):
            with self.subTest(bad=bad):
                out = tempfile.mkdtemp(dir=self.dir)
                with self.assertRaisesRegex(FrameError, 'absolute|climbs'):
                    frame_titles.extract_zip(self.zip({bad: pe(0x8664)}, 'bad.zip'), out)
                self.assertFalse(os.path.exists(os.path.join(self.dir, 'evil.exe')))

    def test_link_out_of_the_zip_is_refused(self):
        p = os.path.join(self.dir, 'link.zip')
        with zipfile.ZipFile(p, 'w') as z:
            info = zipfile.ZipInfo('game/escape')
            info.external_attr = (0o120777 << 16)
            z.writestr(info, '../../etc/passwd')
        with self.assertRaisesRegex(FrameError, 'outside'):
            frame_titles.extract_zip(p, tempfile.mkdtemp(dir=self.dir))

    def link_zip(self, members):
        """members: (name, data, is_link) in order."""
        p = os.path.join(self.dir, 'links.zip')
        with zipfile.ZipFile(p, 'w') as z:
            for name, data, is_link in members:
                info = zipfile.ZipInfo(name)
                info.external_attr = ((0o120777 if is_link else 0o100644) << 16)
                z.writestr(info, data)
        return p

    def test_chained_links_cannot_escape(self):
        # alias -> . ; alias/alias/escape -> ../.. ; escape/victim would land outside if links were real.
        p = self.link_zip([('alias', '.', True), ('alias/alias/escape', '../..', True), ('escape/victim', b'x', False)])
        out = tempfile.mkdtemp(dir=self.dir)
        frame_titles.extract_zip(p, out)
        self.assertTrue(os.path.isfile(os.path.join(out, 'escape', 'victim')))    # stayed inside
        self.assertFalse(os.path.exists(os.path.join(self.dir, 'victim')))
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(self.dir), 'victim')))
        for root, dirs, files in os.walk(out):
            self.assertFalse([n for n in dirs + files if os.path.islink(os.path.join(root, n))])

    def test_folder_links_are_dropped_and_order_does_not_matter(self):
        # b -> a/file listed before a -> dir; and a folder link that would contain itself.
        p = self.link_zip([('dir/file', b'data', False), ('b', 'a/file', True), ('a', 'dir', True),
                           ('dir/sub/loop', '../../a', True)])
        out = tempfile.mkdtemp(dir=self.dir)
        frame_titles.extract_zip(p, out)
        with open(os.path.join(out, 'b'), 'rb') as f:
            self.assertEqual(f.read(), b'data')
        self.assertFalse(os.path.lexists(os.path.join(out, 'a')))
        self.assertFalse(os.path.lexists(os.path.join(out, 'dir', 'sub', 'loop')))

    def test_link_components_resolve_before_parent_steps(self):
        # alias -> dirlink/../game.exe, dirlink -> deep/subdir: that's deep/game.exe, not game.exe.
        p = self.link_zip([('deep/subdir/x', b'', False), ('deep/game.exe', b'deep one', False),
                           ('game.exe', b'top one', False), ('dirlink', 'deep/subdir', True),
                           ('alias', 'dirlink/../game.exe', True)])
        out = tempfile.mkdtemp(dir=self.dir)
        frame_titles.extract_zip(p, out)
        with open(os.path.join(out, 'alias'), 'rb') as f:
            self.assertEqual(f.read(), b'deep one')

    def test_many_links_to_one_file_count_against_the_limit(self):
        # The zip (1 KB) and the copies (15 KB) each fit under the limit; together they don't.
        members = [('big', b'x' * 1000, False)] + [(f'alias{i}', 'big', True) for i in range(15)]
        old = frame_titles.MAX_UNPACKED
        frame_titles.MAX_UNPACKED = 15500
        out = tempfile.mkdtemp(dir=self.dir)
        try:
            with self.assertRaisesRegex(FrameError, 'links would copy'):
                frame_titles.extract_zip(self.link_zip(members), out)
        finally:
            frame_titles.MAX_UNPACKED = old
        self.assertEqual(os.listdir(out), ['big'])   # refused before copying any link

    def test_oversized_link_is_refused(self):
        p = self.link_zip([('big', 'x' * 5000, True)])
        with self.assertRaisesRegex(FrameError, 'oversized link'):
            frame_titles.extract_zip(p, tempfile.mkdtemp(dir=self.dir))

    @unittest.skipIf(os.name == 'nt', 'needs symlinks')
    def test_unwrap_never_steps_through_a_link(self):
        # A folder whose only entry links elsewhere (a junction on Windows) stays the boundary.
        outside, game = os.path.join(self.dir, 'outside'), os.path.join(self.dir, 'Game')
        os.makedirs(outside)
        os.makedirs(game)
        with open(os.path.join(outside, 'Other.exe'), 'wb') as f:
            f.write(pe(0x8664))
        os.symlink(outside, os.path.join(game, 'inner'))
        with self.assertRaisesRegex(FrameError, 'no Linux or Windows program'):
            frame_titles.inspect(game)

    @unittest.skipIf(os.name == 'nt', 'needs symlinks')
    def test_folder_with_outside_link_is_staged_without_it(self):
        game, secret = os.path.join(self.dir, 'Game'), os.path.join(self.dir, 'secret')
        os.makedirs(game)
        os.makedirs(secret)
        with open(os.path.join(secret, 'key'), 'wb') as f:
            f.write(b'private')
        with open(os.path.join(game, 'Game.exe'), 'wb') as f:
            f.write(pe(0x8664))
        os.symlink(secret, os.path.join(game, 'leak'))
        os.symlink(os.path.join(secret, 'key'), os.path.join(game, 'leak-file'))
        os.symlink('Game.exe', os.path.join(game, 'Alias.exe'))
        plan = frame_titles.inspect(game)
        try:
            self.assertNotEqual(os.path.realpath(plan['root']), os.path.realpath(game))
            self.assertEqual(sorted(os.listdir(plan['root'])), ['Alias.exe', 'Game.exe'])
            self.assertFalse(os.path.islink(os.path.join(plan['root'], 'Alias.exe')))
        finally:
            frame_titles.discard(plan)

    def test_links_become_copies(self):
        # No symlinks on disk (Windows may not allow them); the library a link names is still there.
        p = self.link_zip([('game/lib/libfoo.so.1.2', b'ELF-ish', False), ('game/lib/libfoo.so.1', 'libfoo.so.1.2', True),
                           ('game/lib/libfoo.so', 'libfoo.so.1', True), ('game/dangling', 'nowhere', True)])
        out = tempfile.mkdtemp(dir=self.dir)
        frame_titles.extract_zip(p, out)
        for name in ('libfoo.so.1', 'libfoo.so'):
            path = os.path.join(out, 'game', 'lib', name)
            self.assertFalse(os.path.islink(path))
            with open(path, 'rb') as f:
                self.assertEqual(f.read(), b'ELF-ish')
        self.assertFalse(os.path.lexists(os.path.join(out, 'game', 'dangling')))

    def test_drive_qualified_parts_are_refused(self):
        for bad in ('sub/C:../C:../victim.txt', 'game/file.exe:stream'):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(FrameError, 'drive or stream'):
                    frame_titles.extract_zip(self.zip({bad: b'x'}, 'drive.zip'), tempfile.mkdtemp(dir=self.dir))

    def test_absurd_size_is_refused(self):
        p = self.zip({'game.exe': pe(0x8664)}, 'bomb.zip')
        old = frame_titles.MAX_UNPACKED
        frame_titles.MAX_UNPACKED = 10
        try:
            with self.assertRaisesRegex(FrameError, 'looks wrong'):
                frame_titles.extract_zip(p, tempfile.mkdtemp(dir=self.dir))
        finally:
            frame_titles.MAX_UNPACKED = old

    def test_not_a_zip(self):
        p = os.path.join(self.dir, 'x.zip')
        with open(p, 'wb') as f:
            f.write(b'nope')
        with self.assertRaisesRegex(FrameError, 'not a readable zip'):
            frame_titles.inspect(p)

    def test_control_chars_in_zip_member_path_are_refused(self):
        for bad in ('game/foo\x00bar.exe', 'game/line\nbreak.exe'):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(FrameError, 'invalid path'):
                    frame_titles._safe_member(bad)

    def test_corrupt_deflate_stream_raises_frame_error(self):
        import zlib
        p = self.zip({'game.bin': b'hello'}, 'corrupt.zip')
        with mock.patch.object(frame_titles, '_extract_members', side_effect=zlib.error('bad deflate')):
            with self.assertRaisesRegex(FrameError, 'could not unpack'):
                frame_titles.extract_zip(p, tempfile.mkdtemp(dir=self.dir))


@unittest.skipUnless(sys.platform.startswith('linux') and shutil.which('rsync'), 'Linux rsync receiver')
class TitleTransfer(unittest.TestCase):
    def test_losing_first_install_keeps_winners_files_and_metadata(self):
        for placeholder in (False, True):
            for failure in ('publication', 'registration'):
                with self.subTest(placeholder=placeholder, failure=failure):
                    self.check_failed_install(placeholder, failure)

    def test_interrupted_first_copy_leaves_no_empty_title(self):
        self.check_failed_install(False, 'copy')

    def check_failed_install(self, placeholder, failure):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            source = home / 'Game'
            source.mkdir()
            (source / 'game.exe').write_bytes(pe(0x8664))
            live = home / 'devkit-game' / 'Game'
            metadata = live.parent / 'Game-framecontrol.json'
            if placeholder:
                live.mkdir(parents=True)

            def install_winner():
                (live / 'game.exe').write_bytes(b'winner')
                (live / 'player.sav').write_bytes(b'personal save')
                metadata.write_bytes(b'winner metadata')

            def remote(command, input=None, timeout=120):
                if 'prepare-upload' in command:
                    live.mkdir(parents=True, exist_ok=True)
                    return json.dumps({'directory': str(live)})
                if 'steam-client-create-shortcut' in command:
                    self.assertEqual(failure, 'registration')
                    live.rename(home / 'superseded')
                    live.mkdir()
                    install_winner()
                    raise FrameError('registration failed')
                result = subprocess.run(['sh', '-ec', command], cwd=home, input=input, text=True,
                                        capture_output=True, timeout=timeout)
                if result.returncode:
                    raise FrameError(result.stderr)
                return result.stdout

            def competing_copy(src, dest, **kwargs):
                if failure == 'copy':
                    raise FrameError('transfer interrupted')
                if failure == 'publication':
                    install_winner()
                shutil.copytree(src, dest)

            with mock.patch.object(frame_titles, 'ssh', remote), mock.patch.object(frame_titles, 'ensure_utils'), \
                    mock.patch.object(frame_titles, '_copy_tree', competing_copy), \
                    mock.patch.object(frame_titles.frame_android, 'shortcut_tool', return_value='[]'), \
                    mock.patch.object(frame_titles.frame_android.frame_artwork, 'prepare', return_value=({}, [])):
                with self.assertRaises(FrameError):
                    frame_titles.install(source)
            if failure == 'copy':
                self.assertEqual(list(live.parent.iterdir()), [])
                return
            self.assertEqual(set(live.parent.iterdir()), {live, metadata})
            self.assertEqual((live / 'game.exe').read_bytes(), b'winner')
            self.assertEqual((live / 'player.sav').read_bytes(), b'personal save')
            self.assertEqual(metadata.read_bytes(), b'winner metadata')

    def test_failed_reinstall_preserves_playable_build_and_save_until_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            source = home / 'Game'
            source.mkdir()
            (source / 'game.exe').write_bytes(pe(0x8664))
            (source / 'world.pak').write_bytes(b'x' * 65536)
            live = home / 'devkit-game' / 'Game'
            live.mkdir(parents=True)
            (live / 'game.exe').write_bytes(b'old launcher')
            (live / 'player.sav').write_bytes(b'personal save')
            for folder, data in ((live, b'old'), (source, b'new')):
                (folder / 'level.dat').write_bytes(data)
                os.utime(folder / 'level.dat', (1234567890, 1234567890))
            progress = []

            def remote(command, input=None, timeout=120):
                if 'prepare-upload' in command:
                    return json.dumps({'directory': str(live)})
                if 'steam-client-create-shortcut' in command:
                    return '{"success":"registered"}'
                return subprocess.run(['sh', '-ec', command], cwd=home, input=input, text=True,
                                      capture_output=True, check=True, timeout=timeout).stdout

            def copy(command, **kwargs):
                self.assertEqual(command[0], 'rsync')
                command[command.index('-e') + 1] = f'''sh -c 'shift; {limit} exec "$@"' sh'''
                return subprocess.run(command, cwd=home, **kwargs)

            with mock.patch.object(frame_titles, 'ssh', remote), mock.patch.object(frame_titles, 'ensure_utils'), \
                    mock.patch.object(frame_titles.frame_host, 'run_ssh', copy), \
                    mock.patch.object(frame_titles.frame_android.frame_artwork, 'prepare', return_value=({}, [])), \
                    mock.patch.object(frame_titles.frame_android, 'shortcut_tool',
                                      return_value='[{"appid":7,"devkit_gameid":"Game"}]'), \
                    mock.patch.object(frame_titles.frame_android, 'apply_library', return_value={}):
                limit = 'ulimit -f 16;'
                with self.assertRaisesRegex(FrameError, 'copying Game .* failed'):
                    frame_titles.install(source, progress=lambda stage, fraction: progress.append(fraction))
                self.assertLess(max(progress), 1)
                self.assertEqual({path.name: path.read_bytes() for path in live.iterdir()},
                                 {'game.exe': b'old launcher', 'player.sav': b'personal save', 'level.dat': b'old'})
                self.assertEqual(list(live.parent.iterdir()), [live])

                limit = ''
                result = frame_titles.install(source, progress=lambda stage, fraction: progress.append(fraction))
                self.assertEqual(result['id'], 'Game')
                self.assertEqual(progress[-1], 1)
                self.assertEqual({path.name: path.read_bytes() for path in live.iterdir()},
                                 {path.name: path.read_bytes() for path in source.iterdir()})
                self.assertEqual(set(live.parent.iterdir()), {live, live.parent / 'Game-framecontrol.json'})


class Names(unittest.TestCase):
    def test_title_id(self):
        self.assertEqual(frame_titles.title_id('Hollow Knight: Silksong!'), 'Hollow_Knight_Silksong')
        self.assertEqual(frame_titles.title_id('steam'), 'steam_game')     # Valve's reserved sideload names
        self.assertEqual(frame_titles.title_id('Devkit Steam'), 'Devkit_Steam')
        self.assertEqual(frame_titles.title_id('--rm -rf /'), 'rm_rf')
        self.assertEqual(len(frame_titles.title_id('x' * 200)), 64)
        with self.assertRaises(FrameError):
            frame_titles.title_id('!!!')

    def test_title_id_is_one_steam_accepts(self):
        # The Frame's Steam refused "fc-smoke-exe" ("missing/invalid arguments") and took
        # "FCSmokeProbe" (2026-09-27): Valve's client allows ^[A-Za-z_][A-Za-z0-9_.]+$ only.
        self.assertEqual(frame_titles.title_id('Half-Life 2'), 'Half_Life_2')
        self.assertEqual(frame_titles.title_id('fc-smoke-exe'), 'fc_smoke_exe')
        self.assertEqual(frame_titles.title_id('2048'), '_2048')
        self.assertEqual(frame_titles.title_id('X'), 'X_game')
        self.assertEqual(frame_titles.title_id('devkit-steam'), 'devkit_steam')
        for name in ('Half-Life 2', '2048', 'X', 'steam', 'a' * 90, 'Ünïcödé game', '9' * 70):
            gid = frame_titles.title_id(name)
            self.assertRegex(gid, r'^[A-Za-z_][A-Za-z0-9_.]+$', name)
            self.assertTrue(frame_titles.NEW_ID_RE.match(gid) and frame_titles.ID_RE.match(gid), gid)

    def test_display_name(self):
        self.assertEqual(frame_titles.display_name('MyGame-linux-arm64.zip'), 'MyGame')
        self.assertEqual(frame_titles.display_name('Portal 2.zip'), 'Portal 2')
        self.assertEqual(frame_titles.display_name('Game_v1.0.3_Win64.zip'), 'Game')


class Parms(unittest.TestCase):
    @unittest.skipIf(os.name == 'nt', 'POSIX shell script')
    def test_fex_launcher_quotes_target_and_passes_arguments(self):
        with tempfile.TemporaryDirectory() as home:
            fex = os.path.join(home, '.steam/steam/steamapps/common/FEX-Emu/usr/bin/FEX')
            os.makedirs(os.path.dirname(fex))
            with open(fex, 'w') as out:
                out.write('#!/bin/sh\nprintf "%s\\n" "$@"\n')
            os.chmod(fex, 0o755)
            title = os.path.join(home, 'title')
            os.mkdir(title)
            rel = "bin/game's name; echo unsafe"
            os.mkdir(os.path.join(title, 'bin'))
            open(os.path.join(title, rel), 'w').close()
            wrapper = os.path.join(title, frame_titles.FEX_LAUNCHER)
            with open(wrapper, 'w') as out:
                out.write(frame_titles.fex_launcher(rel))
            os.chmod(wrapper, 0o755)
            run = subprocess.run([wrapper, 'one', 'two words'], env={**os.environ, 'HOME': home},
                                 capture_output=True, text=True, check=True)
            self.assertEqual(run.stdout.splitlines(), [os.path.join(title, rel), 'one', 'two words'])

    def test_static_x86_install_requires_fex_before_device_mutation(self):
        with tempfile.TemporaryDirectory() as root:
            program = os.path.join(root, 'game.x86_64')
            with open(program, 'wb') as out:
                out.write(elf(0x3E, e_type=2, interp=False))
            plan = frame_titles.inspect(root, 'game')
            with mock.patch.object(frame_titles, 'ssh', return_value='') as read:
                with self.assertRaisesRegex(FrameError, 'FEX is unavailable'):
                    frame_titles._install(plan, lambda *_: None)
            read.assert_called_once()
            self.assertIn('test -x', read.call_args.args[0])

    def test_proton_parms(self):
        p = frame_titles.shortcut_parms('Cool_Game', '/home/steamos/devkit-game/Cool_Game',
                                        'Cool Game.exe', 'proton-experimental')
        self.assertEqual(p, {'gameid': 'Cool_Game', 'directory': '/home/steamos/devkit-game/Cool_Game',
                             'argv': ['"Cool Game.exe"'], 'env': {},
                             'settings': {'steam_play': '1', 'steam_play_debug': '0',
                                          'steam_play_debug_version': '2019',
                                          'compat_tool': 'proton-experimental'},
                             'clear_settings': True, 'force_appid': '', 'lepton_args': ''})
        json.dumps(p)

    def test_linux_parms(self):
        p = frame_titles.shortcut_parms('g', '/home/steamos/devkit-game/g', 'bin/game', 'SteamLinuxRuntime_4-arm64')
        self.assertEqual(p['argv'], ['bin/game'])
        self.assertEqual(p['settings'], {'steam_play': '0', 'compat_tool': 'SteamLinuxRuntime_4-arm64'})

    def test_cleanup_names_only_this_title(self):
        # A glob like Game-*.json would also delete Game-Deluxe's files.
        self.assertEqual(frame_titles._json_files('Game').split(),
                         ['devkit-game/Game-argv.json', 'devkit-game/Game-env.json',
                          'devkit-game/Game-settings.json', 'devkit-game/Game-framecontrol.json'])

    def test_launch_needs_steam_to_answer(self):
        # steam-devkit-rpc exits 0 after a timeout; only its 'success' line means Steam took it.
        calls = []
        old = frame_titles.ssh, frame_titles._check_id, frame_titles.ensure_utils
        frame_titles._check_id, frame_titles.ensure_utils = (lambda g: g), (lambda: False)
        try:
            frame_titles.ssh = lambda cmd, **kw: calls.append(cmd) or 'Found steam client pid 1\ntimeout\n'
            with self.assertRaisesRegex(FrameError, "didn't confirm"):
                frame_titles.launch('Game')
            frame_titles.ssh = lambda cmd, **kw: 'Found steam client pid 1\nsuccess\n{}'
            self.assertEqual(frame_titles.launch('Game'), {'id': 'Game'})
        finally:
            frame_titles.ssh, frame_titles._check_id, frame_titles.ensure_utils = old
        self.assertIn('steam-devkit-rpc run-game gameid=Game', calls[0])

    def test_remove_waits_for_installs(self):
        with frame_titles._install_lock:
            with self.assertRaisesRegex(FrameError, 'install is running'):
                frame_titles.remove('Game')

    def test_vendored_utils_are_present(self):
        for name in ('steamos-prepare-upload', 'steam-client-create-shortcut', 'steam-devkit-rpc',
                     'steamos-delete', 'devkit_utils/__init__.py', 'LICENSE'):
            self.assertTrue(os.path.isfile(os.path.join(frame_titles.UTILS_LOCAL, name)), name)
        self.assertEqual(len(frame_titles.utils_stamp()), 20)

    def test_json_out_skips_trailing_bracketed_logs_and_checks_type(self):
        out = '{"directory": "/home/deck/devkit-game/G"}\n[INFO] upload prepared\n'
        self.assertEqual(frame_titles._json_out(out, 'prep', expect=dict),
                         {'directory': '/home/deck/devkit-game/G'})
        with self.assertRaisesRegex(FrameError, 'no usable answer'):
            frame_titles._json_out('[1, 2]\n', 'prep', expect=dict)
        with tempfile.TemporaryDirectory() as root:
            plan = {'id': 'Example', 'name': 'Example', 'root': root, 'size': 3, 'target': 'game.exe',
                    'runtime': 'proton-experimental', 'source': 'example.zip'}
            def fake_ssh(cmd, **kwargs):
                if 'prepare-upload' in cmd:
                    return '[]'
                return ''
            with mock.patch.object(frame_titles, 'ssh', side_effect=fake_ssh), \
                    mock.patch.object(frame_titles, 'ensure_utils'), \
                    mock.patch.object(frame_titles.frame_android.frame_artwork, 'prepare', return_value=({}, [])):
                with self.assertRaisesRegex(FrameError, 'no usable answer'):
                    frame_titles._install(plan, lambda *_: None)

    def test_copy_tree_uses_run_ssh_and_wraps_missing_binary(self):
        with mock.patch.object(frame_titles, '_rsync', return_value=False), \
                mock.patch.object(frame_titles, 'ssh', return_value=''), \
                mock.patch.object(frame_titles.frame_host, 'run_ssh') as run_ssh:
            frame_titles._copy_tree('/tmp/src', 'dest')
        run_ssh.assert_called_once()
        self.assertEqual(run_ssh.call_args.args[0][0], 'scp')
        with mock.patch.object(frame_titles, '_rsync', return_value=False), \
                mock.patch.object(frame_titles, 'ssh', return_value=''), \
                mock.patch.object(frame_titles.frame_host, 'run_ssh', side_effect=FileNotFoundError('scp')):
            with self.assertRaisesRegex(FrameError, 'copying src to the Frame failed'):
                frame_titles._copy_tree('/tmp/src', 'dest')

    def test_library_shortcut_guards_corrupt_payloads_and_bad_appids(self):
        with mock.patch.object(frame_titles.frame_android, 'shortcut_tool', return_value='not json'):
            with self.assertRaisesRegex(FrameError, 'shortcut list'):
                frame_titles._library_shortcut('Game', '/home/steamos/devkit-game/Game')
        with mock.patch.object(frame_titles.frame_android, 'shortcut_tool', return_value='{}'):
            with self.assertRaisesRegex(FrameError, 'shortcut list'):
                frame_titles._library_shortcut('Game', '/home/steamos/devkit-game/Game')
        with mock.patch.object(frame_titles.frame_android, 'shortcut_tool',
                               return_value=json.dumps(['bad', {'appid': 7, 'devkit_gameid': 'Game'}])):
            self.assertEqual(frame_titles._library_shortcut('Game', '/home/steamos/devkit-game/Game'), 7)
        for appid in (True, 7.5, None, 0, -1, 2**32):
            payload = json.dumps([{'appid': appid, 'devkit_gameid': 'Game'}])
            with self.subTest(appid=appid), mock.patch.object(frame_titles.frame_android, 'shortcut_tool', return_value=payload):
                with self.assertRaisesRegex(FrameError, 'invalid Steam shortcut'):
                    frame_titles._library_shortcut('Game', '/home/steamos/devkit-game/Game')

    def test_list_titles_handles_non_dict_rows_and_corrupt_metadata(self):
        payload = json.dumps([
            'not-a-dict',
            {'id': 123, 'settings': {}, 'meta': {}},
            {'id': 'Game', 'settings': ['corrupt'], 'meta': 'corrupt', 'argv': 'bad'},
        ])
        with mock.patch.object(frame_titles, 'ssh', return_value=payload):
            titles = frame_titles.list_titles()
        self.assertEqual(len(titles), 1)
        self.assertEqual(titles[0]['id'], 'Game')
        self.assertFalse(titles[0]['registered'])
        self.assertFalse(titles[0]['frame_control'])

    def test_refresh_art_guards_non_dict_and_corrupt_cached_artwork(self):
        meta = {'id': 'Game', 'name': 'My Game', 'source': 'game.zip'}
        def make_ssh(art_reply):
            def fake_ssh(cmd, input=None, **kwargs):
                if 'test -d' in cmd:
                    return 'yes'
                if 'HOME' in cmd:
                    return '/home/steamos'
                if cmd.startswith('cat devkit-game/Game-framecontrol.json'):
                    return json.dumps(meta)
                if cmd == 'python3 -':
                    return art_reply
                return ''
            return fake_ssh

        with mock.patch.object(frame_titles, 'ssh', side_effect=make_ssh('[]')):
            with self.assertRaisesRegex(FrameError, 'no usable answer'):
                frame_titles.refresh_art('Game')

        corrupt = json.dumps({'artwork': {'bad': '!!!', 'num': 42, 'good': 'YmFubmVy'}, 'icon': '!!!'})
        with mock.patch.object(frame_titles, 'ssh', side_effect=make_ssh(corrupt)), \
                mock.patch.object(frame_titles, '_library_shortcut', return_value=7), \
                mock.patch.object(frame_titles.frame_android.frame_artwork, 'prepare', return_value=({}, [])) as prep, \
                mock.patch.object(frame_titles.frame_android, 'apply_library', return_value={'artwork': {}, 'warnings': []}):
            result = frame_titles.refresh_art('Game')
        self.assertEqual(prep.call_args.args[1], None)
        self.assertEqual(prep.call_args.args[2], {'good': b'banner'})
        self.assertEqual(result['shortcut'], 7)

    def test_id_regexes_reject_trailing_newline_and_copy_tree_uses_utf8(self):
        with mock.patch.object(frame_titles, 'ssh', side_effect=AssertionError('ssh called for bad id')):
            for bad_id in ('Game\n', 123, ['Game']):
                with self.subTest(bad_id=bad_id), self.assertRaisesRegex(FrameError, 'bad title id'):
                    frame_titles._check_id(bad_id)
            with self.assertRaisesRegex(FrameError, 'bad title id'):
                frame_titles._install({'id': 'Game\n', 'name': 'Game', 'root': '/tmp', 'size': 1,
                                       'target': 'game.exe', 'runtime': 'proton-experimental', 'source': 'x'}, lambda *_: None)

        with mock.patch.object(frame_titles, 'ssh', return_value=json.dumps([{'id': 'Game\n', 'settings': {}, 'meta': {}}])):
            self.assertEqual(frame_titles.list_titles(), [])

        with mock.patch.object(frame_titles, '_rsync', return_value=False), \
                mock.patch.object(frame_titles, 'ssh', return_value=''), \
                mock.patch.object(frame_titles.frame_host, 'run_ssh') as run_ssh:
            frame_titles._copy_tree('/tmp/src', 'dest')
        self.assertEqual(run_ssh.call_args.kwargs.get('encoding'), 'utf-8')
        self.assertEqual(run_ssh.call_args.kwargs.get('errors'), 'replace')

    def test_choose_and_install_plan_reject_non_string_and_nul_inputs(self):
        with tempfile.TemporaryDirectory() as root:
            plan = {'root': root, 'candidates': [], 'name': 'Demo', 'id': 'Demo', 'target': 'a.exe'}
            for bad_rel in (123, ['game.exe'], 'game\x00.exe', 'game\n.exe'):
                with self.subTest(bad_rel=bad_rel), self.assertRaises(FrameError):
                    frame_titles._choose(plan, bad_rel)
            with self.assertRaises(FrameError):
                frame_titles.install_plan(plan, name=['Demo'])


if __name__ == '__main__':
    unittest.main()
