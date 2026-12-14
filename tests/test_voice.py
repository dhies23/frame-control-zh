"""Voice input's speech model download (ui/frame_voice.py) and its vendored runtime.

Run: python3 -m unittest discover -s tests -p "test_voice.py"
"""
import sandbox  # noqa: F401  (first: keeps tests off real data and services)
import hashlib
import io
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ui"))

import frame_voice  # noqa: E402

VENDOR = ROOT / "ui" / "vendor" / "transformers-4.3.2"
# The vendored files, exactly as npm ships them (ui/vendor/transformers-4.3.2/README.md).
VENDOR_SHA256 = {
    "transformers.min.js": "8b5a3171f8876bab2b1820a7d65eb87628e3d30bb5ea85b9dd398e76eb34decb",
    "ort-wasm-simd-threaded.mjs": "c57ca56328877353a575e51bbca6f18450027d6c9bf2307a2cb2c41363b4de9f",
    "ort-wasm-simd-threaded.wasm": "06ba057753da3847e4c24f02d91ab133455b0817c69a44993a9a53a2146df9e3",
}


class FakeResponse(io.BytesIO):
    def __init__(self, data, url):
        super().__init__(data)
        self._url = url

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class ModelDownload(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(frame_voice.model_dir(), ignore_errors=True)
        frame_voice._job.update(running=False, done=0, error=None)
        self.data = {"config.json": b'{"model_type":"whisper"}', "onnx/encoder_model_quantized.onnx": b"\x08\x01onnx" * 100}
        pins = {p: (len(d), hashlib.sha256(d).hexdigest()) for p, d in self.data.items()}
        self.patch = mock.patch.multiple(frame_voice, FILES=pins, TOTAL=sum(s for s, _ in pins.values()))
        self.patch.start()
        self.requested = []

    def tearDown(self):
        self.patch.stop()
        shutil.rmtree(frame_voice.model_dir(), ignore_errors=True)
        frame_voice._job.update(running=False, done=0, error=None)

    def opener(self, serve=None, final_url=None):
        def open_(request, timeout=None):
            path = request.full_url[len(frame_voice.BASE):]
            self.requested.append(request.full_url)
            body = (serve or self.data).get(path, b"")
            return FakeResponse(body, final_url or "https://cas-bridge.xethub.hf.co/" + path)
        return open_

    def test_downloads_once_from_the_pinned_revision_and_serves_only_verified_files(self):
        self.assertEqual(frame_voice.state()["status"], "missing")
        self.assertIsNone(frame_voice.model_file("config.json"))
        s = frame_voice.download({}, opener=self.opener(), wait=True)
        self.assertEqual(s, {"status": "ready", "bytes": frame_voice.TOTAL})
        self.assertTrue(all(u.startswith(f"https://huggingface.co/onnx-community/whisper-tiny/resolve/{frame_voice.REVISION}/")
                            for u in self.requested))
        self.assertEqual(frame_voice.model_file("config.json").read_bytes(), self.data["config.json"])
        for bad in ("verified.json", "../config.json", "onnx/../config.json", "tokenizer.json"):
            self.assertIsNone(frame_voice.model_file(bad), bad)
        frame_voice.download({}, opener=self.opener(), wait=True)
        self.assertEqual(len(self.requested), 2, "a second press doesn't download again")
        self.assertFalse(list(frame_voice.model_dir().rglob("*.part")))

    def test_a_wrong_or_oversized_file_keeps_nothing_and_can_be_retried(self):
        tampered = {**self.data, "onnx/encoder_model_quantized.onnx": b"\x08\x01evil" * 100}
        s = frame_voice.download({}, opener=self.opener(tampered), wait=True)
        self.assertEqual(s["status"], "error")
        self.assertIn("didn't match its checksum", s["error"])
        self.assertFalse(frame_voice.model_dir().exists())
        self.assertIsNone(frame_voice.model_file("config.json"))

        bigger = {**self.data, "config.json": self.data["config.json"] + b" " * 10}
        s = frame_voice.download({}, opener=self.opener(bigger), wait=True)
        self.assertIn("bigger than expected", s["error"])

        s = frame_voice.download({}, opener=self.opener(), wait=True)
        self.assertEqual(s["status"], "ready")

    def test_never_over_plain_http_and_network_errors_are_reported(self):
        s = frame_voice.download({}, opener=self.opener(final_url="http://example.com/x"), wait=True)
        self.assertIn("left HTTPS", s["error"])

        def offline(request, timeout=None):
            raise OSError("Network is unreachable")
        s = frame_voice.download({}, opener=offline, wait=True)
        self.assertEqual(s["status"], "error")
        self.assertIn("Network is unreachable", s["error"])

    def test_a_changed_pin_or_a_truncated_file_isnt_ready(self):
        frame_voice.download({}, opener=self.opener(), wait=True)
        (frame_voice.model_dir() / "config.json").write_bytes(b"{}")
        self.assertEqual(frame_voice.state()["status"], "missing")
        frame_voice.download({}, opener=self.opener(), wait=True)
        self.assertEqual(frame_voice.state()["status"], "ready")
        with mock.patch.dict(frame_voice.FILES, {"config.json": (len(self.data["config.json"]), "0" * 64)}):
            self.assertEqual(frame_voice.state()["status"], "missing")


class Pins(unittest.TestCase):
    def test_model_pins_cover_what_the_worker_loads(self):
        self.assertEqual(set(frame_voice.FILES), {
            "config.json", "generation_config.json", "preprocessor_config.json", "tokenizer.json",
            "tokenizer_config.json", "onnx/encoder_model_quantized.onnx", "onnx/decoder_model_merged_quantized.onnx"})
        self.assertEqual(frame_voice.TOTAL, 43613734)
        self.assertRegex(frame_voice.REVISION, r"^[0-9a-f]{40}$")
        worker = (ROOT / "ui" / "voice-worker.js").read_text(encoding="utf-8")
        self.assertIn('pipeline("automatic-speech-recognition", "onnx-community/whisper-tiny", { dtype: "q8", device: "wasm" })', worker)
        self.assertIn("env.allowRemoteModels = false;", worker)

    def test_vendored_runtime_is_exactly_the_pinned_files(self):
        for name, sha in VENDOR_SHA256.items():
            with self.subTest(name=name):
                self.assertEqual(hashlib.sha256((VENDOR / name).read_bytes()).hexdigest(), sha)
        for licence in ("TRANSFORMERS-LICENSE.txt", "ONNXRUNTIME-LICENSE.txt"):
            self.assertTrue((VENDOR / licence).is_file())

    def test_packaged_desktop_app_includes_voice_input(self):
        import json
        pkg = json.loads((ROOT / "app" / "package.json").read_text(encoding="utf-8"))
        entry = next(e for e in pkg["build"]["extraResources"] if e["from"] == "../ui/vendor/transformers-4.3.2")
        for name in VENDOR_SHA256:
            self.assertIn(name, entry["filter"])
        self.assertIn("NSMicrophoneUsageDescription", pkg["build"]["mac"]["extendInfo"])
        check = (ROOT / "app" / "build" / "check-resources.js").read_text(encoding="utf-8")
        for rel in ("ui/voice-input.js", "ui/voice-worker.js", "ui/thanks-card.js", "ui/frame_voice.py",
                    "ui/vendor/transformers-4.3.2/ort-wasm-simd-threaded.wasm"):
            self.assertIn(f'"{rel}"', check)


@unittest.skipUnless(shutil.which("node"), "Node checks the page modules")
class PageModules(unittest.TestCase):
    def test_voice_input_and_thanks_card(self):
        for name in ("voice_input.cjs", "thanks_card.cjs", "what_next_card.cjs"):
            with self.subTest(name=name):
                result = subprocess.run(["node", "--test", str(ROOT / "tests" / name)], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
