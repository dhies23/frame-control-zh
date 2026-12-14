// Frame Control PR shepherd — T3 Code durable workflows.
// Installed at ~/.t3/workflows/frame-pr-shepherd.ts by automation/install-pr-shepherd.sh.
// Forked from PR Hunter's t3-pr-hunter.ts (dispatcher, run cleanup, pause notice, guarded babysit).
// Every decision and side effect goes through the controller ~/.local/share/frame-pr-shepherd/frame_pipeline.py.
// The dispatcher is the only thing that waits on CI, and it starts the follow-up itself: repair on a failure,
// an independent review on a green head with no verdict, then the PM's "Ready to land" batch.
// It never merges: landing is `frame_pipeline.py land`, run by the PM after a yes.

import { execFile } from "node:child_process";
import { readFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

const { workflow, step, agent, ask, title, tags, subject, stop, skip, start, cancel, every, sleep, Tick } = T3;

const SHEPHERD_DIR = process.env.FRAME_SHEPHERD_DIR || join(homedir(), ".local", "share", "frame-pr-shepherd");
const SHEPHERD_BIN = join(SHEPHERD_DIR, "frame_pipeline.py");
const SHEPHERD_CONFIG = join(SHEPHERD_DIR, "config.json");

// ---------------- Schemas ----------------

const ModelOptions = Schema.Array(
  Schema.Struct({ id: Schema.String, value: Schema.Union([Schema.String, Schema.Boolean, Schema.Number]) }),
);

const RunPayload = Schema.Struct({
  runId: Schema.String,
  project: Schema.String,
  prNumber: Schema.Number,
  prUrl: Schema.String,
  prTitle: Schema.String,
  branch: Schema.String,
  headSha: Schema.String,
  reason: Schema.String,
  provider: Schema.String,
  model: Schema.String,
  options: ModelOptions,
  promptPath: Schema.String,
});

const RepairOutput = Schema.Struct({
  verdict: Schema.Literals(["PUSHED", "RERUN", "HELD", "NO_ACTION", "FAILED"]),
  headSha: Schema.String,
  reason: Schema.String,
});

const ReviewOutput = Schema.Struct({
  verdict: Schema.Literals(["APPROVED", "CHANGES_REQUESTED"]),
  inspectedSha: Schema.String,
  openFindings: Schema.Number,
  findings: Schema.Array(Schema.String),
  summary: Schema.String,
});

const PauseNoticePayload = Schema.Struct({ reason: Schema.String, detectedAt: Schema.String, pauseKey: Schema.String });

const Guard = Schema.Struct({ held: Schema.Boolean, retryable: Schema.Boolean, reason: Schema.String });

// ---------------- Deterministic helpers (inside step / onEnd only) ----------------

type ModelOptionsList = ReadonlyArray<{ readonly id: string; readonly value: string | boolean | number }>;

function toModelOptions(raw: unknown): ModelOptionsList {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return [];
  const out: Array<{ readonly id: string; readonly value: string | boolean | number }> = [];
  for (const [id, value] of Object.entries(raw as Record<string, unknown>)) {
    if (typeof value === "string" || typeof value === "boolean" || typeof value === "number") out.push({ id, value });
  }
  return out;
}

function modelSpec(instanceId: string, model: string, options: ModelOptionsList) {
  return options.length > 0 ? { instanceId, model, options } : { instanceId, model };
}

function runShepherd<T = Record<string, unknown>>(args: ReadonlyArray<string>, timeoutMs = 150_000, input?: string) {
  return Effect.tryPromise({
    try: () =>
      new Promise<T>((resolve, reject) => {
        const child = execFile(
          "python3",
          [SHEPHERD_BIN, "--config", SHEPHERD_CONFIG, ...args],
          { timeout: timeoutMs, maxBuffer: 16 * 1024 * 1024 },
          (err, stdout, stderr) => {
            const trimmed = stdout.trim();
            // Exit 1 with JSON is a deliberate refusal; pass it back as data.
            if (err && !trimmed.startsWith("{")) {
              reject(new Error(`frame_pipeline.py ${args[0] ?? ""} failed: ${(stderr || err.message).trim().slice(0, 500)}`));
              return;
            }
            try {
              resolve((trimmed ? JSON.parse(trimmed) : {}) as T);
            } catch (parseErr) {
              reject(new Error(`frame_pipeline.py ${args[0] ?? ""} returned invalid JSON: ${String(parseErr)}`));
            }
          },
        );
        if (input !== undefined) child.stdin?.end(input);
      }),
    catch: (cause) => (cause instanceof Error ? cause : new Error(String(cause))),
  });
}

function classifyProviderError(reason: string): string {
  const low = reason.toLowerCase();
  if (/\b402\b/.test(low) || /quota|usage limit|usage_limit|credit|billing|resource_exhausted/.test(low)) return "quota";
  if (/\b429\b/.test(low) || /rate.limit|too many requests/.test(low)) return "429";
  if (/\b50[0234]\b/.test(low) || /overloaded|unavailable|cut short/.test(low)) return "5xx";
  if (/timeout|timed out/.test(low)) return "timeout";
  return "other";
}

function cleanupRun(runId: string, end: { readonly outcome: string; readonly reason?: string }) {
  return runShepherd([
    "cancel-if-live",
    "--run",
    runId,
    "--reason",
    `workflow_${end.outcome}${end.reason ? `:${end.reason.slice(0, 120)}` : ""}`,
  ]).pipe(Effect.asVoid);
}

function guardStep(payload: { prNumber: number; headSha: string }, outside = false) {
  return step(
    "guard",
    { returns: Guard },
    runShepherd<{ held?: boolean; retryable?: boolean; reason?: string }>([
      "guard",
      "--pr",
      String(payload.prNumber),
      "--head",
      payload.headSha,
      ...(outside ? ["--outside"] : []),
    ]).pipe(
      Effect.map((g) => ({ held: g.held !== false, retryable: Boolean(g.retryable), reason: String(g.reason ?? "") })),
      Effect.catch((err) => Effect.succeed({ held: true, retryable: true, reason: `guard_unavailable: ${String(err)}`.slice(0, 200) })),
    ),
  );
}

// Run one agent; on a passing 429/5xx, wait once and retry. A used-up quota holds the lane in the controller.
function runAgent<A>(
  name: string,
  payload: typeof RunPayload.Type,
  opts: { title: string; brief: string; timeout: string; returns: Schema.Schema<A> },
) {
  return Effect.gen(function* () {
    const spec = {
      project: payload.project,
      title: opts.title,
      brief: opts.brief,
      model: modelSpec(payload.provider, payload.model, payload.options),
      workspace: { type: "worktree" as const, baseRef: "origin/main", startFromOrigin: true },
      runtimeMode: "full-access" as const,
      timeout: opts.timeout,
      returns: opts.returns,
    };
    const first = yield* agent.try(name, spec);
    if (first.outcome === "done") return { res: first, providerFailure: false };
    const cls = yield* step(
      `${name}-classify`,
      { returns: Schema.String },
      runShepherd<{ class?: string }>(["record-provider-error", "--error-class", classifyProviderError(first.reason), "--reason", first.reason.slice(0, 500)]).pipe(
        Effect.map((o) => String(o.class ?? "other")),
        Effect.catch(() => Effect.succeed(classifyProviderError(first.reason))),
      ),
    );
    if (cls !== "429" && cls !== "5xx") return { res: first, providerFailure: cls === "quota" };
    yield* sleep(`${name}-backoff`, "4 minutes");
    const retry = yield* agent.try(`${name}-retry`, { ...spec, title: `${opts.title} (retry)` });
    if (retry.outcome === "done") return { res: retry, providerFailure: false };
    const cls2 = yield* step(
      `${name}-retry-classify`,
      { returns: Schema.String },
      runShepherd<{ class?: string }>(["record-provider-error", "--error-class", classifyProviderError(retry.reason), "--reason", retry.reason.slice(0, 500)]).pipe(
        Effect.map((o) => String(o.class ?? "other")),
        Effect.catch(() => Effect.succeed("other")),
      ),
    );
    return { res: retry, providerFailure: cls2 !== "other" && cls2 !== "timeout" };
  });
}

// ---------------- Pause notice ----------------

const shepherdPauseNotice = workflow(
  "frame-shepherd-pause-notice",
  { version: 1, payload: PauseNoticePayload, concurrency: 1, asks: { intervention: "Frame PR shepherd paused" } },
  Effect.fn(function* (payload) {
    yield* title(`Frame PR shepherd paused: ${payload.reason.slice(0, 120)}`);
    yield* tags(["frame-shepherd", "paused"]);
    const answer = yield* ask("pause-action", {
      kind: "intervention",
      title: `Frame PR shepherd paused: ${payload.reason}`,
      data: { reason: payload.reason, detectedAt: payload.detectedAt },
      choices: [
        { value: "resume", description: "Clear the pause and let the shepherd repair and announce PRs again" },
        { value: "keep-paused", description: "Stay paused for a person to look" },
      ],
      timeout: "24 hours",
    });
    if (Option.isNone(answer) || answer.value.choice !== "resume") return yield* stop("kept paused");
    // Keyed: answering an old question never clears a newer, different pause.
    const res = yield* step(
      "resume-controller",
      { returns: Schema.Struct({ paused: Schema.Boolean, refused: Schema.String }) },
      runShepherd<{ paused?: boolean; refused?: string }>(["resume", "--pause-key", payload.pauseKey]).pipe(
        Effect.map((r) => ({ paused: Boolean(r.paused), refused: String(r.refused ?? "") })),
      ),
    );
    if (res.paused) return yield* stop(`not resumed: ${res.refused.slice(0, 140)}`);
    return { resumed: true };
  }),
);

// ---------------- Repair ----------------

const shepherdRepair = workflow(
  "frame-shepherd-repair",
  { version: 1, payload: RunPayload, concurrency: 2, onEnd: (payload, end) => cleanupRun(payload.runId, end) },
  Effect.fn(function* (payload) {
    if (payload.prUrl) yield* subject(payload.prUrl);
    yield* title(`Shepherd repair #${payload.prNumber}: ${payload.reason.slice(0, 100)}`);
    yield* tags(["frame-shepherd", "repair", `pr-${payload.prNumber}`]);

    const brief = yield* step("read-brief", { returns: Schema.String }, Effect.sync(() => readFileSync(payload.promptPath, "utf8")));
    const guard = yield* guardStep(payload);
    if (guard.held) {
      yield* step(
        "record-held",
        { returns: Schema.Void },
        runShepherd(["complete-run", "--run", payload.runId, "--status", guard.retryable ? "cancelled" : "completed", "--verdict", "HELD", "--reason", guard.reason]).pipe(Effect.asVoid),
      );
      return yield* stop(`repair skipped: ${guard.reason.slice(0, 140)}`);
    }

    const { res, providerFailure } = yield* runAgent("repair", payload, {
      title: `Shepherd repair #${payload.prNumber}: ${payload.prTitle.slice(0, 56)}`,
      brief,
      timeout: "45 minutes",
      returns: RepairOutput,
    });
    if (res.outcome === "failed") {
      yield* step(
        "record-failure",
        { returns: Schema.Void },
        runShepherd([
          "complete-run", "--run", payload.runId, "--status", "failed", "--reason", res.reason.slice(0, 300),
          ...(res.thread?.threadId ? ["--thread-id", res.thread.threadId] : []),
          ...(providerFailure ? ["--provider-failure"] : []),
        ]).pipe(Effect.asVoid),
      );
      return yield* stop(`repair failed: ${res.reason.slice(0, 140)}`);
    }
    const out = res.value;
    yield* step(
      "record-outcome",
      { returns: Schema.Void },
      Effect.gen(function* () {
        yield* runShepherd(["record-provider-success"]).pipe(Effect.ignore);
        yield* runShepherd([
          "complete-run", "--run", payload.runId, "--status", out.verdict === "FAILED" ? "failed" : "completed",
          "--verdict", out.verdict, "--head-sha", out.headSha, "--thread-id", res.thread.threadId,
          "--reason", out.reason.slice(0, 300),
        ]);
      }),
    );
    yield* title(`Shepherd repair #${payload.prNumber} (${out.verdict}): ${out.reason.slice(0, 100)}`);
    return out;
  }),
);

// ---------------- Independent review (review-loop rules, one round per run) ----------------

const shepherdReview = workflow(
  "frame-shepherd-review",
  { version: 1, payload: RunPayload, concurrency: 2, onEnd: (payload, end) => cleanupRun(payload.runId, end) },
  Effect.fn(function* (payload) {
    if (payload.prUrl) yield* subject(payload.prUrl);
    yield* title(`Shepherd review #${payload.prNumber} @ ${payload.headSha.slice(0, 10)}`);
    yield* tags(["frame-shepherd", "review", `pr-${payload.prNumber}`]);

    const brief = yield* step("read-brief", { returns: Schema.String }, Effect.sync(() => readFileSync(payload.promptPath, "utf8")));
    const guard = yield* guardStep(payload);
    if (guard.held) {
      yield* step(
        "record-held",
        { returns: Schema.Void },
        runShepherd(["complete-run", "--run", payload.runId, "--status", "cancelled", "--verdict", "HELD", "--reason", guard.reason]).pipe(Effect.asVoid),
      );
      return yield* stop(`review skipped: ${guard.reason.slice(0, 140)}`);
    }

    // A fresh thread on every call, so the reviewer never shares a thread with the author or a repair.
    const { res, providerFailure } = yield* runAgent("review", payload, {
      title: `Shepherd review #${payload.prNumber}: ${payload.prTitle.slice(0, 56)}`,
      brief,
      timeout: "40 minutes",
      returns: ReviewOutput,
    });
    if (res.outcome === "failed") {
      yield* step(
        "record-failure",
        { returns: Schema.Void },
        runShepherd([
          "complete-run", "--run", payload.runId, "--status", "failed", "--reason", res.reason.slice(0, 300),
          ...(providerFailure ? ["--provider-failure"] : []),
        ]).pipe(Effect.asVoid),
      );
      return yield* stop(`review failed: ${res.reason.slice(0, 140)}`);
    }
    const out = res.value;
    // The controller, not the agent, posts frame-control/verified, and only for the head the agent inspected.
    const recorded = yield* step(
      "record-verdict",
      { returns: Schema.Struct({ ok: Schema.Boolean, detail: Schema.String }) },
      Effect.gen(function* () {
        yield* runShepherd(["record-provider-success"]).pipe(Effect.ignore);
        const r = yield* runShepherd<{ ok?: boolean; refused?: string; status?: string }>(
          ["record-verdict", "--pr", String(payload.prNumber), "--json", "-", "--source", "shepherd-review"],
          60_000,
          JSON.stringify({
            headSha: out.inspectedSha,
            verdict: out.verdict,
            rounds: 1,
            models: [payload.model],
            openFindings: out.verdict === "APPROVED" ? out.openFindings : Math.max(1, out.openFindings),
            findings: out.findings,
            summary: out.summary,
          }),
        );
        const ok = r.ok !== false;
        // Only a head that moved under the review is free (the next head gets its own review). Any other
        // refusal (bad SHA, open findings on an approval) is a review that ended without a verdict.
        const moved = String(r.refused ?? "").startsWith("head_moved");
        yield* runShepherd([
          "complete-run", "--run", payload.runId, "--status", ok ? "completed" : "failed",
          "--verdict", ok ? out.verdict : moved ? "HELD" : "INVALID",
          "--thread-id", res.thread.threadId, "--reason", (ok ? out.summary : `record-verdict refused: ${r.refused}`).slice(0, 300),
        ]);
        return { ok, detail: String(r.refused ?? r.status ?? "") };
      }),
    );
    yield* title(`Shepherd review #${payload.prNumber} (${out.verdict}): ${recorded.detail.slice(0, 100)}`);
    return out;
  }),
);

// ---------------- Outside PRs: triage (review + classify + reply draft) and takeover ----------------

const TriageOutput = Schema.Struct({
  classification: Schema.Literals(["bug_fix", "feature", "docs", "spam"]),
  verdict: Schema.Literals(["APPROVED", "CHANGES_REQUESTED"]),
  inspectedSha: Schema.String,
  openFindings: Schema.Number,
  findings: Schema.Array(Schema.String),
  needsDevice: Schema.Boolean,
  productCall: Schema.Boolean,
  safeToRunCi: Schema.Boolean,
  replyDraft: Schema.String,
  summary: Schema.String,
});

const TakeoverOutput = Schema.Struct({
  verdict: Schema.Literals(["OPENED", "FAILED"]),
  prUrl: Schema.String,
  reason: Schema.String,
});

const shepherdTriage = workflow(
  "frame-shepherd-triage",
  { version: 1, payload: RunPayload, concurrency: 2, onEnd: (payload, end) => cleanupRun(payload.runId, end) },
  Effect.fn(function* (payload) {
    if (payload.prUrl) yield* subject(payload.prUrl);
    yield* title(`Shepherd triage (outside) #${payload.prNumber} @ ${payload.headSha.slice(0, 10)}`);
    yield* tags(["frame-shepherd", "triage", `pr-${payload.prNumber}`]);
    const brief = yield* step("read-brief", { returns: Schema.String }, Effect.sync(() => readFileSync(payload.promptPath, "utf8")));
    const guard = yield* guardStep(payload, true);
    if (guard.held) {
      yield* step(
        "record-held",
        { returns: Schema.Void },
        runShepherd(["complete-run", "--run", payload.runId, "--status", "cancelled", "--verdict", "HELD", "--reason", guard.reason]).pipe(Effect.asVoid),
      );
      return yield* stop(`triage skipped: ${guard.reason.slice(0, 140)}`);
    }
    const { res, providerFailure } = yield* runAgent("triage", payload, {
      title: `Shepherd triage #${payload.prNumber}: ${payload.prTitle.slice(0, 56)}`,
      brief,
      timeout: "45 minutes",
      returns: TriageOutput,
    });
    if (res.outcome === "failed") {
      yield* step(
        "record-failure",
        { returns: Schema.Void },
        runShepherd([
          "complete-run", "--run", payload.runId, "--status", "failed", "--reason", res.reason.slice(0, 300),
          ...(providerFailure ? ["--provider-failure"] : []),
        ]).pipe(Effect.asVoid),
      );
      return yield* stop(`triage failed: ${res.reason.slice(0, 140)}`);
    }
    const out = res.value;
    const recorded = yield* step(
      "record-triage",
      { returns: Schema.Struct({ ok: Schema.Boolean, detail: Schema.String }) },
      Effect.gen(function* () {
        yield* runShepherd(["record-provider-success"]).pipe(Effect.ignore);
        const r = yield* runShepherd<{ ok?: boolean; refused?: string }>(
          ["record-triage", "--pr", String(payload.prNumber), "--json", "-"], 60_000, JSON.stringify(out),
        );
        const ok = r.ok !== false;
        const moved = String(r.refused ?? "").startsWith("head_moved");
        yield* runShepherd([
          "complete-run", "--run", payload.runId, "--status", ok ? "completed" : "failed",
          "--verdict", ok ? out.verdict : moved ? "HELD" : "INVALID",
          "--thread-id", res.thread.threadId, "--reason", (ok ? out.summary : `record-triage refused: ${r.refused}`).slice(0, 300),
        ]);
        return { ok, detail: String(r.refused ?? out.classification) };
      }),
    );
    yield* title(`Shepherd triage #${payload.prNumber} (${out.verdict}, ${recorded.detail.slice(0, 60)})`);
    return out;
  }),
);

const shepherdTakeover = workflow(
  "frame-shepherd-takeover",
  { version: 1, payload: RunPayload, concurrency: 1, onEnd: (payload, end) => cleanupRun(payload.runId, end) },
  Effect.fn(function* (payload) {
    if (payload.prUrl) yield* subject(payload.prUrl);
    yield* title(`Shepherd takeover of #${payload.prNumber}`);
    yield* tags(["frame-shepherd", "takeover", `pr-${payload.prNumber}`]);
    const brief = yield* step("read-brief", { returns: Schema.String }, Effect.sync(() => readFileSync(payload.promptPath, "utf8")));
    const guard = yield* guardStep(payload, true);
    if (guard.held) {
      yield* step(
        "record-held",
        { returns: Schema.Void },
        runShepherd(["complete-run", "--run", payload.runId, "--status", "cancelled", "--verdict", "HELD", "--reason", guard.reason]).pipe(Effect.asVoid),
      );
      return yield* stop(`takeover skipped: ${guard.reason.slice(0, 140)}`);
    }
    const { res, providerFailure } = yield* runAgent("takeover", payload, {
      title: `Shepherd takeover #${payload.prNumber}: ${payload.prTitle.slice(0, 56)}`,
      brief,
      timeout: "60 minutes",
      returns: TakeoverOutput,
    });
    const ok = res.outcome === "done" && res.value.verdict === "OPENED";
    yield* step(
      "record-outcome",
      { returns: Schema.Void },
      runShepherd([
        "complete-run", "--run", payload.runId, "--status", ok ? "completed" : "failed",
        "--verdict", res.outcome === "done" ? res.value.verdict : "FAILED",
        "--reason", (res.outcome === "done" ? `${res.value.prUrl} ${res.value.reason}` : res.reason).slice(0, 300),
        ...(res.outcome === "failed" && providerFailure ? ["--provider-failure"] : []),
      ]).pipe(Effect.asVoid),
    );
    return ok ? res.value : yield* stop("takeover did not open a PR");
  }),
);

// ---------------- Zero-model dispatcher ----------------

const TickAction = Schema.Struct({
  action: Schema.String,
  run_id: Schema.String,
  task_id: Schema.NullOr(Schema.String),
  reason: Schema.String,
  pr_number: Schema.Number,
  pr_url: Schema.String,
  pr_title: Schema.String,
  branch: Schema.String,
  head_sha: Schema.String,
  project: Schema.String,
  provider: Schema.String,
  model: Schema.String,
  options: ModelOptions,
  prompt_path: Schema.String,
});

const TickPlan = Schema.Struct({
  tick_at: Schema.String,
  paused: Schema.Boolean,
  pause_reason: Schema.String,
  pause_key: Schema.String,
  actions: Schema.Array(TickAction),
  blocked_reasons: Schema.Array(Schema.String),
  summary: Schema.String,
});

const shepherdDispatch = workflow(
  "frame-shepherd-dispatch",
  { version: 1, payload: Tick, triggers: [every("2 minutes")], concurrency: 1 },
  Effect.fn(function* (tick) {
    yield* tags(["frame-shepherd", "dispatch"]);

    const plan = yield* step(
      "plan-tick",
      { returns: TickPlan },
      runShepherd<Record<string, unknown>>(["tick", "--json", "--replay-key", String(tick.scheduledAt ?? "")]).pipe(
        Effect.map((raw) => {
          const decisions = (raw.decisions ?? {}) as Record<string, { decision?: string }>;
          const actions = ((raw.actions ?? []) as Array<Record<string, unknown>>).map((a) => ({
            action: String(a.action ?? ""),
            run_id: String(a.run_id ?? ""),
            task_id: a.task_id == null ? null : String(a.task_id),
            reason: String(a.reason ?? ""),
            pr_number: Number(a.pr_number ?? 0),
            pr_url: String(a.pr_url ?? ""),
            pr_title: String(a.pr_title ?? ""),
            branch: String(a.branch ?? ""),
            head_sha: String(a.head_sha ?? ""),
            project: String(a.project ?? ""),
            provider: String(a.provider ?? "claudeAgent"),
            model: String(a.model ?? "claude-opus-5-5"),
            options: toModelOptions(a.options),
            prompt_path: String(a.prompt_path ?? ""),
          }));
          return {
            tick_at: String(raw.tick_at ?? tick.scheduledAt),
            paused: Boolean(raw.paused),
            pause_reason: String(raw.pause_reason ?? ""),
            pause_key: String(raw.pause_key ?? ""),
            actions,
            blocked_reasons: ((raw.blocked_reasons ?? []) as Array<unknown>).map(String),
            summary: Object.entries(decisions).map(([n, d]) => `#${n} ${d.decision ?? "?"}`).join(", "),
          };
        }),
      ),
    );

    if (plan.paused) {
      // One question per pause (keyed by when it paused), never one per tick.
      yield* step(
        "notify-paused",
        { returns: Schema.Void },
        start(
          shepherdPauseNotice,
          { reason: plan.pause_reason || "paused", detectedAt: plan.tick_at, pauseKey: plan.pause_key },
          { key: `frame-shepherd-pause:${plan.pause_key || "manual"}` },
        ).pipe(Effect.asVoid),
      );
    }

    if (plan.actions.length === 0) {
      const why = plan.blocked_reasons.length ? `; ${plan.blocked_reasons.join("; ")}` : "";
      return yield* skip(`idle: ${plan.summary || "no worker PRs"}${why}`.slice(0, 190));
    }

    const result = yield* step(
      "dispatch-actions",
      { returns: Schema.Array(Schema.String) },
      Effect.gen(function* () {
        const done: Array<string> = [];
        for (const act of plan.actions) {
          if (act.action === "cancel_run") {
            if (act.task_id) yield* cancel(act.task_id, act.reason).pipe(Effect.catch(() => Effect.void));
            yield* runShepherd(["complete-run", "--run", act.run_id, "--status", "cancelled", "--reason", act.reason]);
            done.push(`cancel:${act.run_id}`);
            continue;
          }
          const targets: Record<string, typeof shepherdRepair> = {
            dispatch_repair: shepherdRepair,
            dispatch_review: shepherdReview,
            dispatch_triage: shepherdTriage,
            dispatch_takeover: shepherdTakeover,
          };
          const target = targets[act.action] ?? null;
          const outside = act.action === "dispatch_triage" || act.action === "dispatch_takeover";
          if (!target) {
            // e.g. dispatch_fix before the stage-4 workflow exists: release the reservation, start nothing.
            yield* runShepherd(["complete-run", "--run", act.run_id, "--status", "cancelled", "--verdict", "HELD", "--reason", `no workflow for ${act.action}`]).pipe(Effect.ignore);
            continue;
          }
          // A person may have stepped in since the tick planned this; never start it then.
          const guard = yield* runShepherd<{ held?: boolean; reason?: string }>(["guard", "--pr", String(act.pr_number), "--head", act.head_sha, ...(outside ? ["--outside"] : [])]).pipe(
            Effect.catch((err) => Effect.succeed({ held: true, reason: `guard_unavailable: ${String(err)}` })),
          );
          if (guard.held !== false) {
            yield* runShepherd(["complete-run", "--run", act.run_id, "--status", "cancelled", "--verdict", "HELD", "--reason", `not started: ${String(guard.reason ?? "held")}`.slice(0, 200)]).pipe(Effect.ignore);
            continue;
          }
          const launched = yield* start(
            target,
            {
              runId: act.run_id,
              project: act.project,
              prNumber: act.pr_number,
              prUrl: act.pr_url,
              prTitle: act.pr_title,
              branch: act.branch,
              headSha: act.head_sha,
              reason: act.reason,
              provider: act.provider,
              model: act.model,
              options: act.options,
              promptPath: act.prompt_path,
            },
            act.pr_url ? { key: act.run_id, subject: act.pr_url } : { key: act.run_id },
          );
          yield* runShepherd(["record-dispatch", "--run", act.run_id, "--task-id", launched.runId]);
          done.push(`${act.action.replace("dispatch_", "")}:#${act.pr_number}`);
        }
        return done;
      }),
    );
    yield* title(`Shepherd: ${result.join(", ") || "nothing started"} | ${plan.summary}`.slice(0, 200));
    return result;
  }),
);

export default [shepherdDispatch, shepherdRepair, shepherdReview, shepherdTriage, shepherdTakeover, shepherdPauseNotice];
