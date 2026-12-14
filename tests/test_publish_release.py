"""scripts/publish-release.sh against a stand-in gh (tests/fakegh/gh): finds the draft
through the REST API even when its tag_name still says untagged-..., refuses
missing installers or digests, writes update.json's page from the tag, and
publishes with one PATCH. Nothing here talks to GitHub.

Run: python3 -m unittest discover -s tests
"""
import sandbox  # noqa: F401  (first: keeps tests off real data and services)
import json
import hashlib
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from release_writer_fixture import REF, workflow_checkout, writer_remote
from test_release_workflow import CHECKSUM_STEP, UPLOAD_STEP, step_script

ROOT = Path(__file__).resolve().parent.parent
FAKEGH = ROOT / "tests" / "fakegh"
INSTALLERS = ["Frame-Control-mac-arm64.dmg", "Frame-Control-mac-arm64.zip",
              "Frame-Control-mac-x64.dmg", "Frame-Control-mac-x64.zip", "Frame-Control-Setup-x64.exe",
              "Frame-Control-win-x64.zip", "Frame-Control-linux-x86_64.AppImage",
              "Frame-Control-linux-arm64.AppImage", "Frame-Control-linux-amd64.deb",
              "Frame-Control-linux-arm64.deb"]


def draft(tag_name="untagged-c6ddfed7f75d67db2e99", name="Frame Control 9.8.7", rid=42, assets=None):
    if assets is None:
        assets = [{"id": 100 + i, "name": n, "size": 1000 + i, "digest": "sha256:" + "%064x" % i}
                  for i, n in enumerate(INSTALLERS)]
        body = "".join(f"{i:064x}  {n}\n" for i, n in enumerate(INSTALLERS)).encode()
        assets.append({"id": 200, "name": "SHA256SUMS", "size": len(body),
                       "digest": "sha256:" + hashlib.sha256(body).hexdigest()})
    return {"id": rid, "tag_name": tag_name, "name": name, "draft": True, "prerelease": False,
            "body": "notes", "html_url": "https://github.com/saphid/frame-control/releases/tag/" + tag_name,
            "assets": assets}


def asset_audit(release, tag="v9.8.7"):
    rows = []
    for asset in release['assets']:
        name = asset['name']
        if name not in INSTALLERS:
            continue
        row = {'name': name, 'size': asset['size'], 'sha256': asset['digest'][7:] if asset['digest'] else ''}
        if name.endswith('.dmg'):
            row['udifTrailer'] = 'ok'
        elif name.endswith('.zip'):
            row.update(zipCrc='ok', members=1)
            if '-mac-' in name:
                row['bundleVersion'] = tag[1:]
        elif name.endswith('.exe'):
            row['peMachine'] = 0x8664
        elif name.endswith('.AppImage'):
            row['elfMachine'] = 183 if 'arm64' in name else 62
            if 'x86_64' in name:
                row['appimageLaunch'] = 'HTTP 200; FrameControl/1; server stopped'
        elif name.endswith('.deb'):
            row.update(debVersion=tag[1:], architecture='arm64' if 'arm64' in name else 'amd64')
        rows.append(row)
    sums = next((asset['digest'] for asset in release['assets'] if asset['name'] == 'SHA256SUMS'), '')
    return {'tag': tag, 'releaseId': release['id'], 'tagNameAtAudit': release['tag_name'],
            'draftAtAudit': True, 'sha256sumsSha256': sums[7:], 'updateManifest': None,
            'assets': rows}


class PublishRelease(unittest.TestCase):
    def run_script(self, releases, *args, tags="v9.8.7", gates=None,
                   corrupt_manifest_readback=False, smoke=None, audit=None, swap_on_upload=(),
                   local_head=None, local_dirty=False, local_status_fail=False, qualified=None,
                   local_version="9.8.7", overlap=None, ambiguous_patch=False, occupied=False,
                   cancelled_retry=False, after_readback=""):
        d = Path(tempfile.mkdtemp())
        self.fixture = d
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        checkout = d / "checkout"
        scripts = checkout / "scripts"
        scripts.mkdir(parents=True)
        for name in ("publish-release.sh", "verify-release-gates.py",
                     "verify-frame-smoke-result.py", "release-checksums.py",
                     "verify-release-asset-audit.py", "release-safety-note.md",
                     "verify-release-qualified.py", "release-writer.sh"):
            shutil.copy2(ROOT / "scripts" / name, scripts / name)
        app = checkout / "app"
        app.mkdir()
        (app / "package.json").write_text(json.dumps({"version": local_version}))
        subprocess.run(["git", "-C", str(checkout), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(checkout), "add", "."], check=True)
        subprocess.run(["git", "-C", str(checkout), "-c", "user.name=Release Test",
                        "-c", "user.email=release-test@example.invalid", "commit", "-qm", "fixture"], check=True)
        commit = subprocess.check_output(["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True).strip()
        tag_commit = local_head or commit
        if local_dirty:
            (checkout / "owned-test-file").write_text("dirty")
        if local_status_fail:
            (checkout / ".git" / "index").write_bytes(b"invalid index")
        (d / "releases.json").write_text(json.dumps(releases))
        (d / "gates.json").write_text(json.dumps({"tag_commit": tag_commit, **(gates or {})}))
        steps = ["cleanup: leftovers from earlier runs", "devkit service: properties.json",
                 "status", "cleanup: everything this run installed"] + [
                     f"{kind}: {action}" for kind in ("arm64", "x86_64", "exe")
                     for action in ("install", "launch", "remove")]
        clean_smoke = {"source": {"commit": tag_commit, "clean": True},
                       "simulated": False, "lock_released": True,
                       "steps": [{"step": name, "ok": True} for name in steps],
                       "passed": len(steps), "skipped": 0, "failed": 0,
                       "preflight": {"activity": 3, "proximity": [2.3125], "battery": [100]}}
        if smoke == "skipped":
            clean_smoke["steps"][0].update(ok=False, skipped=True)
            clean_smoke.update(passed=len(steps) - 1, skipped=1)
        elif smoke == "unreleased":
            clean_smoke["lock_released"] = False
        if smoke is not False:
            (d / "smoke.json").write_text(json.dumps(
                clean_smoke if smoke is None or isinstance(smoke, str) else smoke))
        matching = next((r for r in releases if r.get('tag_name') == tags), None)
        matching = matching or next((r for r in releases if r.get('name', '').startswith('Frame Control 9.8.7')), None)
        if qualified is None and matching:
            # What scripts/release-qualifier.py posts for exactly this draft.
            sums = next((a["digest"] for a in matching["assets"] if a["name"] == "SHA256SUMS"), None)
            qualified = [{"state": "success", "description":
                          f"qualified release {matching['id']} SHA256SUMS {sums[7:]} (headset smoke 13/13)"}
                         ] if sums else []
        (d / "statuses.json").write_text(json.dumps(
            [dict(item, sha=tag_commit, context=item.get("context", "frame-control/release-qualified"))
             for item in (qualified or [])]))
        if audit is not False and matching:
            (d / 'asset-audit.json').write_text(json.dumps(
                asset_audit(matching, tags) if audit is None else audit))
        env = dict(os.environ, PATH="%s:%s" % (FAKEGH, os.environ["PATH"]),
                   FAKEGH_RELEASES=str(d / "releases.json"), FAKEGH_TAGS=tags,
                   FAKEGH_LOG=str(d / "log"), FAKEGH_UPLOAD=str(d / "upload.json"),
                   FAKEGH_GATES=str(d / "gates.json"), FAKEGH_STATUSES=str(d / "statuses.json"),
                   FAKEGH_CORRUPT_MANIFEST_READBACK="1" if corrupt_manifest_readback else "0",
                   FAKEGH_SWAP_ON_UPLOAD=",".join(swap_on_upload),
                   FAKEGH_AFTER_READBACK=after_readback, **writer_remote(d))
        env.pop("FRAME_SMOKE_RESULT", None)
        if cancelled_retry:
            hook = d / "writer.git/hooks/post-receive"
            hook.write_text('#!/bin/sh\ncat ../cancelled.json > "$FAKEGH_GATES"\n')
            hook.chmod(0o755)
            (d / "cancelled.json").write_text(json.dumps({
                "tag_commit": tag_commit, "release_attempts": 2, "release_conclusion": "cancelled"}))
        if occupied:
            subprocess.run(["git", "-C", str(checkout), "push", "-q", str(d / "writer.git"),
                            f"HEAD:{REF}"], check=True)
        if ambiguous_patch:
            env["FAKEGH_AMBIGUOUS_PATCH"] = "1"
        if overlap:
            worker = d / "worker"
            workflow_checkout(worker)
            step = worker / "upload.sh"
            (worker / INSTALLERS[0]).write_bytes(b"replacement")
            script = step_script(overlap).replace("${{ matrix.files }}", INSTALLERS[0])
            step.write_text("sleep() { exit 75; }\n" + script)
            env.update(FAKEGH_AFTER_FINAL_GET=str(step), FAKEGH_ALLOW_RELEASE_UPLOAD="1",
                       GH_REPO="saphid/frame-control", GITHUB_REF_NAME="v9.8.7")
        if smoke is not False:
            env["FRAME_SMOKE_RESULT"] = str(d / "smoke.json")
        if audit is not False:
            env['RELEASE_ASSET_AUDIT'] = str(d / 'asset-audit.json')
        else:
            env.pop('RELEASE_ASSET_AUDIT', None)
        p = subprocess.run(["sh", str(scripts / "publish-release.sh"), *args],
                           env=env, capture_output=True, text=True, timeout=30)
        log = [json.loads(line) for line in (d / "log").read_text().splitlines()] if (d / "log").exists() else []
        upload = json.loads((d / "upload.json").read_text()) if (d / "upload.json").exists() else None
        return p, log, upload

    def writer_refs(self):
        return subprocess.check_output(["git", "-C", str(self.fixture / "writer.git"),
                                        "for-each-ref", "--format=%(refname)"], text=True).splitlines()

    @unittest.skipUnless(os.name == "posix", "uses a shell hook in the disposable Git remote")
    def test_retry_cancelled_at_lease_acquisition_blocks_manifest_and_publication(self):
        result, log, upload = self.run_script([draft()], "v9.8.7", cancelled_retry=True)
        self.assert_refused_before_any_change(result, log, upload, "completed/cancelled")
        self.assertEqual(self.writer_refs(), [])

    @unittest.skipUnless(os.name == "posix" and shutil.which("jq"), "workflow needs bash and jq")
    def test_workflow_cannot_replace_assets_between_final_get_and_patch(self):
        for step, target in ((UPLOAD_STEP, INSTALLERS[0]), (CHECKSUM_STEP, "SHA256SUMS")):
            with self.subTest(target=target):
                original = draft(tag_name="v9.8.7")
                result, log, _ = self.run_script([original], "v9.8.7", overlap=step)
                self.assertEqual(result.returncode, 0, result.stderr)
                code, error = json.loads((self.fixture / "worker/upload.json").read_text())
                [published] = json.loads((self.fixture / "releases.json").read_text())
                self.assertIs(published["draft"], False)
                self.assertEqual(published["assets"][:-1], original["assets"], (target, code, error))
                self.assertEqual(published["assets"][-1]["name"], "update.json")
                self.assertNotEqual(code, 0, error)
                self.assertIn(REF, error)
                self.assertFalse(any(call[:2] == ["release", "upload"] or "DELETE" in call for call in log))
                self.assertEqual(self.writer_refs(), [])

    def test_unconfirmed_publication_retains_the_writer_lease(self):
        result, _, _ = self.run_script([draft()], "v9.8.7", ambiguous_patch=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unconfirmed release write", result.stderr)
        self.assertEqual(self.writer_refs(), [REF])

    def test_publisher_refuses_an_active_writer_but_dry_run_never_locks(self):
        for args in (("v9.8.7",), ("--dry-run", "v9.8.7")):
            result, log, upload = self.run_script([draft()], *args, occupied=True)
            if args[0] == "--dry-run":
                self.assertEqual(result.returncode, 0, result.stderr)
            else:
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Cannot acquire", result.stderr)
            self.assertEqual(self.writer_refs(), [REF])
            self.assertIsNone(upload)
            self.assertFalse(any("-X" in call for call in log))

    def test_publishes_an_untagged_draft_by_title_with_the_tag_page(self):
        old = {"id": 7, "name": "update.json", "size": 1, "digest": None}
        rel = draft(assets=draft()["assets"] + [old])
        p, log, upload = self.run_script([rel], "v9.8.7")
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertEqual(upload["page"], "https://github.com/saphid/frame-control/releases/tag/v9.8.7")
        self.assertEqual(upload["version"], "9.8.7")
        self.assertEqual(sorted(a["name"] for a in upload["assets"]), sorted(INSTALLERS))
        self.assertIn(["api", "-X", "DELETE", "repos/saphid/frame-control/releases/assets/7"], log)
        patch = next(c for c in log if "PATCH" in c)
        readback = next(c for c in log if any("releases/assets/901" in arg for arg in c))
        self.assertLess(log.index(readback), log.index(patch))
        self.assertEqual(patch[3], "repos/saphid/frame-control/releases/42")
        for f in ("tag_name=v9.8.7", "draft=false", "prerelease=false", "make_latest=true"):
            self.assertIn(f, patch)
        self.assertTrue(all(c[0] == "api" for c in log))  # never `gh release ...` (GraphQL)

    def test_refuses_mismatched_manifest_readback_before_publication(self):
        p, log, upload = self.run_script([draft()], "v9.8.7",
                                         corrupt_manifest_readback=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("downloaded update.json differs", p.stderr)
        self.assertIsNotNone(upload)
        self.assertFalse(any("PATCH" in call for call in log))

    def test_late_gate_or_qualification_failure_alone_blocks_publication(self):
        for change, error in (("ci", "release.yml run 502 is completed/failure"),
                              ("status", "is failure: qualification revoked")):
            with self.subTest(change=change):
                result, log, upload = self.run_script([draft()], "v9.8.7", after_readback=change)
                self.assertIsNotNone(upload)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn(error, result.stderr)
                self.assertFalse(any("PATCH" in call for call in log))
                self.assertEqual(self.writer_refs(), [])

    def test_final_draft_requires_the_single_verified_manifest(self):
        for change in ("missing", "duplicate", "id", "size", "digest"):
            with self.subTest(change=change):
                result, log, upload = self.run_script([draft()], "v9.8.7", after_readback=change)
                self.assertIsNotNone(upload)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("assets changed while publishing", result.stderr)
                self.assertFalse(any("PATCH" in call for call in log))
                self.assertEqual(self.writer_refs(), [])

    def qualified_status(self, release, state="success", sums=None, rid=None):
        sums = sums or next(a["digest"][7:] for a in release["assets"] if a["name"] == "SHA256SUMS")
        return {"state": state, "description":
                f"qualified release {rid or release['id']} SHA256SUMS {sums} (headset smoke 13/13)"}

    def assert_refused_before_any_change(self, p, log, upload, text):
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.assertIn(text, p.stderr)
        self.assertIsNone(upload)
        self.assertFalse(any("-X" in call for call in log), log)

    def test_publishes_only_the_qualified_draft_and_sha256sums(self):
        rel = draft()
        p, log, upload = self.run_script([rel], "v9.8.7", qualified=[self.qualified_status(rel)])
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        sums = rel["assets"][-1]["digest"][7:]
        self.assertIn(f"qualified: release 42 with SHA256SUMS {sums}", p.stdout)
        self.assertTrue(any("PATCH" in call for call in log))

    def test_refuses_installers_changed_since_qualification(self):
        # The qualifier saw other installer bytes: its SHA256SUMS digest differs.
        p, log, upload = self.run_script([draft()], "v9.8.7",
                                         qualified=[self.qualified_status(draft(), sums="f" * 64)])
        self.assert_refused_before_any_change(p, log, upload, "re-run scripts/release-qualifier.py")
        self.assertIn("SHA256SUMS " + "f" * 64, p.stderr)

    def test_refuses_installers_replaced_while_publishing(self):
        installer = "Frame-Control-Setup-x64.exe"
        for names in ((installer,), ("SHA256SUMS",), (installer, "SHA256SUMS")):
            with self.subTest(replaced=names):
                result, log, upload = self.run_script([draft()], "v9.8.7", swap_on_upload=names)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("the draft's assets changed while publishing", result.stderr)
                self.assertIsNotNone(upload)
                self.assertFalse(any("PATCH" in call for call in log), log)

    def test_accepts_only_the_manifest_changing_while_publishing(self):
        release = draft()
        release["assets"].append({"id": 7, "name": "update.json", "size": 1, "digest": None})
        result, log, upload = self.run_script([release], "v9.8.7")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNotNone(upload)
        [updated] = json.loads((self.fixture / "releases.json").read_text())
        self.assertEqual([asset["id"] for asset in updated["assets"] if asset["name"] == "update.json"], [901])
        self.assertTrue(any("PATCH" in call for call in log), log)

    def test_refuses_without_a_qualifying_status(self):
        p, log, upload = self.run_script([draft()], "v9.8.7", qualified=[])
        self.assert_refused_before_any_change(p, log, upload, "no frame-control/release-qualified status")

    def test_refuses_a_success_that_only_contains_the_qualification_text(self):
        release = draft()
        status = self.qualified_status(release)
        status["description"] = "un" + status["description"]
        result, log, upload = self.run_script([release], "v9.8.7", qualified=[status])
        self.assert_refused_before_any_change(result, log, upload, "does not name a release")

    def test_refuses_when_the_newest_qualification_is_not_success(self):
        rel = draft()
        for state in ("pending", "failure"):
            with self.subTest(state=state):
                newest = {"state": state, "description": "headset unreachable over SSH (frame)"}
                p, log, upload = self.run_script([rel], "v9.8.7",
                                                 qualified=[newest, self.qualified_status(rel)])
                self.assert_refused_before_any_change(p, log, upload, f"is {state}: headset unreachable")

    def test_refuses_a_qualification_of_another_draft(self):
        p, log, upload = self.run_script([draft()], "v9.8.7",
                                         qualified=[self.qualified_status(draft(), rid=41)])
        self.assert_refused_before_any_change(p, log, upload, "qualified release 41")

    def test_dry_run_needs_no_qualification(self):
        # The qualifier runs the dry run before it posts its status.
        p, log, upload = self.run_script([draft()], "--dry-run", "v9.8.7", qualified=[])
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertNotIn("qualified", p.stdout + p.stderr)
        self.assertIsNone(upload)
        self.assertFalse(any("-X" in call for call in log), log)

    def test_an_untagged_draft_may_carry_a_subtitle(self):
        p, log, upload = self.run_script([draft(name="Frame Control 9.8.7: faster")], "v9.8.7")
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertEqual(upload["version"], "9.8.7")

    def test_prefers_the_release_whose_tag_name_matches(self):
        p, log, upload = self.run_script([draft(name="Frame Control 9.8.7 old", rid=1),
                                          draft(tag_name="v9.8.7", name="Renamed", rid=2)], "v9.8.7")
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertEqual(next(c for c in log if "PATCH" in c)[3], "repos/saphid/frame-control/releases/2")

    def test_already_published_release_keeps_its_live_update_manifest(self):
        old = {"id": 7, "name": "update.json", "size": 100,
               "digest": "sha256:" + "a" * 64}
        rel = dict(draft(tag_name="v9.8.7", assets=draft()["assets"] + [old]), draft=False)
        p, log, upload = self.run_script([rel], "v9.8.7")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("already published", p.stderr)
        self.assertIsNone(upload)
        self.assertFalse(any("-X" in call for call in log))

    def test_refuses_missing_or_unhashed_installers(self):
        assets = draft()["assets"][1:]
        assets[0] = dict(assets[0], digest=None)
        p, log, upload = self.run_script([draft(assets=assets)], "v9.8.7")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("MISSING  Frame-Control-mac-arm64.dmg", p.stdout)
        self.assertIn("NO HASH  Frame-Control-mac-arm64.zip", p.stdout)
        self.assertIsNone(upload)
        self.assertFalse(any(c[1:3] == ["-X", "PATCH"] for c in log))

    def test_refuses_missing_or_stale_checksums(self):
        for assets in (draft()["assets"][:-1],
                       draft()["assets"][:-1] + [{"id": 200, "name": "SHA256SUMS",
                                                  "digest": "sha256:" + "0" * 64}]):
            p, log, upload = self.run_script([draft(assets=assets)], "v9.8.7")
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("SHA256SUMS is absent or does not match", p.stderr)
            self.assertIsNone(upload)
            self.assertFalse(any("PATCH" in c for c in log))

    def test_refuses_ambiguous_or_absent_drafts_and_missing_tags(self):
        p, _, _ = self.run_script([draft(rid=1), draft(rid=2)], "v9.8.7")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("2 releases", p.stderr)
        p, _, _ = self.run_script([draft(name="Frame Control 9.8.70")], "v9.8.7")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("no release", p.stderr)
        # A pre-release's draft, or one bound to an unrelated tag, is never taken for v9.8.7.
        for rel in (draft(name="Frame Control 9.8.7-rc.1"), draft(name="Frame Control 9.8.7.1"),
                    draft(tag_name="kdeconnect-frame-1"), draft(tag_name="")):
            p, log, upload = self.run_script([rel], "v9.8.7")
            self.assertNotEqual(p.returncode, 0, rel)
            self.assertIn("no release", p.stderr)
            self.assertIsNone(upload)
            self.assertFalse(any("PATCH" in c for c in log))
        p, log, _ = self.run_script([draft()], "v9.8.7", tags="")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("push it first", p.stderr)

    def test_dry_run_changes_nothing(self):
        p, log, upload = self.run_script([draft()], "--dry-run", "v9.8.7")
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        self.assertIn('"page": "https://github.com/saphid/frame-control/releases/tag/v9.8.7"', p.stdout)
        self.assertIsNone(upload)
        self.assertTrue(all("-X" not in c for c in log))

    def test_refuses_wrong_dirty_or_misversioned_local_checkout(self):
        for kwargs, message in (({'local_head': 'b' * 40}, 'differs from release commit'),
                                ({'local_dirty': True}, 'uncommitted or untracked'),
                                ({'local_status_fail': True}, 'could not inspect local release checkout'),
                                ({'local_version': '9.8.8'}, 'package version')):
            with self.subTest(kwargs=kwargs):
                p, log, upload = self.run_script([draft()], 'v9.8.7', **kwargs)
                self.assertNotEqual(p.returncode, 0)
                self.assertIn(message, p.stderr)
                self.assertIsNone(upload)
                self.assertFalse(any('-X' in call for call in log))

    def test_refuses_failed_e2e_or_cancelled_installer_before_mutation(self):
        for gates in ({"bad_job": "e2e", "bad_job_conclusion": "failure"},
                      {"bad_job": "decky-runtime (ubuntu-24.04-arm)",
                       "bad_job_conclusion": "failure"},
                      {"bad_job": "build (macos-latest, dist, app/dist/*.dmg app/dist/*.zip)",
                       "bad_job_conclusion": "cancelled"}):
            p, log, upload = self.run_script([draft()], "v9.8.7", gates=gates)
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("release gate failed", p.stderr)
            self.assertIsNone(upload)
            self.assertFalse(any("-X" in call for call in log))

    def test_refuses_missing_or_skipped_frame_smoke_before_mutation(self):
        for smoke in (False,
                      {"source": {"commit": "b" * 40, "clean": True}},
                      {"source": {"commit": "a" * 40, "clean": False}},
                      "skipped", "unreleased"):
            with self.subTest(smoke=smoke):
                p, log, upload = self.run_script([draft()], "v9.8.7", smoke=smoke)
                self.assertNotEqual(p.returncode, 0)
                self.assertIn("release gate failed", p.stderr)
                self.assertIsNone(upload)
                self.assertFalse(any("-X" in call for call in log))

    def test_prior_main_or_native_run_cannot_be_hidden_by_later_success(self):
        for kind, job in (('main', 'e2e'), ('decky', 'decky-runtime (ubuntu-24.04-arm)')):
            cases = [{f'prior_{kind}_conclusion': state}
                     for state in ('failure', 'cancelled', 'skipped')]
            cases += [{f'prior_{kind}_status': 'in_progress', f'prior_{kind}_conclusion': None},
                      {'prior_runtime_bad_job': job, 'prior_runtime_bad_conclusion': 'failure'}]
            for case in cases:
                gates = {f'prior_{kind}_run': True, **case}
                with self.subTest(gates=gates):
                    p, log, upload = self.run_script([draft()], 'v9.8.7', gates=gates)
                    self.assertNotEqual(p.returncode, 0, p.stdout)
                    self.assertIn('release gate failed', p.stderr)
                    self.assertIsNone(upload)
                    self.assertFalse(any('-X' in call for call in log))

    def test_all_successful_main_and_native_runs_are_checked(self):
        p, log, upload = self.run_script([draft()], '--dry-run', 'v9.8.7',
                                        gates={'prior_main_run': True, 'prior_decky_run': True})
        self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
        for run in (497, 498, 501, 503):
            self.assertTrue(any(f'actions/runs/{run}/attempts/1/jobs' in arg
                                for call in log for arg in call), run)
        self.assertIsNone(upload)
        self.assertFalse(any('-X' in call for call in log))

    def test_signed_package_gates_stop_publication_before_any_mutation(self):
        cases = [{"signed_missing": True}, {"signed_sha": "c" * 40},
                 {"signed_branch": "unrelated"}, {"signed_event": "pull_request"},
                 {"signed_status": "in_progress"}, {"signed_conclusion": "failure"}]
        cases += [{"omit_job": name} for name in (
            "signed-package (ubuntu-latest)", "signed-package (ubuntu-24.04-arm)",
            "signed-package (ubuntu-latest, browser HTTP)",
            "signed-package (ubuntu-24.04-arm, browser HTTP)",
            "signed-package (ubuntu-latest, production parent HTTP)")]
        cases += [{"bad_job": name, "bad_job_conclusion": conclusion}
                  for name in ("signed-package (ubuntu-24.04-arm)",
                               "signed-package (ubuntu-24.04-arm, browser HTTP)")
                  for conclusion in ("failure", "cancelled", "skipped")]
        cases += [{"prior_signed_run_conclusion": "failure"},
                  {"signed_attempts": 2, "signed_prior_bad_job": "signed-package (ubuntu-latest)",
                   "signed_prior_bad_conclusion": "cancelled"}]
        for gates in cases:
            with self.subTest(gates=gates):
                p, log, upload = self.run_script([draft()], "v9.8.7", gates=gates)
                self.assertNotEqual(p.returncode, 0, p.stdout)
                self.assertIn("release gate failed", p.stderr)
                self.assertRegex(p.stderr, 'syncthing-flatpak-package|signed-package')
                self.assertIsNone(upload)
                self.assertFalse(any("-X" in call for call in log))

    def test_dry_run_also_requires_the_arm_signed_browser_job(self):
        p, log, upload = self.run_script(
            [draft()], "--dry-run", "v9.8.7",
            gates={"omit_job": "signed-package (ubuntu-24.04-arm, browser HTTP)"})
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.assertIn("missing jobs", p.stderr)
        self.assertIn("signed-package (ubuntu-24.04-arm, browser HTTP)", p.stderr)
        self.assertIsNone(upload)
        self.assertFalse(any("-X" in call for call in log))

    def test_missing_sample_workflows_stop_publish_and_dry_run_before_mutation(self):
        for kind in ('sample_runtime', 'sample_browser'):
            for args in (('v9.8.7',), ('--dry-run', 'v9.8.7')):
                with self.subTest(kind=kind, args=args):
                    p, log, upload = self.run_script([draft()], *args,
                                                     gates={kind + '_missing': True})
                    self.assertNotEqual(p.returncode, 0, p.stdout)
                    self.assertIn('no exact framey-sample-', p.stderr)
                    self.assertIsNone(upload)
                    self.assertFalse(any('-X' in call for call in log))

    def test_sample_jobs_runs_and_attempts_must_all_qualify_before_mutation(self):
        kinds = {
            'sample_runtime': ('sample-runtime (ubuntu-latest)', 'sample-runtime (ubuntu-24.04-arm)'),
            'sample_browser': ('sample-browser',),
        }
        for kind, names in kinds.items():
            cases = [{kind + '_sha': 'c' * 40}, {kind + '_branch': 'unrelated'},
                     {kind + '_event': 'pull_request'}, {kind + '_status': 'in_progress'}]
            cases += [{'omit_job': name} for name in names]
            cases += [{'bad_job': names[-1], 'bad_job_conclusion': state}
                      for state in ('failure', 'cancelled', 'skipped')]
            cases += [{'prior_' + kind + '_run': True,
                       'prior_' + kind + '_conclusion': state}
                      for state in ('failure', 'cancelled', 'skipped')]
            cases += [{'prior_' + kind + '_run': True,
                       'prior_' + kind + '_status': 'in_progress',
                       'prior_' + kind + '_conclusion': None},
                      {kind + '_attempts': 2, kind + '_prior_bad_job': names[-1],
                       kind + '_prior_bad_conclusion': 'cancelled'}]
            for gates in cases:
                with self.subTest(kind=kind, gates=gates):
                    p, log, upload = self.run_script([draft()], 'v9.8.7', gates=gates)
                    self.assertNotEqual(p.returncode, 0, p.stdout)
                    self.assertIn('release gate failed', p.stderr)
                    self.assertRegex(p.stderr, 'framey-sample-|sample-runtime|sample-browser|run (494|495|506|507)')
                    self.assertIsNone(upload)
                    self.assertFalse(any('-X' in call for call in log))

    def test_sample_push_and_manual_runs_are_accepted_and_prior_successes_inspected(self):
        for event in ('push', 'workflow_dispatch'):
            with self.subTest(event=event):
                p, log, upload = self.run_script(
                    [draft()], '--dry-run', 'v9.8.7',
                    gates={'sample_runtime_event': event, 'sample_browser_event': event,
                           'prior_sample_runtime_run': True, 'prior_sample_browser_run': True})
                self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
                for run in (494, 495, 506, 507):
                    self.assertTrue(any(f'actions/runs/{run}/attempts/1/jobs' in arg
                                        for call in log for arg in call), run)
                self.assertIsNone(upload)
                self.assertFalse(any('-X' in call for call in log))

    def test_ownership_gates_stop_publication_before_any_mutation(self):
        cases = [{"ownership_missing": True}, {"ownership_sha": "c" * 40},
                 {"ownership_branch": "unrelated"}, {"ownership_event": "pull_request"},
                 {"ownership_status": "in_progress"}, {"ownership_conclusion": "failure"}]
        names = ("owned-watchdog (ubuntu-latest)", "owned-watchdog (ubuntu-24.04-arm)")
        cases += [{"omit_job": name} for name in names]
        cases += [{"bad_job": name, "bad_job_conclusion": conclusion}
                  for name in names for conclusion in ("failure", "cancelled", "skipped")]
        cases += [{"prior_ownership_run_conclusion": "failure"},
                  {"ownership_attempts": 2, "ownership_prior_bad_job": names[1],
                   "ownership_prior_bad_conclusion": "cancelled"}]
        for gates in cases:
            with self.subTest(gates=gates):
                p, log, upload = self.run_script([draft()], "v9.8.7", gates=gates)
                self.assertNotEqual(p.returncode, 0, p.stdout)
                self.assertIn("release gate failed", p.stderr)
                self.assertRegex(p.stderr, 'syncthing-candidate|owned-watchdog')
                self.assertIsNone(upload)
                self.assertFalse(any("-X" in call for call in log))

    def test_ownership_push_and_manual_runs_are_accepted(self):
        for event in ("push", "workflow_dispatch"):
            with self.subTest(event=event):
                p, log, upload = self.run_script([draft()], "--dry-run", "v9.8.7",
                                                 gates={"ownership_event": event})
                self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
                self.assertTrue(any("syncthing-candidate.yml/runs" in arg
                                    for call in log for arg in call))
                self.assertTrue(any("actions/runs/505/attempts/1/jobs" in arg
                                    for call in log for arg in call))
                self.assertIsNone(upload)
                self.assertFalse(any("-X" in call for call in log))

    def test_signed_package_push_and_manual_runs_are_accepted(self):
        for event in ("push", "workflow_dispatch"):
            with self.subTest(event=event):
                p, log, upload = self.run_script([draft()], "--dry-run", "v9.8.7",
                                                 gates={"signed_event": event})
                self.assertEqual(p.returncode, 0, p.stderr + p.stdout)
                self.assertTrue(any("syncthing-flatpak-package.yml/runs" in arg
                                    for call in log for arg in call))
                self.assertIsNone(upload)
                self.assertFalse(any("-X" in call for call in log))

    def test_refuses_missing_or_stale_independent_asset_audit(self):
        good = asset_audit(draft())
        cases = [False,
                 dict(good, releaseId=999),
                 dict(good, sha256sumsSha256='0' * 64),
                 dict(good, assets=good['assets'][:-1])]
        changed = json.loads(json.dumps(good))
        changed['assets'][0]['sha256'] = 'f' * 64
        cases.append(changed)
        changed = json.loads(json.dumps(good))
        next(row for row in changed['assets'] if row['name'].endswith('x86_64.AppImage')).pop('appimageLaunch')
        cases.append(changed)
        for audit in cases:
            with self.subTest(audit=audit):
                p, log, upload = self.run_script([draft()], 'v9.8.7', audit=audit)
                self.assertNotEqual(p.returncode, 0)
                self.assertIsNone(upload)
                self.assertFalse(any('-X' in call for call in log))

    def test_refuses_unexpected_draft_asset_outside_the_audit(self):
        extra = {'id': 300, 'name': 'unreviewed-installer.exe', 'size': 123,
                 'digest': 'sha256:' + 'f' * 64}
        p, log, upload = self.run_script([draft(assets=draft()['assets'] + [extra])], 'v9.8.7')
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('outside the audited installer set', p.stderr)
        self.assertIsNone(upload)
        self.assertFalse(any('-X' in call for call in log))

    def test_leftover_manifest_cannot_alias_an_installer_or_repeat(self):
        release = draft()
        manifest = {"name": "update.json", "id": 7, "size": 1, "digest": None}
        for extras in ([dict(manifest, id=release["assets"][0]["id"])],
                       [manifest, dict(manifest, id=8)]):
            with self.subTest(extras=extras):
                result, log, upload = self.run_script([draft(assets=release["assets"] + extras)], "v9.8.7")
                self.assert_refused_before_any_change(result, log, upload, "duplicate")

    def test_refuses_a_prior_cancelled_installer_after_successful_rerun(self):
        gates = {"release_attempts": 2,
                 "prior_bad_job": "build (macos-latest, dist, app/dist/*.dmg app/dist/*.zip)",
                 "prior_bad_job_conclusion": "cancelled"}
        p, log, upload = self.run_script([draft()], "v9.8.7", gates=gates)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("attempt 1", p.stderr)
        self.assertIn("cancelled", p.stderr)
        self.assertIsNone(upload)
        self.assertFalse(any("-X" in call for call in log))

    def test_refuses_bad_installer_in_separate_prior_tag_run(self):
        for run_conclusion, job_conclusion, expected in (
                ("failure", "cancelled", "failure"),
                ("success", "skipped", "skipped")):
            with self.subTest(run_conclusion=run_conclusion, job_conclusion=job_conclusion):
                gates = {"prior_release_run_bad_job":
                         "build (macos-latest, dist, app/dist/*.dmg app/dist/*.zip)",
                         "prior_release_run_conclusion": run_conclusion,
                         "prior_release_run_bad_conclusion": job_conclusion}
                p, log, upload = self.run_script([draft()], "v9.8.7", gates=gates)
                self.assertNotEqual(p.returncode, 0)
                self.assertIn("run 500", p.stderr)
                self.assertIn(expected, p.stderr)
                self.assertIsNone(upload)
                self.assertFalse(any("-X" in call for call in log))

    def test_refuses_incomplete_tag_run_list(self):
        p, log, upload = self.run_script([draft()], "v9.8.7",
                                         gates={"release_run_list_incomplete": True})
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("incomplete", p.stderr)
        self.assertIsNone(upload)
        self.assertFalse(any("-X" in call for call in log))

    def test_refuses_missing_or_nonexact_gate_results(self):
        for gates in ({"omit_job": "e2e"}, {"main_sha": "c" * 40},
                      {"decky_conclusion": "failure"}, {"release_conclusion": "failure"},
                      {"release_status": "in_progress"}):
            p, log, upload = self.run_script([draft()], "v9.8.7", gates=gates)
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("release gate failed", p.stderr)
            self.assertIsNone(upload)
            self.assertFalse(any("-X" in call for call in log))

    def test_refuses_a_withdrawn_release_even_when_ci_is_green(self):
        rel = dict(draft(), body="> **WITHDRAWN 26 October 2026.** Do not install.\n\n# Notes")
        p, log, upload = self.run_script([rel], "v9.8.7")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("marked WITHDRAWN", p.stderr)
        self.assertIsNone(upload)
        self.assertFalse(any("-X" in call for call in log))


if __name__ == "__main__":
    unittest.main()
