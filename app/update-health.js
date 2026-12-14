// Whether a newly installed version works on this computer (docs/releasing.md,
// "Health after an update"). Kept in <userData>/update-health.json, whatever the
// analytics choices are; only the coarse update_health event built from it is ever
// sent (ui/frame_telemetry.py, docs/privacy.md).
//
// Each start leaves a launch marker. The page loading marks it `ui`, five minutes
// with the page up marks it `survived`, and quitting marks it `clean`. At the next
// start, a marker for the same version that neither survived nor quit cleanly after
// the page loaded counts as a bad launch (a crash, a hang the user killed, a server
// that never came up). Two bad launches in a row is a crash loop: the app offers to
// roll back at that start, before the page has to work.
//
// A version change is an update (newer) or a rollback (older). An update leaves a
// report for the server to send once (FRAME_CONTROL_UPDATE_HEALTH); a rollback
// finishes that report, and pins the version rolled back from so the update check
// doesn't offer it again until something newer is published.
const fs = require("fs");
const path = require("path");

const SURVIVE_MS = 5 * 60 * 1000;
const LOOP_AFTER = 2;              // consecutive bad launches that make a crash loop
const REPORT_DAYS = 14;            // a report the server never got to send is dropped after this
const VERSION_RE = /^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$/;

function validVersion(v) {
  return typeof v === "string" && v.length <= 40 && VERSION_RE.test(v);
}

function defaults() {
  return { version: null, previous: null, badLaunches: 0, survived: false, launch: null, skipped: [], report: null };
}

// Only known fields with the right types survive a read, so a damaged file can't
// put anything unexpected into the environment or the update check.
function clean(raw) {
  const s = defaults();
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return s;
  if (validVersion(raw.version)) s.version = raw.version;
  if (validVersion(raw.previous)) s.previous = raw.previous;
  if (Number.isInteger(raw.badLaunches) && raw.badLaunches >= 0) s.badLaunches = Math.min(raw.badLaunches, 99);
  s.survived = raw.survived === true;
  const l = raw.launch;
  if (l && typeof l === "object" && validVersion(l.version)) {
    s.launch = { version: l.version, startedAt: Number(l.startedAt) || 0,
                 ui: l.ui === true, survived: l.survived === true, clean: l.clean === true };
  }
  if (Array.isArray(raw.skipped)) s.skipped = raw.skipped.filter(validVersion).slice(-10);
  const r = raw.report;
  if (r && typeof r === "object" && validVersion(r.from) && validVersion(r.to) && Number.isFinite(r.at)) {
    s.report = { from: r.from, to: r.to, at: r.at, rolled_back: r.rolled_back === true,
                 crash_loop: r.crash_loop === true, started_ok: r.started_ok === true,
                 bad_launches: Number.isInteger(r.bad_launches) && r.bad_launches >= 0 ? Math.min(r.bad_launches, 99) : 0 };
  }
  return s;
}

function createHealth({ file, version, isNewer, now = Date.now }) {
  if (!validVersion(version)) version = null;  // a source checkout's odd version: track nothing
  let state = read();

  function read() {
    try { return clean(JSON.parse(fs.readFileSync(file, "utf8"))); } catch { return defaults(); }
  }

  function write() {
    const tmp = `${file}.tmp`;
    try {
      fs.mkdirSync(path.dirname(file), { recursive: true });
      fs.writeFileSync(tmp, JSON.stringify(state, null, 1));
      fs.renameSync(tmp, file);
    } catch {
      try { fs.rmSync(tmp, { force: true }); } catch {}
    }
  }

  // Called once, as early as possible in a start. Returns what the app should do now.
  function launched() {
    if (!version) return { crashLoop: false, badLaunches: 0 };
    state = read();
    const l = state.launch;
    if (l && l.version === state.version) {
      if (l.survived) state.survived = true;
      const bad = !l.survived && !(l.clean && l.ui);
      state.badLaunches = bad ? state.badLaunches + 1 : 0;
    }
    if (state.version && state.version !== version) changed(state.version);
    state.skipped = state.skipped.filter((v) => isNewer(v, version));
    if (state.report && now() - state.report.at > REPORT_DAYS * 86400000) state.report = null;
    state.version = version;
    const crashLoop = state.badLaunches >= LOOP_AFTER;
    // Kept on the report: a later good start (or the start that rolls back) resets the count.
    if (state.report && state.report.to === version) {
      if (crashLoop) state.report.crash_loop = true;
      state.report.bad_launches = Math.max(state.report.bad_launches, state.badLaunches);
    }
    state.launch = { version, startedAt: now(), ui: false, survived: false, clean: false };
    write();
    return { crashLoop, badLaunches: state.badLaunches };
  }

  function changed(from) {
    const was = { badLaunches: state.badLaunches, survived: state.survived };
    if (isNewer(version, from)) {
      state.previous = from;
      state.report = { from, to: version, at: now(), rolled_back: false, crash_loop: false, started_ok: false,
                       bad_launches: 0 };
    } else {
      // Back on an older version, by the app or by hand: don't offer the newer one again.
      if (!state.skipped.includes(from)) state.skipped.push(from);
      if (state.report && state.report.to === from) {
        state.report = { ...state.report, rolled_back: true,
                         crash_loop: state.report.crash_loop || was.badLaunches >= LOOP_AFTER,
                         bad_launches: Math.max(state.report.bad_launches, was.badLaunches),
                         started_ok: was.survived };
      } else {
        state.report = null;
      }
      state.previous = null;  // the version before this one isn't known; the release list is asked
    }
    state.badLaunches = 0;
    state.survived = false;
  }

  function mark(field) {
    if (!version || !state.launch || state.launch.version !== version || state.launch[field]) return;
    state.launch[field] = true;
    if (field === "survived") { state.survived = true; state.badLaunches = 0; }
    write();
  }

  // What the server sends as update_health (ui/frame_telemetry.py), or null.
  function pendingReport() {
    const r = state.report;
    if (!r) return null;
    const live = r.to === version;
    return { from: r.from, to: r.to, rolled_back: r.rolled_back,
             crash_loop: r.crash_loop || (live && state.badLaunches >= LOOP_AFTER),
             started_ok: r.rolled_back ? r.started_ok : state.survived,
             // The most bad starts in a row the new version had, kept through a rollback.
             bad_launches: live ? Math.max(r.bad_launches, state.badLaunches) : r.bad_launches };
  }

  return {
    launched,
    uiReached: () => mark("ui"),
    survived: () => mark("survived"),
    quitCleanly: () => mark("clean"),
    pendingReport,
    previous: () => state.previous,
    skipped: () => state.skipped.slice(),
    // Pin a version before an app rollback restarts, in case the older version can't.
    skip: (v) => { if (validVersion(v) && !state.skipped.includes(v)) { state.skipped.push(v); write(); } },
    state: () => JSON.parse(JSON.stringify(state)),
  };
}

module.exports = { createHealth, SURVIVE_MS, LOOP_AFTER, validVersion };
