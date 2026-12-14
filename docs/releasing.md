# Releasing and updates

Frame Control checks for updates itself. The desktop app offers a new version
only once it's GitHub's **latest release**, and drafts and pre-releases never
count. So a build reaches people only when you publish it, after testing it.

The release manager owns the cut, qualification review, publication,
post-publish verification and any withdrawal. No separate per-release signoff
is needed. Record the tag and commit at cut, the green attempts, audit, smoke,
qualification and dry run before publishing, and the public audit and health
verdict afterward. Stop on missing or conflicting evidence.

## Steps

1. Bump `version` in `app/package.json`, commit, and push a tag:

   ```sh
   git tag v0.4.0 && git push origin v0.4.0
   ```

   `.github/workflows/release.yml` builds macOS, Windows and Linux, and
   attaches everything to a **draft** release for that tag. After all ten
   installers upload, the workflow also attaches `SHA256SUMS` built from
   GitHub's SHA-256 digests of those uploaded bytes. Nobody is
   offered a draft. Editing a draft while installers are uploading can make
   GitHub temporarily show its tag as `untagged-…`. The workflow finds that
   draft by its exact version title and restores the tag association before
   upload; it refuses ambiguous matches.
   The Linux build runs `scripts/check-appimage-launch.py` before upload. It
   starts the built x86_64 AppImage on an isolated Xvfb display, checks that
   its bundled server answers, and checks that the server stops on exit. The
   check disables telemetry and update requests, and keeps extraction in its
   temporary profile. This CI test does not test a physical display, FUSE mount
   or a headset.
   Each Mac build also mounts its DMG and extracts its ZIP, then checks the
   packaged app version, runner architecture and bundled resource bytes against
   the unpacked build. This checks the delivered packages, but does not launch
   them on a physical Mac.

2. Independently download and inspect the draft's installers on an x86_64
   Linux host with `gh`, `dpkg-deb` and `xvfb-run` installed:

   ```sh
   scripts/audit-release-assets.py v0.4.0 \
     --report /tmp/frame-v0.4.0-assets.json --launch-x86-appimage
   ```

   The command downloads each of the ten installers by asset ID, verifies its
   size and SHA-256 against GitHub metadata, matches the downloaded
   `SHA256SUMS` byte for byte, checks package formats and versions, and starts
   the x86_64 AppImage with a temporary profile and isolated Xvfb display. It
   writes the report only after all checks pass. Keep that report for the
   publisher; it must match the same draft, all ten current asset digests,
   package checks and the isolated x86 AppImage launch. This does not prove
   that the Mac or Windows installers launch on physical machines. Test those packages
   separately when the required machines are available. An installed copy of
   the previous version won't offer the draft, so install it directly.

3. Write the release notes on the draft. The update banner links to them.

4. Publish:

   Run the publisher from a clean checkout of the exact release tag commit.
   Both its dry run and publish command reject a different commit, tracked or
   untracked local changes, or a package version that differs from the tag.

   Confirm the exact tag commit's main CI and e2e, the locked real Frame smoke,
   release verification, independent package checks, and all four tagged
   installer builds have passed. Hold the release if any gate is failed,
   cancelled, skipped, still running, or unverified. The publisher also reads
   the exact commit's GitHub CI, native Decky runtime and ownership/watchdog gates, signed Syncthing
   package jobs (AMD64 and ARM64 base and browser HTTP, plus AMD64
   production-parent HTTP), AMD64/ARM64 sample runtime and sample browser
   persistence, and tagged build job records and refuses to
   publish unless every required job succeeded; it cannot prove physical
   headset or installer behavior on its own.

   The ownership, signed-package and sample workflows use path filters, so a
   version-only commit may need explicit runs while `main` still points to
   the release commit:

   ```sh
   gh workflow run syncthing-candidate.yml --ref main
   gh workflow run syncthing-flatpak-package.yml --ref main
   gh workflow run framey-sample-runtime.yml --ref main
   gh workflow run framey-sample-browser.yml --ref main
   ```

   Both ownership/watchdog jobs, every signed-package job, both sample runtime
   jobs and the sample browser persistence job must succeed at the exact release
   commit on `main`, from a push or manual dispatch. PR results, another branch, or an
   older commit do not satisfy it. Every matching main checks, native Decky,
   ownership/watchdog, signed-package, sample and tagged installer run and attempt
   must pass;
   a later success does not conceal a failure, cancellation or skip. The
   signed-package evidence verifies the isolated candidate, not a managed installation or
   wearer-visible Syncthing controls.

   Offline bundle preparation retains each command's elapsed time, waited-child
   user/system CPU time and bounded failure output in `preparation.json` and
   `FRAMEY_PREPARATION_COMMAND_JSON` log records. The CPU values describe
   completed, waited children; they are not live progress or a success gate.
   A command timeout still fails preparation after 600 seconds. Preserve the
   partial report and failed attempt when investigating export failures;
   these diagnostics do not qualify package installation or explain an older
   timeout that did not record them.

   The signed-package browser fixture gives cold Chromium attachment and panel
   initialization separate 60-second allowances. The panel allowance starts
   after the owned CDP page connects, and reconnecting never renews it. The
   report retains both deadlines and rejects readiness observed after either
   applicable deadline. This changes the fixture's aggregate startup limit
   from 60 to at most 120 seconds, excluding a socket call returning late,
   which is rejected. It does not change production RPC deadlines or the
   subsequent setup, signed-service, sync, sandbox and cleanup assertions.
   Keep earlier failed runs visible; changing this timing policy does not
   repair a product defect or qualify a release without a new passing exact
   source run and all other release gates.

   Supply the saved smoke result to the publisher. Both its dry run and publish
   command reject a result from another or dirty commit, incomplete title or
   cleanup steps, a skip or failure, or an unconfirmed headset lock release:

   ```sh
   export FRAME_SMOKE_RESULT=/path/to/smoke-result.json
   export RELEASE_ASSET_AUDIT=/path/to/asset-audit.json
   python3 scripts/verify-frame-smoke-result.py "$FRAME_SMOKE_RESULT" \
     "$(git rev-parse 'v0.4.0^{commit}')"
   ```

   ```sh
   scripts/publish-release.sh --dry-run v0.4.0   # checks and shows update.json, changes nothing
   scripts/publish-release.sh v0.4.0
   ```

   Publishing (not the dry run) also requires the release qualifier's success
   for these exact artifacts: the newest `frame-control/release-qualified`
   status on the release commit must be `success` and name this draft's
   release id and the SHA-256 of its current `SHA256SUMS` asset
   (`scripts/verify-release-qualified.py`). `SHA256SUMS` lists every
   installer's digest, so installers rebuilt or replaced after qualification
   are refused until the qualifier runs again (see below).

   **Writer exclusion.** The draft, installer and checksum steps (including
   retries) and the live publisher take the same [per-tag lease](#release-writer-recovery).
   The publisher holds it from draft selection through the final asset read
   and confirmed publishing `PATCH`. Matrix uploads wait for each other;
   no writer cancels the publisher. Each retry checks for a unique, writable
   draft after acquiring the lease. The dry run never takes a lease.

   The publisher checks the exact tag, CI attempts, smoke result and newest
   qualification under the lease before replacing `update.json`, then checks
   them again after downloading and comparing the uploaded bytes. The final
   draft must still contain the same ten installers and `SHA256SUMS`, plus
   exactly the verified manifest, matching by name, asset ID, size and digest.
   A failed check leaves the release in draft.

   GitHub cannot make these reads and the publishing `PATCH` atomic. The
   lease does not freeze CI, tags or statuses. A change after its last read
   can go undetected. Avoid retries and forced qualification during publication;
   exclude manual UI/API edits and old workflows that bypass the lease.

   The script checks that the tag is on GitHub, that exact-commit main CI
   (including e2e), native amd64/ARM64 Decky runtime and ownership/watchdog checks, signed Syncthing
   AMD64/ARM64 base and browser HTTP, plus AMD64 production-parent HTTP
   package checks, AMD64/ARM64 sample runtime and sample browser persistence,
   and the tagged release workflow are green with no failed, cancelled, skipped or running
   jobs in any exact-tag push run or attempt, and that all ten installers are
   attached, each with the SHA-256 digest GitHub records. It checks the saved
   independent installer report against the current draft and requires its
   package checks and isolated x86 AppImage launch. It also checks
   that the draft does not begin with a `WITHDRAWN` notice, so the preserved
   v0.4.48 draft cannot accidentally be offered again. It checks
   that the uploaded `SHA256SUMS` digest matches a fresh list of those ten
   installer digests. It attaches
   `update.json` (the version, the notes, the release page and each
   installer's digest), verifies the uploaded asset's SHA-256 and downloads
   its bytes for an exact readback before publishing the release and marking
   it latest. It
   refuses an already published release before replacing its live update
   manifest; use a new tested release for changes after publication. It
   uses the REST API for release operations: `gh release view` can't find a draft whose
   `tag_name` still reads `untagged-…`, and GraphQL is often rate-limited.
   Such a draft is found by its exact title (`Frame Control 0.4.0`, or that
   followed by `: subtitle`) and tied to the tag when it's published. The release page in `update.json` is always
   `releases/tag/<tag>`, because a draft's own address (`releases/tag/untagged-…`)
   stops working once it's published. From then on, running copies see the update. They check about 8
   seconds after starting, then every 6 hours, and anyone can use **Check for
   Updates…** (the app menu on macOS, the Help menu elsewhere).

   After publication, rerun `audit-release-assets.py` with a new report path.
   For a published release it also downloads `update.json`, verifies its
   GitHub SHA-256, and checks that the offered version, release page, notes,
   installer names, sizes, and digests match that release. This checks the
   updater channel's published bytes, which the draft audit cannot inspect.

To pull a bad release, withdraw it with `scripts/withdraw-release.py`; see
[Release health and withdrawal](#release-health-and-withdrawal). Don't turn a
published release back into a draft: that breaks its download links, including
the ones the app's rollback uses. Copies that already updated stay on it until
their users roll back; see [Rolling back](#rolling-back).

## Release writer recovery

`scripts/release-writer.sh` creates `refs/heads/release-writer/<tag>` only
if absent, with a unique owner commit. Normal cleanup deletes only that exact
owner. An interrupted job or uncertain write can leave the lease in place.
Never expire or steal it. Inspect the owner commit and job or local publisher
logs. Confirm the writer and its children have stopped, all requests have
settled, and reconcile the release by ID, draft state and asset digests. If
uncertain, stop. Only then remove the observed owner with a conditional Git
deletion (`--force-with-lease="$ref:$owner"` and refspec `:$ref`, using the
full ref and inspected commit SHA on the release repository). If it changed,
stop. For a draft, rerun the necessary checks and qualification before retrying.
One leftover `update.json` does not invalidate qualification. The draft audit
ignores its contents, even when rebuilding requires a fresh installer audit.
The publisher replaces it; duplicate names or IDs and extra assets still fail.
After a rebuild, require success for the current draft ID and new `SHA256SUMS`
digest. If already published, verify the public release, including the live
manifest, instead of retrying publication.

## Unattended qualification on lxso2

`scripts/release-qualifier.py` runs steps 2 and 4's checks without a person:
code, not an agent. It never publishes, tags, edits or deletes a release, and
runs the publisher only with `--dry-run`. It picks the newest draft that is
newer than the latest published release; older and `WITHDRAWN` drafts are
ignored. Then, from a clean checkout of the exact tag commit and with that
commit's own scripts, it:

1. checks the exact-commit CI gates (`verify-release-gates.py`). Once the main
   CI has passed, every path-filtered workflow with no run at the release commit
   is dispatched with `--ref main`, all at once, while `main` still points to it
   (again after 3 hours if no run appears). If `main` has moved on, that is a
   failure. A GitHub read error here or in a later step posts nothing and the
   next run retries; after 8 runs in a row it is a failure;
2. runs `audit-release-assets.py --launch-x86-appimage`;
3. checks that `ssh frame` connects and, read-only, that the headset's Steam
   connection log shows a signed-in account. It never signs in;
4. runs `frame-smoke.sh`, whose own lock and read-only preflight decide whether
   the headset is idle, unworn and charged (at least 20%), and checks the
   result with `verify-frame-smoke-result.py`;
5. runs `verify-release-gates.py` with that result and
   `publish-release.sh --dry-run`. For an already published release the
   publisher refuses after all its gates and checkout checks pass; the
   qualifier accepts exactly that refusal and says so.

It posts the commit status `frame-control/release-qualified` on the tag commit:
`success`, `failure` with the cause, or `pending` with what is needed, for
example `headset unreachable over SSH (frame)`, `Steam signed out on headset`,
`headset battery 14%; smoke needs 20%` or `waiting for CI: …`. A success reads
`qualified release <id> SHA256SUMS <sha-256> (headset smoke 13/13)`: the draft
and the `SHA256SUMS` digest it qualified, which the publisher requires. A commit
that already has `failure`, or a `success` that still names the draft's current
id and `SHA256SUMS`, is left alone; `--force` re-qualifies it. A success for
other artifacts, after a rebuild, is qualified again.

The timer selects drafts only. For a published `--tag`, even an existing
success must pass the **current qualifier's** public audit checks, including
on older tags. It checks the release ID and tag, all twelve asset records,
and the saved package checks, sizes and digests for the ten installers.
It downloads `SHA256SUMS` and `update.json` by ID, verifies both files against
GitHub and the report, and checks the installer list, version, page and first
4,000 characters of release notes. A full qualification repeats this check
after the dry run, before recording success. A draft report never suffices
for a published release.

An unchanged public release needs only those two small downloads to reuse
success. This trusts GitHub's current installer sizes and digests, not a
fresh download of the installers. A missing, stale or incomplete report
triggers the tag's full audit; the current verifier must accept the result.
`--force` reruns qualification, not an accepted installer audit or smoke.
Use the standalone post-publication audit for fresh installer bytes.

A `pending` status is re-posted only when its cause changes. Passing audit
reports and smoke results are kept per commit in
`~/.local/state/frame-control-qualifier/runs/<commit>/` and reused when the
verifiers accept them again, so a later run never repeats a passed smoke. A stop
signal or the 45-minute timeout during the smoke becomes one SIGINT for it, sent
only after it prints that it holds the lock, never while one of its ssh calls on
the lock runs, and never after its final summary line. Its cleanup then removes
its titles (a stop during that final cleanup leaves them for the next smoke's
first step) and releases its `/tmp/frame-test.lock`. If the lock still names
that smoke afterwards, the qualifier releases it with the smoke's own
`release_lock`. A stop signal posts nothing.

```sh
scripts/release-qualifier.py                          # what the timer runs
scripts/release-qualifier.py --tag v0.4.68            # one tag, draft or published
scripts/release-qualifier.py --tag v0.4.68 --force    # after a failure was fixed
```

The timer and service are in `automation/systemd/`. They run a reviewed clean
checkout of `main` at `~/Services/frame-control-qualifier` every 15 minutes;
update that checkout yourself (`git -C ~/Services/frame-control-qualifier pull
--ff-only`) after a qualifier change is merged. Install on lxso2:

```sh
git clone https://github.com/saphid/frame-control.git ~/Services/frame-control-qualifier
mkdir -p -m 0700 ~/.local/state/frame-control-qualifier
cp ~/Services/frame-control-qualifier/automation/systemd/frame-release-qualifier.* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now frame-release-qualifier.timer
journalctl --user -u frame-release-qualifier.service   # what each run did
```

## NxNative and LÖVE candidate checks

Before tagging a candidate, run the NxNative data/source/UI suites, headset
bundle tests, LÖVE packaging tests and iOS contracts. Check the desktop resource
gate includes every bundled profile's shader metadata, not just `game.tsv` and
`dmsh_chain.h`. Desktop, iOS server and headset bundles must include the same
helpers and metadata. No generated game APK, `.nxnative.zip`, rewritten module,
shader bytecode, RomFS, private catalog, ROM URL, or key belongs in those packages
or in public release assets. The official LÖVE engine download URL is a runtime
source, not a game source.

Record physical results for each game and version separately: installation via
the app, cold launch, visible gameplay, controller input, audio, and save/reload
after an APK or dataset update. Menu rendering or successful package creation
does not satisfy gameplay or save checks. Keep experimental failures visible in
the profile notes and release notes. Distinguish injected keyboard/touch input
from physical Frame controller checks; record worn-headset comfort separately.
Save-file creation alone does not establish a successful cold save reload.
The locked release smoke above must still
run on the exact clean candidate commit after the final changes.

## TestFlight from the same candidate

Use a clean checkout of the desktop candidate commit on the Mac. Generate the
Xcode project with `(cd ios && xcodegen generate)` when needed. The Xcode build
phase generates a fresh server bundle from that checkout; never reuse a bundle
from an earlier candidate. See [iPhone signing setup](iphone.md#testflight-beta)
for the existing App Store Connect app and account.

Set `FRAME_IOS_VERSION` to the candidate's `app/package.json` version,
`FRAME_IOS_BUILD` to a new unused positive integer, `FRAME_IOS_OUTPUT` to a fresh
absolute output directory, and `FRAME_IOS_TEAM_ID` to the configured team. Select
Xcode's device SDK with `DEVELOPER_DIR` if needed. Keep the existing App Store
Connect API key outside the checkout; export/upload also need
`FRAME_ASC_KEY_ID`, `FRAME_ASC_ISSUER_ID`, and `FRAME_ASC_KEY_PATH`.

```sh
ios/scripts/testflight.sh archive
ios/scripts/testflight.sh export
ios/scripts/testflight.sh upload
```

The archive checks bundle ID and version. Export checks the signed IPA's team,
Store provisioning profile, version and build; upload rechecks it and submits
the same archive. Save those results with the candidate commit and server-bundle
digest. Confirm App Store Connect processing becomes valid, add the build to the
intended tester group, and submit external beta review when required. Upload,
processing, tester availability and external review are separate states; report
the state actually observed. Exercise the phone's user-source UI against Frame
after installing that build before calling the TestFlight path tested.

## How a copy updates itself

`app/updater.js` reads `update.json` from
`github.com/saphid/frame-control/releases/latest/download/`. It falls back to the
REST API only when a release has no manifest, because the API allows just 60
unauthenticated requests an hour per IP address, shared by a whole household.
Then it downloads the installer for its platform and checks it
against the SHA-256 digest GitHub publishes for the asset. It refuses if the
digest is missing or doesn't match. Then:

| Installed from | Update |
|---|---|
| macOS `.dmg`, app in a writable folder such as Applications | The `.zip` is unpacked next to the app and its version checked. After the app quits, a small script swaps the new app in, putting the old one back if that fails, and reopens it. Updates don't get the download quarantine, so there's no `xattr` step. |
| Windows installer | The new `Setup` runs silently over the install (`/S --force-run`) and reopens the app. |
| Linux AppImage | The new AppImage replaces the old file and is started. |
| macOS app still on the disk image or translocated, Windows `.zip`, Linux `.deb` | The banner opens the release page instead. |

Version 0.3.1 and earlier have no updater, so people on them have to download
the new version once by hand.

Each update also keeps an installer for a later rollback, in `rollback/` in the
app's data folder: the AppImage being replaced, or the Windows installer or
macOS `.zip` just downloaded. Only the two newest versions stay.

## Rolling back

**Settings → Privacy & updates → Roll back to 0.4.x** (`rollBack` in
`app/main.js`) installs an older published release through the same paths as
an update. The target is, in this order:

1. the `rollback_to` version that the withdrawn release's `update.json` names;
2. the version this copy updated from (`app/update-health.js`);
3. the newest published, non-withdrawn release older than the running one,
   from one REST API request.

The installer's digest must be the same in that release's `update.json` (or
GitHub's asset record) and in its `SHA256SUMS`, and the downloaded bytes must
match it. A release without `SHA256SUMS` (before v0.4.26) can't be rolled back to
from the app. A kept installer is used when its bytes still match the digest
that was checked when it was kept, and, when GitHub can be reached, the
release's digest too. That way a rollback works offline. The version rolled back from is
pinned: automatic checks don't offer it again, but a newer one is offered. A
rollback by hand pins it too. Copies that can't replace themselves (`.deb`,
Windows `.zip`, macOS from the disk image) open the target's release page.
[rollback.md](rollback.md) is the user guide, including rolling back by hand.

## Health after an update

`app/update-health.js` leaves a marker at each start. The marker records
whether the page loaded, whether it stayed up for 5 minutes, and whether the
app quit cleanly. A start that neither stayed up nor quit cleanly after
loading the page is bad. Two bad starts of the same version in a row are a
crash loop: at the next start a dialog offers the rollback before the page has
to work, and the page shows a banner. Nothing rolls back without a click.

After an update the app passes a pending report to the server
(`FRAME_CONTROL_UPDATE_HEALTH`). `ui/frame_update_health.py` adds whether a
headset connected and whether installs failed about as often (within 25 points) as this computer
saw on the version before. Then it sends the usage event `update_health` once.
It sends it after the page has been up for 5 minutes, straight away after a
crash loop, or from the older version after a rollback. Its fields are in
[privacy.md](privacy.md#usage-events). Usage statistics are on by default
after the first-run notice. So unlike crash reports, which are opt-in, most
updated copies send this.

A copy running a withdrawn release finds that out from its own release's
`update.json` (`"withdrawn": true`, optional `"rollback_to": "x.y.z"`) at each
update check, and shows the rollback banner. A withdrawn release is never
offered as an update.

## Release health and withdrawal

After publishing, check how the release is doing against the previous published
release. The script only reads from PostHog, and every query is limited to
`properties.$lib = 'frame-control'`. It needs a personal API key with query read
access for project 343535 in `POSTHOG_PERSONAL_API_KEY`:

```sh
scripts/release-health.py v0.4.68                 # baseline: the previous published release
scripts/release-health.py v0.4.68 --baseline v0.4.66 --json /tmp/health.json --save-metrics /tmp/counts.json
scripts/release-health.py v0.4.68 --metrics /tmp/counts.json   # judge saved counts again, offline
```

It compares these signals. Each one needs a minimum sample before it counts:

| Signal | From | Minimum |
|---|---|---|
| Crash loops, updates that didn't stay up, rollbacks, headsets that stopped connecting, installs that got worse | `update_health` for the version | 20 reports (20 with `connected_ok` or `installs_ok`) |
| Copies that went back to an older version | `app_updated` from this version to an older one | 30 copies on the version |
| Copies not opened again within 3 days of first running the version | `app_opened` (any version) | 30 copies first seen 3+ days ago, on both versions |
| Installs that failed, except expected causes (headset asleep or not set up, cancelled, too-old Android) | `install_finished` | 50 installs from 10 copies, on both versions |

A rate counts as worse than the baseline only when the rise is large and
clear (two-proportion z ≥ 2), so a few failures in a small group don't trip
it. Crash loops, failed starts, rollbacks and downgrades also have fixed limits,
because the baseline may be too old to send `update_health`. `frame_connected`
isn't used: it is sent once per headset and SteamOS build, not per app version.

The verdict is `healthy`, `degraded`, `bad` or `unknown`. `healthy` needs the
crash and start counts from `update_health`, or both retention and install
failures; with less data the verdict is `unknown`, even if what is known looks
fine. It is printed with reasons on stderr. The JSON result goes to stdout or
`--json`: `schema`, `version`, `baseline`, `verdict`, `reasons`, `signals` (status,
rate, sample size and baseline for each), `action`, and for `degraded` or `bad`
the `withdraw_dry_run` command. Exit status: 0 healthy, 10 unknown, 11
degraded, 12 bad, 1 error. Update-health signals stay `unknown` until a release
that sends `update_health` has been updated to by enough people.

**Nothing withdraws a release automatically.** A `bad` or `degraded` verdict
goes to the release manager, who decides. To withdraw:

```sh
scripts/withdraw-release.py v0.4.68 --reason "installs fail on Windows"   # dry run: changes nothing
scripts/withdraw-release.py v0.4.68 --rollback-to v0.4.67 --execute --confirm v0.4.68
```

The dry run shows the whole plan (`--json` for the release train). The rollback
target defaults to the newest published release that is older and not
withdrawn, and whose `update.json` (for that version, not marked withdrawn)
and `SHA256SUMS` let the app roll back to it. `--execute` saves the original `update.json` and notes in
`--backup-dir`, then:

1. makes the rollback release GitHub's latest, if the bad one is latest. Copies
   on older versions read `latest/download/update.json`, so they stop being
   offered it, even 0.4.67 and earlier;
2. replaces the bad release's `update.json` with the same manifest plus
   `"withdrawn": true` and `"rollback_to"`. It uploads it as
   `update-withdrawn.json`, reads it back, then deletes the old manifest and
   renames the new one. If a step fails, run the same command again to finish. Copies running the bad release show the rollback banner at their
   next update check (within 6 hours, or at the next start). They roll back
   only when the user clicks;
3. puts a `> **WITHDRAWN` notice first in its notes. The app's release list
   skips it as a rollback target, and `publish-release.sh` refuses such a draft.

Installers are not deleted. To undo a withdrawal, upload the saved
`update.json` over the withdrawn one, restore the saved notes, and mark the
release latest again (`gh release edit v0.4.68 --latest`).

## Website (framecontrol.fun)

The website in `site/` is the Cloudflare Pages project `frame-control`. It has
no build step. Deploy it from a clean checkout on lxso2 (or any host that can
`ssh lxso1`):

```sh
scripts/deploy-site.sh                 # preview, checks, production, checks
scripts/deploy-site.sh --preview-only  # stop after the preview and its checks
```

The script refuses uncommitted or ignored files among the deployed paths
(`site/public`, `site/functions`, `site/lib`, `site/wrangler.toml`). It
refuses production unless those paths match `origin/main`
(`--allow-unmerged` overrides). It runs the site tests,
then lists what production lacks compared with the checkout. It deploys a
preview (branch `preview`) and runs `scripts/check-site.py` against that
deployment's own URL. Only if the checks pass does it deploy production
(branch `main`) and run the same checks on `https://framecontrol.fun`.

`scripts/check-site.py BASE_URL --local site/public` checks the home page,
the guides hub, every guide, `/feedback/` and `/privacy/`:

- each page answers 200;
- each page matches the checkout in title, visible text, element ids and
  links (external ones included), so a stale deployment fails. Production's
  Cloudflare email obfuscation is decoded first, and the scripts Cloudflare
  injects are ignored;
- every internal link (`href`, `src`, `poster`, and `og:image`-style meta
  URLs) and `#fragment` on those pages resolves;
- the home page links the Discord invite and all eight desktop downloads, and
  each download resolves on GitHub;
- `GET /api/feedback` answers the function's 405, so Functions deployed. No
  report is sent.

The checker runs without deploying, for example to see what production lacks.

The Cloudflare token is the 1Password item **Cloudflare API token -
frame-control-pages-deploy** in the Agents vault (expires 2027-12-11). The
script reads it through `op-agent` at run time and gives it only to
wrangler's environment. Its only permission is **Account → Cloudflare Pages →
Edit** on Alex's one account: no zone, DNS or other permissions. Cloudflare
cannot scope Pages permissions to one project, so the token could also deploy
the account's other Pages projects. The script pins
`--project-name frame-control`. To replace the token, create one with the same
permission in the dashboard (My Profile → API Tokens) and update that item.

If production checks fail after a deploy, roll back in the Pages dashboard
(Deployments → the previous production deployment → Rollback) or redeploy a
known-good commit.
