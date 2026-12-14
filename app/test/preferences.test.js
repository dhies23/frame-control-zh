const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const {
  preferenceStore,
  parseWindowBounds,
  clampWindowBounds,
  DEFAULT_WINDOW_BOUNDS,
} = require("../preferences");

function fixture(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "frame-preferences-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  return path.join(dir, "client-preferences.json");
}

test("desktop packaging includes every local application module dependency", () => {
  const root = path.resolve(__dirname, "..");
  const packaged = new Set(require("../package.json").build.files);
  for (const file of ["main.js", "preload.js"]) {
    const source = fs.readFileSync(path.join(root, file), "utf8");
    for (const match of source.matchAll(/require\(["'](\.\/[^"']+)["']\)/g)) {
      const target = match[1].slice(2) + ".js";
      assert.ok(packaged.has(target), `${file} needs packaged ${target}`);
    }
  }
});

test("client choices survive a new native session and local server origin", t => {
  const file = fixture(t);
  const first = preferenceStore(file);
  assert.deepEqual(first.read(), {});
  first.write("mvSeparate", "0");
  first.write("padUsed", "1");
  // A new process/session reads the same client store, regardless of its URL.
  const second = preferenceStore(file);
  assert.deepEqual(second.read(), { mvSeparate: "0", padUsed: "1" });
  second.write("mvSeparate", "1");
  assert.deepEqual(first.read(), { mvSeparate: "1", padUsed: "1" });
});

test("only the non-sensitive binary choices can enter the native store", t => {
  const file = fixture(t), store = preferenceStore(file);
  for (const [key, value] of [["token", "secret"], ["__proto__", "1"], ["padUsed", true], ["mvSeparate", "yes"]]) {
    assert.throws(() => store.write(key, value), /Invalid preference/);
  }
  assert.equal(fs.existsSync(file), false);
  fs.writeFileSync(file, JSON.stringify({ token: "discard", mvSeparate: "0", padUsed: 1 }));
  assert.deepEqual(store.read(), { mvSeparate: "0" });
  store.write("padUsed", "1");
  assert.deepEqual(JSON.parse(fs.readFileSync(file, "utf8")), { mvSeparate: "0", padUsed: "1" });
});

test("a missing or damaged preference file retains usable defaults", t => {
  const file = fixture(t), store = preferenceStore(file);
  assert.deepEqual(store.read(), {});
  for (const bad of ["{broken", "null", "[]", '"text"']) {
    fs.writeFileSync(file, bad);
    assert.deepEqual(store.read(), {});
  }
  store.write("padUsed", "1");
  assert.deepEqual(store.read(), { padUsed: "1" });
});

test("the PC in the headset opt-in is remembered and off unless saved", t => {
  const file = fixture(t), store = preferenceStore(file);
  assert.equal(store.read().pcView, undefined);
  store.write("pcView", "1");
  assert.deepEqual(preferenceStore(file).read(), { pcView: "1" });
  assert.throws(() => store.write("pcView", "on"), /Invalid preference/);
});

test("the community card remembers the version it last showed for, and nothing else", t => {
  const file = fixture(t), store = preferenceStore(file);
  assert.equal(store.read().communityCardSeen, undefined);
  store.write("communityCardSeen", "0.4.67");
  store.write("padUsed", "1");
  assert.deepEqual(preferenceStore(file).read(), { communityCardSeen: "0.4.67", padUsed: "1" });
  store.write("communityCardSeen", "0.5.0-beta.2");
  assert.equal(preferenceStore(file).read().communityCardSeen, "0.5.0-beta.2");
  for (const bad of ["1", "", "v0.4.67", "0.4", "0.4.67<script>", 467, null, "0.4.67-" + "x".repeat(40)]) {
    assert.throws(() => store.write("communityCardSeen", bad), /Invalid preference/);
  }
  fs.writeFileSync(file, JSON.stringify({ communityCardSeen: "../../etc", padUsed: "1" }));
  assert.deepEqual(store.read(), { padUsed: "1" });
});

test("the thank-you card's day count stays local, plain and bounded", t => {
  const file = fixture(t), store = preferenceStore(file);
  store.write("activeDays", "5");
  store.write("lastActiveDay", "2026-12-11");
  store.write("thanksCardShown", "1");
  assert.deepEqual(preferenceStore(file).read(), { activeDays: "5", lastActiveDay: "2026-12-11", thanksCardShown: "1" });
  for (const [key, bad] of [["activeDays", 5], ["activeDays", "-1"], ["activeDays", "123456"], ["activeDays", "5 days"],
                            ["lastActiveDay", "11/12/2026"], ["lastActiveDay", "2026-12-11T00:00"], ["thanksCardShown", "yes"]]) {
    assert.throws(() => store.write(key, bad), /Invalid preference/, `${key}=${bad}`);
  }
});

test("the what-next card is only ever pending or done", t => {
  const file = fixture(t), store = preferenceStore(file);
  store.write("whatNextCard", "pending");
  assert.deepEqual(preferenceStore(file).read(), { whatNextCard: "pending" });
  store.write("whatNextCard", "done");
  assert.deepEqual(preferenceStore(file).read(), { whatNextCard: "done" });
  for (const bad of ["1", "", "shown", "Pending", null, 1]) {
    assert.throws(() => store.write("whatNextCard", bad), /Invalid preference/, `whatNextCard=${bad}`);
  }
  fs.writeFileSync(file, JSON.stringify({ whatNextCard: "<b>", padUsed: "1" }));
  assert.deepEqual(store.read(), { padUsed: "1" });
});

test("window bounds persist alongside binary preferences without leaking to renderer read()", t => {
  const file = fixture(t), store = preferenceStore(file);
  assert.equal(store.readWindowBounds(), null);
  store.write("pcView", "1");
  store.writeWindowBounds({ x: 120.4, y: 80.6, width: 1280, height: 820 });
  // Renderer preferences stay strictly limited to binary client keys.
  assert.deepEqual(store.read(), { pcView: "1" });
  assert.throws(() => store.write("windowBounds", "1"), /Invalid preference/);
  assert.deepEqual(preferenceStore(file).readWindowBounds(), { x: 120, y: 81, width: 1280, height: 820 });
  // Updating a binary preference keeps saved window bounds intact.
  store.write("padUsed", "1");
  assert.deepEqual(store.readWindowBounds(), { x: 120, y: 81, width: 1280, height: 820 });
  assert.deepEqual(store.read(), { padUsed: "1", pcView: "1" });
});

test("invalid window bounds are rejected on write and ignored on read", t => {
  const file = fixture(t), store = preferenceStore(file);
  for (const bad of [
    null,
    "1400x950",
    { width: 100, height: 600 },
    { width: 1000, height: Number.NaN },
    { width: 1000, height: 800, x: 50 },
    { width: 1000, height: 800, x: 50, y: Number.POSITIVE_INFINITY },
    { width: 99999, height: 800, x: 0, y: 0 },
  ]) {
    assert.equal(parseWindowBounds(bad), null);
    assert.throws(() => store.writeWindowBounds(bad), /Invalid window bounds/);
  }
  fs.writeFileSync(file, JSON.stringify({ pcView: "1", windowBounds: { width: -5, height: 800 } }));
  assert.equal(store.readWindowBounds(), null);
  assert.deepEqual(store.read(), { pcView: "1" });
});

test("clampWindowBounds keeps windows safely within visible display work areas", () => {
  const primary = { workArea: { x: 0, y: 25, width: 1440, height: 875 } };
  const external = { workArea: { x: 1440, y: 0, width: 2560, height: 1440 } };
  const leftMonitor = { workArea: { x: -1920, y: 0, width: 1920, height: 1080 } };

  // Missing saved bounds: defaults clamped to primary work area (no x/y so Electron centers).
  assert.deepEqual(clampWindowBounds(null, [primary], primary), {
    width: Math.min(DEFAULT_WINDOW_BOUNDS.width, 1440),
    height: 875,
  });

  // Valid bounds on external monitor stay on external monitor.
  assert.deepEqual(
    clampWindowBounds({ x: 1600, y: 100, width: 1400, height: 950 }, [primary, external], primary),
    { x: 1600, y: 100, width: 1400, height: 950 },
  );

  // Partially off-edge window on left monitor (negative coordinates) clamps back inside its workArea.
  assert.deepEqual(
    clampWindowBounds({ x: -2050, y: -40, width: 1200, height: 800 }, [primary, leftMonitor], primary),
    { x: -1920, y: 0, width: 1200, height: 800 },
  );

  // Window dragged partially past bottom-right of primary clamps inside workArea respecting menu bar y=25.
  assert.deepEqual(
    clampWindowBounds({ x: 800, y: 700, width: 1000, height: 700 }, [primary], primary),
    { x: 440, y: 200, width: 1000, height: 700 },
  );

  // External monitor unplugged -> zero overlap -> centered cleanly inside primary work area.
  assert.deepEqual(
    clampWindowBounds({ x: 2200, y: 200, width: 1200, height: 700 }, [primary], primary),
    { x: 120, y: 112, width: 1200, height: 700 },
  );

  // Oversized saved window on a smaller display shrinks to fit workArea.
  const laptop = { workArea: { x: 0, y: 25, width: 1280, height: 775 } };
  assert.deepEqual(
    clampWindowBounds({ x: 10, y: 0, width: 1800, height: 1100 }, [laptop], laptop),
    { x: 0, y: 25, width: 1280, height: 775 },
  );

  // Empty display list falls back cleanly without throwing.
  assert.deepEqual(clampWindowBounds(null, [], null), { width: 1400, height: 950 });
});
