#!/usr/bin/env python3
"""Qualify a Frame Control release candidate on lxso2 without a person or agent.

For the newest draft that is newer than the latest published release (or the
tag given with --tag), this checks the exact tag commit's CI, runs the
independent installer audit, the locked real-headset smoke, the release gates
and the publisher's dry run, each from a clean checkout of the tag commit. It
then posts the GitHub commit status frame-control/release-qualified on that
commit: success, failure with the cause, or pending with the physical step the
headset needs. It never publishes, tags or edits a release.

The smoke is the tag's own scripts/frame-smoke.sh. That script owns
/tmp/frame-test.lock on the headset and runs its read-only standby, proximity
and battery preflight; this script only reads that outcome. Before the smoke it
checks that `ssh frame` connects and reads the Steam connection log (read-only)
to see whether Steam on the headset is signed in. It never signs in.

Re-running is safe. A failure or a success for the current draft id and
SHA256SUMS is left alone (--force re-qualifies it). Published tags also
require a current manifest and checksum check. A pending status is
re-posted only when its cause changes. A passing audit report and smoke result
are kept per commit and reused once the gate verifiers accept them again.

Usage:
  scripts/release-qualifier.py                 (newest qualifying draft; the timer)
  scripts/release-qualifier.py --tag v0.4.68   (one tag, draft or published)
  scripts/release-qualifier.py --tag v0.4.68 --force
See docs/releasing.md.
"""
import argparse
import contextlib
import fcntl
import json
import os
import re
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
if __name__ == "__main__":
    # Held until entry() installs the stop handler, so an early stop gives 130 too.
    signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)

REPO = "saphid/frame-control"
CONTEXT = "frame-control/release-qualified"
SCRIPTS = Path(__file__).resolve().parent
GATES = runpy.run_path(str(SCRIPTS / "verify-release-gates.py"))
CHECKSUMS = runpy.run_path(str(SCRIPTS / "release-checksums.py"))
# The publisher refuses unless the newest status names the draft and its
# SHA256SUMS digest exactly as this module's describe() writes them.
QUALIFIED = runpy.run_path(str(SCRIPTS / "verify-release-qualified.py"))
# Path-filtered workflows that a version-only release commit never triggers;
# docs/releasing.md runs them by hand with `gh workflow run X --ref main`.
DISPATCHABLE = ("syncthing-candidate.yml", "syncthing-flatpak-package.yml",
                "framey-sample-runtime.yml", "framey-sample-browser.yml")
REDISPATCH_AFTER = 3 * 3600
SMOKE_TIMEOUT = 45 * 60
SMOKE_STOP_GRACE = 5 * 60
LOCK = "/tmp/frame-test.lock"   # tests/smoke/frame_smoke.py's shared headset lock
TOKEN = re.compile(r"frame-smoke-[0-9a-f]{20}")   # its lock owner token
# GitHub read errors from the gates, the audit and the publisher. The next run
# retries them; after this many runs in a row the commit gets a failure.
TRANSIENT = ("GitHub gate read failed", "invalid GitHub gate response", "GitHub read failed",
             "download failed for", "HTTP 429", "HTTP 500", "HTTP 502", "HTTP 503", "HTTP 504")
TRANSIENT_LIMIT = 8
# Put first on the smoke's PATH: logs each ssh call's pid and arguments, then
# becomes the real ssh. The lock calls in that log carry the smoke's owner token.
SSH_TAP = """#!/bin/sh
printf '%s %s\\n' "$$" "$*" >> "$FRAME_QUALIFIER_SSH_LOG"
exec "$FRAME_QUALIFIER_SSH" "$@"
"""
STEAM_LOG = "~/.local/share/Steam/logs/connection_log.txt"
VERSION = re.compile(r"([0-9]+)\.([0-9]+)\.([0-9]+)")


class Outcome(Exception):
    """What to post: success, failure or pending, with a short description."""

    def __init__(self, state, description):
        super().__init__(description)
        self.state = state
        self.description = description


def pending(description):
    return Outcome("pending", description)


def failure(description):
    return Outcome("failure", description)


class Interrupted(Exception):
    pass


class GhError(RuntimeError):
    """A gh call failed; the qualifier counts it as a GitHub read error."""


def say(text):
    """Write to stdout; if it is gone (a closed pipe, a hung-up terminal), carry on.

    A failed write must never cut short the stop path (the smoke's SIGINT, the
    release of its lock), and Python's flush at exit must not fail either, so
    stdout is then pointed at /dev/null for the rest of the run.
    """
    try:
        print(text, flush=True)
    except (OSError, ValueError):
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
            os.close(devnull)
        except (OSError, ValueError):
            pass
        try:
            sys.stdout = open(os.devnull, "w")
        except OSError:
            pass


def log(message):
    say(time.strftime("%Y-%m-%dT%H:%M:%SZ ", time.gmtime()) + message)


def tail(text, lines=1):
    rows = [row.strip() for row in (text or "").splitlines() if row.strip()]
    return " ".join(rows[-lines:])


def clean_text(text, limit=140):
    """GitHub status descriptions hold 140 characters and no personal paths."""
    text = re.sub(r"/(?:home|Users)/[^/\s]+", "~", text or "")
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[:limit - 1] + "…"


# --- Stop signals ---------------------------------------------------------------
#
# SIGTERM, SIGINT and SIGHUP stop a run: exit 130, and no status posted after the
# stop. A handler that only sets a flag leaves a window between checking the flag
# and acting on it, so the sections that must not be cut short (starting a
# command, the smoke and the release of a lock it left, posting the status)
# block the signals instead and read them with sigpending(). When the outermost
# such section ends, a stop that came meanwhile is consumed and raised as
# Interrupted, in place of anything else being raised.

_stop = {"signal": 0, "raised": False}


def interrupted(message):
    """The Interrupted to raise for a stop. Later stop signals are then ignored."""
    _stop["raised"] = True
    return Interrupted(message)


def on_stop(signum, _frame):
    # No I/O: a print interrupted by this handler and repeated in it would raise
    # "reentrant call inside BufferedWriter".
    _stop["signal"] = _stop["signal"] or signum
    if not _stop["raised"]:
        raise interrupted(f"stop signal {signum}")


def pending_stop():
    """A stop signal held pending right now, or 0. It stays pending."""
    pending = signal.sigpending()
    return next((signum for signum in STOP_SIGNALS if signum in pending), 0)


@contextlib.contextmanager
def stops_held(message):
    """Hold stop signals for the block; then raise Interrupted for one that came."""
    old = signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
    outermost = not any(signum in old for signum in STOP_SIGNALS)
    try:
        yield
    finally:
        came = 0
        if outermost:
            pending = signal.sigpending()
            for signum in STOP_SIGNALS:
                if signum in pending:
                    signal.sigwait({signum})
                    came = came or signum
        signal.pthread_sigmask(signal.SIG_SETMASK, old)
        if came:
            _stop["signal"] = _stop["signal"] or came
            if not _stop["raised"]:
                raise interrupted(f"stop signal {came} received {message}")


def default_signal_mask():
    """preexec_fn: commands start without the qualifier's held stop signals."""
    signal.pthread_sigmask(signal.SIG_UNBLOCK, STOP_SIGNALS)


class _UnblockedSubprocess:
    """verify-release-gates.py's subprocess module, whose children start with stop
    signals unblocked like run()'s. Its reads run while stops are held, and some
    shells (bash as /bin/sh, as on macOS) pass a blocked mask on to gh."""

    def __getattr__(self, name):
        return getattr(subprocess, name)

    @staticmethod
    def run(*args, **kwargs):
        kwargs.setdefault("preexec_fn", default_signal_mask)
        return subprocess.run(*args, **kwargs)


GATES["api"].__globals__["subprocess"] = _UnblockedSubprocess()


def stops_are_held():
    return any(signum in signal.pthread_sigmask(signal.SIG_BLOCK, []) for signum in STOP_SIGNALS)


def run(command, *, timeout=600, env=None, cwd=None):
    """Run one command in its own process group; a stop or a timeout kills the whole group.

    Stops stay held for the whole command: raised from inside subprocess's own
    waiting, an exception can leave its internal lock taken and hang the next
    wait. A stop is noticed between short waits instead. Inside an outer held
    section (the smoke window) the command is left to finish.
    """
    args = [str(part) for part in command]
    log("run: " + " ".join(args))
    outermost = not stops_are_held()
    with stops_held("while a command ran; no status posted"):
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                encoding="utf-8", errors="replace", env=env, cwd=cwd,
                                start_new_session=True, preexec_fn=default_signal_mask)
        try:
            deadline = time.monotonic() + timeout
            while True:
                if outermost and pending_stop():
                    raise RuntimeError("stopped")   # stops_held raises Interrupted instead
                try:
                    out, err = proc.communicate(timeout=max(0.01, min(0.2, deadline - time.monotonic())))
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= deadline:
                        raise subprocess.TimeoutExpired(args, timeout)
        except BaseException:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            proc.wait()
            raise
    return subprocess.CompletedProcess(args, proc.returncode, out, err)


# --- GitHub ------------------------------------------------------------------

def gh(*args, timeout=120):
    result = run(["gh", *args], timeout=timeout)
    if result.returncode:
        raise GhError(f"gh {' '.join(args[:3])} failed: {tail(result.stderr)}")
    return result.stdout


def gh_json(path):
    return json.loads(gh("api", f"repos/{REPO}/{path}"))


def releases():
    lines = gh("api", "--paginate", f"repos/{REPO}/releases?per_page=100", "--jq", ".[]")
    return [json.loads(line) for line in lines.split("\n") if line.strip()]


def version_of(release):
    tag = release.get("tag_name") or ""
    match = re.fullmatch(r"v" + VERSION.pattern, tag)
    if not match and str(tag).startswith("untagged-"):
        match = re.fullmatch(r"Frame Control " + VERSION.pattern + r"(?:: .*)?",
                             release.get("name") or "", re.S)
    return tuple(int(part) for part in match.groups()[:3]) if match else None


def candidate(listing):
    """The newest non-withdrawn draft newer than the latest published release."""
    published = [version_of(r) for r in listing if r.get("draft") is False and not r.get("prerelease")]
    latest = max((v for v in published if v), default=(0, 0, 0))
    drafts = [(version_of(r), r) for r in listing if r.get("draft") is True]
    drafts = [(v, r) for v, r in drafts if v and v > latest
              and not (r.get("body") or "").lstrip().startswith("> **WITHDRAWN")]
    if not drafts:
        log("nothing to qualify: no draft newer than published "
            + "v%d.%d.%d" % latest)
        return None
    version, _ = max(drafts, key=lambda item: item[0])
    return "v%d.%d.%d" % version


def latest_status(sha):
    statuses = gh_json(f"commits/{sha}/statuses?per_page=100")
    for status in statuses if isinstance(statuses, list) else []:
        if isinstance(status, dict) and status.get("context") == CONTEXT:
            return status   # GitHub lists the newest first
    return None


def post_status(sha, outcome, previous):
    description = clean_text(outcome.description)
    if previous and previous.get("state") == outcome.state and previous.get("description") == description:
        log(f"status unchanged: {outcome.state}: {description}")
        return False
    gh("api", "-X", "POST", f"repos/{REPO}/statuses/{sha}", "-f", f"state={outcome.state}",
       "-f", f"context={CONTEXT}", "-f", f"description={description}")
    log(f"posted {CONTEXT} {outcome.state} on {sha}: {description}")
    return True


# --- The steps ------------------------------------------------------------------

class Qualifier:
    def __init__(self, args):
        self.args = args
        self.state = Path(args.state_dir)
        self.child = None
        self.stop_logged = False
        self.interrupted = False   # the smoke was sent its one SIGINT
        self.token = None   # the smoke's lock owner token, seen in its own ssh calls
        self.recovered = False   # the qualifier released a lock the smoke left

    @staticmethod
    def interruptible(out, lock_calls):
        """Whether one SIGINT now runs the smoke's cleanup and lock release.

        frame_smoke.py prints "Locked read-only preflight" once it owns the lock
        and is inside the try block whose finally releases it, and "==> N passed,"
        just before it leaves run_smoke to release the lock. A SIGINT while it
        takes or releases the lock would strand it, so none is sent while one of
        its ssh calls on the lock runs either (an error can skip the "==>" line).
        release_stranded covers what is left.
        """
        try:
            text = (out / "smoke.out").read_text(errors="replace")
        except OSError:
            return False
        return ("Locked read-only preflight" in text and not lock_calls
                and not re.search(r"^==> [0-9]+ passed, ", text, re.M))

    def lock_calls(self, out):
        """The smoke's running ssh calls on the headset lock, from the ssh tap's log.

        Also keeps the smoke's owner token, which those calls carry.
        """
        try:
            lines = (out / "ssh-calls.log").read_text(errors="replace").splitlines()
        except OSError:
            return []
        running = []
        for line in lines:
            pid, _, command = line.partition(" ")
            if LOCK not in command:
                continue
            found = TOKEN.search(command)
            if found:
                self.token = found.group(0)
            try:
                os.kill(int(pid), 0)
            except (ValueError, ProcessLookupError):
                continue
            except PermissionError:
                pass
            running.append(command)
        return running

    def release_stranded(self, out, work, env):
        """Release the lock if it still names this run's smoke, with the smoke's own release_lock.

        Returns "none" (no lock of this smoke's), "released" or "failed". A stop
        signal meanwhile waits for it.
        """
        self.lock_calls(out)
        if not self.token:
            return "none"
        try:
            owner = self.ssh(f"cat {LOCK}/owner 2>/dev/null").stdout.strip()
            if owner != self.token:
                return "none"
            log(f"the smoke left its own headset lock {LOCK}; releasing it")
            code = ("import sys; sys.path.insert(0, sys.argv[1]); import frame_smoke; "
                    "sys.exit(0 if frame_smoke.release_lock(sys.argv[2]) else 1)")
            result = run([sys.executable, "-c", code, work / "tests" / "smoke", self.token],
                         env=env, timeout=60)
            return "released" if result.returncode == 0 else "failed"
        except subprocess.TimeoutExpired:
            return "failed"

    def transient(self, sha, step, text, always=False):
        """Raise for a GitHub read error: retry next run, or fail after TRANSIENT_LIMIT runs.

        Each step counts its own runs in a row; passed() clears a step's count.
        """
        if pending_stop():
            # A stop killed the read (a terminal ^C reaches gh too): not GitHub's
            # fault, and stops_held raises Interrupted in place of this.
            raise RuntimeError("stopped")
        if not always and not any(marker in text for marker in TRANSIENT):
            return
        record = self.run_dir(sha) / "transient.json"
        counts = json.loads(record.read_text()) if record.exists() else {}
        counts[step] = counts.get(step, 0) + 1
        record.write_text(json.dumps(counts))
        if counts[step] >= TRANSIENT_LIMIT:
            raise failure(f"{step}: failed {counts[step]} runs in a row: {tail(text)}")
        raise RuntimeError(f"{step}: retrying next run ({counts[step]}/{TRANSIENT_LIMIT}): {tail(text)}")

    def passed(self, sha, step):
        record = self.run_dir(sha) / "transient.json"
        if record.exists():
            counts = json.loads(record.read_text())
            if counts.pop(step, None) is not None:
                record.write_text(json.dumps(counts))

    # CI
    def check_ci(self, tag, sha):
        with stops_held("during the CI check; no status posted"):
            self.check_ci_held(tag, sha)

    def check_ci_held(self, tag, sha):
        try:
            GATES["check_ci"](tag)
        except GATES["GateReadError"] as error:
            self.transient(sha, "CI gates", f"GitHub gate read failed: {error}")
        except GATES["GatePending"] as error:
            raise self.waiting_for_ci(sha, error)
        except GATES["GateError"] as error:
            raise failure(f"CI gate failed: {error}")
        self.passed(sha, "CI gates")

    def waiting_for_ci(self, sha, error):
        workflow = getattr(error, "workflow", None)
        if workflow not in DISPATCHABLE:
            return pending(f"waiting for CI: {error}")
        # The main CI runs before these in check_ci have passed, so any push run of
        # theirs would be listed by now: dispatch every one still missing at once.
        missing = []
        for name in DISPATCHABLE:
            try:
                GATES["exact_runs"](name, "main", sha, ("push", "workflow_dispatch"))
            except GATES["GateReadError"] as read:
                self.transient(sha, "CI gates", f"GitHub gate read failed: {read}")
            except GATES["GatePending"]:
                missing.append(name)
            except GATES["GateError"] as other:
                return failure(f"CI gate failed: {other}")
        main = gh_json("git/ref/heads/main").get("object", {}).get("sha")
        if main != sha:
            return failure(f"{', '.join(missing)} never ran at the release commit and main has moved on; "
                           "it can no longer run there")
        record = self.run_dir(sha) / "dispatched.json"
        sent = json.loads(record.read_text()) if record.exists() else {}
        due = [name for name in missing if time.time() - sent.get(name, 0) >= REDISPATCH_AFTER]
        for name in due:
            gh("api", "-X", "POST", f"repos/{REPO}/actions/workflows/{name}/dispatches", "-f", "ref=main")
            sent[name] = time.time()
        record.write_text(json.dumps(sent))
        if due:
            return pending(f"dispatched {len(due)} path-filtered workflow(s) on main at {sha[:12]}; waiting for them")
        return pending(f"waiting for {len(missing)} dispatched workflow(s) at {sha[:12]}")

    # Clean checkout of the tag commit
    def checkout(self, sha):
        work = self.state / "checkout"
        if not (work / ".git").exists():
            shutil.rmtree(work, ignore_errors=True)
            self.git(None, "clone", "--quiet", "--no-checkout", self.args.repo_url, str(work))
        self.git(work, "fetch", "--quiet", "--force", "--tags", "origin")
        self.git(work, "-c", "advice.detachedHead=false", "checkout", "--quiet", "--force", "--detach", sha)
        self.git(work, "clean", "-ffdxq")
        head = self.git(work, "rev-parse", "HEAD").strip()
        if head != sha or self.git(work, "status", "--porcelain", "--untracked-files=normal").strip():
            raise RuntimeError(f"could not make a clean checkout of {sha}")
        return work

    def git(self, cwd, *args):
        command = ["git"] + (["-C", str(cwd)] if cwd else []) + list(args)
        result = run(command, timeout=900)
        if result.returncode:
            raise RuntimeError(f"git {args[0]} failed: {tail(result.stderr)}")
        return result.stdout

    def run_dir(self, sha):
        folder = self.state / "runs" / sha
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    # Installer audit
    def audit(self, tag, sha, release, work):
        folder = self.run_dir(sha)
        saved = folder / "asset-audit.json"
        if saved.exists() and self.audit_matches(saved, tag, release, work):
            log(f"reusing installer audit {saved}")
            return saved
        report = folder / time.strftime("asset-audit-%Y%m%dT%H%M%SZ.json", time.gmtime())
        result = run([sys.executable, work / "scripts" / "audit-release-assets.py", tag,
                      "--report", report, "--launch-x86-appimage"], timeout=3600, env=self.env())
        (folder / "asset-audit.log").write_text(result.stdout + result.stderr)
        if result.returncode or not report.exists():
            self.transient(sha, "installer audit", result.stderr)
            raise failure(f"installer audit failed: {tail(result.stderr) or tail(result.stdout)}")
        if not self.audit_matches(report, tag, release, work):
            raise failure("installer audit report does not match the release")
        os.replace(report, saved)
        self.passed(sha, "installer audit")
        return saved

    def audit_matches(self, path, tag, release, work=None):
        if release.get("draft") is False:
            verifier = [SCRIPTS / "verify-release-asset-audit.py", "--published"]
        else:
            verifier = [work / "scripts" / "verify-release-asset-audit.py"]
        release_file = path.with_name("release.json")
        release_file.write_text(json.dumps(release))
        result = run([sys.executable, *verifier, path, release_file, tag], timeout=120, env=self.env())
        if result.returncode:
            if "download failed for" in result.stderr:
                raise GhError(tail(result.stderr))
            log("installer audit not accepted: " + tail(result.stderr))
        return result.returncode == 0

    # Headset
    def ssh(self, command, timeout=25):
        return run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", self.args.alias, command],
                   timeout=timeout)

    def reachable(self):
        try:
            return self.ssh("true").returncode == 0
        except subprocess.TimeoutExpired:
            return False

    def steam_signed_in(self):
        """True when the newest real-account "Logged On" follows any access denial."""
        try:
            # test -r first: the pipeline's status is tail's, so an unreadable
            # log would otherwise look like one with no sign-in.
            result = self.ssh(f"test -r {STEAM_LOG} && {{ grep -a -e 'Logged On' -e 'Access Denied' "
                              f"-e 'Do not reconnect' {STEAM_LOG} | tail -n 400; }}")
        except subprocess.TimeoutExpired:
            return None
        if result.returncode:
            return None
        signed_on = denied = -1
        for index, line in enumerate(result.stdout.splitlines()):
            if re.search(r"\[Logged On,[^\]]*\] \[U:1:[1-9][0-9]*\]", line):
                signed_on = index
            if "Access Denied" in line or "Do not reconnect" in line:
                denied = index
        return signed_on > denied

    def headset_ready(self):
        alias = self.args.alias
        if not self.reachable():
            raise pending(f"headset unreachable over SSH ({alias}): turn it on and connect it to the network")
        signed_in = self.steam_signed_in()
        if signed_in is None:
            raise pending("could not read the headset's Steam connection log")
        if not signed_in:
            raise pending("Steam signed out on headset: sign in to Steam on the headset (needs phone approval)")

    def smoke(self, sha, work):
        folder = self.run_dir(sha)
        saved = folder / "smoke-result.json"
        if saved.exists() and self.smoke_accepted(saved, sha, work):
            log(f"reusing headset smoke result {saved}")
            return saved
        self.headset_ready()
        prefix = time.strftime("smoke-%Y%m%dT%H%M%SZ-", time.gmtime())
        out = Path(tempfile.mkdtemp(prefix=prefix, dir=folder))
        # Unbuffered, so its "Locked read-only preflight" and "==> N passed" lines reach
        # smoke.out as they happen (see interruptible).
        tap = self.state / "ssh-tap"
        tap.mkdir(exist_ok=True)
        (tap / "ssh").write_text(SSH_TAP)
        (tap / "ssh").chmod(0o755)
        env = self.env(FRAME_ALIAS=self.args.alias, FRAME_SMOKE_RESULTS=str(out), PYTHONUNBUFFERED="1",
                       PATH=str(tap) + os.pathsep + os.environ.get("PATH", ""),
                       FRAME_QUALIFIER_SSH=shutil.which("ssh") or "ssh",
                       FRAME_QUALIFIER_SSH_LOG=str(out / "ssh-calls.log"))
        # Stops are held from before the smoke starts until a lock it left is
        # released; run_smoke reads them with pending_stop().
        with stops_held("during the smoke; no status posted"):
            code = self.run_smoke(["sh", str(work / "scripts" / "frame-smoke.sh")], env, out, work)
        output = (out / "smoke.out").read_text(errors="replace")
        errors = (out / "smoke.err").read_text(errors="replace")
        say(output + errors)
        if "could not release owned Frame lock" in errors:
            if self.recovered:
                # The lock is free again, but the smoke's result says it was not
                # released, so the gate rejects it: run the smoke again next time.
                self.transient(sha, "headset smoke lock", "the smoke could not release its headset lock; "
                               "the qualifier released it", always=True)
            raise failure(f"smoke could not release its headset lock {LOCK}")
        if code == 2:
            raise self.blocked(errors)
        results = sorted(out.glob("*.json"))
        if code != 0:
            if "sync of devkit games failed" in output + errors and self.steam_signed_in() is False:
                raise pending("Steam signed out on headset: sign in to Steam on the headset (needs phone approval)")
            raise failure("headset smoke failed: " + self.first_failure(results, errors))
        if len(results) != 1:
            raise failure("headset smoke left no single result file")
        if not self.smoke_accepted(results[0], sha, work, report=True):
            raise failure("headset smoke result rejected: " + self.rejection)
        shutil.copyfile(results[0], saved)
        return saved

    def run_smoke(self, command, env, out, work):
        log("run: " + " ".join(command))
        with open(out / "smoke.out", "w") as stdout, open(out / "smoke.err", "w") as stderr:
            # Its own session: a terminal ^C or systemd's stop signal reaches only
            # this process, which turns it into one SIGINT for the smoke, sent only
            # while that SIGINT cannot strand the headset lock.
            if pending_stop():   # stopped before the smoke exists: never start it
                raise interrupted(f"stop signal {pending_stop()} received before the smoke started; "
                                  "no status posted")
            self.child = subprocess.Popen(command, env=env, stdout=stdout, stderr=stderr,
                                          stdin=subprocess.DEVNULL, start_new_session=True,
                                          preexec_fn=default_signal_mask)
            try:
                deadline = time.monotonic() + self.args.smoke_timeout
                timed_out = killed = False
                if pending_stop():
                    # It came as the smoke was being started: it is still starting
                    # Python, far from its lock. Stop it and everything it started.
                    os.killpg(self.child.pid, signal.SIGKILL)
                    self.child.wait()
                while self.child.poll() is None:
                    if time.monotonic() > deadline and not timed_out:
                        log("smoke timed out: it will be asked to stop once that cannot strand its lock")
                        timed_out = True
                        deadline = time.monotonic() + self.args.smoke_stop_grace
                    elif time.monotonic() > deadline:
                        # Its whole session: an ssh call still in flight must not
                        # outlive it and take the lock after release_stranded looked.
                        os.killpg(self.child.pid, signal.SIGKILL)
                        self.child.wait()
                        deadline = time.monotonic() + 30
                        while self.lock_calls(out) and time.monotonic() < deadline:
                            time.sleep(0.1)
                        killed = True
                        break
                    stop = pending_stop()
                    if stop and not self.stop_logged:
                        log(f"signal {stop}: the smoke will be asked to stop once that cannot strand its lock")
                        self.stop_logged = True
                    if ((timed_out or stop) and not self.interrupted
                            and self.interruptible(out, self.lock_calls(out))):
                        log("asking the smoke to stop and release the headset lock")
                        self.interrupted = True
                        # SIGINT is KeyboardInterrupt in frame_smoke.py, whose finally
                        # blocks clean up the titles and release only its own lock.
                        os.kill(self.child.pid, signal.SIGINT)
                    time.sleep(0.05)
                code = self.child.returncode
            finally:
                self.child = None
        released = self.release_stranded(out, work, env)
        self.recovered = released == "released"
        if pending_stop():   # stops_held raises it when the smoke window closes
            if released == "failed":
                log(f"the smoke's headset lock {LOCK} is still held and could not be released")
            return code
        if released == "failed":
            raise failure(f"smoke left its headset lock {LOCK} and it could not be released")
        if killed:
            raise failure(f"headset smoke did not stop and was killed"
                          + ("; the qualifier released its lock" if self.recovered else ""))
        if timed_out and self.interrupted:
            raise failure(f"headset smoke timed out after {int(self.args.smoke_timeout)} s and was stopped")
        return code

    def blocked(self, errors):
        """The smoke's own lock and preflight refused to start: say what the headset needs."""
        if "Shared Frame lock busy or unreachable" in errors:
            if not self.reachable():
                return pending(f"headset unreachable over SSH ({self.args.alias}): "
                               "turn it on and connect it to the network")
            owner = self.ssh(f"cat {LOCK}/owner 2>/dev/null").stdout.strip()
            return pending(f"headset busy: {LOCK} is held by {owner or 'another test'}; "
                           "waits for it to finish (remove it only if nothing runs)")
        if "Frame is awake or SteamVR activity is unknown" in errors:
            return pending("headset awake or in use (SteamVR not in standby): leave it docked and idle")
        if "Frame proximity is active or unknown" in errors:
            return pending("headset proximity sensor active (worn?): take it off and leave it idle")
        if "Frame battery is unavailable or below the smoke threshold" in errors:
            match = re.search(r"battery \[([0-9, ]*)\]", errors)
            level = f"battery {match.group(1)}%" if match and match.group(1) else "battery low or unreadable"
            return pending(f"headset {level}; smoke needs 20%: dock it to charge")
        return pending("headset smoke did not start: " + tail(errors))

    @staticmethod
    def first_failure(results, errors):
        for path in results:
            try:
                steps = json.loads(path.read_text()).get("steps", [])
            except (OSError, ValueError):
                continue
            for step in steps:
                if not step.get("ok"):
                    why = step.get("reason") or step.get("error") or "failed"
                    return f"{step.get('step')}: {why}"
        return tail(errors) or "no result"

    def smoke_accepted(self, path, sha, work, report=False):
        result = run([sys.executable, work / "scripts" / "verify-frame-smoke-result.py", path, sha], timeout=60)
        self.rejection = tail(result.stderr)
        if result.returncode and report:
            log("smoke result rejected: " + self.rejection)
        return result.returncode == 0

    # Gates and the publisher's dry run, both from the tag commit's own scripts
    def gates(self, tag, sha, smoke, work):
        result = run([sys.executable, work / "scripts" / "verify-release-gates.py", tag, smoke],
                     timeout=900, env=self.env())
        say(result.stdout + result.stderr)
        if result.returncode:
            self.transient(sha, "release gates", result.stderr)
            raise failure(tail(result.stderr) or "release gates failed")
        self.passed(sha, "release gates")

    def dry_run(self, tag, sha, release, smoke, audit, work):
        env = self.env(FRAME_SMOKE_RESULT=str(smoke), RELEASE_ASSET_AUDIT=str(audit))
        result = run(["sh", work / "scripts" / "publish-release.sh", "--dry-run", tag],
                     timeout=900, env=env)
        say(result.stdout + result.stderr)
        (self.run_dir(sha) / "publish-dry-run.log").write_text(result.stdout + result.stderr)
        if result.returncode == 0 and release.get("draft"):
            return "publisher dry run passed"
        if (result.returncode and not release.get("draft") and "is already published" in result.stderr
                and f"exact release commit: {sha}" in result.stdout):
            # publish-release.sh checks every gate and the clean tag checkout,
            # then refuses a published release before touching it.
            return "already published: dry run passed its gates, then refused as designed"
        self.transient(sha, "publisher dry run", result.stdout + result.stderr)
        raise failure("publisher dry run refused: " + (tail(result.stderr) or tail(result.stdout)))

    @staticmethod
    def qualified(release, audit, smoke):
        """The success description: the exact draft and SHA256SUMS digest the publisher will require."""
        try:
            words = QUALIFIED["describe"](release)
        except ValueError as error:
            raise failure(f"cannot name the qualified artifacts: {error}")
        if json.loads(audit.read_text()).get("sha256sumsSha256") != QUALIFIED["sums_digest"](release):
            raise failure("installer audit saw a different SHA256SUMS than the release has")
        passed = json.loads(smoke.read_text()).get("passed")
        detail = f" ({'published; ' if not release.get('draft') else 'headset '}smoke {passed}/{passed})"
        return words + detail if len(words + detail) <= 140 else words

    def still_qualified(self, tag, sha, status):
        """A public success also needs current evidence for the updater channel."""
        try:
            release = CHECKSUMS["find_release"]((json.dumps(r) for r in releases()), tag)
            QUALIFIED["verify_description"](release, status.get("description"))
        except ValueError:
            return False
        if release.get("draft") is True:
            return True
        saved = self.run_dir(sha) / "asset-audit.json"
        return release.get("draft") is False and saved.exists() and self.audit_matches(saved, tag, release)

    def env(self, **extra):
        return dict(os.environ, PYTHONDONTWRITEBYTECODE="1", GH_NO_UPDATE_NOTIFIER="1", **extra)

    # One tag
    def qualify(self, tag):
        try:
            with stops_held("while reading the tag; no status posted"):
                sha = GATES["tag_commit"](tag)
        except GATES["GateError"] as error:
            log(f"{tag}: not qualifying: {error}")
            return None
        previous = latest_status(sha)
        started = time.time()
        steps = {}
        try:
            try:
                if previous and previous.get("state") in ("success", "failure") and not self.args.force:
                    if previous["state"] == "failure" or self.still_qualified(tag, sha, previous):
                        self.passed(sha, "GitHub")
                        log(f"{tag} at {sha}: already {previous['state']}: {previous.get('description')}")
                        return previous["state"]
                    log(f"{tag} at {sha}: success names other artifacts or needs a fresh audit; qualifying again")
                log(f"qualifying {tag} at {sha}")
                self.check_ci(tag, sha)
                steps["ci"] = "passed"
                try:
                    release = CHECKSUMS["find_release"]((json.dumps(r) for r in releases()), tag)
                except ValueError as error:
                    raise failure(f"release lookup failed: {error}")
                work = self.checkout(sha)
                audit = self.audit(tag, sha, release, work)
                steps["audit"] = str(audit)
                smoke = self.smoke(sha, work)
                steps["smoke"] = str(smoke)
                self.gates(tag, sha, smoke, work)
                steps["gates"] = "passed"
                steps["dry_run"] = self.dry_run(tag, sha, release, smoke, audit, work)
                if release.get("draft") is False:
                    current = gh_json(f"releases/{release['id']}")
                    if (not isinstance(current, dict) or current.get("draft") is not False
                            or not self.audit_matches(audit, tag, current)):
                        raise failure("public release no longer matches the verified audit")
            except GhError as error:
                self.transient(sha, "GitHub", str(error), always=True)
            outcome = Outcome("success", self.qualified(release, audit, smoke))
        except Outcome as result:
            outcome = result
        record = {"tag": tag, "commit": sha, "state": outcome.state,
                  "description": clean_text(outcome.description), "steps": steps,
                  "started": started, "finished": time.time()}
        with open(self.run_dir(sha) / "history.jsonl", "a") as history:
            history.write(json.dumps(record) + "\n")
        with stops_held("while the status was being posted; it may be on GitHub"):
            if pending_stop():
                raise interrupted(f"stop signal {pending_stop()} received before the status was posted; "
                                  "no status posted")
            post_status(sha, outcome, previous)
            # Only once the outcome is on GitHub: a failed post keeps the counts.
            (self.run_dir(sha) / "transient.json").unlink(missing_ok=True)
        return outcome.state

    def main(self):
        self.state.mkdir(parents=True, exist_ok=True)
        with open(self.state / "qualifier.lock", "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                log("another qualifier run holds the lock; nothing to do")
                return 0
            tag = self.args.tag or candidate(releases())
            if tag:
                self.qualify(tag)
        return 0


def parse_args(argv):
    state_home = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tag", help="qualify this tag (default: newest draft newer than the latest release)")
    parser.add_argument("--force", action="store_true", help="re-qualify a commit that already has success or failure")
    parser.add_argument("--state-dir", default=os.path.join(state_home, "frame-control-qualifier"))
    parser.add_argument("--repo-url", default=f"https://github.com/{REPO}.git")
    parser.add_argument("--alias", default=os.environ.get("FRAME_ALIAS", "frame"))
    parser.add_argument("--smoke-timeout", type=float, default=SMOKE_TIMEOUT, help=argparse.SUPPRESS)
    parser.add_argument("--smoke-stop-grace", type=float, default=SMOKE_STOP_GRACE, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.tag and not re.fullmatch(r"v" + VERSION.pattern, args.tag):
        parser.error("--tag must look like v0.4.68")
    return args


def entry(argv):
    for signum in STOP_SIGNALS:
        signal.signal(signum, on_stop)
    try:
        # The outer try also catches a stop that lands while an error is handled.
        try:
            # Held since the script started: a stop that came during the imports
            # is delivered here and handled like any other.
            signal.pthread_sigmask(signal.SIG_UNBLOCK, STOP_SIGNALS)
            code = Qualifier(parse_args(argv)).main()
            # Finished: from here a stop cannot cut the exit short; it still gives 130.
            signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
            late = pending_stop()
            if late:
                log(f"stopped: stop signal {late} received after the run finished")
                sys.exit(130)
            sys.exit(code)
        except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as error:
            signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
            log(f"qualifier error: {error}")
            sys.exit(130 if pending_stop() else 1)
    except Interrupted as stop:
        signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)   # the run is over
        log(f"stopped: {stop}")
        sys.exit(130)


if __name__ == "__main__":
    entry(sys.argv[1:])
