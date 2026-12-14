"""Route release-writer Git operations only to a disposable file remote."""
import shutil
import subprocess
from pathlib import Path


REF = "refs/heads/release-writer/v9.8.7"


def writer_remote(root):
    remote = root / "writer.git"
    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
    return dict(GIT_ALLOW_PROTOCOL="file", GIT_CONFIG_COUNT="1",
                GIT_CONFIG_KEY_0=f"url.{remote.as_uri()}.insteadOf",
                GIT_CONFIG_VALUE_0="https://github.com/saphid/frame-control.git")


def workflow_checkout(root):
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    for name in ("release-checksums.py", "release-writer.sh"):
        shutil.copy2(Path(__file__).resolve().parents[1] / "scripts" / name, scripts / name)
    git = ["git", "-C", str(root)]
    subprocess.run(git + ["init", "-q"], check=True)
    subprocess.run(git + ["add", "scripts"], check=True)
    subprocess.run(git + ["-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                          "commit", "-qm", "fixture"], check=True)
