"""Custom Steam artwork validation, persistence, overwrite protection, and API routing."""
import sandbox  # noqa: F401  (first: keeps tests off real data and services)
import base64
import http.client
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import zlib

from android_fixture_shell import fixture_command

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'ui'))
import frame_android as android  # noqa: E402
import frame_artwork as art  # noqa: E402
import frame_titles as titles  # noqa: E402
import server  # noqa: E402

FIXTURES = ROOT / 'tests/fixtures/library'
PNG_BYTES = (FIXTURES / 'icon.png').read_bytes()
JPG_BYTES = (FIXTURES / 'icon.jpg').read_bytes()


def make_png(w, h, payload=b'\x00\x00\x00\x00'):
    ihdr = struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)
    idat = zlib.compress(payload)
    return art.PNG + art.chunk(b'IHDR', ihdr) + art.chunk(b'IDAT', idat) + art.chunk(b'IEND', b'')


def make_jpeg(w, h):
    sof0 = struct.pack('>HBHHB', 8, 8, h, w, 1)
    return b'\xff\xd8\xff\xc0' + sof0 + b'\xff\xd9'


def make_gif(w, h, frames=1):
    # Minimal valid GIF89a with a 2-color global color table and `frames` image descriptors.
    head = b'GIF89a' + struct.pack('<HHBBB', w, h, 0x80, 0, 0) + b'\x00\x00\x00\xff\xff\xff'
    frame = (b'\x21\xf9\x04\x00\x0a\x00\x00\x00'
             + b'\x2c' + struct.pack('<HHHHB', 0, 0, min(w, 1), min(h, 1), 0)
             + b'\x02\x02\x4c\x01\x00')
    return head + (frame * frames) + b'\x3b'


class ValidationTests(unittest.TestCase):
    def test_validate_slot_accepts_five_steam_slots_and_rejects_others(self):
        for slot in ('grid', 'wide', 'hero', 'logo', 'icon'):
            self.assertEqual(art.validate_slot(slot), slot)
        for bad in ('', 'banner', 'cover', None, 123, 'grid\n'):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, 'Unknown artwork slot'):
                art.validate_slot(bad)

    def test_validate_custom_image_accepts_png_jpeg_and_normalizes_multiframe_gif(self):
        ext, w, h, data = art.validate_custom_image(PNG_BYTES)
        self.assertEqual((ext, data), ('png', PNG_BYTES))
        self.assertGreater(w, 0)
        self.assertGreater(h, 0)

        ext, w, h, data = art.validate_custom_image(JPG_BYTES)
        self.assertEqual((ext, data), ('jpg', JPG_BYTES))
        self.assertGreater(w, 0)

        anim = make_gif(32, 32, frames=3)
        ext, w, h, data = art.validate_custom_image(anim)
        self.assertEqual((ext, w, h), ('gif', 32, 32))
        self.assertLess(len(data), len(anim))
        self.assertEqual(data.count(b'\x2c'), 1)

    def test_validate_custom_image_rejects_empty_oversized_bad_format_and_dimensions(self):
        with self.assertRaisesRegex(ValueError, 'empty'):
            art.validate_custom_image(b'')
        with self.assertRaisesRegex(ValueError, 'too large'):
            art.validate_custom_image(PNG_BYTES + b'\x00' * art.MAX_IMAGE)
        for bad in (b'<svg></svg>', b'RIFF\x00\x00\x00\x00WEBP', b'plain text'):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, 'Unsupported image format'):
                art.validate_custom_image(bad)
        with self.assertRaisesRegex(ValueError, 'PNG dimensions exceed limits'):
            art.validate_custom_image(make_png(9000, 100))
        with self.assertRaisesRegex(ValueError, 'PNG dimensions exceed limits'):
            art.validate_custom_image(make_png(5000, 5000))
        with self.assertRaisesRegex(ValueError, 'JPEG dimensions exceed limits'):
            art.validate_custom_image(make_jpeg(9000, 100))
        with self.assertRaisesRegex(ValueError, 'JPEG dimensions exceed limits'):
            art.validate_custom_image(make_jpeg(5000, 5000))
        with self.assertRaisesRegex(ValueError, 'GIF dimensions exceed limits'):
            art.validate_custom_image(make_gif(5000, 100))
        with self.assertRaisesRegex(ValueError, 'Invalid PNG'):
            art.validate_custom_image(art.PNG + b'broken')
        with self.assertRaisesRegex(ValueError, 'Invalid or corrupted JPEG'):
            art.validate_custom_image(b'\xff\xd8\xff\xd9')


class OverwriteProtectionTests(unittest.TestCase):
    def test_prepare_preserves_custom_slots_over_source_icon_and_steamgriddb(self):
        custom_grid = make_png(60, 90)
        custom_icon = make_png(32, 32)
        sgdb_grid = make_jpeg(60, 90)
        sgdb_hero = make_jpeg(192, 62)
        with patch('frame_steamgriddb.lookup', return_value=({'grid': sgdb_grid, 'hero': sgdb_hero, 'icon': JPG_BYTES}, [])) as lookup:
            supplied, warnings = art.prepare(
                'Demo Game',
                icon_png=PNG_BYTES,
                artwork={'grid': JPG_BYTES, 'wide': PNG_BYTES},
                custom={'grid': custom_grid, 'icon': custom_icon},
            )
        lookup.assert_called_once()
        self.assertEqual(supplied['grid'], ('png', custom_grid))
        self.assertEqual(supplied['icon'], ('png', custom_icon))
        self.assertEqual(supplied['hero'], ('jpg', sgdb_hero))
        self.assertEqual(supplied['wide'], ('png', PNG_BYTES))
        self.assertEqual(warnings, [])

    def test_prepare_skips_steamgriddb_when_all_five_slots_are_custom_or_disabled(self):
        all_custom = {slot: make_png(16, 16) for slot in art.SLOTS}
        with patch('frame_steamgriddb.lookup', side_effect=AssertionError('should not query SteamGridDB')):
            supplied, warnings = art.prepare('Demo Game', custom=all_custom)
            self.assertEqual(set(supplied), set(art.SLOTS))
            self.assertEqual(warnings, [])
            supplied2, warnings2 = art.prepare('Demo Game', icon_png=PNG_BYTES, custom={'grid': PNG_BYTES}, use_provider=False)
            self.assertEqual(supplied2['grid'], ('png', PNG_BYTES))
            self.assertEqual(supplied2['icon'], ('png', PNG_BYTES))
            self.assertEqual(warnings2, [])


@unittest.skipIf(os.name == 'nt', 'POSIX shell fixture simulates Frame SSH home')
class FramePersistenceFlowTests(unittest.TestCase):
    """Exercise custom artwork storage, refresh/backfill protection, and per-slot/full reset
    against a real temporary filesystem standing in for the Frame's $HOME."""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix='frame-custom-art-')
        self.addCleanup(shutil.rmtree, self.home)
        self.rendered_inputs = []
        self.configured_calls = []

    def fake_ssh(self, cmd, input=None, timeout=120):
        env = {**os.environ, 'HOME': self.home}
        is_bytes = isinstance(input, (bytes, bytearray))
        proc = subprocess.run(
            ['/bin/sh', '-c', fixture_command(cmd)],
            cwd=self.home,
            env=env,
            input=input,
            capture_output=True,
            text=not is_bytes,
            timeout=timeout,
        )
        if proc.returncode != 0:
            err = proc.stderr if isinstance(proc.stderr, str) else proc.stderr.decode('utf-8', 'replace')
            raise android.FrameError(err.strip() or f'ssh exit {proc.returncode}')
        return proc.stdout

    def fake_shortcut_tool(self, *args, timeout=60):
        cmd = args[0]
        if cmd == 'list':
            return json.dumps([{'appid': 42, 'devkit_gameid': 'MyGame',
                                'exe': f'{self.home}/devkit-game/MyGame/game.exe',
                                'start_dir': f'{self.home}/devkit-game/MyGame'},
                               {'appid': 77, 'name': 'Test App',
                                'exe': f'{self.home}/Applications/Android/org.test.app/launch.sh',
                                'start_dir': f'{self.home}/Applications/Android/org.test.app'}])
        if cmd == 'render':
            plan_path = Path(args[1])
            plan = json.loads(plan_path.read_text(encoding='utf-8'))
            self.rendered_inputs.append(plan)
            art_dir = plan_path.parent
            paths = {}
            for slot in art.SLOTS:
                src = plan['images'].get(slot)
                data = Path(src).read_bytes() if src and Path(src).is_file() else PNG_BYTES
                ext = 'jpg' if data.startswith(b'\xff\xd8') and slot not in ('logo', 'icon') else 'png'
                out = art_dir / f'{slot}.{ext}'
                out.write_bytes(data)
                for other in ('png', 'jpg'):
                    stale = art_dir / f'{slot}.{other}'
                    if stale != out and stale.exists():
                        stale.unlink()
                paths[slot] = str(out)
            return json.dumps({'paths': paths, 'warnings': []})
        if cmd == 'configure':
            self.configured_calls.append(args)
            return json.dumps({'warnings': []})
        return '{}'

    def test_sideloaded_title_upload_backfill_refresh_and_reset_lifecycle(self):
        game_dir = Path(self.home, 'devkit-game', 'MyGame')
        game_dir.mkdir(parents=True)
        meta = {'id': 'MyGame', 'name': 'My Game', 'source': 'mygame.zip', 'shortcut': 42, 'art_pending': True}
        Path(self.home, 'devkit-game', 'MyGame-framecontrol.json').write_text(json.dumps(meta), encoding='utf-8')

        custom_grid = make_png(60, 90)
        custom_hero = make_jpeg(192, 62)
        sgdb_grid = make_jpeg(64, 96)
        sgdb_wide = make_jpeg(92, 43)

        with patch.object(android, 'ssh', side_effect=self.fake_ssh), \
                patch.object(android, 'shortcut_tool', side_effect=self.fake_shortcut_tool), \
                patch('frame_steamgriddb.lookup', return_value=({'grid': sgdb_grid, 'wide': sgdb_wide}, [])):
            # 1. Upload custom grid & custom hero.
            st1 = titles.set_custom_artwork('MyGame', 'grid', custom_grid)
            self.assertEqual(st1['custom_slots'], ['grid'])
            self.assertEqual(st1['uploaded']['ext'], 'png')
            self.assertEqual(Path(self.home, 'devkit-game/MyGame/.frame-artwork/artwork/custom/grid.png').read_bytes(), custom_grid)

            st2 = titles.set_custom_artwork('MyGame', 'hero', custom_hero)
            self.assertEqual(st2['custom_slots'], ['grid', 'hero'])
            self.assertEqual(Path(self.home, 'devkit-game/MyGame/.frame-artwork/artwork/custom/hero.jpg').read_bytes(), custom_hero)

            # 2. Replacing custom grid with a JPEG cleans up the stale custom/grid.png.
            custom_grid_jpg = make_jpeg(60, 90)
            st3 = titles.set_custom_artwork('MyGame', 'grid', custom_grid_jpg)
            self.assertEqual(st3['custom_slots'], ['grid', 'hero'])
            self.assertFalse(Path(self.home, 'devkit-game/MyGame/.frame-artwork/artwork/custom/grid.png').exists())
            self.assertEqual(Path(self.home, 'devkit-game/MyGame/.frame-artwork/artwork/custom/grid.jpg').read_bytes(), custom_grid_jpg)

            # 3. Preview image read returns the rendered image bytes and MIME type.
            img_bytes, mime = titles.artwork_image('MyGame', 'grid')
            self.assertEqual((img_bytes, mime), (custom_grid_jpg, 'image/jpeg'))

            # 4. Automatic backfill (fill_only=True) AND full refresh_art() preserve BOTH custom slots
            # while refreshing Auto slots (wide) from SteamGridDB.
            titles.refresh_art('MyGame', fill_only=True)
            refreshed = titles.refresh_art('MyGame', fill_only=False)
            self.assertEqual(refreshed['custom_artwork'], ['grid', 'hero'])
            last_plan = self.rendered_inputs[-1]
            self.assertIn('/artwork/custom/grid.jpg', last_plan['images']['grid'])
            self.assertIn('/artwork/custom/hero.jpg', last_plan['images']['hero'])
            self.assertIn('/artwork/source-wide.jpg', last_plan['images']['wide'])
            self.assertEqual(Path(self.home, 'devkit-game/MyGame/.frame-artwork/artwork/grid.jpg').read_bytes(), custom_grid_jpg)
            self.assertEqual(Path(self.home, 'devkit-game/MyGame/.frame-artwork/artwork/wide.jpg').read_bytes(), sgdb_wide)

            # 5. Per-slot reset reverts ONLY grid to SteamGridDB and keeps hero custom.
            after_one = titles.reset_custom_artwork('MyGame', 'grid')
            self.assertEqual(after_one['custom_slots'], ['hero'])
            self.assertFalse(Path(self.home, 'devkit-game/MyGame/.frame-artwork/artwork/custom/grid.jpg').exists())
            self.assertEqual(Path(self.home, 'devkit-game/MyGame/.frame-artwork/artwork/grid.jpg').read_bytes(), sgdb_grid)
            self.assertEqual(Path(self.home, 'devkit-game/MyGame/.frame-artwork/artwork/hero.jpg').read_bytes(), custom_hero)

            # 6. Full reset clears all custom slots.
            after_all = titles.reset_custom_artwork('MyGame', None)
            self.assertEqual(after_all['custom_slots'], [])
            self.assertFalse(Path(self.home, 'devkit-game/MyGame/.frame-artwork/artwork/custom').exists())

    def test_android_app_upload_refresh_protection_and_reset_lifecycle(self):
        app_dir = Path(self.home, 'Applications/Android/org.test.app')
        app_dir.mkdir(parents=True)
        meta = {'package': 'org.test.app', 'label': 'Test App', 'version': '1.0',
                'instance': 2800000001, 'shortcut': 77, 'flatscreen': False}
        (app_dir / 'meta.json').write_text(json.dumps(meta), encoding='utf-8')
        # Fake APK parser script to avoid needing a full binary AndroidManifest.xml inside app.apk.
        fake_parser = ("import sys, types, json, base64\n"
                       "m = types.ModuleType('frame_apk')\n"
                       f"m.apk_info = lambda p: {{'package': 'org.test.app', 'label': 'Test App', 'icon_png': {PNG_BYTES!r}}}\n"
                       "sys.modules['frame_apk'] = m\n")
        custom_logo = make_png(128, 48)
        sgdb_logo = make_png(64, 24)

        with patch.object(android, 'ssh', side_effect=self.fake_ssh), \
                patch.object(android, 'shortcut_tool', side_effect=self.fake_shortcut_tool), \
                patch.object(android, '_apk_parser_script', return_value=fake_parser), \
                patch('frame_steamgriddb.lookup', return_value=({'logo': sgdb_logo}, [])):
            uploaded = android.set_custom_artwork('org.test.app', 'logo', custom_logo)
            self.assertEqual(uploaded['custom_slots'], ['logo'])
            self.assertEqual(Path(app_dir, 'artwork/custom/logo.png').read_bytes(), custom_logo)

            # Refresh & backfill never overwrite custom logo.
            refreshed = android.refresh_art('org.test.app', fill_only=False)
            self.assertEqual(refreshed['custom_artwork'], ['logo'])
            self.assertEqual(Path(app_dir, 'artwork/logo.png').read_bytes(), custom_logo)

            # Reset logo restores SteamGridDB logo.
            after_reset = android.reset_custom_artwork('org.test.app', 'logo')
            self.assertEqual(after_reset['custom_slots'], [])
            self.assertEqual(Path(app_dir, 'artwork/logo.png').read_bytes(), sgdb_logo)


class ServerEndpointTests(unittest.TestCase):
    def setUp(self):
        self.old_key = server.UI_KEY
        server.UI_KEY = 'test-ui-key'
        self.httpd = server.LoopbackServer(('127.0.0.1', 0), server.Handler)
        self.port = self.httpd.server_port
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self._stop)

    def _stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        server.UI_KEY = self.old_key

    def req(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        try:
            hdrs = {'Host': f'127.0.0.1:{self.port}'}
            if headers:
                hdrs.update(headers)
            conn.request(method, path, body=body, headers=hdrs)
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, dict(resp.getheaders()), data
        finally:
            conn.close()

    def auth(self, extra=None):
        h = {'X-Frame-UI': 'test-ui-key'}
        if extra:
            h.update(extra)
        return h

    def test_static_asset_and_auth_guards(self):
        code, headers, body = self.req('GET', '/custom-artwork.js')
        self.assertEqual(code, 200)
        self.assertIn('text/javascript', headers.get('Content-Type', ''))
        self.assertIn(b'FrameCustomArtwork', body)

        self.assertEqual(self.req('GET', '/api/artwork/custom?kind=title&id=MyGame')[0], 403)
        self.assertEqual(self.req('GET', '/api/artwork/custom/image?kind=title&id=MyGame&slot=grid')[0], 403)
        self.assertEqual(self.req('POST', '/api/artwork/custom', b'{}', {'Content-Type': 'application/json'})[0], 403)

    def test_validation_errors_on_bad_params_format_and_size(self):
        for path in (
            '/api/artwork/custom?kind=bad&id=MyGame',
            '/api/artwork/custom?kind=title&id=../evil',
            '/api/artwork/custom?kind=android&id=not-a-package',
            '/api/artwork/custom/image?kind=title&id=MyGame&slot=bogus',
        ):
            code, _, body = self.req('GET', path, headers=self.auth())
            self.assertEqual(code, 400, (path, body))

        # Empty upload -> 400
        code, _, body = self.req('POST', '/api/artwork/custom?kind=title&id=MyGame&slot=grid',
                                 body=b'', headers=self.auth({'Content-Type': 'image/png'}))
        self.assertEqual(code, 400)
        self.assertIn('empty', json.loads(body)['error'].lower())

        # Unsupported format -> 400
        code, _, body = self.req('POST', '/api/artwork/custom?kind=title&id=MyGame&slot=grid',
                                 body=b'<svg></svg>', headers=self.auth({'Content-Type': 'image/svg+xml'}))
        self.assertEqual(code, 400)
        self.assertIn('Unsupported image format', json.loads(body)['error'])

        # Oversized Content-Length -> 413 without needing SSH
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        try:
            conn.putrequest('POST', '/api/artwork/custom?kind=title&id=MyGame&slot=grid')
            conn.putheader('Host', f'127.0.0.1:{self.port}')
            conn.putheader('X-Frame-UI', 'test-ui-key')
            conn.putheader('Content-Type', 'image/png')
            conn.putheader('Content-Length', str(art.MAX_IMAGE + 1))
            conn.endheaders()
            resp = conn.getresponse()
            body = resp.read()
            self.assertEqual(resp.status, 413)
            self.assertIn('12 MiB', json.loads(body)['error'])
        finally:
            conn.close()

    def test_get_upload_image_and_reset_routes_for_titles_and_android(self):
        fake_title_status = {'kind': 'title', 'id': 'MyGame', 'name': 'My Game', 'custom_slots': ['grid'], 'slots': []}
        fake_android_status = {'kind': 'android', 'id': 'org.test.app', 'name': 'Test App', 'custom_slots': [], 'slots': []}

        with patch.object(server, 'ensure_master'), \
                patch.object(titles, 'artwork_status', return_value=fake_title_status) as t_status, \
                patch.object(titles, 'artwork_image', return_value=(PNG_BYTES, 'image/png')) as t_img, \
                patch.object(titles, 'set_custom_artwork', return_value=dict(fake_title_status)) as t_set, \
                patch.object(titles, 'reset_custom_artwork', return_value=dict(fake_title_status, custom_slots=[])) as t_reset, \
                patch.object(android, 'set_custom_artwork', return_value=dict(fake_android_status, custom_slots=['hero'])) as a_set, \
                patch.object(android, 'reset_custom_artwork', return_value=dict(fake_android_status)) as a_reset:
            # GET metadata
            code, _, body = self.req('GET', '/api/artwork/custom?kind=title&id=MyGame', headers=self.auth())
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(body)['id'], 'MyGame')
            t_status.assert_called_once_with('MyGame')

            # GET preview image
            code, headers, body = self.req('GET', '/api/artwork/custom/image?kind=title&id=MyGame&slot=grid', headers=self.auth())
            self.assertEqual(code, 200)
            self.assertEqual(headers.get('Content-Type'), 'image/png')
            self.assertEqual(body, PNG_BYTES)
            t_img.assert_called_once_with('MyGame', 'grid')

            # Raw binary POST upload (title)
            code, _, body = self.req('POST', '/api/artwork/custom?kind=title&id=MyGame&slot=grid',
                                     body=PNG_BYTES, headers=self.auth({'Content-Type': 'image/png'}))
            self.assertEqual(code, 200)
            self.assertIn('Updated Vertical cover (Grid)', json.loads(body)['message'])
            t_set.assert_called_once_with('MyGame', 'grid', PNG_BYTES)

            # JSON base64 POST upload (android)
            payload = json.dumps({
                'action': 'upload', 'kind': 'android', 'id': 'org.test.app', 'slot': 'hero',
                'data': 'data:image/jpeg;base64,' + base64.b64encode(JPG_BYTES).decode(),
            }).encode()
            code, _, body = self.req('POST', '/api/artwork/custom', body=payload,
                                     headers=self.auth({'Content-Type': 'application/json'}))
            self.assertEqual(code, 200)
            self.assertIn('Hero background', json.loads(body)['message'])
            a_set.assert_called_once_with('org.test.app', 'hero', JPG_BYTES)

            # Per-slot reset (title)
            payload = json.dumps({'action': 'reset', 'kind': 'title', 'id': 'MyGame', 'slot': 'grid'}).encode()
            code, _, body = self.req('POST', '/api/artwork/custom', body=payload,
                                     headers=self.auth({'Content-Type': 'application/json'}))
            self.assertEqual(code, 200)
            self.assertIn('Reset Vertical cover (Grid) to Auto', json.loads(body)['message'])
            t_reset.assert_called_once_with('MyGame', 'grid')

            # Full reset (android)
            payload = json.dumps({'action': 'reset', 'kind': 'android', 'id': 'org.test.app', 'all': True}).encode()
            code, _, body = self.req('POST', '/api/artwork/custom', body=payload,
                                     headers=self.auth({'Content-Type': 'application/json'}))
            self.assertEqual(code, 200)
            self.assertIn('Reset all artwork slots to Auto', json.loads(body)['message'])
            a_reset.assert_called_once_with('org.test.app', None)

        with patch.object(server, 'ensure_master'), patch.object(titles, 'artwork_image', return_value=None):
            code, _, _ = self.req('GET', '/api/artwork/custom/image?kind=title&id=MyGame&slot=logo', headers=self.auth())
            self.assertEqual(code, 404)


class PackagingAndUITests(unittest.TestCase):
    def test_index_loads_custom_artwork_module_and_packaging_includes_it(self):
        page = (ROOT / 'ui/index.html').read_text(encoding='utf-8')
        store_ui = (ROOT / 'ui/store-ui.js').read_text(encoding='utf-8')
        self.assertIn('<script src="/custom-artwork.js"></script>', page)
        self.assertLess(page.index('async function api('), page.index('<script src="/custom-artwork.js"></script>'))
        self.assertIn('data-title="artwork"', page)
        self.assertIn('data-and="artwork"', store_ui)
        checker = (ROOT / 'app/build/check-resources.js').read_text(encoding='utf-8')
        self.assertIn('"ui/custom-artwork.js"', checker)

    @unittest.skipUnless(shutil.which('node'), 'Node tests UI module behavior')
    def test_node_ui_contract_and_syntax(self):
        subprocess.run(['node', '--check', str(ROOT / 'ui/custom-artwork.js')], check=True)
        subprocess.run(['node', '--test', str(ROOT / 'tests/custom_artwork_ui.cjs')], check=True)


if __name__ == '__main__':
    unittest.main()
