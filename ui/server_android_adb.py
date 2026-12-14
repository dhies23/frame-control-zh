"""ADB tunnel lifecycle, Podman shell fallback, and Android display controls for ui/server.py.

Each running Lepton instance listens for ADB on the Frame (5555 is Lepton
Development; own-instance apps get the next free port). ADB goes through a
dedicated SSH forward that lives only for the request, like
scripts/install-apk.sh, and is always torn down with an adb disconnect.
"""
import json
import math
import re
import shlex
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

_HERE_DIR = str(Path(__file__).resolve().parent)
if _HERE_DIR not in sys.path:
    sys.path.insert(0, _HERE_DIR)

import frame_android  # noqa: E402
import frame_host  # noqa: E402
import server_ssh  # noqa: E402
from server_ssh import Failure, _Binding  # noqa: E402

_binding = _Binding(globals(), fallback=server_ssh)
_get = _binding.get


def bind(module):
    """Bind this module's dynamic hook lookups to the `server` facade module."""
    _binding.bind(module)


def __getattr__(name):
    if name == "_live_tunnels":
        return server_ssh._live_tunnels
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


ADB_PORTS = range(5555, 5600)
SIZE_RE = re.compile(r"^([0-9]{3,4})x([0-9]{3,4})$")
DENSITY_RANGE = (120, 640)
WIDTH_RANGE, HEIGHT_RANGE = (640, 3840), (360, 2160)
FONT_RANGE = (0.5, 2.0)
KNOWN_LABELS = {"com.t3tools.t3code": "T3 Code", "org.fdroid.fdroid": "F-Droid"}
# One ADB session at a time: requests are rare, and it keeps adb's state simple.
_adb_lock = threading.Lock()


def adb_path():
    fh = _get("frame_host")
    try:
        return fh.adb()
    except fh.HostError as e:
        raise Failure(str(e), 500)


def adb(adb_bin, *args, timeout=20):
    sub = _get("subprocess")
    try:
        r = sub.run([adb_bin, *args], capture_output=True, stdin=sub.DEVNULL, text=True,
                    encoding="utf-8", errors="replace", timeout=timeout)
    except sub.TimeoutExpired:
        raise Failure(f"adb {' '.join(args[-2:])} timed out")
    except OSError as exc:
        raise Failure(f"adb {' '.join(args[-2:])} failed: {exc}") from exc
    out = (r.stdout + r.stderr).strip()
    if r.returncode != 0:
        raise Failure(out or f"adb exited {r.returncode}")
    return out


def free_local_port():
    with _get("socket").socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class AdbTunnel:
    """SSH forwards from local loopback to Frame ADB ports, plus adb connections.

    `with AdbTunnel([5555, 5557]) as t: t.shell(5555, "wm size")`. On exit it
    disconnects adb and kills the ssh process, whatever happened inside.
    """

    def __init__(self, ports):
        self.remote = list(ports)
        self.local = {}
        self.proc = None
        self.adb = _get("adb_path")()

    def __enter__(self):
        if not _get("_adb_lock").acquire(timeout=60):
            raise Failure("another Android display request is still running; try again", 503)
        try:
            self._open()
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def _open(self):
        try:
            self._forward()
        except Failure:
            # A local port picked by free_local_port() can be taken before ssh
            # binds it (ExitOnForwardFailure turns that into an error): retry once.
            self._stop_ssh()
            self._forward()
        self.failed = {}
        run_adb = _get("adb")
        for p in self.remote:
            out = run_adb(self.adb, "connect", self.serial(p), timeout=15)
            # adb connect exits 0 even when it fails; check what it says. Keep
            # going so one stuck port doesn't hide the healthy instances.
            if "connected to" not in out:
                self.failed[p] = f"adb couldn't connect to Frame port {p}: {out}"

    def _forward(self):
        sub = _get("subprocess")
        tm = _get("time")
        sock = _get("socket")
        fh = _get("frame_host")
        tunnels = _get("_live_tunnels")
        pick_port = _get("free_local_port")
        self.local = {p: pick_port() for p in self.remote}
        fwd = [a for p, lp in self.local.items() for a in ("-L", f"127.0.0.1:{lp}:127.0.0.1:{p}")]
        # Its own connection (ControlPath=none), so killing it drops the forwards.
        self.proc = _proc = sub.Popen(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "ControlPath=none", *_get("HOST_OPTS"),
             "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=5", "-N", *fwd, _get("FRAME")],
            stdin=sub.DEVNULL, stdout=sub.DEVNULL, stderr=sub.PIPE)
        tunnels.add(_proc)
        deadline = tm.time() + 12
        pending = set(self.local.values())
        while pending:
            if self.proc.poll() is not None:
                err = self.proc.stderr.read().decode(errors="replace").strip()
                message = err or fh.ssh_exit_message(self.proc.returncode)
                failure = Failure(f"ADB tunnel failed: {message}")
                if fh.ssh_link_failed(self.proc.returncode, err):
                    fh.link_failure(failure)
                raise failure
            if tm.time() > deadline:
                raise Failure("ADB tunnel didn't come up within 12s")
            for lp in list(pending):
                try:
                    sock.create_connection(("127.0.0.1", lp), timeout=0.5).close()
                    pending.discard(lp)
                except OSError:
                    pass
            if pending:
                tm.sleep(0.1)

    def serial(self, port):
        return f"127.0.0.1:{self.local[port]}"

    def shell(self, port, command, timeout=20):
        if port in getattr(self, "failed", {}):
            raise Failure(self.failed[port])
        return _get("adb")(self.adb, "-s", self.serial(port), "shell", command, timeout=timeout)

    def _stop_ssh(self):
        sub = _get("subprocess")
        tunnels = _get("_live_tunnels")
        proc, self.proc = self.proc, None
        if not proc:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(5)
                except sub.TimeoutExpired:
                    try:
                        proc.kill()
                    except OSError:
                        pass
                    try:
                        proc.wait(5)
                    except (sub.TimeoutExpired, OSError):
                        pass
        except OSError:
            pass
        finally:
            tunnels.discard(proc)
            if proc.stderr:
                try:
                    proc.stderr.close()
                except OSError:
                    pass

    def __exit__(self, *exc):
        sub = _get("subprocess")
        try:
            # Tunnel first: it's what could outlive us. `adb disconnect` only
            # talks to the local adb server, so it works without the tunnel.
            self._stop_ssh()
            for p in self.local:
                try:
                    sub.run([self.adb, "disconnect", self.serial(p)], capture_output=True, stdin=sub.DEVNULL, timeout=10)
                except (sub.TimeoutExpired, OSError):
                    pass
        finally:
            _get("_adb_lock").release()
        return False


class PodmanShell:
    """AdbTunnel's stand-in on the Frame itself: there's no adb there, but each
    instance is a podman container, so run Android's shell inside it."""

    def __init__(self, ports, containers):
        self.containers = containers

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def shell(self, port, command, timeout=20):
        ctr = self.containers.get(port)
        if not ctr:
            raise Failure(f"port {port} isn't a Lepton container this app can reach")
        return _get("ssh")(f"podman exec {shlex.quote(ctr)} /system/bin/sh -c {shlex.quote(command)}", timeout=timeout)


def android_shell(ports, containers):
    return _get("PodmanShell")(ports, containers) if _get("LOCAL") else _get("AdbTunnel")(ports)


DISPLAY_READ = "echo @@pkgs; pm list packages -3; echo @@size; wm size; echo @@density; wm density; " \
               "echo @@font; settings get system font_scale"


def parse_display(out):
    sec, parts = None, {}
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("@@"):
            sec = line[2:]
            parts[sec] = []
        elif sec and line:
            parts[sec].append(line)

    def pick(lines, key):
        for line in lines:
            if line.lower().startswith(key) and ":" in line:
                return line.split(":", 1)[1].strip()
        return None

    size, density = parts.get("size", []), parts.get("density", [])
    font = (parts.get("font") or ["null"])[0]
    try:
        parsed_font = None if font == "null" else float(font)
        font_scale = parsed_font if parsed_font is not None and math.isfinite(parsed_font) else None
    except ValueError:
        font_scale = None
    phys_d, over_d = pick(density, "physical density"), pick(density, "override density")
    return {
        "packages": sorted(line.split(":", 1)[1] for line in parts.get("pkgs", []) if line.startswith("package:")),
        "physicalSize": pick(size, "physical size"),
        "overrideSize": pick(size, "override size"),
        "physicalDensity": int(phys_d) if phys_d and phys_d.isascii() and phys_d.isdigit() else None,
        "overrideDensity": int(over_d) if over_d and over_d.isascii() and over_d.isdigit() else None,
        # null means never set, which Android treats as 1.0.
        "fontScale": font_scale,
    }


def lepton_ports():
    """Frame ADB ports (5555-5599) that are listening now, with container names and app labels."""
    apps_dir = _get("frame_android").APPS_DIR
    adb_ports = _get("ADB_PORTS")
    out = _get("ssh")(
        "ss -ltnH; echo @@podman; podman ps --format '{{.Names}} {{.Labels.adb_port}}' 2>/dev/null; "
        f"echo @@meta; for f in {apps_dir}/*/meta.json; do [ -f \"$f\" ] && cat \"$f\" && echo @@m; done; true",
        timeout=20,
    )
    listen, _, rest = out.partition("@@podman")
    podman, _, meta = rest.partition("@@meta")
    ports = set()
    for line in listen.splitlines():
        cols = line.split()
        if len(cols) >= 4:
            port = cols[3].rsplit(":", 1)[-1]
            if port.isascii() and port.isdigit() and int(port) in adb_ports:
                ports.add(int(port))
    containers = {}
    for line in podman.splitlines():
        cols = line.split()
        if len(cols) == 2 and cols[1].isascii() and cols[1].isdigit():
            containers[int(cols[1])] = cols[0]
    labels = dict(_get("KNOWN_LABELS"))
    for chunk in meta.split("@@m"):
        try:
            m = json.loads(chunk)
            labels[str(m["package"])] = str(m["label"])
        except (ValueError, KeyError, TypeError):
            pass
    return sorted(ports), containers, labels


def android_displays():
    ports, containers, labels = _get("lepton_ports")()
    if not ports:
        return {"instances": []}
    instances = []
    display_read = _get("DISPLAY_READ")
    parse = _get("parse_display")
    with _get("android_shell")(ports, containers) as t:
        for p in ports:
            item = {"port": p, "container": containers.get(p)}
            try:
                item.update(parse(t.shell(p, display_read)))
            except Failure as e:
                item["error"] = str(e)
            item["labels"] = {pkg: labels[pkg] for pkg in item.get("packages", []) if pkg in labels}
            instances.append(item)
    return {"instances": instances}


def android_display(body):
    adb_ports = _get("ADB_PORTS")
    size_re = _get("SIZE_RE")
    width_range = _get("WIDTH_RANGE")
    height_range = _get("HEIGHT_RANGE")
    density_range = _get("DENSITY_RANGE")
    font_range = _get("FONT_RANGE")
    port = body.get("port")
    if type(port) is not int or port not in adb_ports:
        raise Failure(f"port must be an integer {adb_ports.start}-{adb_ports.stop - 1}", 400)
    cmds = []

    size = body.get("size")
    if size is not None:
        if size == "reset":
            cmds.append("wm size reset")
        else:
            m = size_re.fullmatch(size) if isinstance(size, str) else None
            if not m:
                raise Failure("size must be WIDTHxHEIGHT (e.g. 2560x1440) or \"reset\"", 400)
            w, h = int(m[1]), int(m[2])
            if not (width_range[0] <= w <= width_range[1] and height_range[0] <= h <= height_range[1]):
                raise Failure(f"size must be {width_range[0]}-{width_range[1]} wide and "
                              f"{height_range[0]}-{height_range[1]} high", 400)
            cmds.append(f"wm size {w}x{h}")

    density = body.get("density")
    if density is not None:
        if density == "reset":
            cmds.append("wm density reset")
        elif type(density) is int and density_range[0] <= density <= density_range[1]:
            cmds.append(f"wm density {density}")
        else:
            raise Failure(f"density must be an integer {density_range[0]}-{density_range[1]} or \"reset\"", 400)

    font = body.get("fontScale")
    if font is not None:
        if font == "reset":
            # Applying a config change (e.g. the wm resets just before) writes
            # font_scale=1.0 back asynchronously, so delete again once it settles.
            cmds.append("settings delete system font_scale; sleep 1; settings delete system font_scale")
        elif type(font) in (int, float) and font_range[0] <= font <= font_range[1]:
            cmds.append(f"settings put system font_scale {round(float(font), 3):g}")
        else:
            raise Failure(f"fontScale must be a number {font_range[0]}-{font_range[1]} or \"reset\"", 400)

    if not cmds:
        raise Failure("nothing to change: give density, size or fontScale", 400)
    ports, containers, _ = _get("lepton_ports")()
    if port not in ports:
        raise Failure(f"no Lepton instance is listening on Frame port {port}", 404)
    display_read = _get("DISPLAY_READ")
    with _get("android_shell")([port], containers) as t:
        for c in cmds:
            out = t.shell(port, c)
            # wm prints usage or an exception on failure but may still exit 0.
            if re.search(r"exception|error|usage", out, re.I):
                raise Failure(f"{c}: {out}")
        now = _get("parse_display")(t.shell(port, display_read))
    now["port"] = port
    return {"message": f"Port {port}: " + "; ".join(c.split(";")[0] for c in cmds), "display": now}
