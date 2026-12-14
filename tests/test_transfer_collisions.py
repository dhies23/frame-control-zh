"""Run both transfer commands against a disposable local stand-in for the Frame."""
import sandbox  # noqa: F401
import concurrent.futures
import io
import os
import shutil
import sys
import tempfile
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ui'))
import server
from server_ssh import Download
from test_large_transfer import _wait_job


@unittest.skipIf(os.name == 'nt', 'POSIX receiver')
class TransferCollisions(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.downloads = self.home / 'Downloads'
        self.downloads.mkdir()
        self.name = "a film's $cut.bin"
        self.original = self.downloads / self.name
        self.original.write_bytes(b'original')
        self.sources = []
        for index in range(2):
            source = self.home / str(index) / self.name
            source.parent.mkdir()
            source.write_bytes(bytes([index]) * 16384)
            self.sources.append(source)
        shell = 'cd "$HOME" || exit 1; shift; if [ "$#" = 1 ]; then exec sh -c "$1"; else exec "$@"; fi'
        stack.enter_context(patch.dict(os.environ, {'HOME': str(self.home), 'FRAME_CONTROL_APP': '1'}))
        stack.enter_context(patch.object(server, 'SSH', ['sh', '-c', shell, 'sh']))
        stack.enter_context(patch.object(server, 'FRAME', 'fixture'))
        stack.enter_context(patch.object(server, 'ensure_master'))
        stack.enter_context(patch.object(server, 'LINK', None))

    def check_sends(self):
        cancel = server._CancelHandle(threading.Event(), threading.Lock())
        progress = []

        def stop(stage, percent, **extra):
            progress.append(percent)
            if percent > 0:
                cancel.trigger()

        with self.assertRaises(server.JobCancelled):
            server.push_file(Download(self.sources[0], replace=True), report=stop, cancel=cancel)
        self.assertLess(max(progress), 100)
        self.assertEqual(self.original.read_bytes(), b'original')
        self.assertEqual(list(self.downloads.iterdir()), [self.original])

        with concurrent.futures.ThreadPoolExecutor(2) as workers:
            messages = list(workers.map(server.push_file, self.sources))
        self.assertEqual(self.original.read_bytes(), b'original')
        copies = {f"a film's $cut ({index}).bin" for index in (1, 2)}
        self.assertEqual({path.name for path in self.downloads.iterdir()}, copies | {self.name})
        for source, message in zip(self.sources, messages):
            actual = next(name for name in copies if (self.downloads / name).read_bytes() == source.read_bytes())
            self.assertIn(f'~/Downloads/{actual}', message)

        message = server.push_file(Download(self.sources[1], replace=True))
        self.assertIn(f'~/Downloads/{self.name}', message)
        self.assertEqual(self.original.read_bytes(), self.sources[1].read_bytes())
        self.assertEqual({path.name for path in self.downloads.iterdir()}, copies | {self.name})

    @patch.object(server, '_rsync_supports_progress2', return_value=False)
    def test_stream_cancel_concurrent_sends_and_replace(self, _probe):
        self.check_sends()

    @unittest.skipUnless(shutil.which('rsync'), 'rsync required')
    def test_rsync_cancel_concurrent_sends_and_replace(self):
        if not server._rsync_supports_progress2(shutil.which('rsync')):
            self.skipTest('rsync lacks progress2')
        self.check_sends()

    def test_cancel_while_reconnecting_before_publication(self):
        for replace in (False, True):
            with self.subTest(replace=replace):
                ready, resume = threading.Event(), threading.Event()

                def reconnect():
                    if list(self.downloads.glob('*.part')):
                        ready.set()
                        self.assertTrue(resume.wait(5))

                with patch.object(server, 'ensure_master', side_effect=reconnect):
                    job = server.transfer_local({'action': 'copy-local', 'path': str(self.sources[0]),
                                                 'replace': replace})['job']
                    try:
                        self.assertTrue(ready.wait(5))
                        self.assertTrue(server.cancel_job({'job': job})['cancelled'])
                    finally:
                        resume.set()
                    result = _wait_job(job)
                self.assertTrue(result.get('cancelled'), result)
                self.assertEqual(self.original.read_bytes(), b'original')
                self.assertEqual(list(self.downloads.iterdir()), [self.original])

    def test_cancel_cannot_be_accepted_after_publication_starts(self):
        ready, resume = threading.Event(), threading.Event()
        run = server.frame_host.run_ssh

        def dispatch(argv, **kwargs):
            if 'python3 -c' in argv[-1]:
                ready.set()
                self.assertTrue(resume.wait(5))
            return run(argv, **kwargs)

        with patch.object(server.frame_host, 'run_ssh', dispatch):
            job = server.transfer_local({'action': 'copy-local', 'path': str(self.sources[0])})['job']
            try:
                self.assertTrue(ready.wait(5))
                with self.assertRaises(server.Failure) as denied:
                    server.cancel_job({'job': job})
                self.assertEqual(denied.exception.status, 409)
                self.assertFalse(server.job_status('id=' + job).get('cancelling'))
            finally:
                resume.set()
                result = _wait_job(job)
        self.assertFalse(result.get('cancelled'))
        self.assertEqual(result['message'], "Sent to ~/Downloads/a film's $cut (1).bin")
        self.assertEqual(self.original.read_bytes(), b'original')

    def test_browser_requires_explicit_replace_and_reports_saved_name(self):
        def upload(mode):
            headers = {'X-Filename': quote(self.name), 'Content-Length': '7', 'X-Mode': mode}
            return server.Handler.upload(SimpleNamespace(headers=headers, rfile=io.BytesIO(b'payload')))

        result = upload('push')
        self.assertEqual(self.original.read_bytes(), b'original')
        self.assertEqual(result['message'], "Sent to ~/Downloads/a film's $cut (1).bin")
        self.assertEqual((self.downloads / "a film's $cut (1).bin").read_bytes(), b'payload')
        self.assertEqual(upload('push-replace')['message'], f'Sent to ~/Downloads/{self.name}')
        self.assertEqual(self.original.read_bytes(), b'payload')

    def test_desktop_replaces_only_for_boolean_true(self):
        body = {'action': 'copy-local', 'path': str(self.sources[0])}
        with self.assertRaises(server.Failure) as error:
            server.transfer_local(dict(body, replace='false'))
        self.assertEqual(error.exception.status, 400)
        kept = _wait_job(server.transfer_local(body)['job'])
        self.assertEqual(self.original.read_bytes(), b'original')
        self.assertEqual(kept['message'], "Sent to ~/Downloads/a film's $cut (1).bin")
        replaced = _wait_job(server.transfer_local(dict(body, replace=True))['job'])
        self.assertEqual(replaced['message'], f'Sent to ~/Downloads/{self.name}')
        self.assertEqual(self.original.read_bytes(), self.sources[0].read_bytes())

    def test_internal_copy_keeps_its_path(self):
        media = self.home / 'Videos' / 'FrameControl' / 'fixture'
        media.mkdir(parents=True)
        (media / self.name).write_bytes(b'old')
        server.push_file(self.sources[0], 'Videos/FrameControl/fixture/')
        self.assertEqual(list(media.iterdir()), [media / self.name])
        self.assertEqual((media / self.name).read_bytes(), self.sources[0].read_bytes())

    def test_occupied_directory_and_dangling_link_are_not_followed(self):
        self.original.unlink()
        self.original.mkdir()
        link = self.downloads / "a film's $cut (1).bin"
        link.symlink_to(self.home / 'missing')
        result = server.push_file(self.sources[0])
        self.assertIn("~/Downloads/a film's $cut (2).bin", result)
        self.assertTrue(link.is_symlink())
        self.assertFalse(link.exists())
        with self.assertRaises(server.Failure):
            server.push_file(Download(self.sources[1], replace=True))
        self.assertEqual(list(self.original.iterdir()), [])
        self.assertFalse(list(self.downloads.glob('*.part')))

    def test_numbered_multibyte_name_fits_the_receiver(self):
        source = self.home / ('界' * 83 + '.txt')
        source.write_bytes(b'new')
        (self.downloads / source.name).write_bytes(b'old')
        result = server.push_file(source)
        actual = '界' * 82 + ' (1).txt'
        self.assertEqual(result, f'Sent to ~/Downloads/{actual}')
        self.assertEqual((self.downloads / actual).read_bytes(), b'new')
        self.assertEqual((self.downloads / source.name).read_bytes(), b'old')
