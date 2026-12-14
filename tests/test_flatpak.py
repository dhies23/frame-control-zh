"""Tests for Flatpak ARM64 (aarch64) pre-check, x86_64-only guidance, and verified quick picks.

Run: python3 -m unittest discover -s tests -p "test_flatpak.py"
"""
import sandbox  # noqa: F401  (first: keeps tests off real data and services)
import json
import re
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ui"))

import frame_telemetry as tm  # noqa: E402
import server  # noqa: E402


def wait_job(job_id, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        with server._jobs_lock:
            job = dict(server._jobs[job_id])
        if job["done"]:
            return job
        time.sleep(0.01)
    raise AssertionError(f"job {job_id} did not finish within {timeout}s")


class FlatpakArm64Precheck(unittest.TestCase):
    def run_install(self, app, ssh_side_effect):
        calls = []

        def fake_ssh(cmd, **kw):
            calls.append((cmd, kw))
            return ssh_side_effect(cmd, kw, len(calls))

        with mock.patch.object(server, "ssh", side_effect=fake_ssh), \
                mock.patch.object(server.frame_telemetry, "install_finished") as finished, \
                mock.patch.object(server.frame_telemetry, "diagnostic") as diag:
            started = server.flatpak({"id": app, "action": "install"})
            job = wait_job(started["job"])
        return job, calls, finished, diag

    def test_x86_64_only_apps_fail_fast_with_clear_guidance_and_alternatives(self):
        cases = {
            "com.discordapp.Discord": ("Vesktop", "dev.vencord.Vesktop", "Android APK"),
            "tv.plex.PlexHTPC": ("Jellyfin", "org.jellyfin.JellyfinDesktop", "FramePlayerX", "Android APK"),
            "tv.plex.PlexDesktop": ("Jellyfin", "FramePlayerX", "Android APK"),
            "com.spotify.Client": ("open.spotify.com", "Android APK"),
            "com.google.Chrome": ("org.chromium.Chromium", "org.mozilla.firefox"),
            "com.example.SomeX86OnlyApp": ("ARM64 Flatpak", "Android APK"),
        }
        for app, hints in cases.items():
            with self.subTest(app=app):
                job, calls, finished, _ = self.run_install(
                    app, lambda cmd, kw, n: "FRAME_FLATPAK_CHECK=x86_64_only\n"
                )
                self.assertEqual(len(calls), 1, "must not run flatpak install after x86_64_only pre-check")
                self.assertIn("flatpak remote-info --user --arch=aarch64 flathub", calls[0][0])
                self.assertIn("flatpak remote-info --user --arch=x86_64 flathub", calls[0][0])
                self.assertIsNotNone(job["error"])
                self.assertNotIn("\n", job["error"])
                self.assertIn(app, job["error"])
                self.assertIn("ARM64 (aarch64)", job["error"])
                self.assertIn("x86_64 only", job["error"])
                for hint in hints:
                    self.assertIn(hint, job["error"])
                self.assertEqual(tm.categorize(job["error"])[0], "flatpak_wrong_arch")
                finished.assert_called_once()
                args, kwargs = finished.call_args
                self.assertEqual((args[0], args[1], kwargs["flatpak_id"]), ("flatpak", False, app))
                self.assertEqual(tm.categorize(args[3])[0], "flatpak_wrong_arch")

    def test_aarch64_app_installs_cleanly(self):
        def responder(cmd, kw, n):
            if n == 1:
                self.assertIn("flatpak remote-info --user --arch=aarch64 flathub org.chromium.Chromium", cmd)
                return "FRAME_FLATPAK_CHECK=aarch64\n"
            self.assertEqual(cmd, "flatpak install --user -y --noninteractive flathub org.chromium.Chromium")
            self.assertEqual(kw.get("timeout"), 1800)
            return "Installation complete.\n"

        job, calls, finished, _ = self.run_install("org.chromium.Chromium", responder)
        self.assertIsNone(job["error"])
        self.assertEqual(job["message"], "Installed org.chromium.Chromium")
        self.assertEqual(len(calls), 2)
        finished.assert_called_once()
        args, kwargs = finished.call_args
        self.assertEqual((args[0], args[1], kwargs["flatpak_id"]), ("flatpak", True, "org.chromium.Chromium"))

    def test_known_x86_64_app_is_not_blocked_if_flathub_adds_aarch64(self):
        def responder(cmd, kw, n):
            return "FRAME_FLATPAK_CHECK=aarch64\n" if n == 1 else "Installation complete.\n"

        job, calls, finished, _ = self.run_install("com.discordapp.Discord", responder)
        self.assertIsNone(job["error"])
        self.assertEqual(job["message"], "Installed com.discordapp.Discord")
        self.assertEqual(len(calls), 2)
        self.assertTrue(finished.call_args.args[1])

    def test_unknown_precheck_falls_through_to_install_and_succeeds(self):
        def responder(cmd, kw, n):
            return "FRAME_FLATPAK_CHECK=unknown\n" if n == 1 else "Installation complete.\n"

        job, calls, finished, _ = self.run_install("org.mozilla.firefox", responder)
        self.assertIsNone(job["error"])
        self.assertEqual(job["message"], "Installed org.mozilla.firefox")
        self.assertEqual(len(calls), 2)
        self.assertTrue(finished.call_args.args[1])

    def test_unknown_precheck_classifies_known_x86_64_missing_ref_error(self):
        def responder(cmd, kw, n):
            if n == 1:
                return "FRAME_FLATPAK_CHECK=unknown\n"
            raise server.Failure("error: Nothing matches tv.plex.PlexHTPC in remote flathub")

        job, calls, finished, _ = self.run_install("tv.plex.PlexHTPC", responder)
        self.assertEqual(len(calls), 2)
        self.assertIn("no ARM64 (aarch64) Linux build on Flathub", job["error"])
        self.assertIn("Jellyfin", job["error"])
        self.assertEqual(tm.categorize(job["error"])[0], "flatpak_wrong_arch")
        self.assertEqual(tm.categorize(finished.call_args.args[3])[0], "flatpak_wrong_arch")

    def test_unknown_precheck_preserves_transient_network_error_even_for_known_x86_64_app(self):
        def responder(cmd, kw, n):
            if n == 1:
                return "FRAME_FLATPAK_CHECK=unknown\n"
            raise server.Failure("error: Unable to load summary from remote flathub: Temporary failure in name resolution")

        job, calls, finished, _ = self.run_install("com.discordapp.Discord", responder)
        self.assertEqual(len(calls), 2)
        self.assertIn("Unable to load summary", job["error"])
        self.assertNotIn("x86_64 only", job["error"])
        self.assertEqual(tm.categorize(finished.call_args.args[3])[0], "flatpak")

    def test_unknown_precheck_preserves_missing_ref_for_unknown_typo_app(self):
        def responder(cmd, kw, n):
            if n == 1:
                return "FRAME_FLATPAK_CHECK=unknown\n"
            raise server.Failure("error: Nothing matches org.example.DoesNotExist in remote flathub")

        job, calls, finished, _ = self.run_install("org.example.DoesNotExist", responder)
        self.assertEqual(len(calls), 2)
        self.assertEqual(job["error"], "error: Nothing matches org.example.DoesNotExist in remote flathub")
        self.assertEqual(tm.categorize(finished.call_args.args[3])[0], "flatpak")

    def test_unreachable_headset_stops_at_precheck(self):
        def responder(cmd, kw, n):
            raise server.Failure("ssh: Could not resolve hostname frame: nodename nor servname provided")

        job, calls, finished, _ = self.run_install("org.mozilla.firefox", responder)
        self.assertEqual(len(calls), 1)
        self.assertIn("Can't find the Frame", job["error"])
        self.assertEqual(tm.categorize(finished.call_args.args[3])[0], "frame_not_set_up")

    def test_strict_flatpak_id_validation_blocks_injection(self):
        bad_ids = [
            "",
            "org.example",
            "-org.example.App",
            "org.example.App;id",
            "org.example.App\nid",
            "org.example.$(whoami)",
            "org.example.`id`",
            "org.example.App --arch=x86_64",
        ]
        with mock.patch.object(server, "ssh") as ssh:
            for bad in bad_ids:
                with self.subTest(bad=bad):
                    with self.assertRaises(server.Failure) as ctx:
                        server.flatpak({"id": bad, "action": "install"})
                    self.assertEqual(ctx.exception.status, 400)
                    with self.assertRaises(server.Failure) as ctx2:
                        server._flatpak_check_arm64(bad)
                    self.assertEqual(ctx2.exception.status, 400)
            ssh.assert_not_called()


class FlatpakQuickPicksUI(unittest.TestCase):
    def test_quick_picks_are_valid_expanded_and_exclude_x86_64_only_apps(self):
        html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
        store_ui = (ROOT / "ui" / "store-ui.js").read_text(encoding="utf-8")
        m = re.search(r"const QUICK\s*=\s*(\[[\s\S]*?\]);", store_ui)
        self.assertIsNotNone(m, "QUICK array not found in ui/store-ui.js")
        picks = json.loads(m.group(1))
        ids = [app_id for _, app_id in picks]
        self.assertEqual(len(ids), len(set(ids)), "duplicate IDs in QUICK")
        for label, app_id in picks:
            self.assertTrue(label.strip())
            self.assertIsNotNone(server.FLATPAK_ID.fullmatch(app_id), f"invalid Flatpak ID in QUICK: {app_id}")
            self.assertNotIn(app_id, server.FLATPAK_KNOWN_X86_64_ONLY, f"x86_64-only ID in QUICK: {app_id}")
        # Keep original quick picks and add verified ARM64 apps.
        for required in (
            "org.remmina.Remmina",
            "com.moonlight_stream.Moonlight",
            "org.mozilla.firefox",
            "org.videolan.VLC",
            "org.chromium.Chromium",
            "dev.vencord.Vesktop",
            "org.jellyfin.JellyfinDesktop",
            "org.libretro.RetroArch",
            "com.github.tchx84.Flatseal",
        ):
            self.assertIn(required, ids)
        self.assertIn('id="fpMsg"', html)
        cc = (ROOT / "ui" / "control-center.js").read_text(encoding="utf-8")
        self.assertIn("ARM64", cc)
        self.assertIn("Vesktop", cc)


if __name__ == "__main__":
    unittest.main()
