#!/usr/bin/env python3
"""Refuse publication unless the release qualifier qualified these exact artifacts.

scripts/release-qualifier.py posts the commit status frame-control/release-qualified
on the release commit. Its success description names the draft release id and
the SHA-256 of that draft's SHA256SUMS asset, which lists every installer's
digest. Publishing is allowed only when the newest such status on the commit is
a success naming the draft about to be published and its current SHA256SUMS
digest. Rebuilt or replaced installers change SHA256SUMS, so they need a new
qualification.

Usage: verify-release-qualified.py RELEASE_COMMIT_SHA RELEASE.json
"""
import json
import re
import subprocess
import sys

REPO = "saphid/frame-control"
CONTEXT = "frame-control/release-qualified"
QUALIFIED = re.compile(r"qualified release ([0-9]+) SHA256SUMS ([0-9a-f]{64})(?= |$)")


def describe(release):
    """The words the qualifier puts in a success status for this release."""
    return f"qualified release {release['id']} SHA256SUMS {sums_digest(release)}"


def sums_digest(release):
    matches = [a for a in release.get("assets") or [] if isinstance(a, dict) and a.get("name") == "SHA256SUMS"]
    digest = matches[0].get("digest") if len(matches) == 1 else None
    if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ValueError("the draft has no single SHA256SUMS asset with a SHA-256 digest")
    return digest[7:]


def newest_status(commit):
    # Through sh, like verify-release-gates.py: on Git Bash, Python would skip
    # an extensionless test gh shim and launch the real gh.exe.
    result = subprocess.run(["sh", "-c", 'gh api "$1"', "sh",
                             f"repos/{REPO}/commits/{commit}/statuses?per_page=100"],
                            capture_output=True, text=True, encoding="utf-8", errors="replace",
                            timeout=60, check=False)
    if result.returncode:
        raise ValueError(f"could not read the commit statuses: {result.stderr.strip()}")
    statuses = json.loads(result.stdout)
    if not isinstance(statuses, list):
        raise ValueError("commit statuses are not a list")
    # GitHub lists a commit's statuses newest first.
    return next((s for s in statuses if isinstance(s, dict) and s.get("context") == CONTEXT), None)


def verify(commit, release):
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("expected a full lowercase commit SHA-1")
    status = newest_status(commit)
    if status is None:
        raise ValueError(f"no {CONTEXT} status on {commit}; run scripts/release-qualifier.py first")
    if status.get("state") != "success":
        raise ValueError(f"newest {CONTEXT} status on {commit} is {status.get('state')}: "
                         f"{status.get('description')}")
    return verify_description(release, status.get("description"))


def verify_description(release, description):
    if type(release.get("id")) is not int:
        raise ValueError("the release has no id")
    expected = sums_digest(release)
    found = QUALIFIED.match(description or "")
    if not found:
        raise ValueError(f"newest {CONTEXT} success does not name a release and SHA256SUMS digest; "
                         "re-run scripts/release-qualifier.py --force")
    if int(found.group(1)) != release["id"] or found.group(2) != expected:
        raise ValueError(f"qualified release {found.group(1)} with SHA256SUMS {found.group(2)}, but the "
                         f"draft is release {release['id']} with SHA256SUMS {expected}; "
                         "re-run scripts/release-qualifier.py")
    return expected


def main(argv):
    if len(argv) != 3:
        raise ValueError("usage: verify-release-qualified.py RELEASE_COMMIT_SHA RELEASE.json")
    with open(argv[2], encoding="utf-8") as source:
        release = json.load(source)
    digest = verify(argv[1], release)
    print(f"qualified: release {release['id']} with SHA256SUMS {digest}")


if __name__ == "__main__":
    try:
        main(sys.argv)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        sys.exit(f"not publishing: {error}")
