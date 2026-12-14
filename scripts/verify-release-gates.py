#!/usr/bin/env python3
"""Refuse publication unless CI, tagged installers, and exact Frame smoke passed.

This checks GitHub's current run and job records, not a prior PR's check marks.
Independent package checks and release verification remain release-procedure
gates documented in docs/releasing.md.
"""
import json
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote


REPO = "saphid/frame-control"
MAIN_JOBS = {
    "checks", "e2e", "ios", "wireless-windows",
    "server-tests (ubuntu-latest, 3.13)",
    "server-tests (macos-latest, 3.12)",
    "server-tests (windows-latest, 3.12)",
}
RELEASE_JOBS = {
    "draft", "checksums",
    "build (windows-latest, dist:win, app/dist/*.exe app/dist/*.zip)",
    "build (ubuntu-latest, dist:linux, app/dist/*.AppImage app/dist/*.deb)",
    "build (macos-15-intel, dist:mac:x64, app/dist/*.dmg app/dist/*.zip)",
    "build (macos-latest, dist, app/dist/*.dmg app/dist/*.zip)",
}
DECKY_JOBS = {"decky-runtime (ubuntu-latest)", "decky-runtime (ubuntu-24.04-arm)"}
OWNERSHIP_JOBS = {"owned-watchdog (ubuntu-latest)", "owned-watchdog (ubuntu-24.04-arm)"}
SAMPLE_RUNTIME_JOBS = {"sample-runtime (ubuntu-latest)", "sample-runtime (ubuntu-24.04-arm)"}
SAMPLE_BROWSER_JOBS = {"sample-browser"}
SIGNED_PACKAGE_JOBS = {
    "signed-package (ubuntu-latest)", "signed-package (ubuntu-24.04-arm)",
    "signed-package (ubuntu-latest, browser HTTP)",
    "signed-package (ubuntu-24.04-arm, browser HTTP)",
    "signed-package (ubuntu-latest, production parent HTTP)",
}


class GateError(Exception):
    pass


class GateReadError(GateError):
    """GitHub could not be read; the release qualifier retries instead of failing."""


class GatePending(GateError):
    """A required run or job has not finished, or has not started at this commit.

    The release qualifier waits on these instead of reporting a failure. The
    publisher refuses them exactly like any other gate error.
    """

    def __init__(self, message, workflow=None):
        super().__init__(message)
        self.workflow = workflow


def api(path):
    # publish-release.sh already requires sh. Resolve gh through that same
    # shell: on Git Bash, Python's Windows CreateProcess skips an extensionless
    # test gh shim in PATH and accidentally launches the real gh.exe instead.
    command = ["sh", "-c", 'gh api "$1"', "sh", f"repos/{REPO}/{path}"]
    try:
        result = subprocess.run(
            command, text=True, encoding="utf-8", errors="replace",
            capture_output=True, check=False, timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise GateReadError(f"GitHub gate read failed for {path}: {error}") from error
    if result.returncode:
        raise GateReadError(f"GitHub gate read failed for {path}: {result.stderr.strip()}")
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise GateReadError(f"invalid GitHub gate response for {path}: {error}") from error
    if not isinstance(data, dict):
        raise GateError(f"invalid GitHub gate response for {path}: expected JSON object")
    return data


def tag_commit(tag):
    ref_data = api(f"git/ref/tags/{quote(tag, safe='')}")
    if not isinstance(ref_data, dict):
        raise GateError(f"{tag} returned invalid tag ref response")
    target = ref_data.get("object") if isinstance(ref_data.get("object"), dict) else {}
    for _ in range(5):
        kind, sha = target.get("type"), target.get("sha")
        if not isinstance(sha, str) or len(sha) != 40:
            raise GateError(f"{tag} has no valid tag target")
        if kind == "commit":
            return sha
        if kind != "tag":
            raise GateError(f"{tag} points to unsupported Git object {kind!r}")
        tag_data = api(f"git/tags/{sha}")
        if not isinstance(tag_data, dict):
            raise GateError(f"{tag} returned invalid tag object response")
        target = tag_data.get("object") if isinstance(tag_data.get("object"), dict) else {}
    raise GateError(f"{tag} has too many nested tag objects")


def exact_runs(workflow, branch, sha, event):
    events = (event,) if isinstance(event, str) else event
    query = f"actions/workflows/{workflow}/runs?branch={quote(branch, safe='')}&head_sha={sha}&per_page=100"
    runs = []
    for page in range(1, 21):
        data = api(f"{query}&page={page}")
        if not isinstance(data, dict):
            raise GateError(f"invalid {workflow} run list for {branch} at {sha}")
        batch = data.get("workflow_runs")
        total = data.get("total_count")
        if not isinstance(batch, list) or type(total) is not int or total < 0:
            raise GateError(f"invalid {workflow} run list for {branch} at {sha}")
        runs.extend(batch)
        if len(runs) >= total or len(batch) < 100:
            break
    if (len(runs) != total
            or any(not isinstance(run, dict) or type(run.get("id")) is not int for run in runs)
            or len({run["id"] for run in runs}) != len(runs)):
        raise GateError(f"incomplete or duplicate {workflow} run list for {branch} at {sha}")
    matching = [run for run in runs if run.get("head_sha") == sha
                and run.get("head_branch") == branch and run.get("event") in events]
    if not matching:
        raise GatePending(f"no exact {workflow} {event} run for {branch} at {sha}", workflow)
    return sorted(matching, key=lambda item: item["id"])


def successful_jobs(run, required):
    attempt = run.get("run_attempt")
    if type(attempt) is not int or attempt < 1:
        raise GateError(f"run {run['id']} has no valid attempt number")
    latest_jobs = None
    for number in range(1, attempt + 1):
        data = api(f"actions/runs/{run['id']}/attempts/{number}/jobs?per_page=100")
        if not isinstance(data, dict):
            raise GateError(f"run {run['id']} attempt {number} returned invalid job data")
        jobs = data.get("jobs")
        if not isinstance(jobs, list):
            raise GateError(f"run {run['id']} attempt {number} has invalid job list")
        if type(data.get("total_count")) is not int or data.get("total_count") != len(jobs):
            raise GateError(f"run {run['id']} attempt {number} has more jobs than the gate inspected")
        if not jobs or any(not isinstance(job, dict) or not isinstance(job.get("name"), str) for job in jobs):
            raise GateError(f"run {run['id']} attempt {number} has missing or invalid jobs")
        names = [job["name"] for job in jobs]
        if len(names) != len(set(names)):
            raise GateError(f"run {run['id']} attempt {number} has missing or duplicate jobs")
        bad = [f"{job.get('name')}: {job.get('status')}/{job.get('conclusion')}"
               for job in jobs if job.get("status") != "completed" or job.get("conclusion") != "success"]
        if bad:
            message = f"run {run['id']} attempt {number} has unfinished, failed, cancelled, or skipped jobs: {bad}"
            if all(job.get("status") != "completed" for job in jobs
                   if job.get("status") != "completed" or job.get("conclusion") != "success"):
                raise GatePending(message)
            raise GateError(message)
        latest_jobs = jobs
    names = [job["name"] for job in latest_jobs]
    if not required.issubset(names):
        missing = sorted(required.difference(names))
        raise GateError(f"run {run['id']} has missing jobs in its latest attempt: {missing}")
    print(f"gate passed: {run.get('html_url')} ({len(latest_jobs)} jobs, {attempt} attempts)")


def check_ci(tag):
    """Check every exact-commit CI gate for tag and return the tag's commit."""
    if not tag.startswith("v") or not tag[1:]:
        raise GateError("expected a version tag beginning with v")
    sha = tag_commit(tag)
    # Path filters may omit ownership, signed-package and sample workflows on a
    # version-only main commit; manual runs there supply the same runtime/package
    # and sample persistence proof. Neither a PR result nor an older commit can satisfy this gate.
    # A later successful run must not conceal failed, cancelled, skipped or
    # unfinished work at this same release commit, in any required workflow.
    requirements = (
        ("checks.yml", "main", "push", MAIN_JOBS),
        ("decky-runtime.yml", "main", "push", DECKY_JOBS),
        ("syncthing-candidate.yml", "main", ("push", "workflow_dispatch"), OWNERSHIP_JOBS),
        ("syncthing-flatpak-package.yml", "main", ("push", "workflow_dispatch"), SIGNED_PACKAGE_JOBS),
        ("framey-sample-runtime.yml", "main", ("push", "workflow_dispatch"), SAMPLE_RUNTIME_JOBS),
        ("framey-sample-browser.yml", "main", ("push", "workflow_dispatch"), SAMPLE_BROWSER_JOBS),
        ("release.yml", tag, "push", RELEASE_JOBS),
    )
    for workflow, branch, events, required in requirements:
        for run in exact_runs(workflow, branch, sha, events):
            if run.get("status") != "completed":
                raise GatePending(f"{workflow} run {run['id']} is {run.get('status')}/{run.get('conclusion')}")
            if run.get("conclusion") != "success":
                raise GateError(f"{workflow} run {run['id']} is {run.get('status')}/{run.get('conclusion')}")
            successful_jobs(run, required)
    return sha


def main(tag, smoke_result):
    if not tag.startswith("v") or not tag[1:]:
        raise GateError("expected a version tag beginning with v")
    if not smoke_result:
        raise GateError("FRAME_SMOKE_RESULT is required for the locked real Frame smoke gate")
    sha = check_ci(tag)
    command = [sys.executable, str(Path(__file__).with_name("verify-frame-smoke-result.py")),
               smoke_result, sha]
    try:
        checked = subprocess.run(
            command, text=True, encoding="utf-8", errors="replace",
            capture_output=True, check=False, timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise GateError(f"Frame smoke result verification failed: {error}") from error
    if checked.returncode:
        raise GateError(checked.stderr.strip() or "Frame smoke result verification failed")
    print(checked.stdout.strip())
    print(f"exact release commit: {sha}")


if __name__ == "__main__":
    try:
        main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
    except (IndexError, GateError) as error:
        sys.exit(f"release gate failed: {error}")
