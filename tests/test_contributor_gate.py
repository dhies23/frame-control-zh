"""The contributor-gate scripts in .github/workflows/, taken out of their
actions/github-script steps and run with node against a stand-in `github` client
that records every API call. Issues and PRs from people outside the approved
list stay open and only get the `untriaged` label; nothing in the gate closes,
merges, reviews or comments. Nothing here talks to GitHub.

Run: python3 -m unittest discover -s tests
"""
import sandbox  # noqa: F401  (first: keeps tests off real data and services)
import json
import re
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
GATE_WORKFLOWS = ["issue-gate.yml", "pr-gate.yml", "issue-triage-labels.yml", "approve-contributor.yml"]

# Runs one github-script body the way actions/github-script does (an async function
# with github, context and core in scope) and prints the API calls it made.
HARNESS = r"""
const fs = require('fs');
const [scriptPath, setupPath] = process.argv.slice(2);
const script = fs.readFileSync(scriptPath, 'utf8');
const setup = JSON.parse(fs.readFileSync(setupPath, 'utf8'));
const calls = [];
console.log = (...args) => console.error(...args);  // stdout carries only the calls

function client(path) {
  return new Proxy(function () {}, {
    get(_target, name) {
      if (name === 'then') return undefined;
      if (name === '__path') return path;
      return client(path ? `${path}.${String(name)}` : String(name));
    },
    async apply(_target, _this, args) {
      calls.push({ api: path, args: args[0] ?? null });
      if (path === 'rest.repos.getCollaboratorPermissionLevel') {
        const permission = setup.permissions[args[0].username];
        if (permission === 'server-error') {
          const error = new Error('Server Error');
          error.status = 500;
          throw error;
        }
        if (!permission) {
          const error = new Error('Not Found');
          error.status = 404;
          throw error;
        }
        return { data: { permission } };
      }
      if (path === 'rest.repos.getContent') {
        return { data: { content: Buffer.from(setup.approved).toString('base64') } };
      }
      if (path === 'paginate') {
        const listed = setup.paginated?.[args[0].__path];
        if (args[0].__path === 'rest.issues.listEvents') return listed?.[args[1].issue_number] ?? [];
        return listed ?? setup.listed ?? [];
      }
      return { data: {} };
    },
  });
}

const payload = setup.payload;
const context = {
  payload,
  repo: { owner: 'saphid', repo: 'frame-control' },
  issue: { number: (payload.issue ?? payload.pull_request)?.number },
};
const core = { setOutput() {} };
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
new AsyncFunction('github', 'context', 'core', 'require', script)(client(''), context, core, require)
  .then(() => process.stdout.write(JSON.stringify(calls)))
  .catch((error) => { console.error(error); process.exit(1); });
"""

APPROVED = "# test list\nfriend issue\ntrusted pr\n"


def github_script(workflow):
    """The workflow's first `script: |` block, dedented."""
    lines = (WORKFLOWS / workflow).read_text().splitlines()
    i = next(n for n, line in enumerate(lines) if line.strip() == "script: |")
    indent = len(lines[i]) - len(lines[i].lstrip())
    body = []
    for line in lines[i + 1:]:
        if line.strip() and len(line) - len(line.lstrip()) <= indent:
            break
        body.append(line)
    return textwrap.dedent("\n".join(body)).strip() + "\n"


def issue_payload(author, action="opened", label=None, labels=(), sender=None):
    payload = {
        "action": action,
        "sender": {"login": sender or author},
        "issue": {"number": 77, "user": {"login": author}, "labels": [{"name": n} for n in labels]},
        "repository": {"default_branch": "main"},
    }
    if label:
        payload["label"] = {"name": label}
    return payload


def open_pull(number, author, labels=()):
    return {"number": number, "user": {"login": author}, "labels": [{"name": n} for n in labels]}


SCHEDULE_PAYLOAD = {"schedule": "*/15 * * * *"}


@unittest.skipUnless(shutil.which("node"), "needs node to run the github-script bodies")
class GateScripts(unittest.TestCase):
    def run_script(self, workflow, payload, permissions=None, listed=None, paginated=None, fails=False):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        (d / "harness.js").write_text(HARNESS)
        (d / "script.js").write_text(github_script(workflow))
        (d / "setup.json").write_text(json.dumps({
            "payload": payload, "permissions": permissions or {"saphid": "admin"},
            "approved": APPROVED, "listed": listed or [], "paginated": paginated or {},
        }))
        p = subprocess.run(["node", str(d / "harness.js"), str(d / "script.js"), str(d / "setup.json")],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=60)
        if fails:
            self.assertNotEqual(p.returncode, 0, p.stdout)
            return None
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def writes(self, calls):
        reads = {"rest.repos.getCollaboratorPermissionLevel", "rest.repos.getContent", "paginate"}
        return [c for c in calls if c["api"] not in reads]

    def test_outside_issue_stays_open_with_the_review_label(self):
        calls = self.run_script("issue-gate.yml", issue_payload("stranger"))
        self.assertEqual(self.writes(calls), [{"api": "rest.issues.addLabels", "args": {
            "owner": "saphid", "repo": "frame-control", "issue_number": 77, "labels": ["untriaged"]}}])

    def test_collaborators_and_approved_people_get_no_label(self):
        for author in ("saphid", "friend", "trusted"):
            with self.subTest(author=author):
                self.assertEqual(self.writes(self.run_script("issue-gate.yml", issue_payload(author))), [])

    def sweep(self, pulls, events=None, permissions=None, fails=False):
        return self.run_script("pr-gate.yml", SCHEDULE_PAYLOAD, permissions=permissions, fails=fails,
                               paginated={"rest.pulls.list": pulls, "rest.issues.listEvents": events or {}})

    def test_outside_pr_stays_open_with_the_review_label(self):
        calls = self.sweep([open_pull(88, "stranger")])
        self.assertEqual(self.writes(calls), [{"api": "rest.issues.addLabels", "args": {
            "owner": "saphid", "repo": "frame-control", "issue_number": 88, "labels": ["untriaged"]}}])
        # An issue-only approval still marks a PR for review; a PR approval does not.
        calls = self.sweep([open_pull(89, "friend"), open_pull(90, "trusted")])
        self.assertEqual([(c["api"], c["args"]["issue_number"]) for c in self.writes(calls)],
                         [("rest.issues.addLabels", 89)])

    def test_sweep_skips_collaborators_bots_and_already_marked_prs(self):
        pulls = [open_pull(1, "saphid"), open_pull(2, "dependabot[bot]"), open_pull(3, "stranger", ("untriaged",)),
                 open_pull(4, "helper"), open_pull(5, "someone[bot]")]
        calls = self.sweep(pulls, permissions={"saphid": "admin", "helper": "write", "someone[bot]": "write"})
        # Only the untrusted bot is marked, even with write access.
        self.assertEqual([(c["api"], c["args"]["issue_number"]) for c in self.writes(calls)],
                         [("rest.issues.addLabels", 5)])

    def test_sweep_never_puts_back_a_label_a_maintainer_removed(self):
        events = {"88": [{"event": "labeled", "label": {"name": "untriaged"}},
                         {"event": "unlabeled", "label": {"name": "untriaged"}}],
                  "89": [{"event": "labeled", "label": {"name": "enhancement"}}]}
        calls = self.sweep([open_pull(88, "stranger"), open_pull(89, "stranger")], events=events)
        self.assertEqual([(c["api"], c["args"]["issue_number"]) for c in self.writes(calls)],
                         [("rest.issues.addLabels", 89)])

    def test_failed_permission_lookup_fails_the_sweep(self):
        # A GitHub error must not pass for "outside contributor" and label a maintainer's PR.
        calls = self.sweep([open_pull(88, "saphid")], permissions={"saphid": "server-error"}, fails=True)
        self.assertIsNone(calls)

    def test_last_read_label_no_longer_bulk_closes(self):
        listed = [{"number": n, "labels": [{"name": "untriaged"}]} for n in (70, 75, 77)]
        calls = self.run_script("issue-triage-labels.yml",
                                issue_payload("saphid", action="labeled", label="last-read"), listed=listed)
        self.assertEqual(calls, [])

    def test_no_action_label_and_reopen_only_clear_review_labels(self):
        calls = self.run_script("issue-triage-labels.yml", issue_payload(
            "stranger", action="labeled", label="no-action", labels=("untriaged", "no-action"), sender="saphid"))
        self.assertEqual([(c["api"], c["args"]["name"]) for c in calls], [("rest.issues.removeLabel", "untriaged")])
        calls = self.run_script("issue-triage-labels.yml", issue_payload(
            "stranger", action="reopened", labels=("untriaged", "no-action"), sender="saphid"))
        self.assertEqual([(c["api"], c["args"]["name"]) for c in self.writes(calls)],
                         [("rest.issues.removeLabel", "untriaged"), ("rest.issues.removeLabel", "no-action")])

    def test_failed_permission_lookup_on_reopen_fails_the_run(self):
        # A GitHub error must not pass for "can't triage" and quietly keep the labels.
        self.run_script("issue-triage-labels.yml", issue_payload(
            "stranger", action="reopened", labels=("untriaged",), sender="saphid"),
            permissions={"saphid": "server-error"}, fails=True)

    def test_author_reopening_their_own_issue_keeps_the_review_label(self):
        # Nothing closes outside issues any more, so an author can close and reopen their own.
        calls = self.run_script("issue-triage-labels.yml", issue_payload(
            "stranger", action="reopened", labels=("untriaged",)))
        self.assertEqual(self.writes(calls), [])


class GateWorkflowText(unittest.TestCase):
    def test_no_workflow_uses_the_blocked_pr_target_event(self):
        # GitHub blocks this event on public repositories without an Actions policy
        # (since 2 Dec 2026), and every run ends in startup_failure before any step.
        # That is how the PR gate went dark; see pr-gate.yml.
        for path in sorted(WORKFLOWS.glob("*.y*ml")):
            uses = [n for n, line in enumerate(path.read_text().splitlines(), 1)
                    if re.search(r"\bpull_request_target\b", line.split("#", 1)[0])]
            with self.subTest(workflow=path.name):
                self.assertEqual(uses, [], f"{path.name} uses the blocked trigger on lines {uses}")

    def test_pr_gate_runs_on_a_schedule(self):
        text = (WORKFLOWS / "pr-gate.yml").read_text()
        self.assertRegex(text, r"(?m)^on:\n  schedule:\n    - cron: ")

    def test_gate_workflows_never_close_merge_or_review(self):
        for name in GATE_WORKFLOWS:
            text = (WORKFLOWS / name).read_text()
            with self.subTest(workflow=name):
                for forbidden in ("state: 'closed'", "pulls.update", "pulls.merge", "createReview", "auto-close"):
                    self.assertNotIn(forbidden, text)


if __name__ == "__main__":
    unittest.main()
