"""Whether a newly installed version works about as well as the one before it, sent
once per update as the coarse usage event update_health (docs/privacy.md,
docs/releasing.md "Health after an update").

The desktop app (app/update-health.js) knows whether each start of the new version
reached the page and kept running, and counts crash loops; it passes a pending
report in $FRAME_CONTROL_UPDATE_HEALTH. This server adds what only it sees: whether a
headset connected and installs worked in this session, compared with this computer's
own record for the version before. Local counts stay in update-health.json in the
telemetry folder; the event carries only the fixed fields in FIELDS.
"""
import json
import os
import re
import threading
import time

import frame_telemetry

STATE = frame_telemetry.STATE / 'update-health.json'
WINDOW = 5 * 60          # seconds the page must be up before a start counts as working
KEEP_VERSIONS = 4
KEEP_SENT = 20
VERSION_RE = re.compile(r'\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?')
# Everything update_health may carry besides the common properties (frame_telemetry.common).
FIELDS = ('from_version', 'to_version', 'started_ok', 'crash_loop', 'rolled_back', 'bad_launches',
          'connected_ok', 'installs_ok')

_lock = threading.RLock()
_started = time.monotonic()
session = {'page': False, 'connected': False, 'installs_ok': 0, 'installs_failed': 0, 'counted': False}


def _version(v):
    return v if isinstance(v, str) and len(v) <= 40 and VERSION_RE.fullmatch(v) else None


def pending():
    """The app's report from the environment, checked field by field, or None."""
    try:
        raw = json.loads(os.environ.get('FRAME_CONTROL_UPDATE_HEALTH') or 'null')
    except ValueError:
        return None
    if not isinstance(raw, dict):
        return None
    frm, to = _version(raw.get('from')), _version(raw.get('to'))
    if not frm or not to or frm == to:
        return None
    bad = raw.get('bad_launches')
    return {'from': frm, 'to': to, 'rolled_back': raw.get('rolled_back') is True,
            'crash_loop': raw.get('crash_loop') is True, 'started_ok': raw.get('started_ok') is True,
            'bad_launches': min(bad, 9) if type(bad) is int and bad >= 0 else 0}


def _load():
    try:
        with open(STATE, encoding='utf-8') as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    if not isinstance(d, dict):
        d = {}
    stats = d.get('stats') if isinstance(d.get('stats'), dict) else {}
    clean = {}
    for v, s in stats.items():
        if _version(v) and isinstance(s, dict):
            clean[v] = {k: s[k] if type(s.get(k)) is int and s[k] >= 0 else 0
                        for k in ('sessions', 'connected', 'installs_ok', 'installs_failed')}
    sent = [k for k in d.get('sent', []) if isinstance(k, str)] if isinstance(d.get('sent'), list) else []
    reports = [r for r in d.get('reports', []) if isinstance(r, dict)] if isinstance(d.get('reports'), list) else []
    return {'stats': clean, 'sent': sent[-KEEP_SENT:], 'reports': reports[-KEEP_SENT:]}


def _save(d):
    tmp = STATE.with_suffix('.tmp')
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(d, indent=1), encoding='utf-8')
        os.replace(tmp, STATE)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass


# ---- what this session saw (frame_telemetry and server.py call these) -----------

def note_page():
    session['page'] = True


def note_connected():
    session['connected'] = True


def note_install(ok, expected=False):
    """An install finished. Failures with an expected cause (cancelled, headset asleep) don't count."""
    if ok:
        session['installs_ok'] += 1
    elif not expected:
        session['installs_failed'] += 1


# ---- deciding and sending -------------------------------------------------------

def installs_ok(now, before):
    """Whether installs worked about as well as before: None with none tried; otherwise no
    more than a quarter more of them failing than this computer saw on the version before."""
    tried = now['installs_ok'] + now['installs_failed']
    if not tried:
        return None
    base_tried = before['installs_ok'] + before['installs_failed'] if before else 0
    base_failed = before['installs_failed'] if base_tried else 0
    base_tried = base_tried or 1
    # failed/tried <= base_failed/base_tried + 1/4, in whole numbers so exactly 25 points passes.
    return 4 * now['installs_failed'] * base_tried <= 4 * base_failed * tried + tried * base_tried


def connected_ok(connected, before):
    """True if a headset connected in this session; False if none did, but one did on the
    version before; None (left out) if none ever connected on either. Decided once the page
    has been up WINDOW seconds: a session is never kept waiting for a headset, since people
    whose headset won't connect tend to quit early."""
    if connected:
        return True
    return False if before and before['connected'] else None


def payload(report, *, started_ok, connected=None, installs=None):
    """The event's properties: only FIELDS, and the optional ones only when known."""
    p = {'from_version': report['from'], 'to_version': report['to'], 'started_ok': bool(started_ok),
         'crash_loop': bool(report['crash_loop']), 'rolled_back': bool(report['rolled_back']),
         'bad_launches': int(report['bad_launches'])}
    if connected is not None:
        p['connected_ok'] = bool(connected)
    if installs is not None:
        p['installs_ok'] = bool(installs)
    return p


def tick(now=None):
    """Called every minute or so: keeps this version's local counts current, and sends the
    pending report once its outcome is known. Returns the properties sent, or None."""
    up = (time.monotonic() if now is None else now) - _started
    version = frame_telemetry.app_version()
    with _lock:
        d = _load()
        loaded = json.dumps(d, sort_keys=True)
        _count_session(d, version, up)
        changed = json.dumps(d, sort_keys=True) != loaded
        r = pending()
        if not r or f"{r['from']}>{r['to']}" in d['sent']:
            if changed:
                _save(d)
            return None
        before = d['stats'].get(r['from'])
        props = None
        if r['crash_loop'] or r['rolled_back']:
            # Settled already: it kept failing to start, or the user went back to the older version.
            props = payload(r, started_ok=r['started_ok'] and not r['crash_loop'])
        elif r['to'] == version and session['page'] and up >= WINDOW:
            props = payload(r, started_ok=True, connected=connected_ok(session['connected'], before),
                            installs=installs_ok(session, before))
        if props is None:
            if changed:
                _save(d)
            return None
        d['sent'] = (d['sent'] + [f"{r['from']}>{r['to']}"])[-KEEP_SENT:]
        d['reports'] = (d['reports'] + [dict(props, at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()))])[-KEEP_SENT:]
        _save(d)
    frame_telemetry.capture('update_health', props)
    return props


def _count_session(d, version, up):
    """This session's counts go into the running version's totals once the page has been up
    for WINDOW; after that, at every tick, so later connections and installs count too."""
    if not _version(version) or not session['page'] or up < WINDOW:
        return
    stats = d['stats']
    base = stats.setdefault(version, {'sessions': 0, 'connected': 0, 'installs_ok': 0, 'installs_failed': 0})
    if not session['counted']:
        session['counted'] = {'base': dict(base)}
        session['counted']['base']['sessions'] += 1
    b = session['counted']['base']
    stats[version] = {'sessions': b['sessions'], 'connected': b['connected'] + (1 if session['connected'] else 0),
                      'installs_ok': b['installs_ok'] + session['installs_ok'],
                      'installs_failed': b['installs_failed'] + session['installs_failed']}
    for v in sorted(stats, key=lambda v: [int(x) for x in v.split('-')[0].split('.')])[:-KEEP_VERSIONS]:
        stats.pop(v, None)
