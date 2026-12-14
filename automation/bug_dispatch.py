#!/usr/bin/env python3
"""One local poll; only an admitted job can wake the configured T3 webhook."""
import argparse
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import stat
import sqlite3
import subprocess
import time
from urllib.parse import urlsplit

from bug_intake import Queue, REPO

REQUIRED = {'repository', 'checkout', 'database', 'lock', 'webhook_url', 'key_file'}
FALLBACK = {'fallback_webhook_url', 'fallback_key_file'}
FALLBACK_AFTER = 600


def private_file(path):
    path = Path(path)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('configuration and key must be owned private regular files')
    return path


def load_config(path):
    config = json.loads(private_file(path).read_text(encoding='utf-8'))
    if not isinstance(config, dict) or set(config) not in (REQUIRED, REQUIRED | FALLBACK):
        raise ValueError('invalid configuration fields')
    if config['repository'] != REPO:
        raise ValueError('wrong repository')
    for field in ('checkout', 'database', 'lock', 'key_file', 'fallback_key_file'):
        if field not in config:
            continue
        value = config[field]
        if not isinstance(value, str) or not Path(value).is_absolute():
            raise ValueError('paths must be absolute')
    for field in ('webhook_url', 'fallback_webhook_url'):
        if field not in config:
            continue
        webhook = config[field]
        if not isinstance(webhook, str) or any(ord(c) < 32 or ord(c) == 127 for c in webhook):
            raise ValueError('webhook must be a fixed HTTPS URL')
        url = urlsplit(webhook)
        if url.scheme != 'https' or not url.hostname or url.username or url.password or url.fragment:
            raise ValueError('webhook must be a fixed HTTPS URL')
    if 'fallback_webhook_url' in config:
        def endpoint(webhook):
            url = urlsplit(webhook)
            return url.hostname.lower(), url.port or 443, url.path.rstrip('/') or '/', url.query
        if endpoint(config['fallback_webhook_url']) == endpoint(config['webhook_url']):
            raise ValueError('fallback must be a different webhook')
    return config


def load_key(path):
    key = private_file(path).read_bytes().strip()
    if len(key) < 32:
        raise ValueError('operator key is too short')
    return key


def hmac_key_block(key):
    # HMAC-SHA256 hashes keys over 64 bytes and zero-pads shorter ones, so keys that differ
    # only that way sign identically.
    return (hashlib.sha256(key).digest() if len(key) > 64 else key).ljust(64, b'\0')


def load_fallback_key(path, primary_key):
    # Compare what HMAC signs with, not paths: a copied, hard-linked or HMAC-equivalent
    # primary key must not sign fallback wakes.
    key = load_key(path)
    if hmac.compare_digest(hmac_key_block(key), hmac_key_block(primary_key)):
        raise ValueError('fallback must have its own key')
    return key


def verify_checkout(path):
    def git(*args):
        return subprocess.check_output(['git', '-C', path, *args], stderr=subprocess.DEVNULL,
                                       timeout=10, text=True, encoding='utf-8', errors='replace').strip()
    if git('remote', 'get-url', 'origin') not in (
            'https://github.com/saphid/frame-control.git', 'https://github.com/saphid/frame-control',
            'git@github.com:saphid/frame-control.git'):
        raise ValueError('wrong checkout remote')
    if git('status', '--porcelain'):
        raise ValueError('checkout must be clean')


def send(url, body, key):
    target = urlsplit(url)
    connection = http.client.HTTPSConnection(target.hostname, target.port or 443, timeout=15)
    try:
        request_target = (target.path or '/') + ('?' + target.query if target.query else '')
        connection.request('POST', request_target, body,
                           {'Content-Type': 'application/json',
                            'X-Hub-Signature-256': 'sha256=' + hmac.new(key, body, hashlib.sha256).hexdigest()})
        # Do not follow redirects or log/read a private response body.
        return connection.getresponse().status
    finally:
        connection.close()


def dispatch(queue, url, key, now=None, sender=send, fallback=None):
    """Wake the primary webhook for a new job, or the fallback for a primary that never started.

    `fallback` is an optional (url, key) pair for a second signed task on the same model.
    Without it, there is one delivery per lease, never replayed.
    """
    now = int(time.time()) if now is None else now

    def wake_fallback():
        job = queue.begin_fallback(now, FALLBACK_AFTER) if fallback is not None else None
        return None if job is None else 'fallback-' + deliver(queue, job, 'fallback', *fallback, sender)

    outcome = wake_fallback()
    if outcome is not None:
        return outcome
    job = queue.claim(now)
    if job is None:
        return 'idle'
    # Commit BEFORE any network I/O. A crash here sacrifices availability, never retries a wake.
    with queue.connect() as db:
        db.execute("INSERT INTO dispatches(report_id,lease,started,outcome,route) VALUES(?,?,?,?,'primary')",
                   (job['id'], job['lease'], now, 'uncertain'))
    outcome = deliver(queue, job, 'primary', url, key, sender)
    # A rejected primary wake started no worker, so the fallback can go straight away.
    return (outcome == 'rejected' and wake_fallback()) or outcome


def deliver(queue, job, route, url, key, sender):
    """One signed POST for an already-journaled dispatch; records the outcome."""
    body = json.dumps({'id': job['id'], 'lease': job['lease'], 'route': route},
                      separators=(',', ':')).encode()
    status = None
    try:
        raw_status = sender(url, body, key)
        if type(raw_status) is int:
            status = raw_status
            outcome = 'accepted' if 200 <= status < 300 else 'rejected'
        else:
            outcome = 'uncertain'
    except (OSError, http.client.HTTPException, ValueError):
        outcome = 'uncertain'
    with queue.connect() as db:
        db.execute('UPDATE dispatches SET outcome=?,status=? WHERE report_id=?',
                   (outcome, status, job['id']))
    return outcome


def main():
    import fcntl  # The systemd dispatcher runs on Linux; queue tests also run on Windows.
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        config = load_config(args.config)
        # Bad keys refuse before the lock, checkout or database is touched.
        key = load_key(config['key_file'])
        fallback = None
        if 'fallback_webhook_url' in config:
            fallback = (config['fallback_webhook_url'], load_fallback_key(config['fallback_key_file'], key))
        # The lock covers checkout checks, claim, journal and the entire bounded network request.
        with open(config['lock'], 'a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            verify_checkout(config['checkout'])
            queue = Queue(config['database'])
            dispatch(queue, config['webhook_url'], key, fallback=fallback)
    except (ValueError, OSError, sqlite3.Error, subprocess.SubprocessError):
        # URLs, credentials, reports, and exception strings must never enter journal logs.
        parser.exit(1, 'dispatcher failed; inspect private configuration and queue locally\n')


if __name__ == '__main__':
    main()
