"""The update_health event (ui/frame_update_health.py): when it is sent, that it is sent
once, and that it carries only its fixed fields (docs/privacy.md).

Run: python3 -m unittest discover -s tests
"""
import sandbox  # noqa: F401  (first: keeps tests off real data and services)
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ui"))

import frame_telemetry as tm  # noqa: E402
import frame_update_health as uh  # noqa: E402

COMMON = {"app_version", "os", "arch", "python", "$lib", "$process_person_profile", "$geoip_disable", "$ip", "level"}


class Base(unittest.TestCase):
    """A packaged build with a key, running 0.4.68 after an update from 0.4.67."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state = Path(tmp.name)
        for mod, name, value in ((tm, "STATE", state), (tm, "SETTINGS", state / "settings.json"),
                                 (tm, "OUTBOX", state / "outbox.jsonl"), (tm, "SENT", state / "sent.jsonl"),
                                 (uh, "STATE", state / "update-health.json"), (uh, "_started", 0.0)):
            p = mock.patch.object(mod, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.dict(uh.session, {"page": False, "connected": False, "installs_ok": 0,
                                         "installs_failed": 0, "counted": False})
        p.start()
        self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ, {"FRAME_CONTROL_POSTHOG_KEY": "phc_test", "FRAME_CONTROL_PACKAGED": "1",
                                           "FRAME_CONTROL_POSTHOG_HOST": "http://127.0.0.1:9",
                                           "FRAME_CONTROL_VERSION": "0.4.68"})
        env.start()
        self.addCleanup(env.stop)
        for k in ("DO_NOT_TRACK", "FRAME_CONTROL_TELEMETRY"):
            os.environ.pop(k, None)
        self.report()

    def report(self, **fields):
        r = {"from": "0.4.67", "to": "0.4.68", "rolled_back": False, "crash_loop": False,
             "started_ok": False, "bad_launches": 0, **fields}
        os.environ["FRAME_CONTROL_UPDATE_HEALTH"] = json.dumps(r)

    def sent(self):
        return [e for e in tm._read_lines(tm.OUTBOX) if e["event"] == "update_health"]

    def new_session(self):
        uh.session.update(page=False, connected=False, installs_ok=0, installs_failed=0, counted=False)


class WhenItIsSent(Base):
    def test_after_the_page_has_been_up_for_five_minutes_and_only_once(self):
        self.assertIsNone(uh.tick(now=uh.WINDOW + 1), "the page never loaded")
        uh.note_page()
        self.assertIsNone(uh.tick(now=uh.WINDOW - 1))
        props = uh.tick(now=uh.WINDOW + 1)
        self.assertEqual(props, {"from_version": "0.4.67", "to_version": "0.4.68", "started_ok": True,
                                 "crash_loop": False, "rolled_back": False, "bad_launches": 0})
        self.assertIsNone(uh.tick(now=uh.WINDOW + 120))
        self.new_session()
        uh.note_page()
        self.assertIsNone(uh.tick(now=uh.WINDOW + 1), "a later session doesn't send it again")
        self.assertEqual(len(self.sent()), 1)

    def test_a_crash_loop_is_sent_at_once(self):
        self.report(crash_loop=True, bad_launches=2)
        props = uh.tick(now=1)
        self.assertEqual((props["started_ok"], props["crash_loop"], props["bad_launches"]), (False, True, 2))

    def test_after_a_rollback_the_older_version_sends_it(self):
        os.environ["FRAME_CONTROL_VERSION"] = "0.4.67"
        self.report(rolled_back=True, started_ok=True)
        props = uh.tick(now=1)
        self.assertEqual((props["to_version"], props["rolled_back"], props["started_ok"]), ("0.4.68", True, True))
        self.assertEqual(self.sent()[0]["properties"]["app_version"], "0.4.67")

    def test_a_report_for_another_version_waits(self):
        os.environ["FRAME_CONTROL_VERSION"] = "0.4.69"
        uh.note_page()
        self.assertIsNone(uh.tick(now=uh.WINDOW + 600))

    def test_a_malformed_report_is_ignored(self):
        uh.note_page()
        for raw in ("not json", "[]", json.dumps({"from": "/home/jane", "to": "0.4.68"}),
                    json.dumps({"from": "0.4.68", "to": "0.4.68"})):
            os.environ["FRAME_CONTROL_UPDATE_HEALTH"] = raw
            self.assertIsNone(uh.tick(now=uh.WINDOW + 600))
        self.assertEqual(self.sent(), [])

    def test_with_usage_statistics_off_nothing_is_sent_but_it_is_recorded_here(self):
        tm.update_settings({"usage": False})
        uh.note_page()
        self.assertIsNotNone(uh.tick(now=uh.WINDOW + 1))
        self.assertEqual(self.sent(), [])
        saved = json.loads(uh.STATE.read_text())
        self.assertEqual(saved["sent"], ["0.4.67>0.4.68"])
        self.assertEqual(saved["reports"][0]["to_version"], "0.4.68")


class WhatItCarries(Base):
    def test_only_the_fixed_fields(self):
        uh.note_page()
        uh.note_connected()
        uh.note_install(True)
        os.environ["FRAME_CONTROL_UPDATE_HEALTH"] = json.dumps({
            "from": "0.4.67", "to": "0.4.68", "bad_launches": 1, "path": "/home/jane/x", "host": "frame.local"})
        uh.tick(now=uh.WINDOW + 1)
        props = self.sent()[0]["properties"]
        self.assertEqual(set(props) - COMMON, set(uh.FIELDS))
        self.assertEqual(props["$lib"], "frame-control")
        for key in set(uh.FIELDS) & set(props):
            self.assertIsInstance(props[key], (bool, int, str))
        self.assertNotIn("jane", json.dumps(props))

    def test_installs_compared_with_the_version_before(self):
        before = {"installs_ok": 6, "installs_failed": 2}  # a quarter failed before
        self.assertIsNone(uh.installs_ok({"installs_ok": 0, "installs_failed": 0}, before))
        self.assertTrue(uh.installs_ok({"installs_ok": 1, "installs_failed": 1}, before))
        self.assertFalse(uh.installs_ok({"installs_ok": 1, "installs_failed": 3}, before))
        self.assertFalse(uh.installs_ok({"installs_ok": 0, "installs_failed": 2}, None))
        self.assertTrue(uh.installs_ok({"installs_ok": 3, "installs_failed": 1}, None))
        # Exactly 25 points worse still passes (1 of 3 before, 7 of 12 now).
        self.assertTrue(uh.installs_ok({"installs_ok": 5, "installs_failed": 7}, {"installs_ok": 2, "installs_failed": 1}))
        self.assertFalse(uh.installs_ok({"installs_ok": 4, "installs_failed": 8}, {"installs_ok": 2, "installs_failed": 1}))

    def test_expected_install_failures_dont_count(self):
        tm.install_finished("apk", False, error=RuntimeError("cancelled"))
        tm.install_finished("apk", False, error=RuntimeError("ssh: connect to host x port 22: Connection timed out"))
        tm.install_finished("apk", False, error=RuntimeError("INSTALL_FAILED_INVALID_APK"))
        tm.install_finished("apk", True)
        self.assertEqual((uh.session["installs_ok"], uh.session["installs_failed"]), (1, 1))

    def test_connected_ok_against_this_computers_record_of_the_version_before(self):
        # A headset connected on the version before; none in this session: false, decided at
        # WINDOW, so short sessions can't keep it from being sent (review finding).
        uh.STATE.write_text(json.dumps({"stats": {"0.4.67": {"sessions": 3, "connected": 1,
                                                             "installs_ok": 0, "installs_failed": 0}}}))
        for _ in range(3):  # short sessions without a headset don't hold it back
            uh.note_page()
            props = uh.tick(now=uh.WINDOW + 1)
            if props:
                break
            self.new_session()
        self.assertIs(props["connected_ok"], False)

    def test_connected_ok_true_once_a_headset_connects(self):
        uh.STATE.write_text(json.dumps({"stats": {"0.4.67": {"sessions": 3, "connected": 1,
                                                             "installs_ok": 0, "installs_failed": 0}}}))
        uh.note_page()
        tm.frame_seen("20261201.1", "3.8", None, 1)
        self.assertIs(uh.tick(now=uh.WINDOW + 1)["connected_ok"], True)

    def test_no_headset_before_means_no_connected_ok(self):
        uh.note_page()
        self.assertNotIn("connected_ok", uh.tick(now=uh.WINDOW + 1))

    def test_a_headset_connecting_is_true_even_without_a_record_before(self):
        uh.note_page()
        uh.note_connected()
        self.assertIs(uh.tick(now=uh.WINDOW + 1)["connected_ok"], True)

    def test_each_versions_counts_are_kept_for_the_next_comparison(self):
        os.environ["FRAME_CONTROL_UPDATE_HEALTH"] = ""
        uh.note_page()
        uh.note_connected()
        uh.tick(now=uh.WINDOW + 1)
        uh.note_install(False)
        uh.tick(now=uh.WINDOW + 61)
        self.new_session()
        uh.note_page()
        uh.tick(now=uh.WINDOW + 1)
        stats = json.loads(uh.STATE.read_text())["stats"]["0.4.68"]
        self.assertEqual(stats, {"sessions": 2, "connected": 1, "installs_ok": 0, "installs_failed": 1})


if __name__ == "__main__":
    unittest.main()
