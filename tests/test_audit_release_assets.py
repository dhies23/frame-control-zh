"""Independent release audit rejects incomplete metadata and wrong package versions."""
import sandbox  # noqa: F401  (first: keeps tests off real data and services)
import hashlib
import importlib.util
import json
import plistlib
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "audit-release-assets.py"
spec = importlib.util.spec_from_file_location("audit_release_assets", SCRIPT)
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


def release_assets():
    assets = []
    for number, name in enumerate(audit.INSTALLERS, 1):
        assets.append({
            "id": number, "name": name, "size": number,
            "digest": "sha256:" + hashlib.sha256(str(number).encode()).hexdigest(),
        })
    sums = audit.CHECKSUMS["checksums"]({"assets": assets}).encode("ascii")
    assets.append({
        "id": 99, "name": "SHA256SUMS", "size": len(sums),
        "digest": "sha256:" + hashlib.sha256(sums).hexdigest(),
    })
    return assets, sums


class AssetAudit(unittest.TestCase):
    def test_release_lookup_rejects_matching_draft_on_later_page(self):
        first = {"id": 42, "tag_name": "untagged-first", "draft": True,
                 "name": "Frame Control 9.8.7"}
        second = {"id": 43, "tag_name": "untagged-second", "draft": True,
                  "name": "Frame Control 9.8.7"}
        first_page = [first] + [
            {"id": number, "tag_name": f"v0.0.{number}", "draft": False}
            for number in range(1, 100)
        ]
        with mock.patch.object(audit, "github_json", side_effect=[first_page, [second]]) as github:
            with self.assertRaisesRegex(audit.AuditError, "expected one release"):
                audit.find_release("v9.8.7")
        self.assertEqual(github.call_count, 2)

    def test_release_lookup_finds_match_after_full_first_page(self):
        first_page = [
            {"id": number, "tag_name": f"v0.0.{number}", "draft": False}
            for number in range(1, 101)
        ]
        matching = {"id": 42, "tag_name": "v9.8.7", "draft": True}
        with mock.patch.object(audit, "github_json", side_effect=[first_page, [matching]]) as github:
            self.assertEqual(audit.find_release("v9.8.7"), matching)
        self.assertEqual(github.call_count, 2)

    def test_release_lookup_refuses_unfinished_pagination(self):
        page = [{"id": number, "tag_name": "v9.8.7" if number == 1 else f"v0.0.{number}"}
                for number in range(1, 101)]
        with mock.patch.object(audit, "github_json", return_value=page) as github:
            with self.assertRaisesRegex(audit.AuditError, "cannot verify uniqueness"):
                audit.find_release("v9.8.7")
        self.assertEqual(github.call_count, 20)

    def test_published_manifest_matches_release_bytes(self):
        assets, _ = release_assets()
        release = {"tag_name": "v9.8.7", "body": "Release notes", "assets": assets}
        manifest = {
            "version": "9.8.7",
            "page": "https://github.com/saphid/frame-control/releases/tag/v9.8.7",
            "notes": "Release notes",
            "assets": [{key: asset[key] for key in ("name", "size", "digest")}
                       for asset in assets if asset["name"] in audit.INSTALLERS],
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "update.json"
            path.write_text(json.dumps(manifest), encoding="utf-8")
            self.assertEqual(audit.validate_update_manifest(path, release),
                             {"version": "9.8.7", "installers": 10})
            for change in (
                {"version": "9.8.6"},
                {"page": "https://github.com/elsewhere/releases/tag/v9.8.7"},
                {"notes": "stale notes"},
                {"assets": manifest["assets"][:-1]},
                {"assets": [dict(manifest["assets"][0], digest="sha256:" + "0" * 64),
                            *manifest["assets"][1:]]},
            ):
                with self.subTest(change=change):
                    path.write_text(json.dumps({**manifest, **change}), encoding="utf-8")
                    with self.assertRaises(audit.AuditError):
                        audit.validate_update_manifest(path, release)

    def test_complete_metadata_uses_release_checksum_order(self):
        assets, sums = release_assets()
        by_name, expected = audit.validate_assets({"assets": assets})
        self.assertEqual(len(by_name), 11)
        self.assertEqual(expected, sums)

    def test_published_release_requires_update_manifest(self):
        assets, sums = release_assets()
        manifest = {"id": 100, "name": "update.json", "size": 20,
                    "digest": "sha256:" + "a" * 64}
        with self.assertRaises(audit.AuditError):
            audit.validate_assets({"draft": False, "assets": assets})
        by_name, expected = audit.validate_assets({"draft": False, "assets": [*assets, manifest]})
        self.assertEqual(len(by_name), 12)
        self.assertEqual(expected, sums)

    def test_public_cache_requires_current_files_and_complete_installer_evidence(self):
        from test_publish_release import asset_audit
        spec = importlib.util.spec_from_file_location("audit_gate", SCRIPT.with_name("verify-release-asset-audit.py"))
        gate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gate)
        assets, sums = release_assets()
        release = {"id": 42, "tag_name": "v9.8.7", "body": "notes", "draft": False, "assets": assets}
        manifest = {"version": "9.8.7", "page": "https://github.com/saphid/frame-control/releases/tag/v9.8.7",
                    "notes": "notes", "assets": [{key: asset[key] for key in ("name", "size", "digest")}
                                                  for asset in assets[:-1]]}
        data = json.dumps(manifest).encode()
        digest = hashlib.sha256(data).hexdigest()
        assets.append({"id": 100, "name": "update.json", "size": len(data), "digest": "sha256:" + digest})
        report = dict(asset_audit(release), draftAtAudit=False, updateManifest={
            "version": "9.8.7", "installers": 10, "sha256": digest})
        files = {99: sums, 100: data}

        def download(command, *, stdout, **kwargs):
            stdout.write(files[int(command[-1].split("/")[-1])])
            return mock.Mock(returncode=0)

        with mock.patch.object(audit.subprocess, "run", side_effect=download):
            gate.verify(report, release, "v9.8.7", published=True)
            for changed in (dict(report, updateManifest=None),
                            dict(report, updateManifest=dict(report["updateManifest"], sha256="a" * 64)),
                            dict(report, sha256sumsSha256="f" * 64),
                            dict(report, assets=report["assets"][:-1])):
                with self.assertRaises(ValueError):
                    gate.verify(changed, release, "v9.8.7", published=True)
            for changed in (dict(release, body="edited"),
                            dict(release, assets=assets[1:]),
                            dict(release, assets=assets + [dict(assets[-1], id=101)]),
                            dict(release, assets=[dict(assets[0], size=42), *assets[1:]]),
                            dict(release, assets=[*assets[:-1], dict(assets[-1], digest=None)])):
                with self.assertRaises(ValueError):
                    gate.verify(report, changed, "v9.8.7", published=True)
            for asset_id, contents in files.items():
                with mock.patch.dict(files, {asset_id: b"x" * len(contents)}), self.assertRaisesRegex(
                        ValueError, "SHA-256 differs"):
                    gate.verify(report, release, "v9.8.7", published=True)

    def test_draft_audit_ignores_only_one_leftover_manifest(self):
        assets, sums = release_assets()
        manifest = {"id": 100, "name": "update.json", "size": 1, "digest": None}
        selected, expected = audit.validate_assets({"draft": True, "assets": [manifest, *assets]})
        self.assertEqual(set(selected), set(audit.INSTALLERS) | {"SHA256SUMS"})
        self.assertEqual(expected, sums)
        for invalid in ([manifest, *assets, dict(manifest, id=101)],
                        [manifest, *assets, dict(manifest, name="extra")],
                        [manifest, *assets[1:]], [manifest, *assets[:-1]],
                        [manifest, assets[1], *assets[1:]],
                        [manifest, dict(assets[0], digest=None), *assets[1:]],
                        [dict(manifest, id=assets[0]["id"]), *assets]):
            with self.subTest(invalid=invalid), self.assertRaises(audit.AuditError):
                audit.validate_assets({"draft": True, "assets": invalid})
        with self.assertRaises(audit.AuditError):
            audit.validate_assets({"draft": False, "assets": [manifest, *assets]})

    def test_missing_duplicate_and_unhashed_assets_fail(self):
        assets, _ = release_assets()
        variants = (
            assets[:-1],
            [*assets, assets[0]],
            [dict(assets[0], digest="sha256:bad"), *assets[1:]],
            [dict(assets[0], size=0), *assets[1:]],
        )
        for changed in variants:
            with self.subTest(changed=changed[0]), self.assertRaises(audit.AuditError):
                audit.validate_assets({"assets": changed})

    def test_mac_zip_bundle_version_must_match_tag(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "mac.zip"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr(
                    "Frame Control.app/Contents/Info.plist",
                    plistlib.dumps({"CFBundleShortVersionString": "9.8.7"}),
                )
            self.assertEqual(
                audit.inspect_package(path, "Frame-Control-mac-arm64.zip", "9.8.7")["bundleVersion"],
                "9.8.7",
            )
            with self.assertRaises(audit.AuditError):
                audit.inspect_package(path, "Frame-Control-mac-arm64.zip", "9.8.8")

    def test_appimage_machine_must_match_name(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "image"
            path.write_bytes(b"\x7fELF" + bytes(14) + struct.pack("<H", 183))
            self.assertEqual(
                audit.inspect_package(path, "Frame-Control-linux-arm64.AppImage", "9.8.7"),
                {"elfMachine": 183},
            )
            with self.assertRaises(audit.AuditError):
                audit.inspect_package(path, "Frame-Control-linux-x86_64.AppImage", "9.8.7")

    def test_existing_report_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.json"
            path.write_text("keep")
            with self.assertRaisesRegex(audit.AuditError, "already exists"):
                audit.audit("v9.8.7", path)
            self.assertEqual(path.read_text(), "keep")

    def test_missing_report_directory_fails_before_download(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "missing" / "report.json"
            with self.assertRaisesRegex(audit.AuditError, "directory does not exist"):
                audit.audit("v9.8.7", path)

    def test_bad_downloaded_checksum_file_creates_no_report(self):
        assets, _ = release_assets()
        release = {"id": 42, "tag_name": "v9.8.7", "draft": True, "assets": assets}

        def bad_download(asset, path):
            path.write_bytes(b"wrong checksum file\n")
            return asset["digest"][7:]

        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "report.json"
            with mock.patch.object(audit, "find_release", return_value=release), \
                 mock.patch.object(audit, "download_asset", side_effect=bad_download), \
                 mock.patch.object(audit.shutil, "which", return_value="/fake/tool"):
                with self.assertRaisesRegex(audit.AuditError, "SHA256SUMS bytes differ"):
                    audit.audit("v9.8.7", report)
            self.assertFalse(report.exists())

    def test_bad_published_manifest_creates_no_report(self):
        assets, sums = release_assets()
        assets.append({"id": 100, "name": "update.json", "size": 2,
                       "digest": "sha256:" + hashlib.sha256(b"{}").hexdigest()})
        release = {"id": 42, "tag_name": "v9.8.7", "draft": False,
                   "body": "Release notes", "assets": assets}

        def download(asset, path):
            path.write_bytes(sums if asset["name"] == "SHA256SUMS" else b"{}")
            return asset["digest"][7:]

        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "report.json"
            with mock.patch.object(audit, "find_release", return_value=release), \
                 mock.patch.object(audit, "download_asset", side_effect=download), \
                 mock.patch.object(audit.shutil, "which", return_value="/fake/tool"):
                with self.assertRaisesRegex(audit.AuditError, "version differs"):
                    audit.audit("v9.8.7", report)
            self.assertFalse(report.exists())

    def test_release_scripts_hardening_bools_unicode_tags_unhashable_and_malformed_json(self):
        # 1. audit-release-assets: reject bool id/size, unhashable asset name, non-ASCII tag, non-dict Info.plist
        assets, _ = release_assets()
        for bad_asset in (
            dict(assets[0], id=True),
            dict(assets[0], size=True),
            dict(assets[0], name=["unhashable"]),
        ):
            with self.subTest(bad_asset=bad_asset), self.assertRaises(audit.AuditError):
                audit.validate_assets({"assets": [bad_asset, *assets[1:]]})

        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "report.json"
            with self.assertRaisesRegex(audit.AuditError, "version tag"):
                audit.audit("v⁰.⁴.⁶", report)
            mac_zip = Path(directory) / "mac.zip"
            with zipfile.ZipFile(mac_zip, "w") as archive:
                archive.writestr("Frame Control.app/Contents/Info.plist", plistlib.dumps(["not-a-dict"]))
            with self.assertRaisesRegex(audit.AuditError, "Info.plist"):
                audit.inspect_package(mac_zip, "Frame-Control-mac-arm64.zip", "9.8.7")

        # 2. verify-release-gates: non-dict API response, bool run_attempt, unhashable job name / run id
        gates_spec = importlib.util.spec_from_file_location(
            "verify_release_gates_test", SCRIPT.with_name("verify-release-gates.py")
        )
        gates = importlib.util.module_from_spec(gates_spec)
        gates_spec.loader.exec_module(gates)

        with mock.patch.object(gates, "api", return_value=["not-a-dict"]):
            with self.assertRaises(gates.GateError):
                gates.tag_commit("v9.8.7")
        with self.assertRaises(gates.GateError):
            gates.successful_jobs({"id": 1, "run_attempt": True}, {"checks"})
        with mock.patch.object(gates, "api", return_value={"total_count": 1, "jobs": [{"name": ["bad"], "status": "completed", "conclusion": "success"}]}):
            with self.assertRaises(gates.GateError):
                gates.successful_jobs({"id": 1, "run_attempt": 1}, {"checks"})
        with mock.patch.object(gates, "api", return_value={"total_count": 1, "workflow_runs": [{"id": ["bad"], "head_sha": "a" * 40, "head_branch": "main", "event": "push"}]}):
            with self.assertRaises(gates.GateError):
                gates.exact_runs("checks.yml", "main", "a" * 40, "push")

        # 3. verify-frame-smoke-result: reject integer clean=1 and boolean skipped/failed/passed counts
        smoke_spec = importlib.util.spec_from_file_location(
            "verify_frame_smoke_test", SCRIPT.with_name("verify-frame-smoke-result.py")
        )
        smoke = importlib.util.module_from_spec(smoke_spec)
        smoke_spec.loader.exec_module(smoke)

        commit = "a" * 40
        valid_steps = [{"step": name, "ok": True, "skipped": False} for name in sorted(smoke.REQUIRED_STEPS)]
        base_smoke = {
            "source": {"commit": commit, "clean": True},
            "simulated": False,
            "lock_released": True,
            "steps": valid_steps,
            "passed": len(valid_steps),
            "skipped": 0,
            "failed": 0,
            "preflight": {"activity": 3, "proximity": [1.0], "battery": [80]},
        }
        smoke.verify(base_smoke, commit)
        for bad_smoke in (
            {**base_smoke, "source": {"commit": commit, "clean": 1}},
            {**base_smoke, "skipped": False},
            {**base_smoke, "failed": False},
        ):
            with self.subTest(bad_smoke=bad_smoke["source"] if bad_smoke["source"] != base_smoke["source"] else bad_smoke["skipped"]):
                with self.assertRaises(ValueError):
                    smoke.verify(bad_smoke, commit)

        # 4. release-checksums: reject non-dict release lines, non-str name/digest, non-list assets
        checksums_spec = importlib.util.spec_from_file_location(
            "release_checksums_test", SCRIPT.with_name("release-checksums.py")
        )
        rc = importlib.util.module_from_spec(checksums_spec)
        checksums_spec.loader.exec_module(rc)

        with self.assertRaises(ValueError):
            rc.find_release(['["not-a-dict"]'], "v9.8.7")
        with self.assertRaises(ValueError):
            rc.find_release([json.dumps({"draft": True, "tag_name": "untagged-1", "name": 123})], "v9.8.7")
        with self.assertRaises(ValueError):
            rc.checksums({"assets": "not-a-list"})
        with self.assertRaises(ValueError):
            rc.checksums({"assets": [{"name": rc.INSTALLERS[0], "digest": 12345}]})

    def test_verify_release_asset_audit_rejects_null_ids_unicode_tags_unhashable_names_and_non_str_digests(self):
        gate_spec = importlib.util.spec_from_file_location(
            "verify_release_asset_audit_test", SCRIPT.with_name("verify-release-asset-audit.py")
        )
        gate = importlib.util.module_from_spec(gate_spec)
        gate_spec.loader.exec_module(gate)

        assets, sums = release_assets()
        sums_sha = hashlib.sha256(sums).hexdigest()
        base_release = {"id": 42, "tag_name": "untagged-1", "draft": True, "assets": assets}
        rows = []
        for asset in assets:
            name = asset["name"]
            if name == "SHA256SUMS":
                continue
            row = {"name": name, "sha256": asset["digest"][7:], "size": asset["size"]}
            if name.endswith(".dmg"):
                row["udifTrailer"] = "ok"
            elif name.endswith(".zip"):
                row.update({"zipCrc": "ok", "members": 3})
                if "-mac-" in name:
                    row["bundleVersion"] = "9.8.7"
            elif name.endswith(".exe"):
                row["peMachine"] = 0x8664
            elif name.endswith(".AppImage"):
                row["elfMachine"] = 183 if "arm64" in name else 62
                if "x86_64" in name:
                    row["appimageLaunch"] = gate.APPIMAGE_LAUNCH
            elif name.endswith(".deb"):
                row.update({"debVersion": "9.8.7", "architecture": "arm64" if "arm64" in name else "amd64"})
            rows.append(row)
        base_report = {
            "tag": "v9.8.7",
            "releaseId": 42,
            "draftAtAudit": True,
            "tagNameAtAudit": "untagged-1",
            "updateManifest": None,
            "sha256sumsSha256": sums_sha,
            "assets": rows,
        }
        gate.verify(base_report, base_release, "v9.8.7")

        # 1. Both release.id and report.releaseId are None or bool must fail
        for bad_id in (None, True, 0, "42"):
            with self.subTest(bad_id=bad_id):
                with self.assertRaises(ValueError):
                    gate.verify({**base_report, "releaseId": bad_id}, {**base_release, "id": bad_id}, "v9.8.7")

        # 2. Invalid / non-ASCII tag must fail
        with self.assertRaises(ValueError):
            gate.verify({**base_report, "tag": "v\u2070.\u2074.\u2076"}, base_release, "v\u2070.\u2074.\u2076")

        # 3. Unhashable asset name must raise ValueError (not TypeError)
        bad_assets = [dict(assets[0], name=["unhashable"]), *assets[1:]]
        with self.assertRaises(ValueError):
            gate.verify(base_report, {**base_release, "assets": bad_assets}, "v9.8.7")

        # 4. Non-string SHA256SUMS digest must raise ValueError (not TypeError)
        bad_sums = [*assets[:-1], dict(assets[-1], digest=12345)]
        with self.assertRaises(ValueError):
            gate.verify(base_report, {**base_release, "assets": bad_sums}, "v9.8.7")

        # 5. Boolean row size must not match integer 1
        bad_rows = [dict(rows[0], size=True), *rows[1:]]
        with self.assertRaises(ValueError):
            gate.verify({**base_report, "assets": bad_rows}, base_release, "v9.8.7")


if __name__ == "__main__":
    unittest.main()
