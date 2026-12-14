"""scripts/release-health.py: verdicts on saved counts, including too-small samples, and the
queries it sends (read-only, always filtered to Frame Control's own events).

Run: python3 -m unittest discover -s tests
"""
import importlib.util
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location('release_health', ROOT / 'scripts' / 'release-health.py')
rh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rh)


def cohort(*, n=200, started=196, loops=1, back=1, c_ok=150, c_bad=10, adopters=600, downgraded=3,
           eligible=500, returned=110, installs=800, failed=48, ids=200):
    return {'update_health': {'n': n, 'started_ok': started, 'crash_loop': loops, 'rolled_back': back,
                              'connected_ok': c_ok, 'connected_bad': c_bad, 'installs_ok': 0, 'installs_bad': 0},
            'adopters': adopters, 'downgraded': downgraded,
            'retention': {'eligible': eligible, 'returned': returned},
            'installs': {'n': installs, 'failed': failed, 'ids': ids}}


def verdict(new, base):
    return rh.judge('0.4.68', '0.4.67', {'0.4.68': new, '0.4.67': base})


class Verdicts(unittest.TestCase):
    def test_healthy_when_every_signal_is_about_the_same(self):
        r = verdict(cohort(), cohort())
        self.assertEqual(r['verdict'], 'healthy', r['reasons'])
        self.assertEqual(r['action'], 'none')
        self.assertNotIn('withdraw_dry_run', r)

    def test_crash_loops_make_it_bad(self):
        r = verdict(cohort(loops=14), cohort())
        self.assertEqual(r['verdict'], 'bad')
        self.assertEqual(r['signals']['crash_loop']['status'], 'bad')
        self.assertTrue(r['reasons'][0].startswith('bad: crash loops after updating 7.0% of 200'))
        self.assertEqual(r['action'], 'ask-maintainer-to-withdraw')
        self.assertEqual(r['withdraw_dry_run'], 'scripts/withdraw-release.py v0.4.68 --rollback-to v0.4.67')

    def test_crash_loops_count_without_a_baseline_that_reports_them(self):
        base = cohort()
        del base['update_health']  # releases before update_health never send it
        self.assertEqual(verdict(cohort(loops=14), base)['verdict'], 'bad')
        self.assertEqual(verdict(cohort(), base)['verdict'], 'healthy')

    def test_a_clear_rise_in_install_failures_is_degraded(self):
        r = verdict(cohort(failed=112), cohort(failed=48))  # 14% vs 6%
        self.assertEqual(r['verdict'], 'degraded')
        self.assertEqual(r['signals']['install_failures']['status'], 'degraded')
        r = verdict(cohort(failed=176), cohort(failed=48))  # 22% vs 6%
        self.assertEqual(r['verdict'], 'bad')

    def test_a_rise_that_could_be_noise_isnt_counted(self):
        # 5 of 50 installs failed vs 1 of 60: 8 points more, but z < 2, so not a clear rise.
        r = verdict(cohort(installs=50, failed=5, ids=12), cohort(installs=60, failed=1, ids=12))
        self.assertEqual(r['signals']['install_failures']['status'], 'ok', r['signals']['install_failures'])

    def test_fewer_people_coming_back_is_degraded(self):
        r = verdict(cohort(returned=60), cohort(returned=110))  # 12% vs 22% came back
        self.assertEqual(r['signals']['not_returning']['status'], 'degraded')

    def test_downgrades_and_headsets_not_connecting(self):
        self.assertEqual(verdict(cohort(downgraded=70), cohort())['signals']['downgraded']['status'], 'bad')
        r = verdict(cohort(c_ok=110, c_bad=50), cohort())
        self.assertEqual(r['signals']['not_connected']['status'], 'bad')

    def test_installs_getting_worse_after_updating(self):
        new = cohort()
        new['update_health'].update(installs_ok=100, installs_bad=100)
        base = cohort()
        base['update_health'].update(installs_ok=190, installs_bad=10)
        r = verdict(new, base)
        self.assertEqual(r['signals']['install_regressed']['status'], 'bad')
        self.assertEqual(r['verdict'], 'bad')

    def test_a_rise_exactly_at_the_limit_counts(self):
        # 18% vs 10% not returning: 0.18 - 0.10 is just under 0.08 in floating point.
        r = verdict(cohort(eligible=1000, returned=820), cohort(eligible=1000, returned=900))
        self.assertEqual(r['signals']['not_returning']['status'], 'degraded')

    def test_downgrades_alone_on_day_one_are_not_enough_for_healthy(self):
        day_one = {'adopters': 200, 'downgraded': 0,
                   'update_health': {'n': 15, 'started_ok': 10, 'crash_loop': 5, 'rolled_back': 0}}
        r = verdict(day_one, cohort())
        self.assertEqual(r['signals']['downgraded']['status'], 'ok')
        self.assertEqual(r['verdict'], 'unknown')

    def test_small_samples_are_unknown_not_healthy(self):
        tiny = cohort(n=5, started=2, loops=2, c_ok=1, c_bad=1, adopters=14, downgraded=1,
                      eligible=0, returned=0, installs=9, failed=4, ids=3)
        r = verdict(tiny, cohort())
        self.assertEqual(r['verdict'], 'unknown', r['reasons'])
        self.assertEqual(r['action'], 'wait-for-data')
        self.assertTrue(all(x['status'] == 'unknown' for x in r['signals'].values()))
        self.assertIn('5 samples, fewer than 20', r['signals']['crash_loop']['reason'])

    def test_no_data_at_all_is_unknown(self):
        self.assertEqual(rh.judge('0.4.68', '0.4.67', {})['verdict'], 'unknown')

    def test_some_signals_known_and_fine_is_healthy_and_says_what_is_unknown(self):
        new = cohort()
        del new['update_health']
        r = verdict(new, cohort())
        self.assertEqual(r['verdict'], 'healthy')
        self.assertTrue(any(x.startswith('unknown: crash loops') for x in r['reasons']))


class CommandLine(unittest.TestCase):
    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = rh.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def saved(self, new, base):
        f = tempfile.NamedTemporaryFile('w', suffix='.json', delete=False)
        json.dump({'version': '0.4.68', 'baseline': '0.4.67', 'metrics': {'0.4.68': new, '0.4.67': base}}, f)
        f.close()
        self.addCleanup(Path(f.name).unlink)
        return f.name

    def test_exit_status_and_machine_readable_result(self):
        code, out, err = self.run_main('v0.4.68', '--metrics', self.saved(cohort(loops=14), cohort()))
        self.assertEqual(code, 12)
        result = json.loads(out)
        self.assertEqual((result['schema'], result['version'], result['baseline'], result['verdict']),
                         (1, '0.4.68', '0.4.67', 'bad'))
        self.assertIn('0.4.68 vs 0.4.67: bad', err)
        self.assertEqual(self.run_main('v0.4.68', '--metrics', self.saved(cohort(), cohort()))[0], 0)
        self.assertEqual(self.run_main('v0.4.68', '--metrics', self.saved({}, {}))[0], 10)
        self.assertEqual(self.run_main('v0.4.68', '--metrics', self.saved(cohort(failed=112), cohort()))[0], 11)

    def test_json_file_and_baseline_checks(self):
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / 'result.json'
            code, out, _ = self.run_main('0.4.68', '--metrics', self.saved(cohort(), cohort()), '--json', str(target))
            self.assertEqual((code, out), (0, ''))
            self.assertEqual(json.loads(target.read_text())['verdict'], 'healthy')
        with self.assertRaises(SystemExit):
            self.run_main('0.4.68', '--metrics', self.saved(cohort(), cohort()), '--baseline', '0.4.69')
        with self.assertRaises(SystemExit):
            self.run_main('latest', '--metrics', self.saved(cohort(), cohort()))
        for args in ([], ['v0.4.68', '--bogus']):  # usage errors exit 1, like every other error
            with self.assertRaises(SystemExit) as e, redirect_stderr(io.StringIO()):
                rh.main(args)
            self.assertEqual(e.exception.code, 1, args)


class Queries(unittest.TestCase):
    def test_every_query_is_read_only_and_filtered_to_frame_control(self):
        seen = []

        def query(q):
            seen.append(q)
            if "event = 'update_health'" in q:
                return [['0.4.68', 30, 29, 1, 0, 20, 2, 5, 1]]
            if "event = 'app_updated'" in q:
                return [['0.4.68', '0.4.67', 4], ['0.4.68', '0.4.69', 9], ['0.4.67', '0.4.62', 1]]
            if 'came_back' in q:
                return [['0.4.68', 40, 12], ['0.4.67', 300, 70]]
            if "event = 'install_finished'" in q:
                return [['0.4.68', 120, 9, 40]]
            return [['0.4.68', 55], ['0.4.67', 900]]
        m = rh.collect('0.4.68', '0.4.67', query)
        self.assertEqual(len(seen), 5)
        for q in seen:
            self.assertIn("properties.$lib = 'frame-control'", q)
            self.assertTrue(q.strip().upper().startswith('SELECT'))
            for word in ('INSERT', 'DELETE', 'ALTER', 'DROP'):
                self.assertNotIn(word, q.upper())
        self.assertEqual(m['0.4.68']['update_health']['crash_loop'], 1)
        self.assertEqual(m['0.4.68']['downgraded'], 4, 'only moves to an older version count')
        self.assertEqual(m['0.4.67']['downgraded'], 1)
        self.assertEqual(m['0.4.68']['retention'], {'eligible': 40, 'returned': 12})
        self.assertEqual(m['0.4.67']['adopters'], 900)
        self.assertEqual(m['0.4.68']['installs'], {'n': 120, 'failed': 9, 'ids': 40})
        self.assertIn(rh.judge('0.4.68', '0.4.67', m)['verdict'], ('healthy', 'degraded', 'bad', 'unknown'))

    def test_versions_reach_queries_only_after_validation(self):
        with self.assertRaises(SystemExit):
            rh.clean_version("0.4.68') OR 1=1 --")


if __name__ == '__main__':
    unittest.main()
