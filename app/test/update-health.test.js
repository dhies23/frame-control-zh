// Launch markers, crash loops, version changes and the pending update_health report
// (app/update-health.js). Run: node --test app/test/
const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { isNewer } = require("../updater");
const { createHealth } = require("../update-health");

function setup() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "frame-health-test-"));
  const file = path.join(dir, "update-health.json");
  let t = 1000;
  // Each call is one start of the app at this version.
  const start = (version) => createHealth({ file, version, isNewer, now: () => (t += 1000) });
  return { file, start, done: () => fs.rmSync(dir, { recursive: true, force: true }) };
}

test("a start that crashes before surviving counts as bad; two in a row is a crash loop", () => {
  const h = setup();
  try {
    let a = h.start("0.4.68");
    assert.deepStrictEqual(a.launched(), { crashLoop: false, badLaunches: 0 });
    a.uiReached();                         // then it crashed: no survival, no clean quit
    a = h.start("0.4.68");
    assert.deepStrictEqual(a.launched(), { crashLoop: false, badLaunches: 1 });
    a = h.start("0.4.68");                 // crashed before the page even loaded
    assert.deepStrictEqual(a.launched(), { crashLoop: true, badLaunches: 2 });
    a.uiReached(); a.survived();           // this one stays up
    a = h.start("0.4.68");
    assert.deepStrictEqual(a.launched(), { crashLoop: false, badLaunches: 0 });
  } finally { h.done(); }
});

test("quitting after the page loaded is a good start; quitting before it is bad", () => {
  const h = setup();
  try {
    let a = h.start("0.4.68"); a.launched(); a.uiReached(); a.quitCleanly();
    a = h.start("0.4.68"); assert.strictEqual(a.launched().badLaunches, 0);
    a.quitCleanly();                       // the page never loaded (the server didn't start)
    a = h.start("0.4.68"); assert.strictEqual(a.launched().badLaunches, 1);
  } finally { h.done(); }
});

test("an update leaves a report and remembers the version before", () => {
  const h = setup();
  try {
    let a = h.start("0.4.67"); a.launched(); a.uiReached(); a.survived(); a.quitCleanly();
    assert.strictEqual(a.pendingReport(), null, "a first install has nothing to report");
    a = h.start("0.4.68"); a.launched();
    assert.strictEqual(a.previous(), "0.4.67");
    assert.deepStrictEqual(a.pendingReport(),
      { from: "0.4.67", to: "0.4.68", rolled_back: false, crash_loop: false, started_ok: false, bad_launches: 0 });
    a.uiReached(); a.survived();
    assert.strictEqual(a.pendingReport().started_ok, true);
    // The report stays for the server to send (it dedupes), until another change or 14 days.
    a = h.start("0.4.68"); a.launched();
    assert.strictEqual(a.pendingReport().to, "0.4.68");
  } finally { h.done(); }
});

test("a crash loop then a rollback: the report says so, and the bad version is skipped until a newer one", () => {
  const h = setup();
  try {
    let a = h.start("0.4.67"); a.launched(); a.uiReached(); a.survived(); a.quitCleanly();
    a = h.start("0.4.68"); a.launched();               // crashes
    a = h.start("0.4.68"); a.launched();               // crashes
    a = h.start("0.4.68"); assert.ok(a.launched().crashLoop);
    assert.strictEqual(a.pendingReport().crash_loop, true);
    a.uiReached(); a.quitCleanly();                    // the user chose Roll Back: a clean quit
    a = h.start("0.4.67"); a.launched();
    // bad_launches survives the rollback (review finding: it was sent as 0).
    assert.deepStrictEqual(a.pendingReport(),
      { from: "0.4.67", to: "0.4.68", rolled_back: true, crash_loop: true, started_ok: false, bad_launches: 2 });
    assert.deepStrictEqual(a.skipped(), ["0.4.68"]);
    assert.strictEqual(a.previous(), null);
    // Updating past it clears the skip.
    a = h.start("0.4.69"); a.launched();
    assert.deepStrictEqual(a.skipped(), []);
    assert.deepStrictEqual([a.pendingReport().from, a.pendingReport().to], ["0.4.67", "0.4.69"]);
  } finally { h.done(); }
});

test("a rollback by hand pins the newer version too; the app's own rollback pins before restarting", () => {
  const h = setup();
  try {
    let a = h.start("0.4.68"); a.launched(); a.uiReached(); a.survived();
    a.skip("0.4.68");
    assert.deepStrictEqual(a.skipped(), ["0.4.68"]);
    a = h.start("0.4.62"); a.launched();               // installed an older .deb by hand
    assert.deepStrictEqual(a.skipped(), ["0.4.68"]);
    assert.strictEqual(a.pendingReport(), null, "no update report was pending");
  } finally { h.done(); }
});

test("a damaged or hostile state file is ignored field by field", () => {
  const h = setup();
  try {
    fs.writeFileSync(h.file, JSON.stringify({ version: "0.4.67", previous: "../../etc", badLaunches: -5,
      skipped: ["0.4.70", "$(rm -rf)", 7], report: { from: "0.4.66", to: "x", at: 1 }, extra: "kept out" }));
    const a = h.start("0.4.67"); a.launched();
    const s = a.state();
    assert.strictEqual(s.previous, null);
    assert.strictEqual(s.badLaunches, 0);
    assert.deepStrictEqual(s.skipped, ["0.4.70"]);
    assert.strictEqual(s.report, null);
    assert.ok(!("extra" in s));
    fs.writeFileSync(h.file, "{not json");
    assert.deepStrictEqual(h.start("0.4.67").launched(), { crashLoop: false, badLaunches: 0 });
  } finally { h.done(); }
});

test("a source checkout's odd version tracks nothing", () => {
  const h = setup();
  try {
    const a = h.start("dev");
    assert.deepStrictEqual(a.launched(), { crashLoop: false, badLaunches: 0 });
    a.uiReached();
    assert.strictEqual(fs.existsSync(h.file), false);
  } finally { h.done(); }
});
