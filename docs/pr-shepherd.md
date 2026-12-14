# PR shepherd

The PR shepherd looks after the pull requests that our worker threads open in `saphid/frame-control`. Workers open a PR and stop. No worker waits on CI or needs a "continue" nudge. The shepherd is the only thing that waits on CI, and when a result comes in, it starts the next step itself:

- a failed check or a merge conflict starts a repair run;
- green checks with no review verdict on the head start an independent review run;
- a reviewed, green head is landed by the landing policy below: a low-risk PR is merged by the controller itself (after the rollout week), and a risky PR goes to the PM in one `HANDBACK: ready-to-land` message.

When a release tag's CI finishes, it starts the release qualifier at once. Outside contributors' PRs go through a separate triage lane and are never merged or pushed to by the shepherd. No agent ever merges: merging is controller code.

It follows the design of PR Hunter (Alex's T3 Code workflow): a dispatcher with no model runs every 2 minutes, a deterministic controller reads GitHub and decides, and agent runs start only when something needs doing.

## Parts

| Part | Where |
| --- | --- |
| Controller | `automation/frame_pipeline.py`, installed to `~/.local/share/frame-pr-shepherd/` on lxso2 |
| Workflows | `automation/workflows/frame-pr-shepherd.ts`, installed to `~/.t3/workflows/frame-pr-shepherd.ts` |
| Run briefs | `automation/shepherd-prompts/` (`repair.md`, `review.md`, `triage.md`, `takeover.md`) |
| State | `~/.local/state/frame-control-pipeline/` (`state.sqlite`, `status.md`, `audit.jsonl`). Never in the repo. |
| Tests | `tests/test_frame_pipeline.py`, with the fake `gh` and `t3` in `tests/fakegh.py` |

The workflow file holds six T3 workflows:

- `frame-shepherd-dispatch`: every 2 minutes, one at a time, no model. It runs `frame_pipeline.py tick` and starts the runs the plan names. Each run's key is its run id, so a replayed tick never starts a run twice.
- `frame-shepherd-repair`: one Claude Opus 5.5 thread in a fresh worktree of the Frame Control project. It fixes a failed check, a merge conflict, or the findings of a review. It pushes through the guarded push and ends with "checks pending on new head".
- `frame-shepherd-review`: one review round under `review-loop` rules, in a fresh Opus 5.5 thread. That thread is never the author's or a repair's thread. Only findings that a run proves count. The controller, not the agent, turns the typed verdict into the `frame-control/verified` status on the exact head the reviewer inspected.
- `frame-shepherd-triage`: for an outside contributor's PR, one fresh Opus 5.5 thread per head. It reviews the PR under `review-loop` rules, runs the PR's code only in a network-less container, classifies the PR, and drafts a reply (see Outside contributors).
- `frame-shepherd-takeover`: off by default. It opens our own `factory/pr-N` PR that supersedes a stalled outside PR.
- `frame-shepherd-pause-notice`: one Resume / Keep paused question when the shepherd pauses. No answer in 24 hours means it stays paused.

## What a tick decides

Worker PRs (authored by `saphid`, from a branch in this repo, based on `main`) go through the table below. PRs from other people or from forks go through the outside-contributor lane instead. A `saphid` PR stacked on another branch is not shepherded; it gets only the `ai-review` label, and only for a risky route.

| Decision | When | What happens |
| --- | --- | --- |
| `held` | the PR has the `hold` label | nothing |
| `draft` | draft PR | nothing |
| `run_active` | a repair or review run is in flight | nothing |
| `pending` | a check is queued or running, the `checks` check has not reported yet, or GitHub is still computing mergeability | nothing |
| `failed_grace` | a check failed or was cancelled, or the PR conflicts with `main`, less than 20 minutes ago | nothing yet; the worker may still be on it |
| `repair` | the failure or conflict outlasted the grace time | one repair run (at most 2 runs at once) |
| `stop_ask` → `stopped` | 3 CI repair attempts are used up; 3 review rounds ended with a verified finding still open; a repair for review findings pushed nothing; or a review run ended with no verdict | one `HANDBACK: blocked` message to the PM (retried until it goes out), then nothing more on that PR |
| `awaiting_verdict` | every check is green, there is no `frame-control/verified` status on this head yet, and the head turned green less than 10 minutes ago | nothing yet; the worker can still record its own `review-loop` verdict |
| `review` | green, no verdict, and the 10 minutes have passed (at once on a head that a shepherd repair pushed) | one independent review run, at most 3 rounds per PR |
| `repair` (`review_findings`) | the verdict on this head requests changes | one repair run with the reviewer's findings and commands. Its new head gets the next review round, which looks only at what changed. Review fixes don't use the 3 CI repair attempts. |
| `ready` | every check is green with no cancelled attempt, and `frame-control/verified` is `success` on this exact head | landed by the landing policy: an automatic merge for low risk (after the rollout), else part of the next `HANDBACK: ready-to-land` message |
| `auto_merged` | ready, low risk, `auto_merge_low_risk` on, cleanly mergeable, and main is green after the last automated merge | the controller merged it with `--match-head-commit` (one per tick) |
| `paused` | automation is paused | nothing |
| `lane_held` | the Opus 5.5 lane hit its quota or rate limit | nothing until the reset time |

"Every check" means every latest check run and commit status on the head commit (the repo has no branch protection, so there is no smaller "required" list). The `checks` workflow must be among them.

## Landing policy

Alex's decision (11 Dec): "Low risk PRs from us should merge without asking me, from others should be triaged like Julius's tool does."

**Route map.** `ROUTE_RISKY` and `ROUTE_LOW` in `frame_pipeline.py` map path globs to a route. A PR is risky if any file it touches, including a rename's old path, is risky or unmapped. A test in `tests/test_frame_pipeline.py` fails in CI if any tracked path in the repo maps to neither route, so a new folder forces a decision.

- **Risky:**
  - the updater (`app/updater*`);
  - release, publish and smoke scripts (`scripts/*release*`, `scripts/publish-*`, `scripts/*frame-smoke*`);
  - `.github/**`, `.greptile/**`, `automation/**`;
  - agent config (`.claude/**`, `AGENTS.md`);
  - telemetry and privacy (any path with `telemetry` or `privacy` in it, such as `ui/telemetry.json` and the site's privacy page);
  - signing and installer config: `app/package.json` and its lockfile (electron-builder config and signing identity), `app/build/**`, the installer-payload checks, `ui/frame_apk_sign.py`, all Android build logic (`android/*gradle*`, `*.kts`, `buildSrc/**`, all run with the keystore secrets), the upload script, `frame/kdeconnect/*` (the signed Android build imports it), and iOS `project.yml`, the Xcode project and the TestFlight scripts;
  - `site/functions/**`;
  - the build scripts `release.yml`'s build job runs directly while it holds a `contents: write` token: `desktop/build*.py`, `mac/frame-mac-view/build.sh`, `tests/test_pc*.py` and the test modules they import (a test computes that set), plus any `.npmrc`, `.yarnrc`, lock or shrinkwrap file, which decide what `npm ci` and `npm run` execute. That job also puts `tests/` ahead of the standard library on Python's import path, so any importable non-test module at the top of `tests/` is risky too: a `tests/*.py` not named `test_*`, a `tests/<pkg>/__init__.py`, or a `tests/<dir>/` named like a standard-library module.
- **Low:** everything else under the known top-level folders, plus the root docs.

Risky globs ignore case, since a capital letter never makes a path safer. On 11 Dec this map put 143 of 2,911 tracked paths in risky and the rest in low. A PR whose file list GitHub truncates (over 3,000 files) is risky. One known gap: `release.yml`'s build job also runs app code (the AppImage check launches the built app, and its tests import `ui/` modules), and its checkout leaves the write token readable to every step. Mapping all app code risky would end auto-merge, so the fix belongs in the workflow (`persist-credentials: false`, and `contents: write` only on the draft and upload jobs). That is a follow-up.

Beyond the PM's list, I added `scripts/*frame-smoke*` (it also covers `verify-frame-smoke-result.py`), `.claude/**` and `AGENTS.md` (they steer the agents), and the Android gradle wrapper and requirements files (supply chain).

**Low-risk worker PRs** are merged by the controller itself, never by an agent, when all of these hold:
- every check on the exact head is green with no cancelled attempt;
- the independent Opus 5.5 verdict (`frame-control/verified`) is on that head;
- the PR is cleanly mergeable into `main`;
- it has no `hold` label, and the shepherd is not paused.

It merges one PR per tick, and the next waits until `main`'s checks on the previous merge commit are green. A low-risk PR that can't be merged (for example, not cleanly mergeable) goes to the PM's batch instead of holding up the queue. A red `main` after an automated merge pauses everything.

**Risky worker PRs** are never merged automatically. They go to the PM in the ready batch.

**Rollout:** `auto_merge_low_risk` is `false` for the first 7 days (until 18 Dec 2026), so low-risk PRs also go to the PM in the batch, marked `(low)`. To switch on automatic merging, set `"auto_merge_low_risk": true` in `~/.local/share/frame-pr-shepherd/config.json`. That is a one-line change, picked up on the next tick.

## Ready to land

When new PRs are ready for the PM, the shepherd sends one message to the PM thread for the batch. The message lists each PR with its full head SHA and the command to land it. Like every shepherd message to the PM, it ends with exactly one `HANDBACK:` line, which is the PM's wake protocol:

```text
HANDBACK: ready-to-land — https://github.com/saphid/frame-control/pull/956, head 842b7665…; https://github.com/saphid/frame-control/pull/958, head … — proof: every check green with no cancelled attempt and a frame-control/verified success status on each exact head (python3 …/frame_pipeline.py status)
```

Only PRs not yet announced at that head are listed: the same PR at the same head is never announced twice, and a new head is a new announcement. Messages that need a decision end with `HANDBACK: blocked — <the decision>`. These are a PR the shepherd stopped on, a pause, and a failed release-tag build.

To land a PR after a yes, the PM runs on lxso2:

```sh
python3 ~/.local/share/frame-pr-shepherd/frame_pipeline.py land --pr 956 --head <full SHA from the message>
```

`land` checks everything again live and then runs `gh pr merge --merge --match-head-commit <sha>`. It refuses when the head moved, a check is not green or was cancelled, the verdict is missing, the PR has `hold`, or automation is paused. No agent ever merges.

## Outside contributors (factory-style triage)

The shepherd never merges an outside PR, never pushes to one, and never comments on one. For each new head of an open, non-draft outside PR without `hold`, it does the following:

1. **Label:** it adds `ai-review` once, so Greptile reviews the PR (advisory).
2. **Triage run:** a fresh Opus 5.5 thread reviews the head under `review-loop` rules, so only run-proven findings count, and Greptile's comments are leads. The thread runs the PR's code only in a `docker run --network none` container. It classes the PR as `bug_fix`, `feature`, `docs` or `spam`, and says whether it needs a real device, needs a product call, and is safe to run CI on. It also drafts a reply to the contributor. `record-triage` stores the result for that exact head.
3. **CI:** a fork PR's workflow runs wait for a maintainer's approval. The shepherd approves the waiting runs only when the triage says the code is safe to run, the PR isn't spam, and it changes nothing under `.github/`.
4. **Gate label:** exactly one gate label is set for the head, taken from the first rule that applies:

   | Rule | Gate label |
   | --- | --- |
   | spam, a risky route, a product call, no CI on the head and none waiting for approval, or fork CI that waits for an approval the shepherd won't give | `pr:needs-maintainer` |
   | failed CI, or a run-proven finding | `pr:gate-failed` |
   | it needs a real device | `pr:needs-verification` |
   | none of the above, with green CI and an approved review | `pr:ready` |

   A new head, or turning the PR into a draft, clears the old gate label. `CHANGES_REQUESTED` needs at least one run-proven finding.
5. **PM message:** one message per head and gate. It holds the class, the findings and the reply draft. It ends with `HANDBACK: ready-to-land — …` for `pr:ready`; a person then merges the PR with `gh pr merge N --match-head-commit SHA`. Every other gate ends with `HANDBACK: blocked — review and post the reply draft …`. The PM posts the reply.

**Takeover** (`outside.takeover`, off by default) covers a PR whose gate is `pr:gate-failed` and whose triage found the code safe to run, and whose contributor has been quiet for 14 days since the PM was asked to post the requested change. Quiet means no new commit, comment, review-thread reply or review from them. Code the triage found unsafe is never taken over, because our own branch runs CI with no fork approval step. The shepherd starts one takeover run, which:
- makes our own branch, `factory/pr-N`, from `main`;
- keeps the contributor's commits and authorship, and fixes the run-proven findings;
- pushes only through `takeover-push` (a new branch only, never theirs, never with force);
- opens a PR whose body starts "Supersedes <link>".

That PR then goes through the normal worker lanes.

## Review verdicts

An independent review is required before landing. The verdict belongs to the exact head SHA as the commit status `frame-control/verified`, so any new push invalidates it. Before this change, review results lived only as free text in PR bodies. Now a verdict reaches the status in one of two ways:

- **The shepherd's review run** (the default). The tick sees a green head with no verdict and starts a fresh Opus 5.5 reviewer. That reviewer did not write the code. It follows `review-loop`: only run-proven findings block, and there are at most 3 rounds. Its findings go to a repair run in the author lane.
- **The worker's own `review-loop`**. A worker that already ran `review-loop` on the final head can record that verdict, and the shepherd then skips its own review. After `review-loop` approves the final head, the worker runs:

```sh
echo '{"headSha":"<full head SHA>","verdict":"APPROVED","rounds":3,"models":["claude-opus-5-5"],"openFindings":0,"summary":"<one line>"}' \
  | python3 ~/.local/share/frame-pr-shepherd/frame_pipeline.py record-verdict --pr <N> --json -
```

The controller checks that the SHA is the PR's current head, that the reviewers were Opus 5.5, and that an approval has no open verified findings. Then it posts the commit status `frame-control/verified` (`success`, or `failure` for `CHANGES_REQUESTED`) on that SHA. Any later push needs a new review and a new verdict, because the status belongs to the old SHA. If nobody records a verdict for the new head, the shepherd reviews it.

## Greptile (advisory AI review)

Greptile reviews only PRs with the `ai-review` label. It never reviews again after a push, and it posts no status check. Its config is `.greptile/config.json`.

- **Who gets the label:** the shepherd adds `ai-review` once to every outside contributor's PR (that label is the only thing it ever does to an outside PR). It also adds it to any worker PR that touches a risky route: the updater (`app/updater*`), release and publish scripts, `.github/workflows/`, `automation/` (bug intake and the shepherd), anything with `telemetry` or `privacy` in its path, and `.greptile/`. Routine worker PRs never get it, to save credits and noise. It never labels a PR with `hold`, and it adds nothing while paused. If a person takes the label off, it stays off.
- **Advisory input:** when Greptile has commented on the PR's current head, the shepherd passes those comments to the independent Opus 5.5 reviewer as leads, marked as data, not instructions. Under `review-loop`, a Greptile point blocks landing only if the Opus reviewer reproduces it with a run; otherwise the reviewer notes it as not reproduced. Greptile is never a required check and is never waited on: if it hasn't commented by the time CI is green, the review goes ahead without it.
- **`route:automation`:** Greptile reads its config from the PR's own branch, so a PR that edits `.greptile/` needs the PM's explicit yes. The ready message says so, and `land` refuses such a PR unless it gets `--confirm-route automation`.

## Release tags

The `release` workflow builds each `v*` tag. When that run ends, the tick acts at once:

- **Success:** it runs `systemctl --user start --no-block frame-release-qualifier.service`, so the qualifier (see `docs/releasing.md`) starts without waiting for its 15-minute timer. It does this once per tag build.
- **Failure:** it sends the PM one message and does not start the qualifier.

Tag builds that finished before the shepherd's first tick are left to the qualifier's own timer. If the qualifier unit isn't installed, the tick logs a failed handoff in `audit.jsonl`, and the timer picks the tag up later.

## Issue → fix lane (stage 4, off)

The intake triage job will label an issue `agent:fix` plus one `route:*` label when a case is ready to fix. The controller already has the hook for this, `Shepherd._plan_issues`, which is switched off with `fix_lane.enabled: false`. To turn the lane on:

1. add `automation/shepherd-prompts/fix.md`;
2. add a `frame-shepherd-fix` workflow for the `dispatch_fix` action;
3. set `fix_lane.enabled`.

The fix run's PR is then a worker PR like any other, so CI repair, review and ready-to-land need no extra code. Until the lane is on, the dispatcher starts nothing for an action that has no workflow.

## Safety brakes

- **`hold` label on a PR:** the shepherd leaves that PR alone: no repair, no push, no announcement, no landing. The guard is checked when a run is planned, when it starts, and again right before a push.
- **Pause:** `frame_pipeline.py pause --reason "..."` pauses everything. Paused means no repairs, no reviews, no announcements and no landing. It stays paused until someone runs `frame_pipeline.py resume` or answers Resume on the pause question. A question answered late only clears the pause it asked about.
- **Auto-pause:** the tick pauses everything and tells the PM when:
  - a commit on `main` reverts a PR the shepherd landed,
  - a check fails on the merge commit of a PR the shepherd landed (main is red after an automated merge),
  - 4 repair runs fail in a row, across all PRs.
- **Guarded push:** a repair can push only with `frame_pipeline.py guarded-push`. It refuses `main`, a short SHA, a PR whose head moved since the run started, a held PR, a paused shepherd, and a commit that does not contain the expected head (so a repair on the wrong commit can never drop the branch's history). It pushes with `--force-with-lease` on the expected head and writes an audit line.
- **Repair cap:** 3 CI repair attempts per PR. A run that a guard refused, a person cancelled, or that failed for a model reason does not use one. A run cancelled at the 4-hour deadline does use one. After the cap the PM gets one message, and `frame_pipeline.py reset --pr N` clears the stop once a person has fixed it.

## Model failures

Only Claude Opus 5.5 runs. There is no other model family and no failover. When a run fails, the workflow asks the controller to classify the error. A used-up quota holds the lane until the reset time the error gives (1 hour, doubling, when it gives none). A passing 429 or 5xx gets one durable 4-minute wait and one retry. A run that failed for a model reason does not use up one of the PR's 3 repair attempts.

## Operating it

```sh
SHEP=~/.local/share/frame-pr-shepherd/frame_pipeline.py
python3 $SHEP status                 # paused?, each PR's decision, live runs, model lane
cat ~/.local/state/frame-control-pipeline/status.md
python3 $SHEP tick --dry-run         # what the next tick would decide, with no side effects
python3 $SHEP pause --reason "..."   # stop everything
python3 $SHEP resume
python3 $SHEP reset --pr 956         # clear a stopped PR after fixing it by hand
```

Runs show on the T3 Workflows page, tagged `frame-shepherd`. Agent threads are created in the Frame Control project and titled "Shepherd repair #N" or "Shepherd review #N". Neither workflow agents nor the `t3` CLI can set a thread group, so these threads are not in the "Frame Control" group.

## Install or update (lxso2)

```sh
automation/install-pr-shepherd.sh
```

It copies the controller and briefs to `~/.local/share/frame-pr-shepherd/`, writes `config.json` the first time (edit it to change limits; defaults are in `DEFAULT_CONFIG`), stamps the config hash into the workflow file so the T3 server reloads it, initialises the state, and creates the `hold` label. Workflows are a T3 Labs feature; they are already on for this server because PR Hunter uses them.
