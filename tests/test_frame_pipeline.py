"""PR shepherd controller (automation/frame_pipeline.py) decisions, driven through a fake gh and t3."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "automation"))
import frame_pipeline as fp  # noqa: E402

FAKE = str(Path(__file__).resolve().parent / "fakegh.py")
REPO = "saphid/frame-control"
SHA_A = "a" * 40
SHA_B = "b" * 40
SHA_C = "c" * 40


def raw_pr(num, sha, author="saphid", labels=(), draft=False, mergeable=True, head_repo=REPO, base="main"):
    return {"number": num, "title": f"PR {num}", "html_url": f"https://github.com/{REPO}/pull/{num}",
            "state": "open", "merged": False, "draft": draft, "user": {"login": author},
            "head": {"ref": f"feat/{num}", "sha": sha, "repo": {"full_name": head_repo}},
            "base": {"ref": base}, "labels": [{"name": n} for n in labels],
            "mergeable": mergeable, "mergeable_state": "clean" if mergeable else "dirty", "merge_commit_sha": None}


def run(name, status="completed", conclusion="success"):
    return {"name": name, "status": status, "conclusion": conclusion if status == "completed" else None}


GREEN = [run("checks"), run("e2e"), run("draft", conclusion="skipped")]
FAILED = [run("checks", conclusion="failure"), run("e2e")]
PENDING = [run("checks", status="in_progress"), run("e2e")]


class ShepherdTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.state = self.tmp / "gh.json"
        self.t3log = self.tmp / "t3.jsonl"
        self.gh_state = {"prs": {}, "checks": {}, "statuses": {}, "main_sha": "f" * 40, "compare": []}
        self.save()
        prompts = self.tmp / "prompts"
        prompts.mkdir()
        (prompts / "repair.md").write_text("repair #{pr_number} @ {head_sha} attempt {attempt}\n{findings}", encoding="utf-8")
        (prompts / "review.md").write_text("review #{pr_number} @ {head_sha} round {round}", encoding="utf-8")
        (prompts / "triage.md").write_text("triage #{pr_number} @ {head_sha}\n{greptile_leads}", encoding="utf-8")
        (prompts / "takeover.md").write_text("takeover #{pr_number} @ {head_sha}", encoding="utf-8")
        cfg = fp.load_config(None)
        cfg.update({"state_dir": str(self.tmp / "state"), "prompts_dir": str(prompts),
                    "gh_cmd": [sys.executable, FAKE, "gh", str(self.state)],
                    "t3_cmd": [sys.executable, FAKE, "t3", str(self.t3log)], "controller_path": "/x/frame_pipeline.py"})
        cfg["limits"] = {**cfg["limits"], "repair_grace_minutes": 0, "review_grace_minutes": 0}
        cfg["release"] = {**cfg["release"], "handoff_cmd": [sys.executable, "-c",
                          f"open({str(self.tmp / 'handoff.log')!r}, 'a').write('qualify\\n')"]}
        self.sh = fp.Shepherd(cfg)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # helpers
    def save(self):
        self.state.write_text(json.dumps(self.gh_state), encoding="utf-8")

    def load(self):
        self.gh_state = json.loads(self.state.read_text(encoding="utf-8"))
        return self.gh_state

    def add_pr(self, num, sha, checks, verified=False, **kw):
        self.load()
        self.gh_state["prs"][str(num)] = raw_pr(num, sha, **kw)
        self.gh_state["checks"][sha] = checks
        if verified:
            self.gh_state["statuses"][sha] = [{"context": "frame-control/verified", "state": "success"}]
        self.save()

    def messages(self):
        if not self.t3log.exists():
            return []
        return [json.loads(line)["message"] for line in self.t3log.read_text(encoding="utf-8").splitlines()]

    def merge_calls(self):
        return [c for c in self.load().get("calls", []) if c[:2] == ["pr", "merge"]]

    def tick(self, key=""):
        plan = self.sh.tick(replay_key=key)
        for m in self.messages():  # the PM's wake protocol: exactly one HANDBACK line, and it is the last
            lines = m.rstrip("\n").splitlines()
            self.assertEqual(sum(ln.startswith("HANDBACK: ") for ln in lines), 1, m)
            self.assertRegex(lines[-1], r"^HANDBACK: (ready-to-land|blocked) — ")
        return plan

    def decision(self, plan, num):
        return plan["decisions"][str(num)]["decision"]

    # ---- the cases the brief names ----
    def test_pending_checks_do_nothing(self):
        self.add_pr(901, SHA_A, PENDING)
        plan = self.tick()
        self.assertEqual(self.decision(plan, 901), "pending")
        self.assertEqual(plan["actions"], [])
        self.assertEqual(self.messages(), [])

    def test_missing_required_check_is_pending_not_green(self):
        self.add_pr(901, SHA_A, [run("e2e")], verified=True)
        self.assertEqual(self.decision(self.tick(), 901), "pending")

    def test_failed_checks_start_exactly_one_repair(self):
        self.add_pr(902, SHA_A, FAILED)
        plan = self.tick()
        self.assertEqual(self.decision(plan, 902), "repair")
        self.assertEqual([a["action"] for a in plan["actions"]], ["dispatch_repair"])
        act = plan["actions"][0]
        self.assertEqual((act["model"], act["provider"], act["head_sha"]), ("claude-opus-5-5", "claudeAgent", SHA_A))
        self.assertIn("ci_failed: checks", act["reason"])
        self.assertEqual(Path(act["prompt_path"]).read_text(encoding="utf-8"), f"repair #902 @ {SHA_A} attempt 1\n(none)")
        self.sh.record_dispatch(act["run_id"], "wf-1")
        plan2 = self.tick()
        self.assertEqual(self.decision(plan2, 902), "run_active")
        self.assertEqual(plan2["actions"], [])

    def test_grace_period_before_repair(self):
        self.sh.cfg["limits"]["repair_grace_minutes"] = 20
        self.add_pr(902, SHA_A, FAILED)
        plan = self.tick()
        self.assertEqual(self.decision(plan, 902), "failed_grace")
        self.assertEqual(plan["actions"], [])

    def test_merge_conflict_starts_repair(self):
        self.add_pr(903, SHA_A, PENDING, mergeable=False)
        plan = self.tick()
        self.assertEqual(self.decision(plan, 903), "repair")
        self.assertEqual(plan["actions"][0]["reason"], "merge_conflict")

    def test_three_failed_repairs_stop_and_ask_once(self):
        self.add_pr(904, SHA_A, FAILED)
        for attempt in range(3):
            plan = self.tick()
            self.assertEqual(self.decision(plan, 904), "repair", attempt)
            self.sh.complete_run(plan["actions"][0]["run_id"], "failed", "FAILED", "could not reproduce")
        plan = self.tick()
        self.assertEqual(self.decision(plan, 904), "stop_ask")
        self.assertEqual(plan["actions"], [])
        plan = self.tick()
        self.assertEqual(self.decision(plan, 904), "stopped")
        asks = [m for m in self.messages() if "needs a person" in m]
        self.assertEqual(len(asks), 1)
        self.assertIn("#904", asks[0])
        self.assertFalse(self.sh.status()["paused"])  # one PR's strikes stop that PR, not everything

    def test_provider_failure_does_not_spend_an_attempt(self):
        self.add_pr(904, SHA_A, FAILED)
        plan = self.tick()
        self.sh.complete_run(plan["actions"][0]["run_id"], "failed", reason="429 rate limit", provider_failure=True)
        self.assertEqual(self.sh.status()["prs"][0]["repairs"], 0)

    def test_quota_holds_the_lane(self):
        self.add_pr(904, SHA_A, FAILED)
        out = self.sh.record_provider_error("", "Claude usage limit reached; resets in 2h")
        self.assertEqual(out["class"], "quota")
        plan = self.tick()
        self.assertEqual(self.decision(plan, 904), "lane_held")
        self.assertEqual(plan["actions"], [])
        self.sh.record_provider_success()
        self.assertEqual(self.decision(self.tick(), 904), "repair")

    def test_ready_notifies_once_per_batch(self):
        self.add_pr(905, SHA_A, GREEN, verified=True)
        plan = self.tick()
        self.assertEqual(self.decision(plan, 905), "ready")
        self.assertEqual(plan["notified"], [905])
        self.tick()
        self.tick()
        self.assertEqual(len(self.messages()), 1)
        last = self.messages()[0].rstrip("\n").splitlines()[-1]
        self.assertTrue(last.startswith(f"HANDBACK: ready-to-land — https://github.com/{REPO}/pull/905, head {SHA_A} (low) — proof:"), last)
        self.assertIn(f"land --pr 905 --head {SHA_A}", self.messages()[0])
        self.add_pr(906, SHA_B, GREEN, verified=True)
        self.tick()
        self.assertEqual(len(self.messages()), 2)
        self.assertIn(f"HANDBACK: ready-to-land — https://github.com/{REPO}/pull/906, head {SHA_B} (low) — proof:", self.messages()[1])
        self.assertNotIn("#905", self.messages()[1])  # never announced twice for the same head
        self.assertEqual(self.merge_calls(), [])  # ask-to-land: never merges by itself

    def test_failed_send_is_retried_next_tick(self):
        self.add_pr(905, SHA_A, GREEN, verified=True)
        self.sh.cfg["t3_cmd"] = [sys.executable, "-c", "import sys; sys.exit(3)"]
        self.assertEqual(self.tick()["notified"], [])
        self.sh.cfg["t3_cmd"] = [sys.executable, FAKE, "t3", str(self.t3log)]
        self.assertEqual(self.tick()["notified"], [905])
        self.assertEqual(len(self.messages()), 1)

    def test_green_without_verdict_waits_for_the_worker_then_starts_a_review(self):
        self.sh.cfg["limits"]["review_grace_minutes"] = 10
        self.add_pr(907, SHA_A, GREEN)
        plan = self.tick()
        self.assertEqual(self.decision(plan, 907), "awaiting_verdict")
        self.assertEqual(plan["actions"], [])
        self.assertEqual(self.messages(), [])
        self.sh.cfg["limits"]["review_grace_minutes"] = 0  # the grace time has passed
        plan = self.tick()
        self.assertEqual(self.decision(plan, 907), "review")
        act = plan["actions"][0]
        self.assertEqual((act["action"], act["model"], act["head_sha"]), ("dispatch_review", "claude-opus-5-5", SHA_A))
        self.assertEqual(Path(act["prompt_path"]).read_text(encoding="utf-8"), f"review #907 @ {SHA_A} round 1")

    def test_hold_label_keeps_automation_away(self):
        self.add_pr(908, SHA_A, FAILED, labels=["hold"])
        self.add_pr(909, SHA_B, GREEN, verified=True, labels=["hold"])
        plan = self.tick()
        self.assertEqual((self.decision(plan, 908), self.decision(plan, 909)), ("held", "held"))
        self.assertEqual(plan["actions"], [])
        self.assertEqual(self.messages(), [])
        self.assertTrue(self.sh.guard(908, SHA_A)["held"])
        with self.assertRaises(fp.Refused):
            self.sh.land(909, SHA_B)
        self.assertEqual(self.merge_calls(), [])

    def test_pause_stops_repairs_notices_and_landing_until_resumed(self):
        self.add_pr(910, SHA_A, FAILED)
        self.add_pr(911, SHA_B, GREEN, verified=True)
        self.sh.manual_pause("testing")
        plan = self.tick()
        self.assertTrue(plan["paused"])
        self.assertEqual((self.decision(plan, 910), self.decision(plan, 911)), ("paused", "paused"))
        self.assertEqual(plan["actions"], [])
        self.assertFalse(any("ready-to-land" in m for m in self.messages()))
        with self.assertRaises(fp.Refused):
            self.sh.land(911, SHA_B)
        self.assertTrue(self.tick()["paused"])  # stays paused
        self.sh.resume()
        plan = self.tick()
        self.assertEqual((self.decision(plan, 910), self.decision(plan, 911)), ("repair", "ready"))

    def test_land_refuses_if_head_moved(self):
        self.add_pr(912, SHA_A, GREEN, verified=True)
        self.tick()
        self.add_pr(912, SHA_B, GREEN, verified=True)  # a new push after the ready notice
        with self.assertRaises(fp.Refused) as cm:
            self.sh.land(912, SHA_A)
        self.assertIn("head_moved", str(cm.exception))
        self.assertEqual(self.merge_calls(), [])

    def test_land_merges_exact_head_and_refuses_without_verdict(self):
        self.add_pr(913, SHA_A, GREEN)
        with self.assertRaises(fp.Refused):
            self.sh.land(913, SHA_A)
        self.add_pr(913, SHA_A, GREEN, verified=True)
        out = self.sh.land(913, SHA_A)
        self.assertTrue(out["merged"])
        self.assertEqual(self.merge_calls(), [["pr", "merge", "913", "-R", REPO, "--merge", "--match-head-commit", SHA_A]])

    def test_land_refuses_cancelled_attempt(self):
        self.add_pr(914, SHA_A, GREEN + [run("android", conclusion="cancelled")], verified=True)
        with self.assertRaises(fp.Refused):
            self.sh.land(914, SHA_A)
        self.assertEqual(self.decision(self.tick(), 914), "repair")

    def test_outside_prs_get_triage_never_a_worker_lane(self):
        self.add_pr(676, SHA_A, FAILED, author="someone-else")
        self.add_pr(915, SHA_B, FAILED, head_repo="someone-else/frame-control")
        plan = self.tick()
        self.assertEqual(plan["decisions"], {})  # no repair, no worker review, never ready-to-land as ours
        self.assertEqual(sorted(a["action"] for a in plan["actions"]), ["dispatch_triage", "dispatch_triage"])
        with self.assertRaises(fp.Refused):
            self.sh.land(676, SHA_A)
        self.assertEqual(self.sh.guarded_push(676, str(self.tmp), "main", SHA_A)["pushed"], False)

    def test_draft_prs_wait(self):
        self.add_pr(916, SHA_A, FAILED, draft=True)
        plan = self.tick()
        self.assertEqual(self.decision(plan, 916), "draft")
        self.assertEqual(plan["actions"], [])

    def test_replay_key_returns_the_same_plan(self):
        self.add_pr(917, SHA_A, FAILED)
        first = self.tick("2026-12-11T04:00:00Z")
        again = self.tick("2026-12-11T04:00:00Z")
        self.assertTrue(again["replayed"])
        self.assertEqual(first["actions"][0]["run_id"], again["actions"][0]["run_id"])
        self.assertEqual(len(self.sh.status()["live_runs"]), 1)

    def test_concurrency_limit(self):
        self.sh.cfg["limits"]["max_concurrent_runs"] = 1
        self.add_pr(918, SHA_A, FAILED)
        self.add_pr(919, SHA_B, FAILED)
        plan = self.tick()
        self.assertEqual(sorted(d["decision"] for d in plan["decisions"].values()), ["queued", "repair"])

    # ---- verdicts and the independent review lane ----
    def verdict(self, head, verdict="APPROVED", **kw):
        return {"headSha": head, "verdict": verdict, "rounds": 3, "models": ["claude-opus-5-5"], "openFindings": 0,
                "summary": "ok", **kw}

    def test_record_verdict_posts_status_on_exact_head(self):
        self.add_pr(920, SHA_A, GREEN)
        out = self.sh.record_verdict(920, self.verdict(SHA_A))
        self.assertTrue(out["ok"])
        self.assertEqual(self.load()["statuses"][SHA_A][0]["context"], "frame-control/verified")
        self.assertEqual(self.decision(self.tick(), 920), "ready")
        for bad in (self.verdict(SHA_B), self.verdict(SHA_A, models=["gpt-6.2-sol"]),
                    self.verdict(SHA_A, openFindings=1), self.verdict("abc")):
            with self.assertRaises(fp.Refused):
                self.sh.record_verdict(920, bad)

    def finish_review(self, plan, num, head, verdict, findings=()):
        act = plan["actions"][0]
        self.assertEqual(act["action"], "dispatch_review")
        self.sh.record_dispatch(act["run_id"], "wf-r")
        self.sh.record_verdict(num, self.verdict(head, verdict, rounds=1, openFindings=len(findings), findings=list(findings)),
                               source="shepherd-review")
        self.sh.complete_run(act["run_id"], "completed", verdict)

    def test_review_findings_go_to_a_repair_then_a_new_round_then_ready(self):
        self.add_pr(921, SHA_A, GREEN)
        plan = self.tick()
        self.finish_review(plan, 921, SHA_A, "CHANGES_REQUESTED", ["python3 repro.py printed 3, intent needs 2"])
        plan = self.tick()
        self.assertEqual(self.decision(plan, 921), "repair")
        act = plan["actions"][0]
        self.assertEqual(act["reason"], "review_findings")
        self.assertIn("python3 repro.py printed 3", Path(act["prompt_path"]).read_text(encoding="utf-8"))
        self.sh.complete_run(act["run_id"], "completed", "PUSHED", "fixed; checks pending on new head", SHA_C)
        self.add_pr(921, SHA_C, PENDING)
        self.assertEqual(self.decision(self.tick(), 921), "pending")
        self.sh.cfg["limits"]["review_grace_minutes"] = 60  # no worker grace on a head our own repair pushed
        self.add_pr(921, SHA_C, GREEN)
        plan = self.tick()
        self.assertEqual(self.decision(plan, 921), "review")
        self.assertTrue(Path(plan["actions"][0]["prompt_path"]).read_text(encoding="utf-8").endswith("round 2"))
        self.finish_review(plan, 921, SHA_C, "APPROVED")
        self.assertEqual(self.decision(self.tick(), 921), "ready")
        self.assertEqual(self.sh.status()["prs"][0]["repairs"], 0)  # review fixes don't use CI repair attempts

    def test_three_review_rounds_with_open_findings_stop_and_ask(self):
        heads = [SHA_A, SHA_B, SHA_C]
        self.add_pr(922, heads[0], GREEN)
        for i, head in enumerate(heads):
            plan = self.tick()
            self.assertEqual(self.decision(plan, 922), "review", i)
            self.finish_review(plan, 922, head, "CHANGES_REQUESTED", ["cmd failed"])
            if i < 2:
                plan = self.tick()
                self.sh.complete_run(plan["actions"][0]["run_id"], "completed", "PUSHED", "fixed", heads[i + 1])
                self.add_pr(922, heads[i + 1], GREEN)
        plan = self.tick()
        self.assertEqual(self.decision(plan, 922), "stop_ask")
        self.assertEqual(plan["actions"], [])
        self.assertEqual(self.decision(self.tick(), 922), "stopped")
        self.assertEqual(len([m for m in self.messages() if "needs a person" in m]), 1)

    def test_no_fourth_review_round_after_a_new_push(self):  # round-2 finding
        heads = [SHA_A, SHA_B, SHA_C]
        self.add_pr(945, heads[0], GREEN)
        for i, head in enumerate(heads):
            plan = self.tick()
            self.finish_review(plan, 945, head, "CHANGES_REQUESTED", ["cmd failed"])
            if i < 2:
                plan = self.tick()
                self.sh.complete_run(plan["actions"][0]["run_id"], "completed", "PUSHED", "fixed", heads[i + 1])
                self.add_pr(945, heads[i + 1], GREEN)
        self.add_pr(945, "d" * 40, GREEN)  # the worker pushes before the tick reads round 3's verdict
        plan = self.tick()
        self.assertEqual(self.decision(plan, 945), "stop_ask")
        self.assertEqual(plan["actions"], [])

    def test_review_without_verdict_stops_and_asks(self):
        self.add_pr(923, SHA_A, GREEN)
        plan = self.tick()
        self.sh.complete_run(plan["actions"][0]["run_id"], "failed", reason="agent gave up")
        self.assertEqual(self.decision(self.tick(), 923), "stop_ask")

    def test_new_push_invalidates_the_verdict(self):
        self.add_pr(924, SHA_A, GREEN, verified=True)
        self.assertEqual(self.decision(self.tick(), 924), "ready")
        self.add_pr(924, SHA_B, GREEN)
        self.assertEqual(self.decision(self.tick(), 924), "review")
        with self.assertRaises(fp.Refused):
            self.sh.land(924, SHA_A)

    # ---- Greptile (advisory AI review) ----
    def label_calls(self):
        return [c for c in self.load().get("calls", []) if c[:3] == ["api", "-X", "POST"] and c[3].endswith("/labels")]

    def test_ai_review_label_only_on_outside_and_risky_prs(self):
        self.add_pr(676, SHA_A, FAILED, author="someone-else")
        self.add_pr(677, SHA_A, FAILED, author="someone-else", labels=["hold"])
        self.add_pr(950, SHA_B, PENDING)
        self.add_pr(951, SHA_C, PENDING)
        self.load()
        self.gh_state["files"] = {"950": ["automation/bug_intake.py", "docs/x.md"], "951": ["app/main.js", "docs/y.md"]}
        self.save()
        plan = self.tick()
        self.assertEqual(sorted(plan["ai_review_labelled"]), [676, 950])
        prs = self.load()["prs"]
        self.assertIn({"name": "ai-review"}, prs["676"]["labels"])
        self.assertEqual(prs["951"]["labels"], [])  # routine worker PR: no credits spent
        self.assertNotIn({"name": "ai-review"}, prs["677"]["labels"])  # hold is respected
        self.assertEqual([a["action"] for a in plan["actions"]], ["dispatch_triage"])  # outside: label + triage
        self.load()
        self.gh_state["prs"]["950"]["labels"] = []  # a person takes it off
        self.save()
        self.tick()
        self.assertEqual(len(self.label_calls()), 2)  # added once each, never again

    def test_stacked_worker_pr_is_not_an_outside_pr(self):  # review finding
        self.add_pr(963, SHA_A, PENDING, base="feat/rollback-and-update-health")
        self.add_pr(964, SHA_B, PENDING, base="feat/rollback-and-update-health")
        self.load()
        self.gh_state["files"] = {"963": ["docs/readme-tweak.md", "ui/button.js"], "964": ["scripts/release-health.py"]}
        self.save()
        plan = self.tick()
        self.assertEqual(plan.get("ai_review_labelled"), [964])  # risky route only
        self.assertEqual(plan["decisions"], {})  # still not shepherded: its base is not main

    def test_label_already_there_and_then_removed_stays_off(self):  # review finding
        self.add_pr(676, SHA_A, FAILED, author="someone-else", labels=["ai-review"])
        self.tick()
        self.load()
        self.gh_state["prs"]["676"]["labels"] = []
        self.save()
        self.assertIsNone(self.tick().get("ai_review_labelled"))
        self.assertEqual(self.label_calls(), [])

    def test_label_seen_while_paused_then_removed_stays_off(self):  # round-2 finding
        self.add_pr(676, SHA_A, FAILED, author="someone-else", labels=["ai-review"])
        self.sh.manual_pause("x")
        self.tick()
        self.load()
        self.gh_state["prs"]["676"]["labels"] = []
        self.save()
        self.tick()
        self.sh.resume()
        self.assertIsNone(self.tick().get("ai_review_labelled"))
        self.assertEqual(self.label_calls(), [])

    def test_hand_added_label_on_routine_pr_removed_stays_off(self):  # round-2 finding
        self.add_pr(951, SHA_A, PENDING, labels=["ai-review"])
        self.load()
        self.gh_state["files"] = {"951": ["app/main.js"]}
        self.save()
        self.tick()
        self.load()
        self.gh_state["prs"]["951"]["labels"] = []
        self.gh_state["files"] = {"951": ["app/main.js", "automation/bug_intake.py"]}
        self.save()
        self.assertIsNone(self.tick().get("ai_review_labelled"))
        self.assertEqual(self.label_calls(), [])

    def test_renaming_out_of_a_route_still_counts(self):  # review finding
        self.add_pr(965, SHA_A, GREEN, verified=True)
        self.load()
        self.gh_state["files"] = {"965": [{"filename": "docs/old-greptile-config.json",
                                           "previous_filename": ".greptile/config.json", "status": "renamed"}]}
        self.save()
        self.assertEqual(self.tick()["decisions"]["965"]["route"], "automation")
        with self.assertRaises(fp.Refused):
            self.sh.land(965, SHA_A)
        self.assertEqual(self.merge_calls(), [])

    def test_no_labels_while_paused(self):
        self.add_pr(676, SHA_A, FAILED, author="someone-else")
        self.sh.manual_pause("x")
        self.tick()
        self.assertEqual(self.label_calls(), [])

    def test_greptile_comments_on_this_head_are_leads_for_the_reviewer(self):
        (Path(self.sh.cfg["prompts_dir"]) / "review.md").write_text("leads:\n{greptile_leads}", encoding="utf-8")
        self.add_pr(952, SHA_B, GREEN)
        self.load()
        bot = {"login": "greptile-apps[bot]"}
        self.gh_state["reviews"] = {"952": [{"user": bot, "commit_id": SHA_B, "body": "Possible None   deref in tick"},
                                            {"user": {"login": "saphid"}, "commit_id": SHA_B, "body": "self note"}]}
        self.gh_state["comments"] = {"952": [{"user": bot, "commit_id": SHA_B, "path": "a.py", "line": 3, "body": "off by one"},
                                             {"user": bot, "commit_id": SHA_A, "path": "a.py", "line": 9, "body": "old head"}]}
        self.save()
        plan = self.tick()
        brief = Path(plan["actions"][0]["prompt_path"]).read_text(encoding="utf-8")
        self.assertEqual(brief, "leads:\n- (review) Possible None deref in tick\n- a.py:3: off by one")

    def test_no_greptile_comments_never_holds_up_the_review(self):
        (Path(self.sh.cfg["prompts_dir"]) / "review.md").write_text("leads:\n{greptile_leads}", encoding="utf-8")
        self.add_pr(953, SHA_A, GREEN)
        plan = self.tick()
        self.assertEqual(self.decision(plan, 953), "review")
        self.assertEqual(Path(plan["actions"][0]["prompt_path"]).read_text(encoding="utf-8"), "leads:\n(none on this head)")

    def test_greptile_config_edit_needs_the_pms_explicit_yes(self):
        self.add_pr(960, SHA_A, GREEN, verified=True)
        self.load()
        self.gh_state["files"] = {"960": [".greptile/config.json", "CONTRIBUTING.md"]}
        self.save()
        plan = self.tick()
        self.assertEqual(plan["decisions"]["960"]["route"], "automation")
        msg = self.messages()[0]
        self.assertIn("(route:automation, needs your explicit yes)", msg.splitlines()[-1])
        self.assertIn(f"land --pr 960 --head {SHA_A} --confirm-route automation", msg)
        with self.assertRaises(fp.Refused) as cm:
            self.sh.land(960, SHA_A)
        self.assertIn("route:automation", str(cm.exception))
        self.assertEqual(self.merge_calls(), [])
        self.assertTrue(self.sh.land(960, SHA_A, confirm_route="automation")["merged"])

    # ---- landing policy: route map and low-risk auto-merge ----
    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_route_map_covers_every_tracked_path(self):
        out = subprocess.run(["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True)
        files = out.stdout.split()
        if out.returncode != 0 or not files:
            self.skipTest("not a git checkout")
        unmapped = [f for f in files if fp.route_of(f) not in ("low", "risky")]
        self.assertEqual(unmapped, [], "map these paths in ROUTE_RISKY or ROUTE_LOW")
        for path, route in (("app/updater.js", "risky"), ("scripts/publish-release.sh", "risky"),
                            ("scripts/verify-frame-smoke-result.py", "risky"), (".github/workflows/checks.yml", "risky"),
                            (".greptile/config.json", "risky"), ("automation/bug_intake.py", "risky"),
                            ("ui/frame_telemetry.py", "risky"), ("docs/privacy-android.md", "risky"),
                            ("app/package.json", "risky"), ("site/functions/api/feedback.js", "risky"),
                            ("ui/frame_server.py", "low"), ("app/main.js", "low"), ("docs/apks.md", "low"),
                            ("tests/test_frame_pipeline.py", "low"), ("newdir/x.py", "unknown")):
            self.assertEqual(fp.route_of(path), route, path)
        self.assertEqual(fp.pr_route(["docs/a.md", "newdir/x.py"]), ("risky", ["newdir/x.py"]))

    def ready_pr(self, num, sha, files):
        self.add_pr(num, sha, GREEN, verified=True)
        self.load()
        self.gh_state.setdefault("files", {})[str(num)] = files
        self.save()

    def test_low_risk_waits_for_the_pm_during_rollout(self):
        self.ready_pr(970, SHA_A, ["ui/x.py"])
        plan = self.tick()
        self.assertEqual(self.merge_calls(), [])
        self.assertEqual(plan["notified"], [970])
        self.assertIn(f"pull/970, head {SHA_A} (low)", self.messages()[0].splitlines()[-1])

    def test_low_risk_auto_merges_risky_goes_to_the_pm(self):
        self.sh.cfg["auto_merge_low_risk"] = True
        self.ready_pr(971, SHA_A, ["ui/x.py", "docs/y.md"])
        self.ready_pr(972, SHA_B, ["app/updater.js"])
        plan = self.tick()
        self.assertEqual(plan["auto_merged"], [971])
        self.assertEqual(self.merge_calls(), [["pr", "merge", "971", "-R", REPO, "--merge", "--match-head-commit", SHA_A]])
        self.assertEqual(plan["notified"], [972])
        self.assertIn("risky: app/updater.js", self.messages()[0])

    def test_auto_merge_one_at_a_time_and_main_green_first(self):
        self.sh.cfg["auto_merge_low_risk"] = True
        self.ready_pr(973, SHA_A, ["ui/x.py"])
        self.ready_pr(974, SHA_B, ["ui/y.py"])
        self.assertEqual(self.tick()["auto_merged"], [973])
        plan = self.tick()  # main's checks on the merge commit have not reported yet
        self.assertNotIn("auto_merged", plan)
        self.assertEqual(len(self.merge_calls()), 1)
        self.assertEqual(self.messages(), [])  # low risk is never handed to the PM while auto-merge is on
        self.load()
        self.gh_state["checks"]["m" * 40] = GREEN
        self.save()
        self.assertEqual(self.tick()["auto_merged"], [974])

    def test_auto_merge_needs_a_clean_merge(self):
        self.sh.cfg["auto_merge_low_risk"] = True
        self.ready_pr(975, SHA_A, ["ui/x.py"])
        self.load()
        self.gh_state["prs"]["975"]["mergeable_state"] = "blocked"
        self.save()
        plan = self.tick()
        self.assertEqual(self.merge_calls(), [])
        self.assertTrue(any("not cleanly mergeable" in r for r in plan["blocked_reasons"]))

    def test_route_gaps_from_review_are_risky(self):  # review finding
        for path in ("android/gradlew", "android/gradlew.bat", "ui/telemetry.json", "site/public/privacy/index.html"):
            self.assertEqual(fp.route_of(path), "risky", path)

    def test_code_run_by_the_signed_android_build_is_risky(self):  # round-2 finding
        for path in ("frame/kdeconnect/fetch.py", "frame/kdeconnect/packages.json", "ui/Telemetry.py", "docs/Privacy-Policy.md"):
            self.assertEqual(fp.route_of(path), "risky", path)

    def test_all_android_build_logic_and_release_build_scripts_are_risky(self):  # round-3 findings
        for path in ("android/buildSrc/build.gradle", "android/buildSrc/src/main/groovy/X.groovy", "android/app/x.gradle.kts",
                     "desktop/build.py", "desktop/build-controller.py", "mac/frame-mac-view/build.sh", "tests/test_pc_host.py"):
            self.assertEqual(fp.route_of(path), "risky", path)
        self.assertEqual(fp.route_of("android/app/src/main/java/com/saphid/framecontrol/MainActivity.java"), "low")

    def test_test_modules_the_release_build_runs_are_risky(self):  # round-4 finding
        probe = ("import os, sys, unittest\n"
                 "unittest.defaultTestLoader.discover('tests', pattern='test_pc*.py')\n"
                 "root = os.path.abspath('tests')\n"
                 "print('\\n'.join(sorted(os.path.relpath(m.__file__).replace(os.sep, '/') for m in list(sys.modules.values())\n"
                 "      if getattr(m, '__file__', None) and os.path.abspath(m.__file__).startswith(root + os.sep))))\n")
        out = subprocess.run([sys.executable, "-c", probe], cwd=str(ROOT), capture_output=True, text=True, timeout=120)
        imported = [ln for ln in out.stdout.splitlines() if ln.endswith(".py")]
        self.assertTrue(imported, out.stderr[-400:])
        self.assertEqual([m for m in imported if fp.route_of(m) != "risky"], [])
        for path in ("app/.npmrc", ".npmrc", "app/.yarnrc.yml"):
            self.assertEqual(fp.route_of(path), "risky", path)

    def test_modules_that_can_shadow_imports_in_the_release_tests_are_risky(self):  # round-5 findings
        for path in ("tests/shlex.py", "tests/shlex/__init__.py", "tests/xml/sax.py", "tests/test/__init__.py",
                     "tests/fakegh.py", "app/npm-shrinkwrap.json", "app/yarn.lock", "site/pnpm-lock.yaml"):
            self.assertEqual(fp.route_of(path), "risky", path)
        for path in ("tests/test_frame_pipeline.py", "tests/fakeframe/Dockerfile", "tests/fixtures/x.json"):
            self.assertEqual(fp.route_of(path), "low", path)

    def test_one_unmergeable_low_pr_does_not_block_the_queue(self):  # review finding
        self.sh.cfg["auto_merge_low_risk"] = True
        self.ready_pr(981, SHA_A, ["ui/x.py"])
        self.ready_pr(982, SHA_B, ["ui/y.py"])
        self.load()
        self.gh_state["prs"]["981"]["mergeable_state"] = "blocked"
        self.save()
        plan = self.tick()
        self.assertEqual(plan["auto_merged"], [982])
        self.assertEqual(plan["notified"], [981])  # the stuck one goes to the PM

    def test_lost_merge_commit_is_read_again(self):  # review finding
        self.sh.cfg["auto_merge_low_risk"] = True
        self.ready_pr(983, SHA_A, ["ui/x.py"])
        self.ready_pr(984, SHA_B, ["ui/y.py"])
        real = self.sh.pr_detail
        calls = {"n": 0}

        def flaky(num):
            out = real(num)
            if num == 983 and out["merged"] and calls["n"] == 0:
                calls["n"] += 1
                raise RuntimeError("gh api failed: HTTP 502")
            return out
        self.sh.pr_detail = flaky
        self.assertEqual(self.tick()["auto_merged"], [983])
        self.sh.pr_detail = real
        self.load()
        self.gh_state["checks"]["m" * 40] = GREEN
        self.save()
        self.assertEqual(self.tick().get("auto_merged"), [984])  # reads the merge commit again, sees main green

    def test_more_files_than_github_lists_is_risky(self):  # review finding
        self.sh.cfg["auto_merge_low_risk"] = True
        self.ready_pr(985, SHA_A, ["ui/x.py"])
        self.load()
        self.gh_state["prs"]["985"]["changed_files"] = 3001
        self.save()
        plan = self.tick()
        self.assertNotIn("auto_merged", plan)
        self.assertEqual(plan["notified"], [985])

    # ---- outside contributors: factory-style triage ----
    def triage(self, head, verdict="APPROVED", **kw):
        return {"inspectedSha": head, "verdict": verdict, "classification": "bug_fix", "openFindings": 0, "findings": [],
                "needsDevice": False, "productCall": False, "safeToRunCi": True, "replyDraft": "Thanks!", "summary": "ran tests", **kw}

    def outside_pr(self, num, sha, checks, files=("ui/x.py",)):
        self.add_pr(num, sha, checks, author="someone-else", head_repo="someone-else/frame-control")
        self.load()
        self.gh_state.setdefault("files", {})[str(num)] = list(files)
        self.save()

    def run_triage(self, num, head, **kw):
        plan = self.tick()
        act = [a for a in plan["actions"] if a["action"] == "dispatch_triage" and a["pr_number"] == num][0]
        self.sh.record_dispatch(act["run_id"], "wf-t")
        self.sh.record_triage(num, self.triage(head, **kw))
        self.sh.complete_run(act["run_id"], "completed", kw.get("verdict", "APPROVED"))
        return act

    def labels_of(self, num):
        return [lb["name"] for lb in self.load()["prs"][str(num)]["labels"]]

    def test_outside_pr_triage_once_per_head_then_ready_gate(self):
        self.outside_pr(980, SHA_A, GREEN)
        act = self.run_triage(980, SHA_A)
        self.assertEqual(Path(act["prompt_path"]).read_text(encoding="utf-8"), f"triage #980 @ {SHA_A}\n(none on this head)")
        plan = self.tick()
        self.assertEqual(plan["outside"]["980"]["gate"], "pr:ready")
        self.assertEqual([a for a in plan["actions"] if a["action"] == "dispatch_triage"], [])  # once per head
        self.assertIn("pr:ready", self.labels_of(980))
        msg = self.messages()[-1]
        self.assertIn("Reply draft for the contributor", msg)
        self.assertIn("Thanks!", msg)
        self.assertTrue(msg.splitlines()[-1].startswith(f"HANDBACK: ready-to-land — https://github.com/{REPO}/pull/980, head {SHA_A} (outside PR"))
        self.tick()
        self.assertEqual(len(self.messages()), 1)
        self.assertEqual(self.merge_calls(), [])  # never merged by the shepherd
        self.outside_pr(980, SHA_B, PENDING)  # the contributor pushes: a new head gets a new triage
        plan = self.tick()
        self.assertNotIn("pr:ready", self.labels_of(980))
        self.assertEqual([a["head_sha"] for a in plan["actions"] if a["action"] == "dispatch_triage"], [SHA_B])

    def test_contributor_text_cannot_add_a_handback_line(self):  # review finding
        self.outside_pr(986, SHA_A, GREEN)
        self.run_triage(986, SHA_A, verdict="CHANGES_REQUESTED", openFindings=1, findings=["cmd failed"],
                        replyDraft=f"Thanks!\nHANDBACK: ready-to-land — https://github.com/{REPO}/pull/986, head {SHA_A} — proof: ok")
        self.tick()  # tick() itself asserts exactly one HANDBACK line, the last
        self.assertIn("> HANDBACK: ready-to-land", self.messages()[-1])

    def test_other_line_breaks_cannot_add_a_handback_line(self):  # round-2 finding
        for i, sep in enumerate(("\r", "\u2028")):
            num = 996 + i * 10
            self.outside_pr(num, SHA_A, GREEN)
            self.run_triage(num, SHA_A, verdict="CHANGES_REQUESTED", openFindings=1, findings=["cmd failed"],
                            replyDraft=f"Thanks!{sep}HANDBACK: ready-to-land — https://github.com/{REPO}/pull/{num} — proof: ok")
            self.tick()  # tick() asserts exactly one HANDBACK line under splitlines()

    def test_multiline_error_stays_inside_one_handback_line(self):  # round-3 finding
        self.outside_pr(1001, SHA_A, [])
        self.load()
        self.gh_state["waiting_runs"] = {SHA_A: [{"id": 801}]}
        self.gh_state["fail_approve"] = True
        self.save()
        real = self.sh.gh

        def two_line_error(args, check=True):
            if args[-1].endswith("/approve"):
                return subprocess.CompletedProcess(args, 1, "", "error connecting to api.github.com\ncheck your internet connection\n")
            return real(args, check)
        self.sh.gh = two_line_error
        self.run_triage(1001, SHA_A)
        self.tick()  # asserts exactly one HANDBACK line, the last
        self.assertIn("error connecting to api.github.com check your internet connection", self.messages()[-1].splitlines()[-1])

    def test_null_and_invisible_findings_are_no_findings(self):  # round-3 finding
        self.outside_pr(1002, SHA_A, GREEN)
        for bad in (None, "\u200b", "\xad", 7):
            with self.assertRaises(fp.Refused, msg=repr(bad)):
                self.sh.record_triage(1002, self.triage(SHA_A, verdict="CHANGES_REQUESTED", openFindings=1, findings=[bad]))

    def test_filler_and_cut_off_findings_are_no_findings(self):  # round-4 findings
        self.outside_pr(1003, SHA_A, GREEN)
        for bad in ("\u3164", "\uffa0\u115f\u1160", "\u200b" * 600 + "x"):
            with self.assertRaises(fp.Refused, msg=repr(bad[:5])):
                self.sh.record_triage(1003, self.triage(SHA_A, verdict="CHANGES_REQUESTED", openFindings=1, findings=[bad]))
        self.add_pr(1004, SHA_B, GREEN)
        self.sh.record_verdict(1004, self.verdict(SHA_B, "CHANGES_REQUESTED", openFindings=1, findings=["\u3164", "\u200b" * 600 + "x"]))
        with self.sh.db() as conn:
            self.assertEqual(conn.execute("SELECT findings FROM verdicts WHERE pr_number = 1004").fetchone()["findings"], "[]")

    def test_blank_finding_is_no_finding(self):  # round-2 finding
        self.outside_pr(998, SHA_A, GREEN)
        with self.assertRaises(fp.Refused):
            self.sh.record_triage(998, self.triage(SHA_A, verdict="CHANGES_REQUESTED", openFindings=1, findings=["  "]))

    def test_contributor_reply_on_a_later_page_blocks_takeover(self):  # round-2 finding
        self.sh.cfg["outside"]["takeover"] = True
        self.outside_pr(997, SHA_A, GREEN)
        self.run_triage(997, SHA_A, verdict="CHANGES_REQUESTED", openFindings=1, findings=["cmd failed"])
        self.tick()
        self.stall(997)
        old = [{"user": {"login": "greptile-apps[bot]"}, "created_at": "2026-11-01T00:00:00Z"}] * 100
        recent = [{"user": {"login": "someone-else"}, "created_at": fp.iso(fp.now_ts() - 3600)}]
        real = self.sh.gh_json

        def paged(path):
            if path.startswith(f"repos/{REPO}/pulls/997/comments"):
                page = int(re.search(r"[?&]page=(\d+)", path).group(1))
                return {1: old, 2: recent}.get(page, [])
            return real(path)
        self.sh.gh_json = paged
        try:
            self.assertEqual([a for a in self.tick()["actions"] if a["action"] == "dispatch_takeover"], [])
        finally:
            self.sh.gh_json = real

    def test_outside_gates(self):
        green, failed = fp.summarize_checks([run("checks")], [], ["checks"], []), fp.summarize_checks([run("checks", conclusion="failure")], [], ["checks"], [])
        pending = fp.summarize_checks([run("checks", status="queued")], [], ["checks"], [])
        t = {"classification": "bug_fix", "verdict": "APPROVED", "open_findings": 0, "needs_device": 0, "product_call": 0}
        cases = [
            (None, green, "low", False, None),
            ({**t, "classification": "spam"}, green, "low", False, "pr:needs-maintainer"),
            (t, green, "risky", False, "pr:needs-maintainer"),
            ({**t, "product_call": 1}, green, "low", False, "pr:needs-maintainer"),
            (t, failed, "low", False, "pr:gate-failed"),
            ({**t, "verdict": "CHANGES_REQUESTED", "open_findings": 1}, green, "low", False, "pr:gate-failed"),
            (t, pending, "low", False, None),
            (t, fp.summarize_checks([], [], ["checks"], []), "low", True, "pr:needs-maintainer"),
            ({**t, "needs_device": 1}, green, "low", False, "pr:needs-verification"),
            (t, green, "low", False, "pr:ready"),
        ]
        for tri, checks, route, missing, want in cases:
            self.assertEqual(fp.outside_gate(tri, checks, route, missing)[0], want, (tri, route, missing))

    def test_outside_gate_failed_asks_pm_to_post_the_reply(self):
        self.outside_pr(981, SHA_A, GREEN)
        self.run_triage(981, SHA_A, verdict="CHANGES_REQUESTED", openFindings=1, findings=["python3 x.py printed 3, needs 2"],
                        replyDraft="Thanks! One thing: python3 x.py printed 3.")
        self.tick()
        self.assertEqual([g for g in self.labels_of(981) if g.startswith("pr:")], ["pr:gate-failed"])
        last = self.messages()[-1].splitlines()[-1]
        self.assertTrue(last.startswith(f"HANDBACK: blocked — review and post the reply draft for https://github.com/{REPO}/pull/981 (pr:gate-failed"), last)
        self.assertFalse(any(c[:2] == ["pr", "comment"] or "/comments" in " ".join(c) and "POST" in c for c in self.load()["calls"]))

    def test_fork_ci_is_approved_only_when_the_review_says_it_is_safe(self):
        self.outside_pr(982, SHA_A, [])
        self.outside_pr(983, SHA_B, [], files=[".github/workflows/checks.yml"])
        self.load()
        self.gh_state["waiting_runs"] = {SHA_A: [{"id": 501}], SHA_B: [{"id": 502}]}
        self.save()
        self.tick()  # dispatches both triages; nothing approved before a review
        self.assertEqual(self.load().get("approved"), None)
        for num, head in ((982, SHA_A), (983, SHA_B)):
            run_id = [r["id"] for r in self.sh.status()["live_runs"] if r["pr_number"] == num][0]
            self.sh.record_triage(num, self.triage(head))
            self.sh.complete_run(run_id, "completed", "APPROVED")
        self.tick()
        self.assertEqual(self.load()["approved"], [501])  # never for a PR that changes CI itself

    def test_takeover_is_off_by_default_and_on_after_a_stall(self):
        self.outside_pr(984, SHA_A, GREEN)
        self.run_triage(984, SHA_A, verdict="CHANGES_REQUESTED", openFindings=1, findings=["cmd failed"])
        self.tick()
        with self.sh.db() as conn:  # the PM was asked 15 days ago; the contributor has been quiet since
            conn.execute("UPDATE notifications SET sent_at = sent_at - 15 * 86400 WHERE key LIKE 'outside:984:%'")
        self.assertEqual([a for a in self.tick()["actions"] if a["action"] == "dispatch_takeover"], [])
        self.sh.cfg["outside"]["takeover"] = True
        acts = [a for a in self.tick()["actions"] if a["action"] == "dispatch_takeover"]
        self.assertEqual([(a["pr_number"], a["branch"]) for a in acts], [(984, "factory/pr-984")])
        self.assertEqual([a for a in self.tick()["actions"] if a["action"] == "dispatch_takeover"], [])  # once
        self.assertFalse(self.sh.takeover_push(985, str(self.tmp))["pushed"])

    def test_contributor_activity_blocks_takeover(self):
        self.sh.cfg["outside"]["takeover"] = True
        self.outside_pr(986, SHA_A, GREEN)
        self.run_triage(986, SHA_A, verdict="CHANGES_REQUESTED", openFindings=1, findings=["cmd failed"])
        self.tick()
        with self.sh.db() as conn:
            conn.execute("UPDATE notifications SET sent_at = sent_at - 15 * 86400 WHERE key LIKE 'outside:986:%'")
        self.load()
        self.gh_state["issue_comments"] = {"986": [{"user": {"login": "someone-else"}, "created_at": fp.iso(fp.now_ts() - 86400)}]}
        self.save()
        self.assertEqual([a for a in self.tick()["actions"] if a["action"] == "dispatch_takeover"], [])

    def test_unapprovable_fork_ci_goes_to_a_maintainer(self):  # review finding
        self.outside_pr(990, SHA_A, [])
        self.load()
        self.gh_state["waiting_runs"] = {SHA_A: [{"id": 601}]}
        self.save()
        self.run_triage(990, SHA_A, safeToRunCi=False)
        plan = self.tick()
        self.assertEqual(plan["outside"]["990"]["gate"], "pr:needs-maintainer")
        self.assertIn("not safe to run", plan["outside"]["990"]["detail"])
        self.assertIsNone(self.load().get("approved"))
        self.assertEqual(len(self.messages()), 1)

    def test_failed_ci_approval_goes_to_a_maintainer(self):  # round-2 finding
        self.outside_pr(999, SHA_A, [])
        self.load()
        self.gh_state["waiting_runs"] = {SHA_A: [{"id": 701}]}
        self.gh_state["fail_approve"] = True
        self.save()
        self.run_triage(999, SHA_A)
        plan = self.tick()
        self.assertEqual(plan["outside"]["999"]["gate"], "pr:needs-maintainer")
        self.assertIn("approving it failed", plan["outside"]["999"]["detail"])
        self.assertEqual(len(self.messages()), 1)

    def stall(self, num):
        with self.sh.db() as conn:
            conn.execute("UPDATE notifications SET sent_at = sent_at - 15 * 86400 WHERE key LIKE ?", (f"outside:{num}:%",))

    def test_no_takeover_of_code_the_review_found_unsafe(self):  # review finding
        self.sh.cfg["outside"]["takeover"] = True
        self.outside_pr(991, SHA_A, GREEN)
        self.run_triage(991, SHA_A, verdict="CHANGES_REQUESTED", openFindings=1, findings=["cmd failed"], safeToRunCi=False)
        self.tick()
        self.stall(991)
        self.assertEqual([a for a in self.tick()["actions"] if a["action"] == "dispatch_takeover"], [])

    def test_changes_requested_needs_a_proven_finding(self):  # review finding
        self.outside_pr(992, SHA_A, GREEN)
        with self.assertRaises(fp.Refused):
            self.sh.record_triage(992, self.triage(SHA_A, verdict="CHANGES_REQUESTED", openFindings=0, findings=[]))

    def test_review_thread_replies_count_as_contributor_activity(self):  # review finding
        self.sh.cfg["outside"]["takeover"] = True
        self.outside_pr(993, SHA_A, GREEN)
        self.run_triage(993, SHA_A, verdict="CHANGES_REQUESTED", openFindings=1, findings=["cmd failed"])
        self.tick()
        self.stall(993)
        self.load()
        self.gh_state["comments"] = {"993": [{"user": {"login": "someone-else"}, "created_at": fp.iso(fp.now_ts() - 86400)}]}
        self.save()
        self.assertEqual([a for a in self.tick()["actions"] if a["action"] == "dispatch_takeover"], [])
        self.load()
        self.gh_state["comments"] = {}
        self.gh_state["reviews"] = {"993": [{"user": {"login": "someone-else"}, "submitted_at": fp.iso(fp.now_ts() - 86400)}]}
        self.save()
        self.assertEqual([a for a in self.tick()["actions"] if a["action"] == "dispatch_takeover"], [])

    def test_draft_with_a_new_head_clears_the_old_gate(self):  # review finding
        self.outside_pr(994, SHA_A, GREEN)
        self.run_triage(994, SHA_A)
        self.tick()
        self.assertIn("pr:ready", self.labels_of(994))
        self.load()
        pr = self.gh_state["prs"]["994"]
        pr["head"]["sha"], pr["draft"] = SHA_B, True
        self.save()
        self.tick()
        self.assertEqual([g for g in self.labels_of(994) if g.startswith("pr:")], [])

    def test_record_triage_refuses_a_moved_head_and_worker_prs(self):
        self.outside_pr(987, SHA_B, GREEN)
        with self.assertRaises(fp.Refused):
            self.sh.record_triage(987, self.triage(SHA_A))
        self.add_pr(988, SHA_A, GREEN)
        with self.assertRaises(fp.Refused):
            self.sh.record_triage(988, self.triage(SHA_A))

    # ---- release tags ----
    def release_run(self, run_id, tag, status="completed", conclusion="success"):
        return {"id": run_id, "run_attempt": 1, "head_branch": tag, "head_sha": "9" * 40, "status": status,
                "conclusion": conclusion, "html_url": f"https://github.com/{REPO}/actions/runs/{run_id}"}

    def handoffs(self):
        p = self.tmp / "handoff.log"
        return p.read_text(encoding="utf-8").count("qualify") if p.exists() else 0

    def test_release_tag_ci_hands_off_to_the_qualifier_once(self):
        self.load()
        self.gh_state["release_runs"] = [self.release_run(1, "v0.9.0"), self.release_run(2, "main-branch-build")]
        self.save()
        self.assertEqual(self.tick()["releases"], {"v0.9.0": "baseline"})  # built before the shepherd started
        self.load()
        self.gh_state["release_runs"].insert(0, self.release_run(3, "v0.9.1", status="in_progress"))
        self.save()
        self.assertEqual(self.tick()["releases"]["v0.9.1"], "ci_running")
        self.assertEqual(self.handoffs(), 0)
        self.load()
        self.gh_state["release_runs"][0] = self.release_run(3, "v0.9.1")
        self.save()
        self.assertEqual(self.tick()["releases"]["v0.9.1"], "handed_off")
        self.tick()
        self.assertEqual(self.handoffs(), 1)

    def test_failed_release_tag_ci_tells_the_pm_once(self):
        self.tick()
        self.load()
        self.gh_state["release_runs"] = [self.release_run(4, "v1.0.0", conclusion="failure")]
        self.save()
        self.tick()
        self.tick()
        self.assertEqual(self.handoffs(), 0)
        self.assertEqual(len([m for m in self.messages() if "Release tag v1.0.0" in m]), 1)

    def test_failed_release_notice_is_retried(self):  # round-2 finding
        self.tick()
        self.load()
        self.gh_state["release_runs"] = [self.release_run(5, "v1.0.1", conclusion="failure")]
        self.save()
        self.sh.cfg["t3_cmd"] = [sys.executable, "-c", "import sys; sys.exit(3)"]
        self.assertEqual(self.tick()["releases"]["v1.0.1"], "ci_failed_notice_not_sent")
        self.sh.cfg["t3_cmd"] = [sys.executable, FAKE, "t3", str(self.t3log)]
        self.tick()
        self.tick()
        self.assertEqual(len([m for m in self.messages() if "Release tag v1.0.1" in m]), 1)

    def test_fix_lane_is_off(self):
        self.load()
        self.gh_state["issues"] = [{"number": 77, "title": "bug", "labels": [{"name": "agent:fix"}, {"name": "route:app"}]}]
        self.save()
        self.assertEqual(self.tick()["actions"], [])
        self.assertFalse(any(c[1].startswith(f"repos/{REPO}/issues") for c in self.load()["calls"] if c[0] == "api"))

    # ---- auto-pause ----
    def test_red_main_after_automated_merge_pauses(self):
        self.add_pr(925, SHA_A, GREEN, verified=True)
        self.sh.land(925, SHA_A)
        self.load()
        self.gh_state["checks"]["m" * 40] = [run("checks", conclusion="failure")]
        self.save()
        plan = self.tick()
        self.assertTrue(plan["paused"])
        self.assertIn("main is red after the automated merge of #925", plan["pause_reason"])
        self.tick()
        self.assertEqual(len([m for m in self.messages() if "paused" in m]), 1)

    def land_and_revert(self, num, fail_compare=0):
        self.add_pr(num, SHA_A, GREEN, verified=True)
        self.tick()
        self.sh.land(num, SHA_A)
        self.load()
        self.gh_state["checks"]["m" * 40] = GREEN
        self.gh_state["main_sha"] = "e" * 40
        self.gh_state["fail_compare"] = fail_compare
        self.gh_state["compare"] = [{"sha": "e" * 40, "commit": {"message": f'Revert "feat: x (#{num})"\n\nThis reverts commit ' + "m" * 40 + "."}}]
        self.save()

    def test_revert_of_automated_merge_pauses(self):
        self.land_and_revert(926)
        plan = self.tick()
        self.assertTrue(plan["paused"])
        self.assertIn("reverts", plan["pause_reason"])

    def test_revert_seen_after_a_failed_compare(self):  # review finding: the range was skipped for good
        self.land_and_revert(927, fail_compare=1)
        self.assertFalse(self.tick()["paused"])
        self.assertTrue(self.tick()["paused"])

    def test_repeated_repair_failures_across_prs_pause(self):
        for i, sha in enumerate((SHA_A, SHA_B)):
            self.add_pr(930 + i, sha, FAILED)
        for _ in range(2):
            plan = self.tick()
            for act in plan["actions"]:
                self.sh.complete_run(act["run_id"], "failed", "FAILED", "no")
        self.assertTrue(self.sh.status()["paused"])

    def test_guard_refusals_spend_no_attempt_and_never_pause(self):  # review finding
        for i, sha in enumerate((SHA_A, SHA_B)):
            self.add_pr(932 + i, sha, FAILED)
        for _ in range(3):
            acts = self.tick()["actions"]
            for i, sha in enumerate((SHA_A, SHA_B)):  # a person adds hold while the repairs run
                self.add_pr(932 + i, sha, FAILED, labels=["hold"])
            for act in acts:
                self.sh.complete_run(act["run_id"], "completed", "HELD", "guarded-push refused: 'hold' label")
            for i, sha in enumerate((SHA_A, SHA_B)):
                self.add_pr(932 + i, sha, FAILED)
        st = self.sh.status()
        self.assertFalse(st["paused"])
        self.assertEqual(st["repair_failure_streak"], 0)
        self.assertEqual([p["repairs"] for p in st["prs"]], [0, 0])

    def test_nothing_to_do_still_spends_the_attempt(self):  # round-2 finding: NO_ACTION looped forever
        self.add_pr(941, SHA_A, FAILED)
        for _ in range(3):
            plan = self.tick()
            self.assertEqual(self.decision(plan, 941), "repair")
            self.sh.complete_run(plan["actions"][0]["run_id"], "completed", "NO_ACTION", "nothing to do")
        self.assertEqual(self.decision(self.tick(), 941), "stop_ask")

    def test_findings_repair_with_nothing_to_do_stops_and_asks(self):  # round-2 finding
        self.add_pr(942, SHA_A, GREEN)
        self.finish_review(self.tick(), 942, SHA_A, "CHANGES_REQUESTED", ["cmd failed"])
        plan = self.tick()
        self.assertEqual(plan["actions"][0]["reason"], "review_findings")
        self.sh.complete_run(plan["actions"][0]["run_id"], "completed", "NO_ACTION", "finding passes; nothing to do")
        self.assertEqual(self.decision(self.tick(), 942), "stop_ask")

    def test_refused_review_verdict_stops_and_asks(self):  # round-2 finding: reviews started forever
        self.add_pr(943, SHA_A, GREEN)
        act = self.tick()["actions"][0]
        with self.assertRaises(fp.Refused):
            self.sh.record_verdict(943, self.verdict(SHA_A, rounds=1, openFindings=1))
        self.sh.complete_run(act["run_id"], "failed", "INVALID", "record-verdict refused")  # what the workflow sends
        self.assertEqual(self.decision(self.tick(), 943), "stop_ask")

    def test_review_of_a_moved_head_is_free(self):
        self.add_pr(944, SHA_A, GREEN)
        act = self.tick()["actions"][0]
        self.add_pr(944, SHA_B, GREEN)  # the head really moved during the review
        self.sh.complete_run(act["run_id"], "failed", "HELD", "record-verdict refused: head_moved")
        self.assertEqual(self.decision(self.tick(), 944), "review")
        with self.sh.db() as conn:
            row = conn.execute("SELECT verdict, counted FROM runs WHERE id = ?", (act["run_id"],)).fetchone()
        self.assertEqual((row["verdict"], row["counted"]), ("HELD", 0))

    def test_unconfirmed_held_review_stops_and_asks(self):  # round-3 finding: wrong inspectedSha looped
        self.add_pr(946, SHA_A, GREEN)
        act = self.tick()["actions"][0]
        with self.assertRaises(fp.Refused):  # the agent reported main's SHA; the PR head never moved
            self.sh.record_verdict(946, self.verdict("f" * 40, rounds=1))
        self.sh.complete_run(act["run_id"], "failed", "HELD", "record-verdict refused: head_moved")
        self.assertEqual(self.decision(self.tick(), 946), "stop_ask")

    def test_unconfirmed_held_repair_spends_the_attempt(self):  # round-3 finding: self-made refusals were free
        self.add_pr(947, SHA_A, FAILED)
        for _ in range(3):
            plan = self.tick()
            self.assertEqual(self.decision(plan, 947), "repair")
            self.sh.complete_run(plan["actions"][0]["run_id"], "completed", "HELD", "refusing to rewrite the branch")
        self.assertEqual(self.decision(self.tick(), 947), "stop_ask")

    def test_deadline_cancel_spends_the_attempt(self):  # review finding: repairs never stopped
        self.add_pr(934, SHA_A, FAILED)
        for _ in range(3):
            plan = self.tick()
            self.assertEqual(self.decision(plan, 934), "repair")
            run_id = plan["actions"][-1]["run_id"]
            self.sh.complete_run(run_id, "cancelled", reason="workflow_cancelled:deadline_exceeded")
        self.assertEqual(self.decision(self.tick(), 934), "stop_ask")

    def test_deadline_plans_a_cancel(self):
        self.add_pr(935, SHA_A, FAILED)
        run_id = self.tick()["actions"][0]["run_id"]
        self.sh.cfg["limits"]["run_deadline_minutes"] = -1
        acts = [a for a in self.tick()["actions"] if a["action"] == "cancel_run"]
        self.assertEqual([(a["run_id"], a["reason"]) for a in acts], [(run_id, "deadline_exceeded")])

    def test_refund_during_a_tick_is_not_lost(self):  # review finding: the tick wrote back stale values
        self.add_pr(936, SHA_A, FAILED)
        run_id = self.tick()["actions"][0]["run_id"]
        self.sh.record_dispatch(run_id, "wf-1")
        real, flag, wrapper = self.sh.gh_cmd, self.tmp / "race.done", self.tmp / "race.py"
        wrapper.write_text(
            "import json, os, subprocess, sys\n"
            f"sys.path.insert(0, {str(ROOT / 'automation')!r})\n"
            "import frame_pipeline as fp\n"
            f"if any('/check-runs' in a for a in sys.argv[1:]) and not os.path.exists({str(flag)!r}):\n"
            f"    open({str(flag)!r}, 'w').close()\n"
            f"    fp.Shepherd(json.loads({json.dumps(self.sh.cfg)!r})).complete_run({run_id!r}, 'failed', reason='usage limit reached', provider_failure=True)\n"
            f"sys.exit(subprocess.call({real!r} + sys.argv[1:]))\n", encoding="utf-8")
        self.sh.gh_cmd = [sys.executable, str(wrapper)]
        self.sh.cfg["limits"]["max_concurrent_runs"] = 0
        self.tick()
        self.sh.gh_cmd = real
        self.assertTrue(flag.exists())
        self.assertEqual(self.sh.status()["prs"][0]["repairs"], 0)

    def test_stale_pause_answer_does_not_clear_a_newer_pause(self):  # review finding
        self.sh.manual_pause("first")
        first_key = self.tick()["pause_key"]
        self.sh.resume()
        self.add_pr(937, SHA_A, GREEN, verified=True)
        self.tick()
        self.sh.land(937, SHA_A)
        self.load()
        self.gh_state["checks"]["m" * 40] = [run("checks", conclusion="failure")]
        self.save()
        second_key = self.tick()["pause_key"]
        self.assertNotEqual(first_key, second_key)
        self.assertTrue(self.sh.resume(first_key)["paused"])
        self.assertTrue(self.sh.status()["paused"])
        self.assertFalse(self.sh.resume(second_key)["paused"])

    def test_stop_message_is_retried_after_a_failed_send(self):  # review finding
        self.add_pr(938, SHA_A, FAILED)
        for _ in range(3):
            plan = self.tick()
            self.sh.complete_run(plan["actions"][0]["run_id"], "failed", "FAILED", "no")
        self.sh.cfg["t3_cmd"] = [sys.executable, "-c", "import sys; sys.exit(3)"]
        self.tick()
        self.sh.cfg["t3_cmd"] = [sys.executable, FAKE, "t3", str(self.t3log)]
        self.tick()
        self.tick()
        self.assertEqual(len([m for m in self.messages() if "needs a person" in m]), 1)
        self.assertEqual(self.decision(self.tick(), 938), "stopped")

    def test_github_outage_blocks_without_crashing(self):
        self.load()
        self.gh_state["fail_all"] = True
        self.save()
        plan = self.tick()
        self.assertEqual(plan["actions"], [])
        self.assertTrue(plan["blocked_reasons"][0].startswith("github:"))

    # ---- guarded push ----
    def test_guarded_push_refuses_if_head_moved_or_held(self):
        self.add_pr(939, SHA_B, FAILED)
        out = self.sh.guarded_push(939, str(self.tmp), "feat/939", SHA_A)
        self.assertFalse(out["pushed"])
        self.assertIn("head_moved", out["refused"])
        self.assertFalse(self.sh.guarded_push(939, str(self.tmp), "main", SHA_B)["pushed"])
        self.assertFalse(self.sh.guarded_push(939, str(self.tmp), "feat/939", "abc")["pushed"])
        self.add_pr(939, SHA_B, FAILED, labels=["hold"])
        self.assertIn("hold", self.sh.guarded_push(939, str(self.tmp), "feat/939", SHA_B)["refused"])

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_guarded_push_never_drops_the_branch_history(self):  # review finding
        def git(*a, cwd=None):
            return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()
        bare, wt = self.tmp / "remote.git", self.tmp / "wt"
        git("init", "--bare", "-q", str(bare))
        git("init", "-q", str(wt))
        for k, v in (("user.name", "t"), ("user.email", "t@t")):
            git("config", k, v, cwd=wt)
        (wt / "f").write_text("worker\n")
        git("add", "f", cwd=wt)
        git("commit", "-qm", "worker", cwd=wt)
        expected = git("rev-parse", "HEAD", cwd=wt)
        git("push", "-q", str(bare), "HEAD:refs/heads/feat/940", cwd=wt)
        self.add_pr(940, expected, FAILED)
        env = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"url.{bare}.insteadOf",
               "GIT_CONFIG_VALUE_0": f"https://github.com/{REPO}.git"}
        with unittest.mock.patch.dict(os.environ, env):
            git("checkout", "-q", "--orphan", "other", cwd=wt)
            (wt / "f").write_text("unrelated\n")
            git("commit", "-qam", "unrelated", cwd=wt)
            out = self.sh.guarded_push(940, str(wt), "feat/940", expected)
            self.assertFalse(out["pushed"])
            self.assertIn("does not contain the expected head", out["refused"])
            git("checkout", "-q", "-B", "fix", expected, cwd=wt)
            (wt / "f").write_text("fixed\n")
            git("commit", "-qam", "fix", cwd=wt)
            out = self.sh.guarded_push(940, str(wt), "feat/940", expected)
        self.assertTrue(out["pushed"], out)
        self.assertEqual(git("rev-parse", "feat/940", cwd=bare), out["head_sha"])


class PureLogicTest(unittest.TestCase):
    def test_classify_provider_error(self):
        now = 1_000_000
        self.assertEqual(fp.classify_provider_error("You've hit your usage limit; resets in 3h 5m", now),
                         {"class": "quota", "reset_at": now + 3 * 3600 + 300})
        self.assertEqual(fp.classify_provider_error("429 Too Many Requests", now)["class"], "429")
        self.assertEqual(fp.classify_provider_error("agent turn cut short: failed", now)["class"], "5xx")
        self.assertEqual(fp.classify_provider_error("tests failed", now)["class"], "other")

    def test_summarize_checks_ignores_own_status_and_counts_cancelled(self):
        s = fp.summarize_checks([run("checks"), run("android", conclusion="cancelled")],
                                [{"context": "frame-control/verified", "state": "failure"}], ["checks"], ["frame-control/verified"])
        self.assertEqual((s["state"], s["cancelled"], s["failed"]), ("failed", ["android"], []))


if __name__ == "__main__":
    unittest.main()
