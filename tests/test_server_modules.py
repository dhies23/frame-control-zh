"""Verify modular server backend direct imports, server.* re-exports, and monkeypatch compatibility."""
import sandbox  # noqa: F401  (first: keeps tests off real data and services)
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "ui"
if str(UI) not in sys.path:
    sys.path.insert(0, str(UI))

import server  # noqa: E402
import server_android_adb  # noqa: E402
import server_input  # noqa: E402
import server_ssh  # noqa: E402


class StandaloneImports(unittest.TestCase):
    """Each split module imports and runs cleanly without importing `server`."""

    def test_direct_imports_work_without_loading_server(self):
        code = """
import sys
sys.path.insert(0, %r)
import server_ssh
import server_input
import server_android_adb

assert 'server' not in sys.modules
assert server_ssh.unreachable('Could not resolve hostname foo')
assert server_input.input_event({'key': 'a'}) == {'key': 'a'}
parsed = server_android_adb.parse_display(
    '@@pkgs\\npackage:com.example.app\\n@@size\\nPhysical size: 1920x1080\\n'
    '@@density\\nPhysical density: 320\\n@@font\\n1.25\\n'
)
assert parsed['packages'] == ['com.example.app']
assert parsed['physicalSize'] == '1920x1080'
assert parsed['physicalDensity'] == 320
assert parsed['fontScale'] == 1.25
assert server_android_adb._live_tunnels is server_ssh._live_tunnels
""" % (str(UI),)
        r = subprocess.run(
            [sys.executable, "-I", "-c", code],
            capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=15,
        )
        self.assertEqual(r.returncode, 0, r.stderr)


class ReExportsAndSharedState(unittest.TestCase):
    """`server` re-exports all moved classes, helpers, and mutable containers identically."""

    def test_server_ssh_reexports(self):
        for name in (
            "Failure", "JobCancelled", "_CancelHandle", "UNREACHABLE", "unreachable", "error_body",
            "route", "working", "busy_thread", "agent_target", "ensure_master", "openssh_failure",
            "ssh", "repair_ssh_config", "strip_ansi", "terminal",
            "start_job", "cancel_job", "queue_job", "install_queue", "queue_action", "job_status",
            "fetch_file", "push_file", "transfer_local",
            "open_setup", "devices_post", "devices_get", "connection_state", "connection_route",
            "_jobs", "_jobs_lock", "_queue", "_queue_state", "_work", "_work_lock",
            "_route_lock", "_live_tunnels", "SSH", "MUX", "MUX_BASE",
        ):
            with self.subTest(symbol=name):
                self.assertIs(getattr(server, name), getattr(server_ssh, name))

    def test_server_input_reexports(self):
        for name in (
            "InputAgent", "TouchAgent", "_input", "_touch",
            "DESKTOP_BUS", "PASTE", "PASTE_CMD", "COPY", "COPY_CMD",
            "desktop_failure", "headset_clipboard", "clipboard",
            "input_event", "input_client", "kdeconnect_packages", "kdeconnect_stamp",
            "typed_in_kde", "pad_events", "remote_input", "reset_pad_route",
            "typing_seconds", "pad_status", "start_pad",
            "panels", "panel_target", "panel_capture", "touch_event", "remote_touch",
            "_kde_queue", "_kde_lock", "_pad_send_lock", "_kde_worker",
        ):
            with self.subTest(symbol=name):
                self.assertIs(getattr(server, name), getattr(server_input, name))

    def test_server_android_adb_reexports(self):
        for name in (
            "AdbTunnel", "PodmanShell", "ADB_PORTS", "SIZE_RE", "DENSITY_RANGE",
            "WIDTH_RANGE", "HEIGHT_RANGE", "FONT_RANGE", "KNOWN_LABELS",
            "_adb_lock", "_live_tunnels", "adb_path", "adb", "free_local_port",
            "android_shell", "DISPLAY_READ", "parse_display", "lepton_ports",
            "android_displays", "android_display",
        ):
            with self.subTest(symbol=name):
                self.assertIs(getattr(server, name), getattr(server_android_adb, name))


class MonkeypatchCompatibility(unittest.TestCase):
    """Monkeypatches on `server.*` propagate into the extracted modules and vice versa."""

    def test_patching_server_ssh_hooks_affects_server_input_and_adb(self):
        calls = []

        def fake_ssh(cmd, **kwargs):
            calls.append((cmd, kwargs))
            if "qdbus6" in cmd or "base64 -d" in cmd:
                return "copied via Klipper (5 chars)\n"
            return "LISTEN 0 128 127.0.0.1:5555 0.0.0.0:*\n@@podman\nlepton-0 5555\n@@meta\n"

        with mock.patch.object(server, "ssh", side_effect=fake_ssh):
            reply = server_input.clipboard({"text": "hello"})
            self.assertEqual(reply, {"message": "copied via Klipper (5 chars)"})
            ports, containers, _ = server_android_adb.lepton_ports()
            self.assertEqual(ports, [5555])
            self.assertEqual(containers, {5555: "lepton-0"})
        self.assertEqual(len(calls), 2)

    def test_patching_server_local_switches_android_shell(self):
        with mock.patch.object(server, "LOCAL", True):
            shell = server_android_adb.android_shell([5555], {5555: "lepton-0"})
            self.assertIsInstance(shell, server_android_adb.PodmanShell)
        with mock.patch.object(server, "LOCAL", False), \
             mock.patch.object(server_android_adb, "adb_path", return_value="/usr/bin/adb"):
            shell = server_android_adb.android_shell([5555], {5555: "lepton-0"})
            self.assertIsInstance(shell, server_android_adb.AdbTunnel)

    def test_patching_server_android_adb_hooks_via_server(self):
        fake_shell = mock.MagicMock()
        fake_shell.__enter__.return_value = fake_shell
        fake_shell.shell.return_value = (
            "@@pkgs\npackage:com.t3tools.t3code\n"
            "@@size\nPhysical size: 1920x1080\n"
            "@@density\nPhysical density: 320\n"
            "@@font\n1.0\n"
        )
        with mock.patch.object(server, "lepton_ports", return_value=([5555], {5555: "lepton-0"}, {"com.t3tools.t3code": "T3 Code"})), \
             mock.patch.object(server, "android_shell", return_value=fake_shell):
            res = server.android_displays()
        self.assertEqual(len(res["instances"]), 1)
        self.assertEqual(res["instances"][0]["port"], 5555)
        self.assertEqual(res["instances"][0]["labels"], {"com.t3tools.t3code": "T3 Code"})

    def test_patching_server_route_updates_both_namespaces(self):
        old_frame = server.FRAME
        old_opts = list(server.HOST_OPTS)
        try:
            with mock.patch.object(server._input, "stop"), \
                 mock.patch.object(server._touch, "stop"), \
                 mock.patch.object(server.macview, "retarget"):
                server.route("frame-mod-test", ["-o", "HostName=127.0.0.1"])
                self.assertEqual(server.FRAME, "frame-mod-test")
                self.assertEqual(server_ssh.FRAME, "frame-mod-test")
                self.assertEqual(server.HOST_OPTS, ["-o", "HostName=127.0.0.1"])
                self.assertEqual(server_ssh.HOST_OPTS, ["-o", "HostName=127.0.0.1"])
        finally:
            with mock.patch.object(server._input, "stop"), \
                 mock.patch.object(server._touch, "stop"), \
                 mock.patch.object(server.macview, "retarget"):
                server.route(old_frame, old_opts)

    def test_direct_submodule_monkeypatch_works_even_when_server_bound(self):
        with mock.patch.object(server_ssh, "ssh", return_value="direct-ok") as patched:
            with mock.patch.object(server_input, "headset_clipboard", return_value="clip-text"):
                self.assertEqual(server_input.clipboard({"read": True})["text"], "clip-text")
            self.assertEqual(server_android_adb.PodmanShell([5555], {5555: "c0"}).shell(5555, "true"), "direct-ok")
        patched.assert_called_once()

    def test_packaging_includes_split_server_modules(self):
        # check-resources.js REQUIRED
        r = subprocess.run(
            ["node", "-e", "const cr = require('./app/build/check-resources'); console.log(JSON.stringify(cr.REQUIRED));"],
            cwd=str(ROOT), capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        required = set(json.loads(r.stdout))
        for rel in ("ui/server.py", "ui/server_ssh.py", "ui/server_input.py", "ui/server_android_adb.py"):
            self.assertIn(rel, required)

        # ios/scripts/make_frame_bundle.py glob
        spec = importlib.util.spec_from_file_location(
            "make_frame_bundle", ROOT / "ios" / "scripts" / "make_frame_bundle.py"
        )
        make_frame_bundle = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(make_frame_bundle)
        bundled = {p.relative_to(ROOT).as_posix() for p in make_frame_bundle.files()}
        for rel in ("ui/server.py", "ui/server_ssh.py", "ui/server_input.py", "ui/server_android_adb.py"):
            self.assertIn(rel, bundled)

    def test_binding_set_inside_bound_patch_does_not_leak(self):
        old_frame = server.FRAME
        old_opts = list(server.HOST_OPTS)
        try:
            with mock.patch.object(server._input, "stop"), \
                 mock.patch.object(server._touch, "stop"), \
                 mock.patch.object(server.macview, "retarget"):
                with mock.patch.object(server, "FRAME", "frame-a"):
                    server.route("frame-b", [])
                    self.assertEqual(server.FRAME, "frame-b")
                    self.assertEqual(server_ssh._get("FRAME"), "frame-b")
                    self.assertEqual(server_ssh.FRAME, old_frame)
                    self.assertEqual(server_ssh._binding._synced["FRAME"], old_frame)
                self.assertEqual(server.FRAME, old_frame)
                self.assertEqual(server_ssh.FRAME, old_frame)
                self.assertEqual(server_ssh._get("FRAME"), old_frame)
                with mock.patch.object(server_ssh, "FRAME", "frame-c"):
                    self.assertEqual(server_ssh._get("FRAME"), "frame-c")
                self.assertEqual(server_ssh._get("FRAME"), old_frame)
        finally:
            with mock.patch.object(server._input, "stop"), \
                 mock.patch.object(server._touch, "stop"), \
                 mock.patch.object(server.macview, "retarget"):
                server.route(old_frame, old_opts)

    def test_binding_set_inside_submodule_patch_does_not_leak(self):
        old_frame = server.FRAME
        old_opts = list(server.HOST_OPTS)
        try:
            with mock.patch.object(server._input, "stop"), \
                 mock.patch.object(server._touch, "stop"), \
                 mock.patch.object(server.macview, "retarget"):
                with mock.patch.object(server_ssh, "FRAME", "frame-a"):
                    server_ssh.route("frame-b", [])
                    self.assertEqual(server_ssh.FRAME, "frame-b")
                    self.assertEqual(server_ssh._get("FRAME"), "frame-b")
                    self.assertEqual(server.FRAME, old_frame)
                    self.assertEqual(server_ssh._binding._synced["FRAME"], old_frame)
                self.assertEqual(server.FRAME, old_frame)
                self.assertEqual(server_ssh.FRAME, old_frame)
                self.assertEqual(server_ssh._binding._synced["FRAME"], old_frame)
                self.assertEqual(server_ssh._get("FRAME"), old_frame)
        finally:
            with mock.patch.object(server._input, "stop"), \
                 mock.patch.object(server._touch, "stop"), \
                 mock.patch.object(server.macview, "retarget"):
                server.route(old_frame, old_opts)

    def test_set_link_updates_server_submodule_and_synced_together(self):
        old_server_link = server.LINK
        old_ssh_link = server_ssh.LINK
        old_synced_link = server_ssh._binding._synced.get("LINK")
        try:
            server_ssh._binding._synced["LINK"] = server_ssh.LINK = server.LINK = None
            fake_link = mock.MagicMock(name="fake_link")
            server_ssh._set("LINK", fake_link)
            self.assertIs(server.LINK, fake_link)
            self.assertIs(server_ssh.LINK, fake_link)
            self.assertIs(server_ssh._binding._synced["LINK"], fake_link)
            self.assertIs(server_ssh._get("LINK"), fake_link)

            alt_link = mock.MagicMock(name="alt_link")
            with mock.patch.object(server_ssh, "LINK", alt_link):
                self.assertIs(server_ssh._get("LINK"), alt_link)
            self.assertIs(server_ssh._get("LINK"), fake_link)

            # Also exercise server.main() startup wiring so LINK is never pre-assigned before _set().
            server_ssh._set("LINK", None)
            main_link = mock.MagicMock(name="main_link")
            observed = {}

            class FakeHttpd:
                server_address = ("127.0.0.1", 0)

                def serve_forever(self):
                    observed["server"] = server.LINK
                    observed["ssh"] = server_ssh.LINK
                    observed["synced"] = server_ssh._binding._synced["LINK"]
                    observed["get"] = server_ssh._get("LINK")

            with mock.patch.object(sys, "argv", ["server.py", "--port", "0"]), \
                 mock.patch.dict(os.environ, {"FRAME_COMPAT_SEARCH_REPORTS": "0"}), \
                 mock.patch.multiple(
                     server,
                     LOCAL=False,
                     PRIVATE=True,
                     HEADSET_RUNTIME=False,
                     LoopbackServer=mock.Mock(return_value=FakeHttpd()),
                     sweep_tmp=mock.Mock(),
                     frame_report=mock.MagicMock(),
                     _stop_sync=mock.MagicMock(),
                     _power=mock.MagicMock(),
                     webinstall_shutdown=mock.Mock(),
                     macview=mock.MagicMock(),
                     _purge_titles=mock.Mock(),
                 ), \
                 mock.patch.object(server.threading, "Thread"), \
                 mock.patch.object(server.frame_telemetry, "start"), \
                 mock.patch.object(server.frame_contact, "start"), \
                 mock.patch.object(server.frame_devices, "Registry"), \
                 mock.patch.object(server.frame_link, "Link", return_value=main_link), \
                 mock.patch.object(server.signal, "signal"), \
                 mock.patch.object(server.os, "_exit"), \
                 contextlib.redirect_stdout(io.StringIO()):
                server.main()

            self.assertIs(observed.get("server"), main_link)
            self.assertIs(observed.get("ssh"), main_link)
            self.assertIs(observed.get("synced"), main_link)
            self.assertIs(observed.get("get"), main_link)
            main_link.start.assert_called_once()
            main_link.stop.assert_called_once()
        finally:
            server.LINK = old_server_link
            server_ssh.LINK = old_ssh_link
            server_ssh._binding._synced["LINK"] = old_synced_link

    def test_binding_set_update_order_is_monotonic(self):
        observations = []

        class TrackedDict(dict):
            def __init__(self, label, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self._label = label

            def __setitem__(self, key, value):
                super().__setitem__(key, value)
                if key == "FRAME" and recording[0]:
                    observations.append((self._label, binding.get("FRAME")))

        class TrackedModule:
            def __init__(self, **attrs):
                self.__dict__.update(attrs)

            def __setattr__(self, key, value):
                super().__setattr__(key, value)
                if key == "FRAME" and recording[0]:
                    observations.append(("bound", binding.get("FRAME")))

        recording = [False]
        ns = TrackedDict("ns", FRAME="old")
        bound = TrackedModule(FRAME="old")
        binding = server_ssh._Binding(ns)
        binding.bind(bound)
        binding._synced = TrackedDict("synced", binding._synced)

        before = binding.get("FRAME")
        recording[0] = True
        binding.set("FRAME", "new")
        recording[0] = False

        self.assertEqual(before, "old")
        self.assertEqual([step for step, _ in observations], ["bound", "ns", "synced"])
        self.assertEqual([val for _, val in observations], ["new", "new", "new"])

    def test_binding_get_interleaved_with_set_is_monotonic(self):
        # Exact interleaving:
        # 1. Writer writes `bound.FRAME = "new"` and pauses before writing `_ns`.
        # 2. Reader #1 calls `get("FRAME")` -> observes "new".
        # 3. Reader #2 starts `get("FRAME")` before `_ns` write (capturing `_ns["FRAME"] == "old"`),
        #    unblocks writer so `_ns` and `_synced` both become "new", then finishes `get("FRAME")`.
        # Reader #2 MUST still return "new", never regressing back to "old".
        bound_written = threading.Event()
        reader2_read_ns = threading.Event()
        synced_written = threading.Event()
        reader2_ident = [None]
        reader2_result = []
        writer_errors = []
        reader2_errors = []

        class InterleavedNs(dict):
            def get(self, key, default=None):
                val = super().get(key, default)
                if key == "FRAME" and threading.get_ident() == reader2_ident[0]:
                    reader2_read_ns.set()
                    if not synced_written.wait(5):
                        raise TimeoutError("writer did not finish _synced write")
                return val

        class InterleavedSynced(dict):
            def __setitem__(self, key, value):
                super().__setitem__(key, value)
                if key == "FRAME" and armed[0]:
                    synced_written.set()

        class InterleavedBound:
            def __init__(self, **attrs):
                self.__dict__.update(attrs)

            def __setattr__(self, key, value):
                super().__setattr__(key, value)
                if key == "FRAME" and armed[0]:
                    bound_written.set()
                    if not reader2_read_ns.wait(5):
                        raise TimeoutError("reader #2 did not read _ns before timeout")

        armed = [False]
        ns = InterleavedNs(FRAME="old")
        bound = InterleavedBound(FRAME="old")
        binding = server_ssh._Binding(ns)
        binding.bind(bound)
        binding._synced = InterleavedSynced(binding._synced)

        def writer():
            try:
                binding.set("FRAME", "new")
            except Exception as exc:
                writer_errors.append(exc)

        def reader2():
            reader2_ident[0] = threading.get_ident()
            try:
                reader2_result.append(binding.get("FRAME"))
            except Exception as exc:
                reader2_errors.append(exc)

        armed[0] = True
        wt = threading.Thread(target=writer, daemon=True)
        wt.start()
        self.assertTrue(bound_written.wait(5))

        obs1 = binding.get("FRAME")
        rt = threading.Thread(target=reader2, daemon=True)
        rt.start()

        wt.join(5)
        rt.join(5)
        self.assertFalse(wt.is_alive())
        self.assertFalse(rt.is_alive())
        self.assertEqual(writer_errors, [])
        self.assertEqual(reader2_errors, [])
        self.assertEqual(obs1, "new")
        self.assertEqual(reader2_result, ["new"])

    def test_fallback_owned_attrs_not_shadowed_and_respect_server_ssh_patches(self):
        self.assertNotIn("HERE", server_input.__dict__)
        self.assertIs(server_input.HERE, server_ssh.HERE)
        self.assertNotIn("_live_tunnels", server_android_adb.__dict__)
        self.assertIs(server_android_adb._live_tunnels, server_ssh._live_tunnels)

        with tempfile.TemporaryDirectory() as td:
            fake_here = Path(td)
            with mock.patch.object(server_ssh, "HERE", fake_here):
                self.assertEqual(server_input.HERE, fake_here)
                self.assertEqual(server_input._get("HERE"), fake_here)
                self.assertEqual(server_input.InputAgent(packages=[]).source, fake_here / "frame_input_agent.py")
                self.assertEqual(server_input.TouchAgent().source, fake_here / "frame_touch.py")

        fake_tunnels = set()
        dummy_proc = mock.MagicMock()
        dummy_proc.poll.return_value = 0
        dummy_proc.stderr = None
        fake_tunnels.add(dummy_proc)
        with mock.patch.object(server_ssh, "_live_tunnels", fake_tunnels):
            self.assertIs(server_android_adb._live_tunnels, fake_tunnels)
            self.assertIs(server_android_adb._get("_live_tunnels"), fake_tunnels)
            with mock.patch.object(server_android_adb, "adb_path", return_value="/usr/bin/adb"):
                tunnel = server_android_adb.AdbTunnel([5555])
            tunnel.proc = dummy_proc
            tunnel._stop_ssh()
            self.assertNotIn(dummy_proc, fake_tunnels)

        direct_tunnels = set()
        with mock.patch.object(server_android_adb, "_live_tunnels", direct_tunnels):
            self.assertIs(server_android_adb._get("_live_tunnels"), direct_tunnels)
        self.assertNotIn("_live_tunnels", server_android_adb.__dict__)
        self.assertIs(server_android_adb._live_tunnels, server_ssh._live_tunnels)

    def test_same_value_primitive_equality_preserves_submodule_patches(self):
        self.assertTrue(server_ssh._same_value(3600, int("3600")))
        self.assertTrue(server_ssh._same_value(0.0, float("0.0")))
        self.assertFalse(server_ssh._same_value(-0.0, 0.0))
        self.assertTrue(server_ssh._same_value(float("nan"), float("nan")))
        self.assertTrue(server_ssh._same_value("frame", "".join(["fr", "ame"])))
        self.assertFalse(server_ssh._same_value(True, 1))
        self.assertFalse(server_ssh._same_value(0, 0.0))
        self.assertFalse(server_ssh._same_value([], []))

        old_ttl = (server.JOB_TTL, server_ssh.JOB_TTL, server_ssh._binding._synced.get("JOB_TTL"))
        old_kde = (server._kde_until, server_input._kde_until, server_input._binding._synced.get("_kde_until"))
        try:
            # Start from a synchronized baseline so prior tests that mutate
            # `server._kde_until` directly cannot leave `_synced` stale.
            server_ssh._binding._synced["JOB_TTL"] = server_ssh.JOB_TTL = server.JOB_TTL = 3600
            server_input._binding._synced["_kde_until"] = server_input._kde_until = server._kde_until = 0.0

            server.JOB_TTL = int("3600")
            with mock.patch.object(server_ssh, "JOB_TTL", 42):
                self.assertEqual(server_ssh._get("JOB_TTL"), 42)

            server._kde_until = float("0.0")
            with mock.patch.object(server_input, "_kde_until", 1234.5):
                self.assertEqual(server_input._get("_kde_until"), 1234.5)
        finally:
            server.JOB_TTL, server_ssh.JOB_TTL, synced_ttl = old_ttl
            if synced_ttl is not None:
                server_ssh._binding._synced["JOB_TTL"] = synced_ttl
            server._kde_until, server_input._kde_until, synced_kde = old_kde
            if synced_kde is not None:
                server_input._binding._synced["_kde_until"] = synced_kde

    def test_server_ssh_internal_helpers_respect_server_patches(self):
        res = subprocess.CompletedProcess(["ssh"], 1, "", "\x1b[31mboom\x1b[0m")
        with mock.patch.object(server, "strip_ansi", return_value="stripped-via-server") as patched_strip:
            err = server_ssh.openssh_failure("ssh", res)
        self.assertEqual(str(err), "stripped-via-server")
        self.assertGreaterEqual(patched_strip.call_count, 1)

        with mock.patch.object(server.frame_host, "run_ssh", return_value=res), \
             mock.patch.object(server, "_retryable_windows_ssh", return_value=False) as patched_retry:
            out = server_ssh._run_retryable_ssh(lambda: ["ssh", "frame", "true"])
        self.assertIs(out, res)
        patched_retry.assert_called_once_with(res)

        with tempfile.NamedTemporaryFile(delete=False) as tf:
            tf.write(b"payload")
            tmp_path = Path(tf.name)
        try:
            with mock.patch.object(server.shutil, "which", return_value=None), \
                 mock.patch.object(server, "_push_file_ssh_stream", return_value="streamed") as patched_stream:
                msg = server_ssh.push_file(tmp_path)
            self.assertEqual(msg, "streamed")
            patched_stream.assert_called_once()
        finally:
            tmp_path.unlink(missing_ok=True)

    def test_route_change_hook_fires_standalone_and_bound(self):
        # Standalone: server_ssh.route() resets server_input even without `server` imported.
        code = """
import sys
sys.path.insert(0, %r)
import server_ssh
import server_input

assert 'server' not in sys.modules
server_input._kde_queue.append({'key': 'x'})
server_input._kde_error = 'stale error'
server_input._kde_until = 999.0
server_ssh.route('frame-standalone-next', [])
assert server_input._kde_queue == [], server_input._kde_queue
assert server_input._kde_error is None, server_input._kde_error
assert server_input._kde_until == 0.0, server_input._kde_until
""" % (str(UI),)
        r = subprocess.run(
            [sys.executable, "-I", "-c", code],
            capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=15,
        )
        self.assertEqual(r.returncode, 0, r.stderr)

        # Bound: route() fires custom hooks and calls reset_pad_route once only when alias changes.
        old_frame = server.FRAME
        old_opts = list(server.HOST_OPTS)
        hook_calls = []

        def custom_hook():
            hook_calls.append(True)

        server_ssh.register_route_hook(custom_hook)
        try:
            with mock.patch.object(server, "reset_pad_route") as patched_reset, \
                 mock.patch.object(server.macview, "retarget"):
                server_ssh.route("frame-hook-test", [])
                self.assertEqual(patched_reset.call_count, 1)
                self.assertEqual(len(hook_calls), 1)
                # Same alias: route hooks must not re-fire.
                server_ssh.route("frame-hook-test", ["-o", "HostName=127.0.0.1"])
                self.assertEqual(patched_reset.call_count, 1)
                self.assertEqual(len(hook_calls), 1)
        finally:
            server_ssh._route_hooks.remove(custom_hook)
            with mock.patch.object(server._input, "stop"), \
                 mock.patch.object(server._touch, "stop"), \
                 mock.patch.object(server.macview, "retarget"):
                server.route(old_frame, old_opts)


if __name__ == "__main__":
    unittest.main()
