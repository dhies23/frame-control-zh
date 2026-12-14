"""The speech model for on-device voice input (ui/voice-input.js). Python stdlib only.

Voice input turns speech into text on this computer with OpenAI's Whisper (tiny,
8-bit ONNX; it writes English), run in the page by transformers.js (bundled in
ui/vendor/transformers-4.3.2). The model is about 44 MB, so it isn't in the
installer: the first press of a microphone button downloads it once from Hugging
Face, at a pinned revision, and every file is checked against its SHA-256 here
before the page may load it. Audio never leaves the computer. docs/privacy.md.
"""
import hashlib
import json
import os
import shutil
import threading
import urllib.request

import frame_host

REPO = 'onnx-community/whisper-tiny'
REVISION = 'ff4177021cc41f7db950912b73ea4fdf7d01d8e7'
BASE = f'https://huggingface.co/{REPO}/resolve/{REVISION}/'
# path: (bytes, sha256). Only these files are fetched, kept and served.
FILES = {
    'config.json': (2243, '46aeea0a406afbeb563fc8e59ca10609203df4299af6a83f73752fef369efd2d'),
    'generation_config.json': (3772, 'f5c67e5a4f7102f8cb4d058bc95da276bbc19eeec997267c3bb0f25ef68facd1'),
    'preprocessor_config.json': (339, 'a6a76d28c93edb273669eb9e0b0636a2bddbb1272c3261e47b7ca6dfdbac1b8d'),
    'tokenizer.json': (2480466, '27fc476bfe7f17299480be2273fc0608e4d5a99aba2ab5dec5374b4482d1a566'),
    'tokenizer_config.json': (282683, '2a4c4281cf9f51ac6ccc406fdc711a087afe6530f671fa7b80953edc498275ce'),
    'onnx/encoder_model_quantized.onnx': (10124990, '2af4a414ca47aa30f61246017e5fe82b0a8d229281d1255ba666a2a7f6b84d19'),
    'onnx/decoder_model_merged_quantized.onnx': (30719241, '25e807a962b6349356d0ea5d0dfe530b7e5bf0e2a484aeca0359d03143faddd3'),
}
TOTAL = sum(size for size, _ in FILES.values())
MARKER = 'verified.json'

_lock = threading.Lock()
_job = {'running': False, 'done': 0, 'error': None}


def model_dir():
    return frame_host.data_dir('voice-model', REVISION)


def _ready(folder=None):
    """True when every file is in place and was verified (sizes are rechecked; hashes were
    checked as each file arrived, and the marker records them)."""
    folder = folder or model_dir()
    try:
        marker = json.loads((folder / MARKER).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    if marker != {path: sha for path, (_, sha) in FILES.items()}:
        return False
    return all((folder / path).is_file() and (folder / path).stat().st_size == size
               for path, (size, _) in FILES.items())


def state():
    with _lock:
        if _ready():
            return {'status': 'ready', 'bytes': TOTAL}
        if _job['running']:
            return {'status': 'downloading', 'bytes': TOTAL, 'done': _job['done']}
        if _job['error']:
            return {'status': 'error', 'bytes': TOTAL, 'error': _job['error']}
        return {'status': 'missing', 'bytes': TOTAL}


def _fetch(path, size, sha, dest, progress, opener=urllib.request.urlopen):
    tmp = dest.with_name(dest.name + '.part')
    digest, got = hashlib.sha256(), 0
    request = urllib.request.Request(BASE + path, headers={'User-Agent': 'Frame-Control'})
    with opener(request, timeout=60) as response, open(tmp, 'wb') as out:
        if not response.geturl().startswith('https://'):
            raise ValueError('the speech model download left HTTPS')
        while True:
            chunk = response.read(1 << 16)
            if not chunk:
                break
            got += len(chunk)
            if got > size:
                raise ValueError(f'{path} is bigger than expected')
            digest.update(chunk)
            out.write(chunk)
            progress(len(chunk))
    if got != size or digest.hexdigest() != sha:
        tmp.unlink(missing_ok=True)
        raise ValueError(f"{path} didn't match its checksum")
    os.replace(tmp, dest)


def _download(opener):
    folder = model_dir()
    try:
        shutil.rmtree(folder, ignore_errors=True)  # a partial or older copy starts over
        (folder / 'onnx').mkdir(parents=True, exist_ok=True)

        def progress(n):
            with _lock:
                _job['done'] += n
        for path, (size, sha) in FILES.items():
            _fetch(path, size, sha, folder / path, progress, opener)
        (folder / MARKER).write_text(json.dumps({p: s for p, (_, s) in FILES.items()}), encoding='utf-8')
        error = None
    except Exception as e:  # network, disk or checksum: the page shows it and can try again
        shutil.rmtree(folder, ignore_errors=True)
        error = f"Couldn't download the speech model: {e}"
    with _lock:
        _job.update(running=False, error=error)


def download(body=None, opener=urllib.request.urlopen, wait=False):
    """POST /api/voice: start the one-time download (if it isn't there or running already)."""
    t = None
    with _lock:
        if not _job['running'] and not _ready():
            _job.update(running=True, done=0, error=None)
            t = threading.Thread(target=_download, args=(opener,), daemon=True)
            t.start()
    if t and wait:
        t.join()
    return state()


def model_file(path):
    """The verified file for a /voice-model/<REPO>/<path> request, or None."""
    if path not in FILES or not _ready():
        return None
    return model_dir() / path
