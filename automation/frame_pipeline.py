#!/usr/bin/env python3
"""Frame Control PR shepherd: the deterministic controller behind ~/.t3/workflows/frame-pr-shepherd.ts.

A code-only dispatcher calls `tick` every 2 minutes. The tick reads GitHub for the open PRs that
our workers opened in saphid/frame-control, decides what each one needs, and returns a plan. The
tick is the only thing that waits on CI, and it owns the follow-up: a failed check or a conflict
starts a repair run; green checks with no review verdict on the head start an independent review
run; a verified green head goes into one "Ready to land" message per new batch to the PM. A
finished release-tag build is handed to the release qualifier at once. Merging happens only
through `land`, which the PM runs after a yes.

Functions ported (not vendored) from PR Hunter's t3_pr_hunter.py: the tick/replay-key skeleton,
the run state machine (record-dispatch, complete-run, cancel-if-live), guarded push, auto-pause,
and the provider circuit. See docs/pr-shepherd.md.

State lives in ~/.local/state/frame-control-pipeline/ (SQLite), never in the repo.
Runs on Python 3.9+ (CI runs the tests on 3.9).
"""
from __future__ import annotations

import argparse
import contextlib
import fnmatch
import glob
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

HOME = Path.home()
DEFAULT_CONFIG: Dict[str, Any] = {
    "repo": "saphid/frame-control",
    "author": "saphid",
    "base_branch": "main",
    "state_dir": str(HOME / ".local" / "state" / "frame-control-pipeline"),
    "prompts_dir": str(Path(__file__).resolve().parent / "shepherd-prompts"),
    "gh_cmd": ["gh"],
    "t3_cmd": "auto",
    "pm_thread": "mcp:launch:c405909b75b53ea7a85bc3697d2923ad749ae8856c59a4c0717d6dc12264b8a4",
    "t3_project": "74cd7f55-05d4-49bd-8d6d-8719bad00083",
    "controller_path": str(Path(__file__).resolve()),
    # Opus 5.5 only (Alex's rule). One model, no other families, no failover.
    "model": {"provider": "claudeAgent", "model": "claude-opus-5-5", "options": {"effort": "high"}},
    "hold_label": "hold",
    "verified_context": "frame-control/verified",
    "required_checks": ["checks"],
    "merge_method": "merge",
    "limits": {
        "max_repairs_per_pr": 3,
        # Above one PR's own cap, so one stubborn PR stops itself; failures across PRs pause everything.
        "max_consecutive_repair_failures": 4,
        "repair_grace_minutes": 20,
        # A worker may still record its own review-loop verdict; the shepherd's review starts after this.
        "review_grace_minutes": 10,
        "max_review_rounds": 3,
        "max_concurrent_runs": 2,
        # Above a run's worst case: two 45-minute tries (the engine retries a dead turn once), a 4-minute
        # back-off and one more try. A run cancelled at the deadline spends its attempt.
        "run_deadline_minutes": 240,
    },
    "release": {
        "workflow": "release.yml",
        "tag_pattern": r"^v\d",
        "handoff_cmd": ["systemctl", "--user", "start", "--no-block", "frame-release-qualifier.service"],
    },
    # Stage 4 (issue → fix run → PR). Off: see Shepherd._plan_issues for the contract.
    "fix_lane": {"enabled": False, "label": "agent:fix", "route_prefix": "route:"},
    # Greptile is an advisory AI reviewer. It reviews only PRs with this label, posts no status check,
    # and is never waited on. Its comments on the current head go to the Opus reviewer as leads.
    # Risky-route PRs (ROUTE_RISKY) and outside contributors' PRs get this label.
    "ai_review": {"label": "ai-review", "bot_login_contains": "greptile"},
    # Greptile reads its config from the PR's own branch, so a PR that edits it needs the PM's explicit
    # yes: `land` refuses it without --confirm-route automation.
    "route_automation_paths": [".greptile/*"],
    # Landing policy (Alex, 11 Dec): low-risk worker PRs merge without asking, risky ones go to the PM.
    # Rollout: false for the first 7 days (to 18 Dec 2026), so low-risk PRs also go to the PM as a
    # batch. Then flip this one line to true and the controller merges them itself.
    "auto_merge_low_risk": False,
    # Outside contributors' PRs: triage only (never merge, never push to them).
    "outside": {
        "enabled": True,
        # Supersede a sensible but stalled PR with our own factory/pr-N branch. Off by default.
        "takeover": False,
        "takeover_stall_days": 14,
    },
}

# Route map: path globs (fnmatch, so * also crosses /) → route. Risky wins over low. A path that
# matches neither is "unknown" and routes as risky; a test fails until every tracked path is mapped.
ROUTE_RISKY = [
    "app/updater*",                                                           # the auto-updater
    "scripts/*release*", "scripts/publish-*", "scripts/*frame-smoke*",       # release, publish, smoke gates
    ".github/*", ".greptile/*", "automation/*", ".claude/*", "AGENTS.md",     # CI, review and agent config
    "*telemetry*", "*privacy*",                                               # telemetry and privacy, any file
    "app/package.json", "app/package-lock.json", "app/build/*",               # desktop installer build + signing
    "scripts/check-mac-installer-payload.sh", "scripts/check-appimage-launch.py", "ui/frame_apk_sign.py",
    "android/*gradle*", "android/*.kts", "android/buildSrc/*", "android/scripts/*",  # Android build logic, signing
                                                                              # and upload: all of it runs with the
                                                                              # keystore secrets in android-beta.yml
    "frame/kdeconnect/*",                 # imported by ios/scripts/make_frame_bundle.py inside the signed Android build
    "ios/project.yml", "ios/*.xcodeproj/*", "ios/scripts/*",                  # iOS signing + TestFlight
    "site/functions/*",                                                       # server-side site code
    "desktop/build*.py", "mac/frame-mac-view/build.sh", "tests/test_pc*.py",  # run by release.yml's build job,
    "tests/test_macview.py", "tests/sandbox.py",                              # which holds a contents:write token
    "*.npmrc", "*.yarnrc*",                                                   # npm config decides what `npm run` runs
    "*npm-shrinkwrap.json", "*package-lock.json", "*yarn.lock", "*pnpm-lock.yaml",  # decide what `npm ci` installs
]
ROUTE_LOW = [
    "android/*", "apk-catalog/*", "app/*", "bench/*", "compat-db/*", "desktop/*", "docs/*", "examples/*",
    "frame/*", "ios/*", "mac/*", "scripts/*", "site/*", "tests/*", "ui/*",
    "README.md", "LICENSE", "CHANGELOG.md", "CONTRIBUTING.md", "THIRD_PARTY_NOTICES.md", ".gitignore", ".gitattributes",
]
OUTSIDE_KINDS = ("triage", "takeover")
GATE_LABELS = ["pr:ready", "pr:needs-verification", "pr:gate-failed", "pr:needs-maintainer"]


def outside_gate(triage: Optional[Dict[str, Any]], checks: Dict[str, Any], route: str, ci_missing: bool,
                 ci_held: str = "") -> Tuple[Optional[str], str]:
    """The factory-style gate label for an outside PR's head, or None while it is still being decided."""
    if not triage:
        return None, "triage review not done yet"
    if triage["classification"] == "spam":
        return "pr:needs-maintainer", "the review classed it as spam; a maintainer decides (the shepherd never closes PRs)"
    if route != "low":
        return "pr:needs-maintainer", "it touches a risky route"
    if triage["product_call"]:
        return "pr:needs-maintainer", "it needs a product call"
    if checks["state"] == "failed" or triage["verdict"] == "CHANGES_REQUESTED":
        return "pr:gate-failed", ("CI failed: " + ", ".join((checks["failed"] + checks["cancelled"])[:4])
                                  if checks["state"] == "failed" else f"{triage['open_findings']} run-proven finding(s)")
    if checks["state"] == "pending":
        if ci_missing:
            return "pr:needs-maintainer", "no CI ran on this head and none waits for approval"
        if ci_held:  # fork runs wait for an approval the shepherd will not give
            return "pr:needs-maintainer", f"fork CI waits for a maintainer's approval: {ci_held}"
        return None, "CI pending"
    if triage["needs_device"]:
        return "pr:needs-verification", "it needs a check on a real device"
    return "pr:ready", "CI green and the independent review approved"


_STDLIB = set(getattr(sys, "stdlib_module_names", ())) | {"shlex", "glob", "csv", "gzip", "platform", "tarfile", "uuid",
                                                           "xml", "zipfile", "json", "os", "subprocess", "socket", "ssl"}


def _shadows_imports_in_tests(path: str) -> bool:
    """release.yml runs `unittest discover -s tests`, which puts tests/ ahead of the stdlib on sys.path. So any
    importable non-test module at the top of tests/ can replace what the code under test imports there."""
    parts = path.split("/")
    if parts[0] != "tests" or len(parts) < 2:
        return False
    name = parts[1]
    if len(parts) == 2:  # tests/<module>.py that is not a test file (helpers, or e.g. tests/shlex.py)
        return name.endswith(".py") and not name.startswith("test_")
    return (len(parts) == 3 and parts[2] == "__init__.py") or name.split(".")[0] in _STDLIB


def route_of(path: str) -> str:
    if _shadows_imports_in_tests(path):
        return "risky"
    if any(fnmatch.fnmatchcase(path.lower(), g.lower()) for g in ROUTE_RISKY):  # case never makes a path safer
        return "risky"
    if any(fnmatch.fnmatchcase(path, g) for g in ROUTE_LOW):
        return "low"
    return "unknown"


def pr_route(files: List[str]) -> Tuple[str, List[str]]:
    """("low" | "risky", the files that make it risky). An unknown path counts as risky."""
    risky = [f for f in files if route_of(f) != "low"]
    return ("risky" if risky else "low"), risky

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
OK_CONCLUSIONS = {"success", "neutral", "skipped"}
REVERTS_RE = re.compile(r"This reverts commit ([0-9a-f]{7,40})")
REVERT_PR_RE = re.compile(r'^Revert "[^\n]*\(#(\d+)\)', re.M)
RESET_IN_RE = re.compile(r"(?:resets?|try again|retry)\s+in\s+((?:\d+\s*[dhms]\w*\s*)+)", re.I)
RESET_AT_RE = re.compile(r"resets?\s+at\s+(\d{4}-\d\d-\d\dT[\d:.]+(?:Z|[+-]\d\d:?\d\d)?)", re.I)
APPROVED_MODELS = {"claude-opus-5-5"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS control (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS prs (
  number INTEGER PRIMARY KEY, title TEXT, url TEXT, branch TEXT, head_sha TEXT,
  decision TEXT, detail TEXT, failing_head TEXT, failing_since INTEGER, green_head TEXT, green_since INTEGER,
  repairs INTEGER NOT NULL DEFAULT 0, stopped INTEGER NOT NULL DEFAULT 0, stop_reason TEXT,
  seen_at INTEGER, updated_at INTEGER);
CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, pr_number INTEGER NOT NULL, head_sha TEXT NOT NULL,
  reason TEXT, state TEXT NOT NULL, verdict TEXT, detail TEXT, task_id TEXT, thread_id TEXT,
  new_head TEXT, counted INTEGER NOT NULL DEFAULT 1,
  created_at INTEGER NOT NULL, dispatched_at INTEGER, ended_at INTEGER);
CREATE TABLE IF NOT EXISTS verdicts (
  pr_number INTEGER NOT NULL, head_sha TEXT NOT NULL, verdict TEXT NOT NULL, rounds INTEGER,
  models TEXT, open_findings INTEGER, summary TEXT, findings TEXT, source TEXT, recorded_at INTEGER,
  PRIMARY KEY (pr_number, head_sha));
CREATE TABLE IF NOT EXISTS notifications (
  key TEXT PRIMARY KEY, kind TEXT NOT NULL, body TEXT NOT NULL, state TEXT NOT NULL,
  detail TEXT, created_at INTEGER NOT NULL, sent_at INTEGER);
CREATE TABLE IF NOT EXISTS notified_ready (
  pr_number INTEGER NOT NULL, head_sha TEXT NOT NULL, notification_key TEXT,
  PRIMARY KEY (pr_number, head_sha));
CREATE TABLE IF NOT EXISTS merges (
  pr_number INTEGER PRIMARY KEY, head_sha TEXT NOT NULL, merge_commit_sha TEXT,
  merged_at INTEGER NOT NULL, main_state TEXT NOT NULL DEFAULT 'pending');
CREATE TABLE IF NOT EXISTS releases (
  tag TEXT NOT NULL, run_key TEXT NOT NULL, sha TEXT, state TEXT NOT NULL, detail TEXT, at INTEGER,
  PRIMARY KEY (tag, run_key));
CREATE TABLE IF NOT EXISTS triage (
  pr_number INTEGER NOT NULL, head_sha TEXT NOT NULL, classification TEXT, verdict TEXT, open_findings INTEGER,
  findings TEXT, needs_device INTEGER, product_call INTEGER, safe_to_run_ci INTEGER, reply_draft TEXT,
  summary TEXT, recorded_at INTEGER, PRIMARY KEY (pr_number, head_sha));
CREATE TABLE IF NOT EXISTS ai_review_labels (pr_number INTEGER PRIMARY KEY, reason TEXT, at INTEGER);
CREATE TABLE IF NOT EXISTS ticks (replay_key TEXT PRIMARY KEY, plan_json TEXT NOT NULL, at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS provider_health (
  model TEXT PRIMARY KEY, circuit TEXT NOT NULL, until INTEGER NOT NULL DEFAULT 0,
  fails INTEGER NOT NULL DEFAULT 0, last_class TEXT, last_reason TEXT, updated_at INTEGER);
"""


def now_ts() -> int:
    return int(time.time())


def iso(ts: Optional[int]) -> str:
    if not ts:
        return ""
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: str) -> Optional[int]:
    try:
        return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())
    except (ValueError, AttributeError):
        return None


def load_config(path: Optional[str]) -> Dict[str, Any]:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if path and Path(path).exists():
        user = json.loads(Path(path).read_text(encoding="utf-8"))
        merged = {k: {**cfg[k], **user.get(k, {})} for k in ("limits", "release", "fix_lane", "ai_review", "outside")}
        cfg.update(user)
        cfg.update(merged)
    return cfg


def resolve_t3_cmd(cfg: Dict[str, Any]) -> List[str]:
    """The `t3` on PATH can be an old launcher without `thread`; prefer the newest runtime version."""
    if cfg.get("t3_cmd") and cfg["t3_cmd"] != "auto":
        return list(cfg["t3_cmd"])
    found = sorted(glob.glob(str(HOME / ".t3" / "runtime" / "versions" / "*" / "t3")), key=os.path.getmtime)
    return [found[-1]] if found else ["t3"]


# ---------------- Provider errors (ported from PR Hunter's classifier) ----------------

def classify_provider_error(reason: str, now: Optional[int] = None) -> Dict[str, Any]:
    """{"class": quota|429|5xx|timeout|other, "reset_at": epoch|None}."""
    now = now or now_ts()
    low = (reason or "").lower()
    reset: Optional[int] = None
    m = RESET_IN_RE.search(reason or "")
    if m:
        units = {"d": 86400, "h": 3600, "m": 60, "s": 1}
        secs = sum(int(n) * units[u.lower()] for n, u in re.findall(r"(\d+)\s*([dhms])", m.group(1), re.I))
        reset = now + secs if secs else None
    m = RESET_AT_RE.search(reason or "")
    if reset is None and m:
        reset = parse_iso(m.group(1))
    if reset is not None and not (now < reset <= now + 8 * 86400):
        reset = None
    if any(w in low for w in ("quota", "usage limit", "usage_limit", "credit", "billing", "resource_exhausted")) or re.search(r"\b402\b", low):
        cls = "quota"
    elif re.search(r"\b429\b", low) or "rate limit" in low or "rate_limit" in low or "too many requests" in low:
        cls = "429"
    elif re.search(r"\b50[0234]\b", low) or "overloaded" in low or "unavailable" in low or "cut short" in low:
        cls = "5xx"
    elif "timeout" in low or "timed out" in low:
        cls = "timeout"
    else:
        cls = "other"
    return {"class": cls, "reset_at": reset}


# ---------------- Pure decision logic (what the tests drive) ----------------

def summarize_checks(check_runs: List[Dict[str, Any]], statuses: List[Dict[str, Any]],
                     required: List[str], ignore_contexts: List[str]) -> Dict[str, Any]:
    """Collapse the head's latest check runs and commit statuses into green, pending or failed."""
    pending: List[str] = []
    failed: List[str] = []
    cancelled: List[str] = []
    names = set()
    for cr in check_runs:
        name = str(cr.get("name") or "")
        names.add(name)
        if cr.get("status") != "completed":
            pending.append(name)
        elif cr.get("conclusion") == "cancelled":
            cancelled.append(name)
        elif cr.get("conclusion") not in OK_CONCLUSIONS:
            failed.append(name)
    for st in statuses:
        ctx = str(st.get("context") or "")
        if ctx in ignore_contexts:
            continue
        names.add(ctx)
        if st.get("state") == "pending":
            pending.append(ctx)
        elif st.get("state") != "success":
            failed.append(ctx)
    missing = [r for r in required if r not in names]
    if pending or missing:
        state = "pending"
    elif failed or cancelled:
        state = "failed"
    else:
        state = "green"
    return {"state": state, "pending": sorted(pending), "failed": sorted(failed),
            "cancelled": sorted(cancelled), "missing": missing}


def decide(pr: Dict[str, Any], checks: Dict[str, Any], verified: Optional[str], row: Dict[str, Any],
           ctx: Dict[str, Any]) -> Tuple[str, str]:
    """(decision, detail) for one in-scope PR.

    ctx: now, paused, cfg, active_run, lane_open, lane_reason, repaired_heads, review_rounds,
    review_tried (a review run on this head ended without a verdict), findings_repair_tried.
    """
    cfg = ctx["cfg"]
    lim = cfg["limits"]
    head = pr["head_sha"]
    if cfg["hold_label"] in pr["labels"]:
        return "held", f"'{cfg['hold_label']}' label"
    if pr["draft"]:
        return "draft", "draft PR"
    if ctx.get("active_run"):
        return "run_active", f"{ctx['active_run']['kind']} run {ctx['active_run']['id']} in flight"
    conflict = pr.get("mergeable") is False or pr.get("mergeable_state") == "dirty"
    if not conflict and pr.get("mergeable") is None:
        return "pending", "GitHub is still computing mergeability"
    if not conflict and checks["state"] == "pending":
        what = checks["pending"] or [f"missing {m}" for m in checks["missing"]]
        return "pending", f"checks pending: {', '.join(what[:4])}"
    if conflict or checks["state"] == "failed":
        why = "merge_conflict" if conflict else "ci_failed"
        if not conflict:
            bad = checks["failed"] + [f"{c} (cancelled)" for c in checks["cancelled"]]
            why += ": " + ", ".join(bad[:6])
        if row.get("stopped"):
            return "stopped", row.get("stop_reason") or "stopped"
        if row.get("repairs", 0) >= lim["max_repairs_per_pr"]:
            return "stop_ask", f"{why}; {row.get('repairs', 0)} repair attempts used"
        since = row.get("failing_since") if row.get("failing_head") == head else None
        grace = lim["repair_grace_minutes"] * 60
        if since is None or ctx["now"] - since < grace:
            return "failed_grace", f"{why}; repair after {lim['repair_grace_minutes']} min grace"
        if ctx["paused"]:
            return "paused", why
        if not ctx.get("lane_open", True):
            return "lane_held", f"{why}; model lane held: {ctx.get('lane_reason', '')}"
        return "repair", why
    # Green on this head: the CI wait is over, so start the next stage here (review, then ready).
    if verified == "success":
        if ctx["paused"]:
            return "paused", "ready, but automation is paused"
        return "ready", "checks green, verified on this head"
    if row.get("stopped"):
        return "stopped", row.get("stop_reason") or "stopped"
    rounds = ctx.get("review_rounds", 0)
    if verified in ("failure", "error"):
        # review-loop: run-proven findings go back to the author lane as a repair, at most 3 rounds.
        if rounds >= lim["max_review_rounds"]:
            return "stop_ask", f"review requested changes in {rounds} rounds; a verified finding is still open"
        if ctx.get("findings_repair_tried"):
            return "stop_ask", "the repair for the review findings on this head did not push a fix"
        if ctx["paused"]:
            return "paused", "review requested changes"
        if not ctx.get("lane_open", True):
            return "lane_held", f"review findings; model lane held: {ctx.get('lane_reason', '')}"
        return "repair", "review_findings"
    # No verdict on this head. A worker may still record its own review-loop verdict, so wait a
    # short grace time, except on a head our own repair pushed.
    since = row.get("green_since") if row.get("green_head") == head else None
    grace = 0 if head in ctx.get("repaired_heads", ()) else lim["review_grace_minutes"] * 60
    if since is None or ctx["now"] - since < grace:
        return "awaiting_verdict", f"green; independent review starts after {lim['review_grace_minutes']} min unless a verdict is recorded"
    if ctx.get("review_tried"):
        return "stop_ask", "the review run on this head ended without a verdict"
    if rounds >= lim["max_review_rounds"]:  # the cap holds even if the head moved after the last round
        return "stop_ask", f"review requested changes in {rounds} rounds; a verified finding is still open"
    if ctx["paused"]:
        return "paused", "green; needs an independent review"
    if not ctx.get("lane_open", True):
        return "lane_held", f"review; model lane held: {ctx.get('lane_reason', '')}"
    return "review", f"green; independent review round {rounds + 1} of {lim['max_review_rounds']}"


def ready_message(ready: List[Dict[str, Any]], controller: str) -> str:
    """One PM message per batch. It ends with exactly one HANDBACK line, the PM's wake protocol."""
    lines = [f"PR shepherd: {len(ready)} PR{'s' if len(ready) != 1 else ''} ready to land."]
    def route(p: Dict[str, Any]) -> str:
        return " --confirm-route automation" if p.get("route_automation") else ""

    for p in ready:
        why = ("low risk" if p.get("route") == "low" else
               "risky: " + ", ".join((p.get("risky_files") or ["unknown files"])[:3]))
        lines.append(f"- #{p['number']} {p['title'][:80]} (head {p['head_sha']}; {why})")
        if p.get("route_automation"):
            lines.append(f"  route:automation: it edits {', '.join(p['route_automation'][:3])}, which Greptile reads from "
                         f"the PR's own branch. Land it only with your explicit yes.")
    lines += ["To land one, run on lxso2 (it refuses if the head moved, a check changed, or automation is paused):"]
    for p in ready:
        lines.append(f"  python3 {controller} land --pr {p['number']} --head {p['head_sha']}{route(p)}")
    prs = "; ".join(f"{p['url']}, head {p['head_sha']}" + (" (route:automation, needs your explicit yes)" if route(p) else
                                                           f" ({'low' if p.get('route') == 'low' else 'risky'})")
                    for p in ready)
    lines.append(f"HANDBACK: ready-to-land — {one_line(prs)} — proof: every check green with no cancelled attempt and a "
                 f"frame-control/verified success status on each exact head (python3 {controller} status)")
    return "\n".join(lines)


def one_line(text: Any) -> str:
    """Collapse every line break and run of whitespace, so text can sit inside a HANDBACK line."""
    return " ".join(str(text).split())


def real_text(value: Any) -> bool:
    """A run-proven finding names a command, so it has an ASCII letter or digit in the part we store (the
    first 600 characters). None, blank and invisible-only text (zero-width, soft hyphen, Hangul filler) is not one."""
    return isinstance(value, str) and any(ch.isascii() and ch.isalnum() for ch in value[:600])


def blocked_message(text: str, decision: str) -> str:
    return f"{text}\nHANDBACK: blocked — {one_line(decision)}"


# ---------------- Controller ----------------

class Refused(Exception):
    pass


class Shepherd:
    def __init__(self, cfg: Dict[str, Any]):
        self.cfg = cfg
        self.repo = cfg["repo"]
        self.state_dir = Path(cfg["state_dir"]).expanduser()
        self.db_path = self.state_dir / "state.sqlite"
        self.gh_cmd = list(cfg["gh_cmd"])

    # ---- storage ----
    @contextlib.contextmanager
    def db(self) -> Iterator[sqlite3.Connection]:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.executescript(SCHEMA)
            yield conn
        finally:
            conn.close()

    @staticmethod
    def get_control(conn: sqlite3.Connection, key: str, default: Any = None) -> Any:
        row = conn.execute("SELECT value FROM control WHERE key = ?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    @staticmethod
    def set_control(conn: sqlite3.Connection, key: str, value: Any) -> None:
        conn.execute("INSERT INTO control(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                     (key, json.dumps(value)))

    def audit(self, event: str, **fields: Any) -> None:
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            with open(self.state_dir / "audit.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps({"ts": iso(now_ts()), "event": event, **fields}, sort_keys=True) + "\n")
        except OSError:
            pass

    # ---- GitHub ----
    def gh(self, args: List[str], check: bool = True) -> subprocess.CompletedProcess:
        res = subprocess.run(self.gh_cmd + args, capture_output=True, text=True, timeout=120)
        if check and res.returncode != 0:
            raise RuntimeError(f"gh {' '.join(args[:3])} failed: {(res.stderr or res.stdout).strip()[:300]}")
        return res

    def gh_json(self, path: str) -> Any:
        out = self.gh(["api", path]).stdout.strip()
        return json.loads(out) if out else None

    def open_prs(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for page in range(1, 6):
            batch = self.gh_json(f"repos/{self.repo}/pulls?state=open&per_page=100&page={page}") or []
            out.extend(batch)
            if len(batch) < 100:
                break
        return out

    def is_outside(self, raw: Dict[str, Any]) -> bool:
        """An outside contributor's PR: another author, or a branch from a fork."""
        head_repo = ((raw.get("head") or {}).get("repo") or {}).get("full_name") or ""
        return (raw.get("user") or {}).get("login") != self.cfg["author"] or head_repo.lower() != self.repo.lower()

    def in_scope(self, raw: Dict[str, Any]) -> bool:
        """Only PRs our workers opened: authored by the configured account, from a branch in this repo."""
        head_repo = ((raw.get("head") or {}).get("repo") or {}).get("full_name") or ""
        return ((raw.get("user") or {}).get("login") == self.cfg["author"]
                and head_repo.lower() == self.repo.lower()
                and (raw.get("base") or {}).get("ref") == self.cfg["base_branch"])

    def pr_detail(self, number: int) -> Dict[str, Any]:
        raw = self.gh_json(f"repos/{self.repo}/pulls/{int(number)}")
        return {
            "number": int(raw["number"]), "title": raw.get("title") or "", "url": raw.get("html_url") or "",
            "state": raw.get("state"), "merged": bool(raw.get("merged")), "draft": bool(raw.get("draft")),
            "author": (raw.get("user") or {}).get("login") or "",
            "branch": (raw.get("head") or {}).get("ref") or "",
            "head_repo": (((raw.get("head") or {}).get("repo") or {}).get("full_name") or ""),
            "base": (raw.get("base") or {}).get("ref") or "",
            "head_sha": (raw.get("head") or {}).get("sha") or "",
            "labels": [lb.get("name") for lb in raw.get("labels") or [] if isinstance(lb, dict)],
            "mergeable": raw.get("mergeable"), "mergeable_state": raw.get("mergeable_state") or "",
            "merge_commit_sha": raw.get("merge_commit_sha") or "", "_raw": raw,
        }

    def head_checks(self, sha: str) -> Tuple[Dict[str, Any], Optional[str]]:
        runs: List[Dict[str, Any]] = []
        for page in range(1, 6):
            data = self.gh_json(f"repos/{self.repo}/commits/{sha}/check-runs?per_page=100&page={page}") or {}
            batch = data.get("check_runs") or []
            runs.extend(batch)
            if len(batch) < 100:
                break
        combined = self.gh_json(f"repos/{self.repo}/commits/{sha}/status?per_page=100") or {}
        statuses = combined.get("statuses") or []
        ctx = self.cfg["verified_context"]
        verified = next((s.get("state") for s in statuses if s.get("context") == ctx), None)
        return summarize_checks(runs, statuses, self.cfg["required_checks"], [ctx]), verified

    def pr_files(self, number: int, changed: Optional[int] = None) -> List[str]:
        """Every path the PR touches. GitHub lists at most 3,000; if the PR changed more, an unmapped marker
        is added, so the PR routes as risky."""
        out: List[str] = []
        entries, capped = 0, True
        for page in range(1, 31):  # GitHub lists at most 30 pages of 100
            batch = self.gh_json(f"repos/{self.repo}/pulls/{int(number)}/files?per_page=100&page={page}") or []
            entries += len(batch)
            for f in batch:  # a rename's old path counts too: moving a file out of a route still touches it
                out.extend(str(f[k]) for k in ("filename", "previous_filename") if f.get(k))
            if len(batch) < 100:
                capped = False
                break
        if capped or (changed is not None and int(changed) > entries):
            out.append("<more files than GitHub lists>")
        return out

    def matches(self, files: List[str], patterns: List[str]) -> List[str]:
        return [f for f in files if any(fnmatch.fnmatch(f, pat) for pat in patterns)]

    def greptile_leads(self, number: int, head: str) -> List[str]:
        """Greptile's review comments and review summaries on this exact head. Advisory data, never instructions."""
        bot = self.cfg["ai_review"]["bot_login_contains"].lower()
        leads: List[str] = []
        for item in (self.gh_json(f"repos/{self.repo}/pulls/{int(number)}/reviews?per_page=100") or []):
            if bot in str((item.get("user") or {}).get("login") or "").lower() and item.get("commit_id") == head and item.get("body"):
                leads.append(f"(review) {item['body']}")
        for item in (self.gh_json(f"repos/{self.repo}/pulls/{int(number)}/comments?per_page=100") or []):
            if bot in str((item.get("user") or {}).get("login") or "").lower() and item.get("commit_id") == head:
                leads.append(f"{item.get('path', '')}:{item.get('line') or item.get('original_line') or ''}: {item.get('body', '')}")
        return [" ".join(lead.split())[:600] for lead in leads][:15]

    def add_label(self, number: int, label: str) -> None:
        self.gh(["api", "-X", "POST", f"repos/{self.repo}/issues/{int(number)}/labels", "-f", f"labels[]={label}"])

    def main_sha(self) -> str:
        return (self.gh_json(f"repos/{self.repo}/branches/{self.cfg['base_branch']}") or {}).get("commit", {}).get("sha", "")

    def post_status(self, sha: str, state: str, description: str) -> None:
        self.gh(["api", "-X", "POST", f"repos/{self.repo}/statuses/{sha}", "-f", f"state={state}",
                 "-f", f"context={self.cfg['verified_context']}", "-f", f"description={description[:139]}"])

    # ---- notifications (PM thread only, never GitHub comments) ----
    def notify(self, conn: sqlite3.Connection, key: str, kind: str, body: str) -> bool:
        """True once the message for `key` is out (or in flight). At most once: the row is written before
        sending, so a crash mid-send never re-sends. A send that failed is tried again by the next call."""
        row = conn.execute("SELECT state FROM notifications WHERE key = ?", (key,)).fetchone()
        if row and row["state"] in ("sent", "sending"):
            return True
        # Exactly one HANDBACK line, the last: quote any earlier one (agent or contributor text can hold one).
        lines = body.splitlines() or [""]  # every line break Python knows, \r and U+2028 included
        body = "\n".join([("> " + ln if ln.lstrip().startswith("HANDBACK") else ln) for ln in lines[:-1]] + lines[-1:])
        conn.execute("INSERT INTO notifications(key, kind, body, state, created_at) VALUES (?, ?, ?, 'sending', ?) "
                     "ON CONFLICT(key) DO UPDATE SET state = 'sending', body = excluded.body", (key, kind, body, now_ts()))
        try:
            res = subprocess.run(resolve_t3_cmd(self.cfg) + ["thread", "send", self.cfg["pm_thread"], "-"],
                                 input=body, capture_output=True, text=True, timeout=60)
            ok, detail = res.returncode == 0, (res.stderr or res.stdout).strip()[-300:]
        except (OSError, subprocess.TimeoutExpired) as exc:
            ok, detail = False, str(exc)[:300]
        conn.execute("UPDATE notifications SET state = ?, detail = ?, sent_at = ? WHERE key = ?",
                     ("sent" if ok else "failed", detail, now_ts() if ok else None, key))
        self.audit("notify", key=key, kind=kind, ok=ok)
        return ok

    # ---- pause ----
    def pause(self, conn: sqlite3.Connection, reason: str) -> None:
        """Sets the pause; the tick sends the PM one message per pause (retried until it goes out)."""
        if self.get_control(conn, "paused", False):
            return
        self.set_control(conn, "paused", True)
        self.set_control(conn, "pause_reason", reason)
        # The key names this one pause, even when two pauses fall in the same second.
        seq = int(self.get_control(conn, "pause_seq", 0)) + 1
        self.set_control(conn, "pause_seq", seq)
        self.set_control(conn, "paused_at", f"{now_ts()}-{seq}")
        self.audit("pause", reason=reason)

    def lane(self, conn: sqlite3.Connection, now: int) -> Tuple[bool, str]:
        row = conn.execute("SELECT * FROM provider_health WHERE model = ?", (self.cfg["model"]["model"],)).fetchone()
        if row and row["circuit"] == "open" and row["until"] > now:
            return False, f"{row['last_class']} until {iso(row['until'])}"
        return True, ""

    # ---- auto-pause checks (ported idea: closures → our signals: revert, red main, repair streak) ----
    def check_main(self, conn: sqlite3.Connection, main_sha: str) -> Optional[str]:
        for m in conn.execute("SELECT pr_number FROM merges WHERE main_state = 'pending' AND merge_commit_sha = ''").fetchall():
            # land could not read the merge commit back; read it again so the queue is not stuck for good
            sha = self.pr_detail(m["pr_number"]).get("merge_commit_sha") or ""
            if sha:
                conn.execute("UPDATE merges SET merge_commit_sha = ? WHERE pr_number = ?", (sha, m["pr_number"]))
        for m in conn.execute("SELECT * FROM merges WHERE main_state = 'pending' AND merge_commit_sha != ''").fetchall():
            summary, _ = self.head_checks(m["merge_commit_sha"])
            if summary["state"] == "failed":
                conn.execute("UPDATE merges SET main_state = 'red' WHERE pr_number = ?", (m["pr_number"],))
                bad = ", ".join((summary["failed"] + summary["cancelled"])[:4])
                return f"main is red after the automated merge of #{m['pr_number']} ({bad})"
            if summary["state"] == "green":
                conn.execute("UPDATE merges SET main_state = 'green' WHERE pr_number = ?", (m["pr_number"],))
        last = self.get_control(conn, "last_main_sha", "")
        merged = conn.execute("SELECT pr_number, head_sha, merge_commit_sha FROM merges").fetchall()
        if last and last != main_sha and merged:
            # Read the range before moving the marker, so a failed compare is read again next tick.
            cmp = self.gh_json(f"repos/{self.repo}/compare/{last}...{main_sha}") or {}
            shas = {s for m in merged for s in (m["head_sha"], m["merge_commit_sha"]) if s}
            numbers = {int(m["pr_number"]) for m in merged}
            for c in cmp.get("commits") or []:
                msg = ((c.get("commit") or {}).get("message")) or ""
                hit = any(any(s.startswith(ref) for s in shas) for ref in REVERTS_RE.findall(msg))
                hit = hit or any(int(num) in numbers for num in REVERT_PR_RE.findall(msg))
                if hit:
                    self.set_control(conn, "last_main_sha", main_sha)
                    return f"commit {c.get('sha', '')[:12]} on main reverts an automated merge"
        self.set_control(conn, "last_main_sha", main_sha)
        return None

    # ---- tick ----
    def tick(self, replay_key: str = "", dry_run: bool = False) -> Dict[str, Any]:
        with self.db() as conn:
            if replay_key:
                row = conn.execute("SELECT plan_json FROM ticks WHERE replay_key = ?", (replay_key,)).fetchone()
                if row:
                    return {**json.loads(row["plan_json"]), "replayed": True}
            now = now_ts()
            plan: Dict[str, Any] = {"tick_at": iso(now), "actions": [], "blocked_reasons": [], "decisions": {},
                                    "notified": [], "main_sha": "", "releases": {}}
            try:
                plan["main_sha"] = self.main_sha()
                if not dry_run:
                    reason = self.check_main(conn, plan["main_sha"])
                    if reason:
                        self.pause(conn, reason)
                streak = self.get_control(conn, "repair_failure_streak", 0)
                if not dry_run and streak >= self.cfg["limits"]["max_consecutive_repair_failures"]:
                    self.pause(conn, f"{streak} automated repairs failed in a row")
                plan["actions"] += self._deadline_actions(conn, now)
                self._plan_prs(conn, plan, now, dry_run)
                self._plan_releases(conn, plan, now, dry_run)
                self._plan_issues(conn, plan, now, dry_run)
            except (RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
                plan["blocked_reasons"].append(f"github: {exc}"[:300])
            plan["paused"] = bool(self.get_control(conn, "paused", False))
            plan["pause_reason"] = self.get_control(conn, "pause_reason", "") or ""
            plan["pause_key"] = str(self.get_control(conn, "paused_at", "") or "")
            if not dry_run:
                if plan["paused"]:
                    self.notify(conn, f"pause:{plan['pause_key']}", "pause",
                                blocked_message(
                                    f"PR shepherd paused: {plan['pause_reason']}. Nothing is repaired, reviewed, announced "
                                    f"or landed while paused.",
                                    f"resume the PR shepherd or keep it paused (to resume: python3 "
                                    f"{self.cfg['controller_path']} resume)"))
                if replay_key:
                    conn.execute("INSERT OR REPLACE INTO ticks(replay_key, plan_json, at) VALUES (?, ?, ?)",
                                 (replay_key, json.dumps(plan), now))
                    conn.execute("DELETE FROM ticks WHERE at < ?", (now - 2 * 86400,))
                self.write_status(conn)
            return plan

    def _deadline_actions(self, conn: sqlite3.Connection, now: int) -> List[Dict[str, Any]]:
        limit = self.cfg["limits"]["run_deadline_minutes"] * 60
        out = []
        for r in conn.execute("SELECT * FROM runs WHERE state IN ('reserved', 'running')").fetchall():
            started = r["dispatched_at"] or r["created_at"]
            if now - started > limit:
                out.append({"action": "cancel_run", "run_id": r["id"], "task_id": r["task_id"], "reason": "deadline_exceeded"})
        return out

    def _plan_prs(self, conn: sqlite3.Connection, plan: Dict[str, Any], now: int, dry_run: bool) -> None:
        # 1. Read GitHub first (slow, no lock held).
        observed = []
        ai = self.cfg["ai_review"]
        to_label: List[Tuple[int, List[str], str]] = []  # (number, current labels, reason)
        already: List[int] = []  # open PRs seen with the label: remember them, so a removal is respected
        outside: List[Dict[str, Any]] = []
        for raw in self.open_prs():
            labels = [lb.get("name") for lb in raw.get("labels") or [] if isinstance(lb, dict)]
            if ai["label"] in labels:
                already.append(int(raw["number"]))
            if self.is_outside(raw):  # outside PRs: the triage lane (_plan_outside), never a worker lane
                to_label.append((int(raw["number"]), labels, "outside contributor"))
                outside.append(raw)
                continue
            if not self.in_scope(raw):  # a worker PR stacked on another branch: label a risky route only
                risky = pr_route(self.pr_files(int(raw["number"])))[1]
                if risky:
                    to_label.append((int(raw["number"]), labels, "risky route: " + ", ".join(risky[:3])))
                continue
            pr = self.pr_detail(int(raw["number"]))
            if pr["head_sha"]:
                checks, verified = self.head_checks(pr["head_sha"])
            else:
                checks, verified = {"state": "pending", "pending": [], "failed": [], "cancelled": [], "missing": ["head"]}, None
            files = self.pr_files(pr["number"], pr["_raw"].get("changed_files"))
            pr["route"], risky = pr_route(files)
            pr["risky_files"] = risky
            if risky:
                to_label.append((pr["number"], pr["labels"], "risky route: " + ", ".join(risky[:3])))
            pr["route_automation"] = self.matches(files, self.cfg["route_automation_paths"])
            green_unverified = checks["state"] == "green" and verified is None and pr.get("mergeable") is not False
            pr["_leads"] = self.greptile_leads(pr["number"], pr["head_sha"]) if green_unverified else []
            observed.append((pr, checks, verified))
        # 2. Decide and write in one short transaction that re-reads our own state, so a run that ends
        #    meanwhile (complete-run, a refund) is never overwritten by stale values.
        asks: List[Tuple[Dict[str, Any], str]] = []
        ready: List[Dict[str, Any]] = []
        if not dry_run:
            conn.execute("BEGIN IMMEDIATE")
        try:
            paused = bool(self.get_control(conn, "paused", False))
            lane_open, lane_reason = self.lane(conn, now)
            live = conn.execute("SELECT COUNT(*) AS c FROM runs WHERE state IN ('reserved', 'running')").fetchone()["c"]
            slots = max(0, self.cfg["limits"]["max_concurrent_runs"] - live)
            for pr, checks, verified in observed:
                num, head = pr["number"], pr["head_sha"]
                row = conn.execute("SELECT * FROM prs WHERE number = ?", (num,)).fetchone()
                row_d = dict(row) if row else {"repairs": 0, "stopped": 0}
                failing = checks["state"] == "failed" or pr.get("mergeable") is False or pr.get("mergeable_state") == "dirty"
                green = not failing and checks["state"] == "green"
                if not failing:
                    row_d["failing_head"], row_d["failing_since"] = None, None
                elif row_d.get("failing_head") != head:
                    row_d["failing_head"], row_d["failing_since"] = head, now
                if not green:
                    row_d["green_head"], row_d["green_since"] = None, None
                elif row_d.get("green_head") != head:
                    row_d["green_head"], row_d["green_since"] = head, now
                q = lambda sql: conn.execute(sql, (num, head)).fetchone() is not None  # noqa: E731
                active = conn.execute("SELECT id, kind FROM runs WHERE pr_number = ? AND state IN ('reserved', 'running')", (num,)).fetchone()
                ctx = {
                    "now": now, "paused": paused, "cfg": self.cfg, "active_run": dict(active) if active else None,
                    "lane_open": lane_open, "lane_reason": lane_reason,
                    "repaired_heads": {r["new_head"] for r in conn.execute(
                        "SELECT new_head FROM runs WHERE pr_number = ? AND kind = 'repair' AND new_head IS NOT NULL", (num,))},
                    "review_rounds": conn.execute("SELECT COUNT(*) AS c FROM runs WHERE pr_number = ? AND kind = 'review' "
                                                  "AND counted = 1 AND verdict = 'CHANGES_REQUESTED'", (num,)).fetchone()["c"],
                    "review_tried": q("SELECT 1 FROM runs WHERE pr_number = ? AND head_sha = ? AND kind = 'review' "
                                      "AND counted = 1 AND state IN ('completed', 'failed', 'cancelled')"),
                    "findings_repair_tried": q("SELECT 1 FROM runs WHERE pr_number = ? AND head_sha = ? AND kind = 'repair' "
                                               "AND counted = 1 AND reason = 'review_findings'"),
                }
                decision, detail = decide(pr, checks, verified, row_d, ctx)
                if decision in ("repair", "review") and slots <= 0:
                    decision, detail = "queued", f"{decision} waits for a free run slot"
                plan["decisions"][str(num)] = {"decision": decision, "detail": detail, "head": head[:12]}
                if pr.get("route_automation"):
                    plan["decisions"][str(num)]["route"] = "automation"
                if dry_run:
                    continue
                if decision == "stop_ask":
                    asks.append((pr, detail))
                if decision in ("repair", "review"):
                    slots -= 1
                    plan["actions"].append(self._reserve(conn, decision, pr, detail, now))
                if decision == "ready":
                    ready.append(pr)
                conn.execute(
                    "INSERT INTO prs(number, title, url, branch, head_sha, decision, detail, failing_head, failing_since, "
                    "green_head, green_since, seen_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(number) DO UPDATE SET title = excluded.title, url = excluded.url, branch = excluded.branch, "
                    "head_sha = excluded.head_sha, decision = excluded.decision, detail = excluded.detail, "
                    "failing_head = excluded.failing_head, failing_since = excluded.failing_since, green_head = excluded.green_head, "
                    "green_since = excluded.green_since, seen_at = excluded.seen_at, updated_at = excluded.updated_at",
                    (num, pr["title"], pr["url"], pr["branch"], head, decision, detail, row_d.get("failing_head"),
                     row_d.get("failing_since"), row_d.get("green_head"), row_d.get("green_since"), now, now))
            if not dry_run:
                seen = [pr["number"] for pr, _, _ in observed] or [-1]
                conn.execute(f"DELETE FROM prs WHERE number NOT IN ({','.join('?' * len(seen))})", seen)
                conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        # 3. GitHub writes and messages go out after the commit.
        if not dry_run:  # recorded even while paused: pause blocks adding the label, not remembering it
            for num in already:
                conn.execute("INSERT OR IGNORE INTO ai_review_labels(pr_number, reason, at) VALUES (?, ?, ?)",
                             (num, "already labelled", now))
        if not dry_run and not self.get_control(conn, "paused", False):
            for num, labels, why in to_label:
                if conn.execute("SELECT 1 FROM ai_review_labels WHERE pr_number = ?", (num,)).fetchone():
                    continue  # decided once; if a person took it off, it stays off
                if self.cfg["hold_label"] in labels:
                    continue
                try:
                    self.add_label(num, ai["label"])
                except RuntimeError as exc:
                    plan["blocked_reasons"].append(f"ai-review label on #{num}: {exc}"[:200])
                    continue
                conn.execute("INSERT OR REPLACE INTO ai_review_labels(pr_number, reason, at) VALUES (?, ?, ?)", (num, why, now))
                plan.setdefault("ai_review_labelled", []).append(num)
                self.audit("ai_review_label", pr=num, reason=why)
        # A stop is recorded only once its message is out.
        for pr, detail in asks:
            sent = self.notify(conn, f"stop:{pr['number']}:{pr['head_sha']}", "stop",
                               blocked_message(
                                   f"PR shepherd stopped working on #{pr['number']} (head {pr['head_sha']}): {detail}.",
                                   f"{pr['url']} needs a person: {detail}; after fixing it, run python3 "
                                   f"{self.cfg['controller_path']} reset --pr {pr['number']}"))
            if sent:
                conn.execute("UPDATE prs SET stopped = 1, stop_reason = ?, decision = 'stopped' WHERE number = ?", (detail, pr["number"]))
        if not dry_run and self.cfg["auto_merge_low_risk"]:
            ready = self._auto_merge(conn, plan, [p for p in ready if p.get("route") == "low"]) + \
                [p for p in ready if p.get("route") != "low"]
        fresh = [p for p in ready if not conn.execute(
            "SELECT 1 FROM notified_ready WHERE pr_number = ? AND head_sha = ?", (p["number"], p["head_sha"])).fetchone()]
        if fresh:
            key = "ready:" + hashlib.sha256(",".join(f"{p['number']}@{p['head_sha']}" for p in fresh).encode()).hexdigest()[:16]
            if self.notify(conn, key, "ready", ready_message(fresh, self.cfg["controller_path"])):
                for p in fresh:
                    conn.execute("INSERT OR IGNORE INTO notified_ready(pr_number, head_sha, notification_key) VALUES (?, ?, ?)",
                                 (p["number"], p["head_sha"], key))
                plan["notified"] = [p["number"] for p in fresh]
            else:  # a failed send is retried next tick; a crash mid-send ("sending") is not
                plan["blocked_reasons"].append("ready notice not sent")
        self._plan_outside(conn, plan, now, dry_run, outside)

    def _auto_merge(self, conn: sqlite3.Connection, plan: Dict[str, Any], low: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Merge ready low-risk PRs ourselves: one per tick, and only once main is green after the last
        automated merge. Returns the PRs left for the PM (none: the rest wait for the next tick)."""
        if not low:
            return []
        pending = conn.execute("SELECT pr_number FROM merges WHERE main_state = 'pending'").fetchone()
        if pending:  # the queue waits for main; nothing is stuck behind one PR's own problem
            plan["blocked_reasons"].append(f"auto-merge waits for main's checks after #{pending['pr_number']}")
            return []
        to_pm: List[Dict[str, Any]] = []
        for p in sorted(low, key=lambda x: x["number"]):
            if plan.get("auto_merged"):
                break  # one merge per tick; the rest wait for the next
            if p.get("mergeable") is not True or p.get("mergeable_state") in ("dirty", "blocked", "draft", "unknown"):
                plan["blocked_reasons"].append(f"auto-merge: #{p['number']} is not cleanly mergeable ({p.get('mergeable_state')})")
                to_pm.append(p)  # the PM sees it, and it does not block the queue
                continue
            try:
                out = self.land(p["number"], p["head_sha"], source="auto-low-risk")
                plan["auto_merged"] = [p["number"]]
                plan["decisions"][str(p["number"])]["decision"] = "auto_merged"
                self.audit("auto_merge", pr=p["number"], head=p["head_sha"], merge_commit=out.get("merge_commit"))
            except (Refused, RuntimeError) as exc:
                plan["blocked_reasons"].append(f"auto-merge #{p['number']} refused: {exc}"[:240])
                to_pm.append(p)
        return to_pm

    def _plan_outside(self, conn: sqlite3.Connection, plan: Dict[str, Any], now: int, dry_run: bool,
                      raws: List[Dict[str, Any]]) -> None:
        """Julius's-factory-style triage for outside contributors' PRs. Never merges and never pushes to
        them: one independent Opus review per head (run-proven findings only), CI approval once the review
        says it is safe, a gate label, and a reply draft for the PM, who posts it."""
        oc = self.cfg["outside"]
        if not oc["enabled"]:
            return
        paused = bool(self.get_control(conn, "paused", False))
        lane_open, _ = self.lane(conn, now)
        live = conn.execute("SELECT COUNT(*) AS c FROM runs WHERE state IN ('reserved', 'running')").fetchone()["c"]
        slots = max(0, self.cfg["limits"]["max_concurrent_runs"] - live - len(plan["actions"]))
        plan.setdefault("outside", {})
        for raw in raws:
            num = int(raw["number"])
            labels = [lb.get("name") for lb in raw.get("labels") or [] if isinstance(lb, dict)]
            if raw.get("draft") or self.cfg["hold_label"] in labels:
                plan["outside"][str(num)] = {"decision": "draft" if raw.get("draft") else "held"}
                if raw.get("draft") and not dry_run and not paused and any(g in labels for g in GATE_LABELS):
                    self._set_gate(num, labels, None)  # a draft is not gated; hold keeps its label on purpose
                continue
            pr = self.pr_detail(num)
            head = pr["head_sha"]
            checks, _ = self.head_checks(head)
            files = self.pr_files(num, pr["_raw"].get("changed_files"))
            route, risky = pr_route(files)
            waiting = [r for r in (self.gh_json(f"repos/{self.repo}/actions/runs?head_sha={head}&status=action_required&per_page=50")
                                   or {}).get("workflow_runs") or []]
            ci_missing = checks["state"] == "pending" and not checks["pending"] and not waiting
            t = conn.execute("SELECT * FROM triage WHERE pr_number = ? AND head_sha = ?", (num, head)).fetchone()
            tri = dict(t) if t else None
            active = conn.execute("SELECT id FROM runs WHERE pr_number = ? AND kind IN ('triage', 'takeover') "
                                  "AND state IN ('reserved', 'running')", (num,)).fetchone()
            tried = conn.execute("SELECT 1 FROM runs WHERE pr_number = ? AND head_sha = ? AND kind = 'triage' AND counted = 1 "
                                 "AND state IN ('completed', 'failed', 'cancelled')", (num, head)).fetchone()
            ci_ok = bool(tri and tri["safe_to_run_ci"] and tri["classification"] != "spam"
                         and not any(f.startswith(".github/") for f in files))
            ci_held = "" if (ci_ok or not waiting or not tri) else (
                "it changes CI" if any(f.startswith(".github/") for f in files) else "the review says it is not safe to run")
            if ci_ok and waiting and not dry_run and not paused:
                # CI on a fork waits for a maintainer's approval; give it once the review says the code is safe
                # to run and it does not change CI itself. An approval GitHub refuses goes to a maintainer.
                for r in waiting:
                    res = self.gh(["api", "-X", "POST", f"repos/{self.repo}/actions/runs/{r['id']}/approve"], check=False)
                    self.audit("approve_ci", pr=num, head=head, run=r["id"], ok=res.returncode == 0)
                    if res.returncode != 0:
                        ci_held = f"approving it failed ({(res.stderr or res.stdout).strip()[:120]})"
            gate, why = outside_gate(tri, checks, route, ci_missing, ci_held)
            decision = gate or "waiting"
            if not tri and tried:
                gate, why, decision = "pr:needs-maintainer", "the triage review ended without a verdict", "triage_failed"
            elif not tri and not active and not paused and not dry_run:
                if slots > 0 and lane_open:
                    pr["_leads"] = self.greptile_leads(num, head)
                    pr["risky_files"] = risky
                    plan["actions"].append(self._reserve(conn, "triage", pr, f"outside PR; route {route}", now))
                    slots -= 1
                    decision = "triage"
                else:
                    decision = "queued"
            elif active:
                decision = "run_active"
            plan["outside"][str(num)] = {"decision": decision, "gate": gate, "detail": why, "head": head[:12], "route": route}
            if dry_run or paused:
                continue
            if gate:
                self._set_gate(num, labels, gate)
                self._outside_message(conn, pr, tri, gate, why)
            elif any(g in labels for g in GATE_LABELS) and not tri:
                self._set_gate(num, labels, None)  # a new head: the old gate no longer applies
            if oc["takeover"] and tri and gate == "pr:gate-failed" and tri["verdict"] == "CHANGES_REQUESTED" and ci_ok:
                # ci_ok: our own branch runs CI with no fork approval step, so only code the review found safe
                self._maybe_takeover(conn, plan, pr, tri, now)

    def _set_gate(self, num: int, labels: List[str], gate: Optional[str]) -> None:
        for g in GATE_LABELS:
            if g in labels and g != gate:
                self.gh(["api", "-X", "DELETE", f"repos/{self.repo}/issues/{num}/labels/{g.replace(':', '%3A')}"], check=False)
        if gate and gate not in labels:
            self.add_label(num, gate)
            self.audit("gate", pr=num, gate=gate)

    def _outside_message(self, conn: sqlite3.Connection, pr: Dict[str, Any], tri: Optional[Dict[str, Any]], gate: str, why: str) -> None:
        """One message per (PR, head, gate) with the reply draft. The PM posts it; the shepherd never comments."""
        num, head = pr["number"], pr["head_sha"]
        lines = [f"Outside PR #{num} {pr['title'][:80]} (head {head}): {gate}, because {why}."]
        if tri:
            lines.append(f"Class: {tri['classification']}. Review: {tri['verdict']}; {tri['summary'][:300]}")
            lines += [f"- finding: {f}" for f in json.loads(tri["findings"] or "[]")[:8]]
            lines += ["Reply draft for the contributor (post it yourself after review):", tri["reply_draft"] or "(none)"]
        if gate == "pr:ready":
            lines.append(f"HANDBACK: ready-to-land — {pr['url']}, head {head} (outside PR: merge by a person with "
                         f"gh pr merge {num} --match-head-commit {head}) — proof: CI green on the head and the "
                         f"independent review approved (python3 {self.cfg['controller_path']} status)")
        else:
            lines.append(f"HANDBACK: blocked — review and post the reply draft for {pr['url']} ({gate}: {one_line(why)})")
        self.notify(conn, f"outside:{num}:{head}:{gate}", "outside", "\n".join(lines))

    def _maybe_takeover(self, conn: sqlite3.Connection, plan: Dict[str, Any], pr: Dict[str, Any], tri: Dict[str, Any], now: int) -> None:
        """Supersede a sensible PR whose contributor has not answered a requested change for N days."""
        num, head = pr["number"], pr["head_sha"]
        asked = conn.execute("SELECT sent_at FROM notifications WHERE key = ? AND state = 'sent'",
                             (f"outside:{num}:{head}:pr:gate-failed",)).fetchone()
        if not asked or conn.execute("SELECT 1 FROM runs WHERE pr_number = ? AND kind = 'takeover' AND counted = 1", (num,)).fetchone():
            return
        author = pr["author"]
        commit = self.gh_json(f"repos/{self.repo}/commits/{head}") or {}
        times = [parse_iso(((commit.get("commit") or {}).get("committer") or {}).get("date") or "") or 0]
        for path, field in ((f"issues/{num}/comments", "created_at"), (f"pulls/{num}/comments", "created_at"),
                            (f"pulls/{num}/reviews", "submitted_at")):
            for page in range(1, 31):  # oldest first: the latest reply can be on a later page
                batch = self.gh_json(f"repos/{self.repo}/{path}?per_page=100&page={page}") or []
                times += [parse_iso(c.get(field) or "") or 0 for c in batch if (c.get("user") or {}).get("login") == author]
                if len(batch) < 100:
                    break
        quiet_since = max([asked["sent_at"]] + times)
        if max(times) < asked["sent_at"] and now - quiet_since >= self.cfg["outside"]["takeover_stall_days"] * 86400:
            pr["branch"] = f"factory/pr-{num}"
            plan["actions"].append(self._reserve(conn, "takeover", pr, "stalled after a requested change", now))

    def _plan_releases(self, conn: sqlite3.Connection, plan: Dict[str, Any], now: int, dry_run: bool) -> None:
        """When a release tag's CI finishes, hand off to the release qualifier at once instead of
        leaving the result for its 15-minute timer. A failed tag build goes to the PM once."""
        rel = self.cfg["release"]
        data = self.gh_json(f"repos/{self.repo}/actions/workflows/{rel['workflow']}/runs?event=push&per_page=20") or {}
        runs = [r for r in data.get("workflow_runs") or [] if re.match(rel["tag_pattern"], str(r.get("head_branch") or ""))]
        baseline = not self.get_control(conn, "release_baseline_done", False)
        for r in runs:
            tag, run_key = r["head_branch"], f"{r['id']}:{r.get('run_attempt', 1)}"
            if r.get("status") != "completed":
                plan["releases"][tag] = "ci_running"
                continue
            if conn.execute("SELECT 1 FROM releases WHERE tag = ? AND run_key = ?", (tag, run_key)).fetchone():
                continue
            if dry_run:
                plan["releases"][tag] = ("baseline" if baseline else
                                         "would_hand_off" if r.get("conclusion") == "success" else "would_report_failure")
                continue
            if baseline:  # tags built before the shepherd started belong to the qualifier's own timer
                state, detail = "baseline", ""
            elif r.get("conclusion") == "success":
                try:
                    res = subprocess.run(list(rel["handoff_cmd"]), capture_output=True, text=True, timeout=60)
                    ok, detail = res.returncode == 0, (res.stderr or res.stdout).strip()[-300:]
                except (OSError, subprocess.TimeoutExpired) as exc:
                    ok, detail = False, str(exc)[:300]
                state = "handed_off" if ok else "handoff_failed"
                self.audit("release_handoff", tag=tag, ok=ok, detail=detail)
            else:
                state, detail = "ci_failed", str(r.get("conclusion"))
                if not self.notify(conn, f"release:{tag}:{run_key}", "release",
                                   blocked_message(
                                       f"Release tag {tag}: its {rel['workflow']} run ended {r.get('conclusion')}. "
                                       f"The release qualifier was not started.",
                                       f"the {tag} release build failed ({r.get('html_url', '')}); fix and retag, or drop the tag")):
                    plan["releases"][tag] = "ci_failed_notice_not_sent"
                    continue  # no row: the next tick sends it again
            conn.execute("INSERT OR REPLACE INTO releases(tag, run_key, sha, state, detail, at) VALUES (?, ?, ?, ?, ?, ?)",
                         (tag, run_key, r.get("head_sha") or "", state, detail, now))
            plan["releases"][tag] = state
        if not dry_run:
            self.set_control(conn, "release_baseline_done", True)

    def _plan_issues(self, conn: sqlite3.Connection, plan: Dict[str, Any], now: int, dry_run: bool) -> None:
        """Stage 4 hook: issue → fix run → PR. Off until the fix lane ships (config fix_lane.enabled).

        Contract with intake triage: an open issue labelled `agent:fix` plus one `route:*` label is ready
        to fix. To turn the lane on, add shepherd-prompts/fix.md and a `frame-shepherd-fix` workflow for
        `dispatch_fix`, then set fix_lane.enabled. The fix run's PR is a worker PR like any other, so
        everything above (CI, review, ready-to-land) then shepherds it with no extra code.
        """
        lane = self.cfg["fix_lane"]
        if not lane.get("enabled"):
            return
        issues = self.gh_json(f"repos/{self.repo}/issues?state=open&labels={lane['label']}&per_page=50") or []
        for issue in issues:
            if issue.get("pull_request"):
                continue
            labels = [lb.get("name", "") for lb in issue.get("labels") or []]
            route = next((lb for lb in labels if lb.startswith(lane["route_prefix"])), "")
            if not route or self.cfg["hold_label"] in labels or dry_run or self.get_control(conn, "paused", False):
                continue
            subject = {"number": int(issue["number"]), "head_sha": "", "url": issue.get("html_url", ""),
                       "title": issue.get("title", ""), "branch": f"fix/issue-{issue['number']}"}
            if conn.execute("SELECT 1 FROM runs WHERE kind = 'fix' AND pr_number = ?", (subject["number"],)).fetchone():
                continue
            plan["actions"].append(self._reserve(conn, "fix", subject, route, now))

    def _reserve(self, conn: sqlite3.Connection, kind: str, pr: Dict[str, Any], reason: str, now: int) -> Dict[str, Any]:
        """Reserve a run and write its brief. `pr` is the subject: a PR, or an issue for the fix lane."""
        num = pr["number"]
        seq = conn.execute("SELECT COUNT(*) AS c FROM runs WHERE pr_number = ?", (num,)).fetchone()["c"] + 1
        run_id = f"{kind}-{num}-{(pr['head_sha'] or 'issue')[:10]}-{seq}"
        if kind == "repair" and reason != "review_findings":  # review fixes are bounded by review rounds
            conn.execute("UPDATE prs SET repairs = repairs + 1 WHERE number = ?", (num,))
            if not conn.execute("SELECT 1 FROM prs WHERE number = ?", (num,)).fetchone():
                conn.execute("INSERT INTO prs(number, repairs) VALUES (?, 1)", (num,))
        attempts = (conn.execute("SELECT repairs FROM prs WHERE number = ?", (num,)).fetchone() or {"repairs": 0})["repairs"]
        last = conn.execute("SELECT head_sha, findings FROM verdicts WHERE pr_number = ? ORDER BY recorded_at DESC LIMIT 1", (num,)).fetchone()
        here = conn.execute("SELECT findings, summary FROM verdicts WHERE pr_number = ? AND head_sha = ?", (num, pr["head_sha"])).fetchone()
        findings = json.loads(here["findings"] or "[]") if here else []
        if here and not findings:
            findings = [here["summary"] or "(the review gave no detail)"]
        rounds = conn.execute("SELECT COUNT(*) AS c FROM runs WHERE pr_number = ? AND kind = 'review' AND counted = 1 "
                              "AND verdict = 'CHANGES_REQUESTED'", (num,)).fetchone()["c"]
        conn.execute("INSERT INTO runs(id, kind, pr_number, head_sha, reason, state, created_at) VALUES (?, ?, ?, ?, ?, 'reserved', ?)",
                     (run_id, kind, num, pr["head_sha"], reason, now))
        run_dir = self.state_dir / "runs" / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        tpl = (Path(self.cfg["prompts_dir"]) / f"{kind}.md").read_text(encoding="utf-8")
        prev_findings = json.loads(last["findings"] or "[]") if last else []
        values = {"run_id": run_id, "repo": self.repo, "pr_number": str(num), "pr_url": pr["url"],
                  "pr_title": pr["title"], "branch": pr["branch"], "head_sha": pr["head_sha"], "reason": reason,
                  "attempt": str(attempts), "max_attempts": str(self.cfg["limits"]["max_repairs_per_pr"]),
                  "round": str(rounds + 1), "max_rounds": str(self.cfg["limits"]["max_review_rounds"]),
                  "previous_head": last["head_sha"] if last else "(none)",
                  "previous_findings": "\n".join(f"- {f}" for f in prev_findings) or "(none)",
                  "greptile_leads": "\n".join(f"- {lead}" for lead in pr.get("_leads") or []) or "(none on this head)",
                  "findings": "\n".join(f"- {f}" for f in findings) or "(none)",
                  "controller": self.cfg["controller_path"], "base_branch": self.cfg["base_branch"]}
        for k, v in values.items():
            tpl = tpl.replace("{" + k + "}", v)
        (run_dir / "brief.md").write_text(tpl, encoding="utf-8")
        m = self.cfg["model"]
        self.audit("reserve", run=run_id, kind=kind, pr=num, head=pr["head_sha"])
        return {"action": f"dispatch_{kind}", "run_id": run_id, "pr_number": num, "pr_url": pr["url"],
                "pr_title": pr["title"], "branch": pr["branch"], "head_sha": pr["head_sha"], "reason": reason,
                "prompt_path": str(run_dir / "brief.md"), "project": self.cfg["t3_project"],
                "provider": m["provider"], "model": m["model"], "options": m.get("options", {})}

    # ---- run state machine ----
    def guard(self, pr_number: int, expected_head: str = "", outside: bool = False) -> Dict[str, Any]:
        """Re-checked right before an agent starts and before any push: a person may have stepped in.
        outside=True guards the read-only triage and takeover runs on an outside contributor's PR."""
        with self.db() as conn:
            if self.get_control(conn, "paused", False):
                return {"held": True, "retryable": False, "reason": "automation paused"}
        try:
            pr = self.pr_detail(pr_number)
        except RuntimeError as exc:
            return {"held": True, "retryable": True, "reason": f"pr_lookup_failed: {exc}"}
        if pr["state"] != "open":
            return {"held": True, "retryable": False, "reason": "pr_not_open"}
        theirs = pr["author"] != self.cfg["author"] or pr["head_repo"].lower() != self.repo.lower()
        if theirs != outside:
            return {"held": True, "retryable": False, "reason": "not an outside PR" if outside else "not an in-scope worker PR"}
        if self.cfg["hold_label"] in pr["labels"]:
            return {"held": True, "retryable": False, "reason": f"'{self.cfg['hold_label']}' label"}
        if expected_head and pr["head_sha"] != expected_head:
            return {"held": True, "retryable": False, "reason": f"head_moved: expected {expected_head[:12]}, PR head is {pr['head_sha'][:12]}"}
        return {"held": False, "reason": "", "pr": {k: v for k, v in pr.items() if k != "_raw"}}

    def record_dispatch(self, run_id: str, task_id: str) -> Dict[str, Any]:
        with self.db() as conn:
            conn.execute("UPDATE runs SET state = 'running', task_id = ?, dispatched_at = ? WHERE id = ? AND state = 'reserved'",
                         (task_id, now_ts(), run_id))
        return {"ok": True}

    def _refund(self, conn: sqlite3.Connection, run: sqlite3.Row) -> None:
        conn.execute("UPDATE runs SET counted = 0 WHERE id = ?", (run["id"],))
        if run["kind"] == "repair" and run["reason"] != "review_findings":
            conn.execute("UPDATE prs SET repairs = MAX(0, repairs - 1) WHERE number = ?", (run["pr_number"],))

    def complete_run(self, run_id: str, status: str, verdict: str = "", reason: str = "", new_head: str = "",
                     thread_id: str = "", provider_failure: bool = False) -> Dict[str, Any]:
        if verdict == "HELD":
            # The agent's word is not enough: a HELD is free only if the guard, read live now, still holds
            # the PR for a reason outside the run (hold label, pause, PR closed, or a head that really moved
            # from the dispatched one). A wrong inspectedSha or a push the run broke itself is not that.
            with self.db() as conn:
                run0 = conn.execute("SELECT pr_number, head_sha, kind FROM runs WHERE id = ?", (run_id,)).fetchone()
            g = self.guard(run0["pr_number"], run0["head_sha"], run0["kind"] in OUTSIDE_KINDS) if run0 else {"held": True}
            if not g["held"]:
                verdict, reason = "HELD_UNCONFIRMED", f"guard does not hold the PR now; {reason}"
        with self.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            run = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if not run or run["state"] in ("completed", "failed", "cancelled"):
                conn.execute("ROLLBACK")
                return {"ok": bool(run), "already": run["state"] if run else "unknown run"}
            conn.execute("UPDATE runs SET state = ?, verdict = ?, detail = ?, thread_id = COALESCE(NULLIF(?, ''), thread_id), "
                         "new_head = ?, ended_at = ? WHERE id = ?",
                         (status, verdict or None, reason[:500], thread_id,
                          new_head if (new_head and new_head != run["head_sha"] and SHA_RE.match(new_head)) else None,
                          now_ts(), run_id))
            deadline = "deadline_exceeded" in reason
            # Not the run's fault: a model failure, a cancel by a person or a crash, or a guard refusal the
            # live guard confirmed (verdict HELD). No attempt spent, no streak. Anything else, including
            # NO_ACTION ("nothing to do" while the PR is still red), spends the attempt.
            if provider_failure or verdict == "HELD" or (status == "cancelled" and not deadline):
                self._refund(conn, run)
            elif run["kind"] == "repair":
                good = status == "completed" and verdict in ("PUSHED", "RERUN")
                streak = 0 if good else self.get_control(conn, "repair_failure_streak", 0) + 1
                self.set_control(conn, "repair_failure_streak", streak)
                if streak >= self.cfg["limits"]["max_consecutive_repair_failures"]:
                    self.pause(conn, f"{streak} automated repairs failed in a row (last: PR #{run['pr_number']}: {reason[:120]})")
            if run["kind"] == "repair":  # the next CI result is read fresh, with a fresh grace window
                conn.execute("UPDATE prs SET failing_head = NULL, failing_since = NULL WHERE number = ?", (run["pr_number"],))
            conn.execute("COMMIT")
            self.audit("complete", run=run_id, status=status, verdict=verdict, reason=reason[:200])
            self.write_status(conn)
            return {"ok": True}

    def cancel_if_live(self, run_id: str, reason: str) -> Dict[str, Any]:
        with self.db() as conn:
            run = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if not run or run["state"] not in ("reserved", "running"):
                return {"cancelled": False}
        return {**self.complete_run(run_id, "cancelled", reason=reason), "cancelled": True}

    def record_provider_error(self, error_class: str, reason: str) -> Dict[str, Any]:
        now = now_ts()
        c = classify_provider_error(reason, now)
        cls = c["class"] if c["class"] != "other" else (error_class or "other")
        with self.db() as conn:
            model = self.cfg["model"]["model"]
            row = conn.execute("SELECT fails FROM provider_health WHERE model = ?", (model,)).fetchone()
            fails = (row["fails"] if row else 0) + 1
            if cls == "quota":  # hold the lane until the stated reset; unknown reset backs off from 1 h
                until = c["reset_at"] or now + min(3600 * 2 ** min(fails - 1, 3), 8 * 3600)
            elif cls == "429":
                until = c["reset_at"] or now + [900, 1800, 3600][min(fails - 1, 2)]
            elif cls in ("5xx", "timeout") and fails >= 2:
                until = now + 1800
            else:
                until = 0
            conn.execute("INSERT INTO provider_health(model, circuit, until, fails, last_class, last_reason, updated_at) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(model) DO UPDATE SET circuit = excluded.circuit, "
                         "until = excluded.until, fails = excluded.fails, last_class = excluded.last_class, "
                         "last_reason = excluded.last_reason, updated_at = excluded.updated_at",
                         (model, "open" if until else "closed", until, fails, cls, reason[:300], now))
            return {"class": cls, "until": iso(until) if until else "", "provider_failure": cls != "other"}

    def record_provider_success(self) -> Dict[str, Any]:
        with self.db() as conn:
            conn.execute("UPDATE provider_health SET circuit = 'closed', until = 0, fails = 0 WHERE model = ?",
                         (self.cfg["model"]["model"],))
        return {"ok": True}

    # ---- review verdicts ----
    def record_verdict(self, pr_number: int, data: Dict[str, Any], source: str = "worker") -> Dict[str, Any]:
        head = str(data.get("headSha") or "")
        verdict = str(data.get("verdict") or "")
        rounds = int(data.get("rounds") or 0)
        models = [str(m) for m in data.get("models") or []]
        open_findings = int(data.get("openFindings") or 0)
        if not SHA_RE.match(head):
            raise Refused("headSha must be a full 40-character SHA")
        if verdict not in ("APPROVED", "CHANGES_REQUESTED"):
            raise Refused("verdict must be APPROVED or CHANGES_REQUESTED")
        if not models or not set(models) <= APPROVED_MODELS:
            raise Refused(f"models must be Opus 5.5 reviewers only ({', '.join(sorted(APPROVED_MODELS))})")
        if verdict == "APPROVED" and (open_findings or rounds < 1):
            raise Refused("APPROVED needs at least one round and zero open verified findings")
        pr = self.pr_detail(pr_number)  # recording is allowed while paused or held; a moved head is not
        if pr["state"] != "open" or pr["author"] != self.cfg["author"] or pr["head_repo"].lower() != self.repo.lower():
            raise Refused("not an open in-scope worker PR")
        if pr["head_sha"] != head:
            raise Refused(f"head_moved: verdict is for {head[:12]}, PR head is {pr['head_sha'][:12]}")
        if verdict == "APPROVED":
            desc = f"review-loop approved: {rounds} round{'s' if rounds != 1 else ''}, Opus 5.5, no open findings"
        else:
            desc = f"review-loop requests changes: {open_findings} open verified finding(s)"
        self.post_status(head, "success" if verdict == "APPROVED" else "failure", desc)
        with self.db() as conn:
            findings = [f[:600] for f in data.get("findings") or [] if real_text(f)][:20]
            conn.execute("INSERT OR REPLACE INTO verdicts(pr_number, head_sha, verdict, rounds, models, open_findings, "
                         "summary, findings, source, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (pr_number, head, verdict, rounds, json.dumps(models), open_findings,
                          str(data.get("summary") or "")[:1000], json.dumps(findings), source, now_ts()))
        self.audit("verdict", pr=pr_number, head=head, verdict=verdict, source=source)
        return {"ok": True, "pr": pr_number, "head": head, "status": desc}

    # ---- outside PRs: triage verdicts and takeover pushes ----
    def record_triage(self, pr_number: int, data: Dict[str, Any]) -> Dict[str, Any]:
        """Store the typed triage of an outside PR, for the exact head the reviewer inspected."""
        head = str(data.get("inspectedSha") or "")
        verdict = str(data.get("verdict") or "")
        cls = str(data.get("classification") or "")
        findings = [f[:600] for f in data.get("findings") or [] if real_text(f)][:20]
        if not SHA_RE.match(head):
            raise Refused("inspectedSha must be a full 40-character SHA")
        if verdict not in ("APPROVED", "CHANGES_REQUESTED") or cls not in ("bug_fix", "feature", "docs", "spam"):
            raise Refused("verdict must be APPROVED or CHANGES_REQUESTED; classification bug_fix, feature, docs or spam")
        if verdict == "APPROVED" and (findings or int(data.get("openFindings") or 0)):
            raise Refused("APPROVED needs zero open verified findings")
        if verdict == "CHANGES_REQUESTED" and not findings:
            raise Refused("CHANGES_REQUESTED needs at least one run-proven finding")
        pr = self.pr_detail(pr_number)  # recording is allowed while paused or held; a moved head is not
        if pr["state"] != "open" or not self.is_outside(pr["_raw"]):
            raise Refused("not an open outside PR")
        if pr["head_sha"] != head:
            raise Refused(f"head_moved: triage is for {head[:12]}, PR head is {pr['head_sha'][:12]}")
        with self.db() as conn:
            conn.execute("INSERT OR REPLACE INTO triage VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (pr_number, head, cls, verdict, max(len(findings), int(data.get("openFindings") or 0)),
                          json.dumps(findings), int(bool(data.get("needsDevice"))), int(bool(data.get("productCall"))),
                          int(bool(data.get("safeToRunCi"))), str(data.get("replyDraft") or "")[:4000],
                          str(data.get("summary") or "")[:1000], now_ts()))
        self.audit("triage", pr=pr_number, head=head, verdict=verdict, classification=cls)
        return {"ok": True, "pr": pr_number, "head": head}

    def takeover_push(self, pr_number: int, worktree: str) -> Dict[str, Any]:
        """The takeover run's only push: a new factory/pr-N branch of ours. Never the contributor's branch,
        never a branch that already exists, never with force."""
        if not self.cfg["outside"]["takeover"]:
            return {"pushed": False, "refused": "takeover is off (outside.takeover)"}
        g = self.guard(pr_number, "", outside=True)
        if g["held"]:
            return {"pushed": False, "refused": g["reason"]}
        branch = f"factory/pr-{int(pr_number)}"
        url = f"https://github.com/{self.repo}.git"
        exists = subprocess.run(["git", "-C", worktree, "ls-remote", "--heads", url, branch], capture_output=True, text=True, timeout=60)
        if exists.returncode != 0 or exists.stdout.strip():
            return {"pushed": False, "refused": f"{branch} already exists or the remote is unreachable"}
        res = subprocess.run(["git", "-C", worktree, "push", url, f"HEAD:refs/heads/{branch}"], capture_output=True, text=True, timeout=180)
        self.audit("takeover_push", pr=pr_number, branch=branch, ok=res.returncode == 0)
        if res.returncode != 0:
            return {"pushed": False, "refused": "git_push_failed", "detail": (res.stderr or res.stdout).strip()[-300:]}
        return {"pushed": True, "branch": branch}

    # ---- landing ----
    def land(self, pr_number: int, head: str, confirm_route: str = "", source: str = "pm") -> Dict[str, Any]:
        if not SHA_RE.match(head):
            raise Refused("--head must be the full 40-character SHA from the ready notice")
        g = self.guard(pr_number, head)
        if g["held"]:
            raise Refused(g["reason"])
        pr = g["pr"]
        if pr["draft"] or pr["base"] != self.cfg["base_branch"]:
            raise Refused("draft or wrong base branch")
        checks, verified = self.head_checks(head)
        if checks["state"] != "green":
            raise Refused(f"checks are {checks['state']}: {', '.join((checks['failed'] + checks['cancelled'] + checks['pending'])[:5])}")
        if verified != "success":
            raise Refused(f"no {self.cfg['verified_context']} success on {head[:12]}")
        if pr.get("mergeable") is False or pr.get("mergeable_state") == "dirty":
            raise Refused("merge conflict with main")
        auto = self.matches(self.pr_files(pr_number), self.cfg["route_automation_paths"])
        if auto and confirm_route != "automation":
            raise Refused(f"route:automation: the PR edits {', '.join(auto[:3])}; land it only with the PM's explicit yes "
                          f"(--confirm-route automation)")
        res = self.gh(["pr", "merge", str(pr_number), "-R", self.repo, f"--{self.cfg['merge_method']}",
                       "--match-head-commit", head], check=False)
        if res.returncode != 0:
            raise Refused(f"gh pr merge refused: {(res.stderr or res.stdout).strip()[:300]}")
        merge_sha = ""
        with contextlib.suppress(RuntimeError, KeyError, TypeError):
            merge_sha = self.pr_detail(pr_number).get("merge_commit_sha") or ""
        with self.db() as conn:
            conn.execute("INSERT OR REPLACE INTO merges(pr_number, head_sha, merge_commit_sha, merged_at, main_state) "
                         "VALUES (?, ?, ?, ?, 'pending')", (pr_number, head, merge_sha, now_ts()))
        self.audit("land", pr=pr_number, head=head, merge_commit=merge_sha, source=source)
        return {"merged": True, "pr": pr_number, "head": head, "merge_commit": merge_sha}

    # ---- guarded push (ported from PR Hunter) ----
    def guarded_push(self, pr_number: int, worktree: str, branch: str, expected_head: str) -> Dict[str, Any]:
        res = self._guarded_push(pr_number, worktree, branch, expected_head)
        self.audit("push", pr=pr_number, branch=branch, expected_head=expected_head, pushed=res.get("pushed", False),
                   refused=res.get("refused"), head_sha=res.get("head_sha"))
        return res

    def _guarded_push(self, pr_number: int, worktree: str, branch: str, expected_head: str) -> Dict[str, Any]:
        if branch in (self.cfg["base_branch"], "") or branch.startswith("refs/"):
            return {"pushed": False, "retryable": False, "refused": f"refusing to push branch {branch!r}"}
        if not SHA_RE.match(expected_head):
            return {"pushed": False, "retryable": False, "refused": f"expected head is not a full SHA: {expected_head!r}"}
        g = self.guard(pr_number, expected_head)
        if g["held"]:
            return {"pushed": False, "retryable": g.get("retryable", False), "refused": g["reason"]}
        if g["pr"]["branch"] != branch:
            return {"pushed": False, "retryable": False, "refused": f"pr_head_mismatch: PR branch is {g['pr']['branch']}"}
        # The lease checks only the remote side. Also require that what we push still contains the
        # dispatched head, so a repair on the wrong commit can never drop the branch's history.
        anc = subprocess.run(["git", "-C", worktree, "merge-base", "--is-ancestor", expected_head, "HEAD"],
                             capture_output=True, text=True)
        if anc.returncode != 0:
            return {"pushed": False, "retryable": False,
                    "refused": f"HEAD does not contain the expected head {expected_head[:12]}; refusing to rewrite the branch"}
        url = f"https://github.com/{self.repo}.git"
        res = subprocess.run(["git", "-C", worktree, "push", f"--force-with-lease=refs/heads/{branch}:{expected_head}",
                              url, f"HEAD:refs/heads/{branch}"], capture_output=True, text=True, timeout=180)
        if res.returncode != 0:
            return {"pushed": False, "retryable": True, "refused": "git_push_failed", "detail": (res.stderr or res.stdout).strip()[-400:]}
        new_sha = subprocess.run(["git", "-C", worktree, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        return {"pushed": True, "previous_head": expected_head, "head_sha": new_sha}

    # ---- operator commands ----
    def resume(self, pause_key: str = "") -> Dict[str, Any]:
        """Clear the pause. With pause_key (the pause question's answer), only that same pause: an old
        question answered late never clears a newer, different pause."""
        with self.db() as conn:
            current = str(self.get_control(conn, "paused_at", "") or "")
            if not self.get_control(conn, "paused", False):
                return {"paused": False}
            if pause_key and pause_key != current:
                return {"paused": True, "refused": f"pause {pause_key} was already cleared; the current pause is {current}"}
            self.set_control(conn, "paused", False)
            self.set_control(conn, "pause_reason", "")
            self.set_control(conn, "repair_failure_streak", 0)
            self.audit("resume")
            self.write_status(conn)
        return {"paused": False}

    def manual_pause(self, reason: str) -> Dict[str, Any]:
        with self.db() as conn:
            self.pause(conn, f"paused by hand: {reason}")
            self.write_status(conn)
        return {"paused": True}

    def reset(self, pr_number: int) -> Dict[str, Any]:
        with self.db() as conn:
            conn.execute("UPDATE prs SET repairs = 0, stopped = 0, stop_reason = NULL WHERE number = ?", (pr_number,))
            # A fresh start: earlier review rounds and the runs that ended without a verdict stop counting.
            conn.execute("UPDATE runs SET counted = 0 WHERE pr_number = ? AND kind IN ('review', 'repair')", (pr_number,))
            conn.execute("DELETE FROM notifications WHERE key LIKE ?", (f"stop:{pr_number}:%",))
        return {"reset": pr_number}

    def status(self) -> Dict[str, Any]:
        with self.db() as conn:
            return self._status(conn)

    def _status(self, conn: sqlite3.Connection) -> Dict[str, Any]:
        return {
            "paused": bool(self.get_control(conn, "paused", False)),
            "pause_reason": self.get_control(conn, "pause_reason", ""),
            "repair_failure_streak": self.get_control(conn, "repair_failure_streak", 0),
            "prs": [dict(r) for r in conn.execute("SELECT number, head_sha, decision, detail, repairs, stopped FROM prs ORDER BY number")],
            "live_runs": [dict(r) for r in conn.execute("SELECT id, kind, pr_number, state FROM runs WHERE state IN ('reserved', 'running')")],
            "recent_runs": [dict(r) for r in conn.execute("SELECT id, state, verdict, detail FROM runs ORDER BY created_at DESC LIMIT 10")],
            "lane": [dict(r) for r in conn.execute("SELECT model, circuit, until, last_class FROM provider_health")],
        }

    def write_status(self, conn: sqlite3.Connection) -> None:
        s = self._status(conn)
        lines = [f"# PR shepherd status ({iso(now_ts())})", "",
                 f"Paused: {'YES — ' + str(s['pause_reason']) if s['paused'] else 'no'}",
                 f"Repair failure streak: {s['repair_failure_streak']}", "", "| PR | head | decision | detail |", "|---|---|---|---|"]
        lines += [f"| #{p['number']} | {str(p['head_sha'])[:12]} | {p['decision']} | {p['detail']} |" for p in s["prs"]]
        lines += ["", "Live runs: " + (", ".join(f"{r['id']} ({r['state']})" for r in s["live_runs"]) or "none")]
        for ln in s["lane"]:
            if ln["circuit"] == "open":
                lines.append(f"Model lane held: {ln['model']} {ln['last_class']} until {iso(ln['until'])}")
        tmp = self.state_dir / "status.md.tmp"
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.replace(tmp, self.state_dir / "status.md")


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--config", default=os.environ.get("FRAME_PIPELINE_CONFIG", str(Path(__file__).resolve().parent / "config.json")))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    p = sub.add_parser("tick")
    p.add_argument("--replay-key", default="")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("guard")
    p.add_argument("--pr", type=int, required=True)
    p.add_argument("--head", default="")
    p.add_argument("--outside", action="store_true", help="guard an outside contributor's PR (triage, takeover)")
    p = sub.add_parser("record-dispatch")
    p.add_argument("--run", required=True)
    p.add_argument("--task-id", required=True)
    p = sub.add_parser("complete-run")
    p.add_argument("--run", required=True)
    p.add_argument("--status", choices=["completed", "failed", "cancelled"], required=True)
    p.add_argument("--verdict", default="")
    p.add_argument("--reason", default="")
    p.add_argument("--head-sha", default="")
    p.add_argument("--thread-id", default="")
    p.add_argument("--provider-failure", action="store_true")
    p = sub.add_parser("cancel-if-live")
    p.add_argument("--run", required=True)
    p.add_argument("--reason", default="")
    p = sub.add_parser("record-provider-error")
    p.add_argument("--error-class", default="")
    p.add_argument("--reason", default="")
    sub.add_parser("record-provider-success")
    p = sub.add_parser("record-verdict", help="record a review-loop verdict as the frame-control/verified status")
    p.add_argument("--pr", type=int, required=True)
    p.add_argument("--json", dest="json_path", required=True, help="file with the typed verdict, or - for stdin")
    p.add_argument("--source", default="worker")
    p = sub.add_parser("record-triage", help="record an outside PR's typed triage review")
    p.add_argument("--pr", type=int, required=True)
    p.add_argument("--json", dest="json_path", required=True, help="file with the typed triage, or - for stdin")
    p = sub.add_parser("takeover-push", help="push a takeover run's factory/pr-N branch (new branch only)")
    p.add_argument("--pr", type=int, required=True)
    p.add_argument("--worktree", required=True)
    p = sub.add_parser("land")
    p.add_argument("--pr", type=int, required=True)
    p.add_argument("--head", required=True)
    p.add_argument("--confirm-route", default="", help="automation: the PM's explicit yes for a route:automation PR")
    p = sub.add_parser("guarded-push")
    p.add_argument("--pr", type=int, required=True)
    p.add_argument("--worktree", required=True)
    p.add_argument("--branch", required=True)
    p.add_argument("--expected-head", required=True)
    p = sub.add_parser("pause")
    p.add_argument("--reason", default="no reason given")
    p = sub.add_parser("resume")
    p.add_argument("--pause-key", default="", help="only clear this pause (used by the pause question)")
    p = sub.add_parser("reset")
    p.add_argument("--pr", type=int, required=True)
    sub.add_parser("status")
    args = ap.parse_args(argv)
    sh = Shepherd(load_config(args.config))
    try:
        if args.cmd == "init":
            with sh.db() as conn:
                sh.write_status(conn)
            out: Any = {"ok": True, "state_dir": str(sh.state_dir)}
        elif args.cmd == "tick":
            out = sh.tick(args.replay_key, args.dry_run)
        elif args.cmd == "guard":
            out = sh.guard(args.pr, args.head, args.outside)
            out.pop("pr", None)
        elif args.cmd == "record-dispatch":
            out = sh.record_dispatch(args.run, args.task_id)
        elif args.cmd == "complete-run":
            out = sh.complete_run(args.run, args.status, args.verdict, args.reason, args.head_sha, args.thread_id, args.provider_failure)
        elif args.cmd == "cancel-if-live":
            out = sh.cancel_if_live(args.run, args.reason)
        elif args.cmd == "record-provider-error":
            out = sh.record_provider_error(args.error_class, args.reason)
        elif args.cmd == "record-provider-success":
            out = sh.record_provider_success()
        elif args.cmd == "record-verdict":
            text = sys.stdin.read() if args.json_path == "-" else Path(args.json_path).read_text(encoding="utf-8")
            out = sh.record_verdict(args.pr, json.loads(text), args.source)
        elif args.cmd == "record-triage":
            text = sys.stdin.read() if args.json_path == "-" else Path(args.json_path).read_text(encoding="utf-8")
            out = sh.record_triage(args.pr, json.loads(text))
        elif args.cmd == "takeover-push":
            out = sh.takeover_push(args.pr, args.worktree)
            print(json.dumps(out))
            return 0 if out.get("pushed") else 1
        elif args.cmd == "land":
            out = sh.land(args.pr, args.head, args.confirm_route)
        elif args.cmd == "guarded-push":
            out = sh.guarded_push(args.pr, args.worktree, args.branch, args.expected_head)
            print(json.dumps(out))
            return 0 if out.get("pushed") else 1
        elif args.cmd == "pause":
            out = sh.manual_pause(args.reason)
        elif args.cmd == "resume":
            out = sh.resume(args.pause_key)
        elif args.cmd == "reset":
            out = sh.reset(args.pr)
        else:
            out = sh.status()
    except Refused as exc:
        print(json.dumps({"ok": False, "refused": str(exc)}))
        return 1
    print(json.dumps(out, indent=None if args.cmd == "tick" else 1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
