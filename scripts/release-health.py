#!/usr/bin/env python3
"""Is a published release healthy? Compares its users with the previous release's in
PostHog and prints healthy, degraded, bad or unknown, with reasons (docs/releasing.md,
"Release health and withdrawal").

    POSTHOG_PERSONAL_API_KEY=... scripts/release-health.py v0.4.68 [--baseline v0.4.67]
    scripts/release-health.py v0.4.68 --metrics saved.json      # judge saved counts, no PostHog

It only reads. Every query is limited to properties.$lib = 'frame-control'. The
signals, each needing a minimum sample before it counts:

- update_health (ui/frame_update_health.py): the share of updated copies whose new
  version stayed up (started_ok), crash-looped, were rolled back, connected a headset,
  and installed as well as before. Fixed limits, and the baseline's rates when it has
  enough reports too.

healthy needs crash/start counts from update_health, or else both retention and install
failures; with less, the verdict is unknown even if what is known looks fine.
- Downgrades: copies that sent app_updated from this version to an older one.
- Retention: of the copies first seen on the version at least RETURN_DAYS ago, the share
  that opened Frame Control again (any version) on a later day within RETURN_DAYS.
- Install failures: install_finished with ok false, leaving out expected causes (headset
  asleep or not set up, cancelled, ...), against the baseline's rate.

frame_connected isn't used: it is sent once per headset and SteamOS build, not per app
version, so its rate says nothing about one release; update_health's connected_ok does.

Output: a summary on stderr and, on stdout (or --json FILE), one JSON object that the
release train reads: schema, version, baseline, verdict, reasons, signals, action. Exit
status: 0 healthy, 10 unknown, 11 degraded, 12 bad, 1 on an error. Nothing here
withdraws a release; scripts/withdraw-release.py does, and only when told to.
"""
import argparse
import json
import math
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

SCHEMA = 1
PROJECT = '343535'
HOST = 'https://us.posthog.com'
REPO = 'saphid/frame-control'
RETURN_DAYS = 3
WINDOW_DAYS = 30           # how far back events are read for each version
EXIT = {'healthy': 0, 'unknown': 10, 'degraded': 11, 'bad': 12}
# The smallest samples a signal needs before it counts.
MIN = {'update_health': 20, 'connected': 20, 'adopters': 30, 'retention': 30, 'installs': 50, 'install_ids': 10}
# install_finished causes that are not Frame Control's fault (ui/frame_telemetry.py
# EXPECTED_CATEGORIES and NON_EXCEPTION_CATEGORIES).
EXPECTED_FAILURES = ('frame_unreachable', 'frame_not_set_up', 'frame_auth', 'apk_needs_newer_android',
                     'cancelled', 'desktop_closed', 'flatpak_wrong_arch', 'rdp_client_missing')
VERSION_RE = re.compile(r'\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?')


def version_key(v):
    m = re.fullmatch(r'(\d+)\.(\d+)\.(\d+)(?:-(.+))?', v)
    return (int(m[1]), int(m[2]), int(m[3]), 0 if m[4] else 1, m[4] or '') if m else (-1,)


def clean_version(v):
    v = str(v or '').strip()
    v = v[1:] if v[:1] in 'vV' else v
    if not VERSION_RE.fullmatch(v):
        raise SystemExit(f'not a version: {v!r}')
    return v


# ---- reading PostHog ----------------------------------------------------------

def hogql(query, *, key, host=HOST, project=PROJECT):
    """Rows of a read-only HogQL query."""
    body = json.dumps({'query': {'kind': 'HogQLQuery', 'query': query}}).encode()
    req = urllib.request.Request(f'{host}/api/projects/{project}/query/', data=body, method='POST',
                                 headers={'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.load(r).get('results') or []
    except urllib.error.HTTPError as e:
        raise SystemExit(f'PostHog answered HTTP {e.code}: {e.read()[:300].decode("utf-8", "replace")}')


def collect(version, baseline, query):
    """The counts the verdict is made from, for both versions. query(hogql) -> rows."""
    lib = "properties.$lib = 'frame-control'"
    since = f'timestamp > now() - INTERVAL {WINDOW_DAYS + RETURN_DAYS + 7} DAY'
    vs = f"('{version}', '{baseline}')"
    out = {v: {} for v in (version, baseline)}

    for row in query(f"""
        SELECT properties.to_version, count(),
               countIf(properties.started_ok = true), countIf(properties.crash_loop = true),
               countIf(properties.rolled_back = true),
               countIf(properties.connected_ok = true), countIf(properties.connected_ok = false),
               countIf(properties.installs_ok = true), countIf(properties.installs_ok = false)
        FROM events WHERE event = 'update_health' AND {lib} AND {since} AND properties.to_version IN {vs}
        GROUP BY properties.to_version"""):
        v, n, ok, loop, back, c_ok, c_bad, i_ok, i_bad = row
        out.setdefault(v, {})
        out[v]['update_health'] = {'n': n, 'started_ok': ok, 'crash_loop': loop, 'rolled_back': back,
                                   'connected_ok': c_ok, 'connected_bad': c_bad, 'installs_ok': i_ok,
                                   'installs_bad': i_bad}

    for v, n in query(f"""
        SELECT properties.app_version, uniq(distinct_id) FROM events
        WHERE {lib} AND {since} AND properties.app_version IN {vs} GROUP BY properties.app_version"""):
        out.setdefault(v, {})
        out[v]['adopters'] = n

    # Downgrades: app_updated says from_version; the older app_version is compared here.
    for frm, to, n in query(f"""
        SELECT properties.from_version, properties.app_version, uniq(distinct_id) FROM events
        WHERE event = 'app_updated' AND {lib} AND {since} AND properties.from_version IN {vs}
        GROUP BY properties.from_version, properties.app_version"""):
        if VERSION_RE.fullmatch(str(to or '')) and version_key(to) < version_key(frm):
            out.setdefault(frm, {})
            out[frm]['downgraded'] = out[frm].get('downgraded', 0) + n

    for v, eligible, returned in query(f"""
        SELECT v, countIf(first_seen < now() - INTERVAL {RETURN_DAYS} DAY),
               countIf(first_seen < now() - INTERVAL {RETURN_DAYS} DAY AND came_back)
        FROM (
            SELECT f.v AS v, f.distinct_id AS id, f.first_seen AS first_seen,
                   countIf(toDate(o.timestamp) > toDate(f.first_seen)
                           AND o.timestamp <= f.first_seen + INTERVAL {RETURN_DAYS} DAY) > 0 AS came_back
            FROM (SELECT properties.app_version AS v, distinct_id, min(timestamp) AS first_seen FROM events
                  WHERE {lib} AND {since} AND properties.app_version IN {vs}
                  GROUP BY v, distinct_id) AS f
            LEFT JOIN (SELECT distinct_id, timestamp FROM events
                       WHERE event = 'app_opened' AND {lib} AND {since}) AS o ON o.distinct_id = f.distinct_id
            GROUP BY v, id, first_seen)
        GROUP BY v"""):
        out.setdefault(v, {})
        out[v]['retention'] = {'eligible': eligible, 'returned': returned}

    expected = ', '.join(f"'{c}'" for c in EXPECTED_FAILURES)
    for v, n, failed, ids in query(f"""
        SELECT properties.app_version, count(),
               countIf(properties.ok = false AND properties.error_category NOT IN ({expected})),
               uniq(distinct_id)
        FROM events WHERE event = 'install_finished' AND {lib} AND {since} AND properties.app_version IN {vs}
        GROUP BY properties.app_version"""):
        out.setdefault(v, {})
        out[v]['installs'] = {'n': n, 'failed': failed, 'ids': ids}
    return out


def previous_published(version):
    """The newest published release older than version that isn't withdrawn, from `gh api`."""
    raw = subprocess.run(['gh', 'api', '--paginate', f'repos/{REPO}/releases?per_page=100', '--jq', '.[]'],
                         check=True, capture_output=True, text=True).stdout
    best = None
    for line in raw.splitlines():
        r = json.loads(line)
        v = str(r.get('tag_name') or '').lstrip('v')
        if r.get('draft') or r.get('prerelease') or not VERSION_RE.fullmatch(v):
            continue
        if (r.get('body') or '').lstrip().startswith('> **WITHDRAWN'):
            continue
        if version_key(v) < version_key(version) and (best is None or version_key(v) > version_key(best)):
            best = v
    if not best:
        raise SystemExit(f'no published release older than {version}; give --baseline')
    return best


# ---- judging ------------------------------------------------------------------

def rate(k, n):
    return k / n if n else None


def worse(p_new, n_new, p_base, n_base):
    """How many standard errors p_new is above p_base (two-proportion z)."""
    pooled = (p_new * n_new + p_base * n_base) / (n_new + n_base)
    se = math.sqrt(pooled * (1 - pooled) * (1 / n_new + 1 / n_base)) if 0 < pooled < 1 else 0
    return (p_new - p_base) / se if se else (math.inf if p_new > p_base else 0.0)


def signal(status, reason, **facts):
    return {'status': status, 'reason': reason, **facts}


def judge_rate(name, label, k, n, base_k, base_n, *, minimum, bad_at, degraded_at, bad_delta, degraded_delta):
    """A failure rate (higher is worse): fixed limits, plus a rise over the baseline that is
    both large and statistically clear (z >= 2) when the baseline has enough samples."""
    if n < minimum:
        return signal('unknown', f'{label}: {n} samples, fewer than {minimum}', n=n, minimum=minimum)
    p = k / n
    facts = {'value': round(p, 4), 'n': n}
    has_base = base_n >= minimum
    if has_base:
        b = base_k / base_n
        facts.update(baseline=round(b, 4), baseline_n=base_n)
        z = worse(p, n, b, base_n)
        facts['z'] = round(z, 2) if math.isfinite(z) else 'inf'
    text = f'{label} {p:.1%} of {n}' + (f' (baseline {b:.1%} of {base_n})' if has_base else '')
    eps = 1e-9  # 0.18 - 0.10 is 0.0799999... in floating point
    if p >= bad_at - eps or (has_base and p - b >= bad_delta - eps and z >= 2):
        return signal('bad', text, **facts)
    if p >= degraded_at - eps or (has_base and p - b >= degraded_delta - eps and z >= 2):
        return signal('degraded', text, **facts)
    return signal('ok', text, **facts)


def judge(version, baseline, metrics):
    new, base = metrics.get(version, {}), metrics.get(baseline, {})
    uh, buh = new.get('update_health') or {}, base.get('update_health') or {}
    n, bn = uh.get('n', 0), buh.get('n', 0)
    s = {}
    s['crash_loop'] = judge_rate('crash_loop', 'crash loops after updating', uh.get('crash_loop', 0), n,
                                 buh.get('crash_loop', 0), bn, minimum=MIN['update_health'],
                                 bad_at=0.05, degraded_at=0.02, bad_delta=0.03, degraded_delta=0.015)
    s['not_started'] = judge_rate('not_started', "updates that didn't stay up",
                                  n - uh.get('started_ok', 0), n, bn - buh.get('started_ok', 0), bn,
                                  minimum=MIN['update_health'], bad_at=0.15, degraded_at=0.05,
                                  bad_delta=0.10, degraded_delta=0.04)
    s['rolled_back'] = judge_rate('rolled_back', 'rolled back after updating', uh.get('rolled_back', 0), n,
                                  buh.get('rolled_back', 0), bn, minimum=MIN['update_health'],
                                  bad_at=0.10, degraded_at=0.04, bad_delta=0.08, degraded_delta=0.03)
    cn = uh.get('connected_ok', 0) + uh.get('connected_bad', 0)
    bcn = buh.get('connected_ok', 0) + buh.get('connected_bad', 0)
    s['not_connected'] = judge_rate('not_connected', 'headsets that stopped connecting', uh.get('connected_bad', 0), cn,
                                    buh.get('connected_bad', 0), bcn, minimum=MIN['connected'],
                                    bad_at=0.6, degraded_at=0.4, bad_delta=0.15, degraded_delta=0.07)
    icn = uh.get('installs_ok', 0) + uh.get('installs_bad', 0)
    bicn = buh.get('installs_ok', 0) + buh.get('installs_bad', 0)
    s['install_regressed'] = judge_rate('install_regressed', 'copies whose installs got worse after updating',
                                        uh.get('installs_bad', 0), icn, buh.get('installs_bad', 0), bicn,
                                        minimum=MIN['connected'], bad_at=0.5, degraded_at=0.3,
                                        bad_delta=0.15, degraded_delta=0.07)
    s['downgraded'] = judge_rate('downgraded', 'copies that went back to an older version',
                                 new.get('downgraded', 0), new.get('adopters', 0),
                                 base.get('downgraded', 0), base.get('adopters', 0), minimum=MIN['adopters'],
                                 bad_at=0.10, degraded_at=0.04, bad_delta=0.06, degraded_delta=0.03)
    r, br = new.get('retention') or {}, base.get('retention') or {}
    # Retention is "higher is better": judged as the share that did not come back, against the
    # baseline only (no fixed limit: plenty of people try Frame Control once).
    s['not_returning'] = judge_rate('not_returning', f"copies not opened again within {RETURN_DAYS} days",
                                    r.get('eligible', 0) - r.get('returned', 0), r.get('eligible', 0),
                                    br.get('eligible', 0) - br.get('returned', 0), br.get('eligible', 0),
                                    minimum=MIN['retention'], bad_at=2, degraded_at=2,
                                    bad_delta=0.15, degraded_delta=0.08)
    if s['not_returning']['status'] == 'ok' and br.get('eligible', 0) < MIN['retention']:
        s['not_returning'] = signal('unknown', 'retention: the baseline has too few copies to compare',
                                    **{k: v for k, v in s['not_returning'].items() if k not in ('status', 'reason')})
    i, bi = new.get('installs') or {}, base.get('installs') or {}
    if i.get('ids', 0) < MIN['install_ids'] or bi.get('ids', 0) < MIN['install_ids']:
        s['install_failures'] = signal('unknown', f"install failures: fewer than {MIN['install_ids']} copies installed "
                                       'something on one of the versions', n=i.get('n', 0))
    else:
        s['install_failures'] = judge_rate('install_failures', 'installs that failed', i.get('failed', 0), i.get('n', 0),
                                           bi.get('failed', 0), bi.get('n', 0), minimum=MIN['installs'],
                                           bad_at=2, degraded_at=2, bad_delta=0.15, degraded_delta=0.07)
        if bi.get('n', 0) < MIN['installs'] and s['install_failures']['status'] == 'ok':
            s['install_failures'] = signal('unknown', 'install failures: the baseline has too few installs',
                                           n=i.get('n', 0))

    statuses = [x['status'] for x in s.values()]
    if 'bad' in statuses:
        verdict = 'bad'
    elif 'degraded' in statuses:
        verdict = 'degraded'
    else:
        # Healthy needs the signals that catch a broken release: update_health's crash and
        # start counts, or, without them, both retention and install failures. Downgrades
        # alone on day one aren't enough.
        known = {k for k, x in s.items() if x['status'] != 'unknown'}
        enough = known & {'crash_loop', 'not_started'} or {'not_returning', 'install_failures'} <= known
        verdict = 'healthy' if enough else 'unknown'
    order = {'bad': 0, 'degraded': 1, 'unknown': 2, 'ok': 3}
    reasons = [f"{x['status']}: {x['reason']}" for x in sorted(s.values(), key=lambda x: order[x['status']])]
    action = {'bad': 'ask-maintainer-to-withdraw', 'degraded': 'watch-and-ask-maintainer',
              'unknown': 'wait-for-data', 'healthy': 'none'}[verdict]
    result = {'schema': SCHEMA, 'version': version, 'baseline': baseline, 'verdict': verdict, 'reasons': reasons,
              'signals': s, 'action': action, 'minimum_samples': MIN, 'return_days': RETURN_DAYS,
              'generated_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
    if verdict in ('bad', 'degraded'):
        # What the maintainer would run after deciding; this script never runs it.
        result['withdraw_dry_run'] = f'scripts/withdraw-release.py v{version} --rollback-to v{baseline}'
    return result


class Parser(argparse.ArgumentParser):
    def error(self, message):  # exit 1 like every other error, not argparse's 2
        self.print_usage(sys.stderr)
        print(f'{self.prog}: error: {message}', file=sys.stderr)
        sys.exit(1)


def main(argv=None):
    ap = Parser(description=__doc__.splitlines()[0])
    ap.add_argument('version')
    ap.add_argument('--baseline', help='the version to compare with (default: the previous published release)')
    ap.add_argument('--metrics', help='judge counts saved by --save-metrics instead of asking PostHog')
    ap.add_argument('--save-metrics', help='also write the counts read from PostHog here')
    ap.add_argument('--json', help='write the result here instead of stdout')
    ap.add_argument('--host', default=os.environ.get('POSTHOG_HOST', HOST))
    ap.add_argument('--project', default=os.environ.get('POSTHOG_PROJECT', PROJECT))
    args = ap.parse_args(argv)
    version = clean_version(args.version)
    if args.metrics:
        with open(args.metrics, encoding='utf-8') as f:
            saved = json.load(f)
        baseline = clean_version(args.baseline or saved.get('baseline'))
        metrics = saved.get('metrics', saved)
    else:
        baseline = clean_version(args.baseline) if args.baseline else previous_published(version)
        key = os.environ.get('POSTHOG_PERSONAL_API_KEY')
        if not key:
            raise SystemExit('set POSTHOG_PERSONAL_API_KEY (a personal API key with query read access)')
        metrics = collect(version, baseline, lambda q: hogql(q, key=key, host=args.host, project=args.project))
        if args.save_metrics:
            with open(args.save_metrics, 'w', encoding='utf-8') as f:
                json.dump({'version': version, 'baseline': baseline, 'metrics': metrics}, f, indent=1)
    if version_key(baseline) >= version_key(version):
        raise SystemExit(f'the baseline {baseline} must be older than {version}')
    result = judge(version, baseline, metrics)
    text = json.dumps(result, indent=1)
    if args.json:
        with open(args.json, 'w', encoding='utf-8') as f:
            f.write(text + '\n')
    else:
        print(text)
    print(f'{version} vs {baseline}: {result["verdict"]}', file=sys.stderr)
    for reason in result['reasons']:
        print('  ' + reason, file=sys.stderr)
    return EXIT[result['verdict']]


if __name__ == '__main__':
    sys.exit(main())
