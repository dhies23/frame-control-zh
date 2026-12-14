#!/usr/bin/env python3
"""Print SHA256SUMS for the ten release installers from GitHub asset metadata.

GitHub computes each asset digest from its uploaded bytes. The workflow runs
this only after all platform builds finish; publish-release.sh checks that the
uploaded SHA256SUMS bytes still match these digests before publishing.
"""
import argparse
import json
import re
import sys

INSTALLERS = (
    "Frame-Control-mac-arm64.dmg",
    "Frame-Control-mac-arm64.zip",
    "Frame-Control-mac-x64.dmg", "Frame-Control-mac-x64.zip",
    "Frame-Control-Setup-x64.exe",
    "Frame-Control-win-x64.zip",
    "Frame-Control-linux-x86_64.AppImage",
    "Frame-Control-linux-arm64.AppImage",
    "Frame-Control-linux-amd64.deb",
    "Frame-Control-linux-arm64.deb",
)


def find_release(lines, tag, draft_id=None):
    releases = [json.loads(line) for line in lines if line.strip()]
    if any(not isinstance(r, dict) for r in releases):
        raise ValueError("release JSON-lines input must contain JSON objects")
    hits = [r for r in releases if r.get("tag_name") == tag]
    if not hits or draft_id:
        title = re.compile(r"Frame Control " + re.escape(tag.removeprefix("v")) + r"(: .*)?", re.S)
        hits += [r for r in releases if r.get("draft") is True
                 and isinstance(r.get("tag_name"), str)
                 and r["tag_name"].startswith("untagged-")
                 and isinstance(r.get("name"), str)
                 and title.fullmatch(r["name"])]
    if not hits and draft_id == "optional":
        return None
    if len(hits) != 1:
        count = f"{len(hits)} releases" if hits else "no release"
        raise ValueError(f"expected one release for {tag}; found {count}")
    if draft_id:
        release = hits[0]
        if release.get("draft") is False:
            raise ValueError(f"{tag} is already published; leave its live update manifest intact")
        if (release.get("body") or "").lstrip().startswith("> **WITHDRAWN"):
            raise ValueError(f"{tag} is marked WITHDRAWN")
        if release.get("draft") is not True or type(release.get("id")) is not int or release["id"] <= 0:
            raise ValueError(f"not a writable draft for {tag}")
    return hits[0]


def checksums(release):
    if not isinstance(release, dict):
        raise ValueError("release payload must be a JSON object")
    assets = release.get("assets")
    if assets is None:
        assets = []
    if not isinstance(assets, list) or any(not isinstance(a, dict) for a in assets):
        raise ValueError("release assets must be a list of objects")
    lines = []
    for name in INSTALLERS:
        matches = [a for a in assets if a.get("name") == name]
        if len(matches) != 1:
            raise ValueError(f"expected one asset named {name}; found {len(matches)}")
        digest = matches[0].get("digest")
        if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-fA-F]{64}", digest):
            raise ValueError(f"missing SHA-256 digest for {name}")
        lines.append(f"{digest[7:].lower()}  {name}")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--tag", help="find exact release in JSON-lines input")
    parser.add_argument("--id", action="store_true", help="print the selected release id")
    parser.add_argument("--draft-id", choices=("optional", "required"), help="require a unique writable draft")
    args = parser.parse_args()
    data = sys.stdin.buffer.read().decode("utf-8")
    if args.draft_id:
        release = find_release(data.split("\n"), args.tag, args.draft_id)
        if release:
            sys.stdout.buffer.write(str(release["id"]).encode("ascii"))
        return
    release = find_release(data.split("\n"), args.tag) if args.tag else json.loads(data)
    if args.id:
        print(int(release["id"]))
    else:
        # Windows text stdout changes LF to CRLF. SHA256SUMS must have the same
        # bytes on every runner, including publish-release.sh's verification.
        sys.stdout.buffer.write(checksums(release).encode("ascii"))


if __name__ == "__main__":
    try:
        main()
    except ValueError as exc:
        sys.exit(str(exc))
