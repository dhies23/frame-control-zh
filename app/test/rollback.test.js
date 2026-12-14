// Rolling back to an older release (app/updater.js): which release and installer,
// the SHA256SUMS and digest checks, the offline cache, and withdrawn releases.
// Run: node --test app/test/
const test = require("node:test");
const assert = require("node:assert");
const crypto = require("node:crypto");
const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const https = require("node:https");
const os = require("node:os");
const path = require("node:path");
const { PassThrough } = require("node:stream");
const updater = require("../updater");

const sha = (b) => crypto.createHash("sha256").update(b).digest("hex");
const BASE = "https://github.com/saphid/frame-control/releases";

// Serves `routes` (url -> Buffer | string | object | number status) and records every request.
function serve(routes) {
  const seen = [];
  const original = https.get;
  https.get = (url, _opts, cb) => {
    seen.push(url);
    const req = new EventEmitter();
    req.destroy = () => {};
    queueMicrotask(() => {
      const res = new PassThrough();
      let body = routes[url];
      res.statusCode = body === undefined ? 404 : typeof body === "number" ? body : 200;
      if (typeof body === "object" && !Buffer.isBuffer(body)) body = JSON.stringify(body);
      res.headers = {};
      cb(res);
      res.end(res.statusCode === 200 ? Buffer.from(body) : undefined);
    });
    return req;
  };
  return { seen, restore: () => { https.get = original; } };
}

function tmp() { return fs.mkdtempSync(path.join(os.tmpdir(), "frame-rollback-test-")); }

// A published release as GitHub serves it: update.json and SHA256SUMS for these installers.
function release(version, files, { sums = null, extra = {} } = {}) {
  const assets = Object.entries(files).map(([name, bytes]) => ({ name, size: bytes.length, digest: `sha256:${sha(bytes)}` }));
  const routes = {
    [`${BASE}/download/v${version}/update.json`]: { version, notes: "n", assets, ...extra },
    [`${BASE}/download/v${version}/SHA256SUMS`]: sums ?? Object.entries(files).map(([n, b]) => `${sha(b)}  ${n}`).join("\n") + "\n",
  };
  for (const [name, bytes] of Object.entries(files)) routes[`${BASE}/download/v${version}/${name}`] = bytes;
  return routes;
}

const X64_ASSETS = {
  appimage: "Frame-Control-linux-x86_64.AppImage",
  nsis: "Frame-Control-Setup-x64.exe",
  "mac-zip": "Frame-Control-mac-x64.zip",
};

test("a rollback downloads the installer for this copy's platform, and only that one", { skip: process.arch !== "x64" }, async () => {
  const files = { [X64_ASSETS.appimage]: Buffer.from("old appimage"), [X64_ASSETS.nsis]: Buffer.from("old setup"),
                  [X64_ASSETS["mac-zip"]]: Buffer.from("old zip"), "Frame-Control-linux-amd64.deb": Buffer.from("deb") };
  const s = serve(release("0.4.67", files));
  const dir = tmp();
  const origTmpdir = os.tmpdir;
  try {
    const r = await updater.releaseFor("0.4.67");
    // AppImage: swapped in place of the running file.
    const appImage = path.join(dir, "Frame-Control.AppImage");
    fs.writeFileSync(appImage, "new appimage");
    const start = await updater.prepare(r, { method: "appimage", appImage }, null, "0.4.68", { rollback: true });
    assert.strictEqual(typeof start, "function");
    assert.strictEqual(fs.readFileSync(appImage, "utf8"), "old appimage");
    assert.ok(s.seen.at(-1).endsWith(`/v0.4.67/${X64_ASSETS.appimage}`));
    // Windows: the installer for the older version, staged to run.
    os.tmpdir = () => dir;
    await updater.prepare(r, { method: "nsis" }, null, "0.4.68", { rollback: true });
    assert.ok(s.seen.at(-1).endsWith(`/v0.4.67/${X64_ASSETS.nsis}`));
    // macOS: the zip (unpacking needs macOS's ditto, so this stops after the verified download).
    await updater.prepare(r, { method: "mac-zip", bundle: path.join(dir, "Frame Control.app") }, null, "0.4.68", { rollback: true })
      .catch(() => {});
    assert.ok(s.seen.at(-1).endsWith(`/v0.4.67/${X64_ASSETS["mac-zip"]}`));
    assert.ok(!s.seen.some((u) => u.endsWith(".deb")));
    // A package install or source checkout can't replace itself: nothing is downloaded.
    const before = s.seen.length;
    await assert.rejects(updater.prepare(r, { method: "manual", why: "installed from a package" }, null, "0.4.68", { rollback: true }),
                         /installed from a package/);
    assert.strictEqual(s.seen.length, before);
  } finally {
    os.tmpdir = origTmpdir;
    s.restore();
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("a rollback refuses an installer whose digest differs from SHA256SUMS, or whose bytes differ", async () => {
  const name = updater.assetName("linux", process.arch, "appimage");
  const good = Buffer.from("old appimage");
  const dir = tmp();
  const appImage = path.join(dir, "F.AppImage");
  fs.writeFileSync(appImage, "current");
  // SHA256SUMS lists other bytes than update.json's digest: refused before any download.
  let s = serve(release("0.4.67", { [name]: good }, { sums: `${sha("tampered")}  ${name}\n` }));
  try {
    const r = await updater.releaseFor("0.4.67");
    const before = s.seen.length;
    await assert.rejects(updater.prepare(r, { method: "appimage", appImage }, null, "0.4.68", { rollback: true }),
                         /differs from SHA256SUMS/);
    assert.strictEqual(s.seen.length, before, "nothing downloaded");
    assert.strictEqual(fs.readFileSync(appImage, "utf8"), "current");
  } finally { s.restore(); }
  // SHA256SUMS without this installer: refused too.
  s = serve(release("0.4.67", { [name]: good }, { sums: `${sha(good)}  something-else\n` }));
  try {
    const r = await updater.releaseFor("0.4.67");
    await assert.rejects(updater.prepare(r, { method: "appimage", appImage }, null, "0.4.68", { rollback: true }),
                         /doesn't list/);
  } finally { s.restore(); }
  // Both lists agree but the served bytes are different: the download check refuses them.
  const routes = release("0.4.67", { [name]: good });
  routes[`${BASE}/download/v0.4.67/${name}`] = Buffer.from("swapped bytes");
  s = serve(routes);
  try {
    const r = await updater.releaseFor("0.4.67");
    await assert.rejects(updater.prepare(r, { method: "appimage", appImage }, null, "0.4.68", { rollback: true }),
                         /didn't match its SHA-256/);
    assert.strictEqual(fs.readFileSync(appImage, "utf8"), "current");
  } finally {
    s.restore();
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("a rollback must go to an older version, and an update to a newer one", async () => {
  const r = { version: "0.4.69", assets: [], sums: new Map() };
  await assert.rejects(updater.prepare(r, { method: "appimage", appImage: "/x" }, null, "0.4.68", { rollback: true }), /isn't older/);
  await assert.rejects(updater.prepare({ ...r, version: "0.4.68" }, { method: "appimage", appImage: "/x" }, null, "0.4.68",
                                       { rollback: true }), /isn't older/);
});

test("releaseFor needs SHA256SUMS and the version it asked for", async () => {
  const name = "Frame-Control-linux-x86_64.AppImage";
  let routes = release("0.4.67", { [name]: Buffer.from("x") });
  delete routes[`${BASE}/download/v0.4.67/SHA256SUMS`];
  let s = serve(routes);
  try { await assert.rejects(updater.releaseFor("0.4.67"), /has no SHA256SUMS/); } finally { s.restore(); }
  routes = release("0.4.67", { [name]: Buffer.from("x") });
  routes[`${BASE}/download/v0.4.67/update.json`].version = "0.4.66";
  s = serve(routes);
  try { await assert.rejects(updater.releaseFor("0.4.67"), /says it is 0.4.66/); } finally { s.restore(); }
  assert.throws(() => updater.parseSums("not a checksum list"), /malformed/);
  assert.strictEqual(updater.parseSums(`${"A".repeat(64)} *F.exe\r\n`).get("F.exe"), "a".repeat(64));
});

test("the rollback target: a withdrawal's rollback_to, then the version updated from, then the release list", async () => {
  const fetched = [];
  const fetchRelease = async (v) => { fetched.push(v); return { version: v, withdrawn: v === "0.4.62" }; };
  const listPrevious = async (current, skip) => { fetched.push(`list<${current} skip ${skip.join(",")}`); return "0.4.61"; };
  const pick = (o) => updater.rollbackTarget({ current: "0.4.68", fetchRelease, listPrevious, ...o });
  assert.strictEqual((await pick({ rollbackTo: "0.4.66", previous: "0.4.67" })).version, "0.4.66");
  assert.strictEqual((await pick({ previous: "0.4.67" })).version, "0.4.67");
  // A release that fails its checks stops the rollback; it doesn't quietly pick another one.
  const failing = async (v) => { if (v === "0.4.67") throw new Error("0.4.67 has no SHA256SUMS, so it can't be checked"); return { version: v }; };
  await assert.rejects(updater.rollbackTarget({ current: "0.4.68", previous: "0.4.67", fetchRelease: failing, listPrevious }),
                       /no SHA256SUMS/);
  const http500 = async (v) => { if (v === "0.4.65") throw new Error("HTTP 500 from github.com"); return { version: v }; };
  await assert.rejects(updater.rollbackTarget({ current: "0.4.68", rollbackTo: "0.4.65", previous: "0.4.67",
                                                fetchRelease: http500, listPrevious }), /HTTP 500/);
  // Never a newer or equal version, never a withdrawn one; the list skips what was tried.
  fetched.length = 0;
  assert.strictEqual((await pick({ rollbackTo: "0.4.69", previous: "0.4.62" })).version, "0.4.61");
  assert.deepStrictEqual(fetched, ["0.4.62", "list<0.4.68 skip 0.4.62", "0.4.61"]);
  assert.strictEqual((await pick({})).version, "0.4.61");
  await assert.rejects(updater.rollbackTarget({ current: "0.4.68", fetchRelease, listPrevious: async () => null }),
                       /no published release older than 0.4.68/);
});

test("offline, a rollback uses the kept copy; with nothing kept it says GitHub can't be reached", async () => {
  const offline = async () => { throw Object.assign(new Error("getaddrinfo ENOTFOUND github.com"), { offline: true }); };
  const stand = { version: "0.4.67", assets: [] };
  const r = await updater.rollbackTarget({ current: "0.4.68", previous: "0.4.67", fetchRelease: offline, listPrevious: offline,
                                           cached: (v) => (v === "0.4.67" ? stand : null) });
  assert.strictEqual(r, stand);
  await assert.rejects(updater.rollbackTarget({ current: "0.4.68", previous: "0.4.67", fetchRelease: offline,
                                                listPrevious: offline }), /ENOTFOUND/);
  // GitHub answered but the release failed its checks: the kept copy is NOT used (review finding).
  const failsChecks = async () => { throw new Error("0.4.67 has no SHA256SUMS, so it can't be checked"); };
  await assert.rejects(updater.rollbackTarget({ current: "0.4.68", previous: "0.4.67", fetchRelease: failsChecks,
                                                listPrevious: async () => null, cached: () => stand }), /no SHA256SUMS/);
});

test("a release withdrawn only in its update.json is skipped, and the next older one is used", async () => {
  const fetchRelease = async (v) => ({ version: v, withdrawn: v === "0.4.67" });
  const listPrevious = async (current, skip) => ["0.4.67", "0.4.66"].find((v) => !skip.includes(v)) || null;
  assert.strictEqual((await updater.rollbackTarget({ current: "0.4.68", fetchRelease, listPrevious })).version, "0.4.66");
});

test("the release list gives the newest older published release that isn't withdrawn or skipped", async () => {
  const s = serve({ "https://api.github.com/repos/saphid/frame-control/releases?per_page=50": [
    { tag_name: "v0.4.69", draft: false, prerelease: false },
    { tag_name: "v0.4.66", draft: true, prerelease: false },
    { tag_name: "v0.4.65", draft: false, prerelease: true },
    { tag_name: "v0.4.64", draft: false, prerelease: false, body: "> **WITHDRAWN:** broke installs\n\nNotes" },
    { tag_name: "v0.4.63", draft: false, prerelease: false },
    { tag_name: "v0.4.62", draft: false, prerelease: false },
    { tag_name: "untagged-123", draft: false, prerelease: false },
  ] });
  try {
    assert.strictEqual(await updater.previousPublished("0.4.68"), "0.4.63");
    assert.strictEqual(await updater.previousPublished("0.4.68", ["0.4.63"]), "0.4.62");
    assert.strictEqual(await updater.previousPublished("0.4.62"), null);
  } finally { s.restore(); }
});

test("an AppImage update keeps the replaced AppImage, and rolling back to it needs no network", async () => {
  const dir = tmp();
  const name = updater.assetName("linux", process.arch, "appimage");
  const appImage = path.join(dir, "Frame-Control.AppImage");
  fs.writeFileSync(appImage, "0.4.67 bytes");
  const cache = updater.rollbackCache(path.join(dir, "rollback"));
  let s = serve(release("0.4.68", { [name]: Buffer.from("0.4.68 bytes") }));
  try {
    const r = await updater.releaseFor("0.4.68");
    await updater.prepare(r, { method: "appimage", appImage }, null, "0.4.67", { cache });
    assert.strictEqual(fs.readFileSync(appImage, "utf8"), "0.4.68 bytes");
  } finally { s.restore(); }
  // GitHub unreachable: every request fails before any answer.
  s = serve({});
  const original = https.get;
  https.get = () => {
    const req = new EventEmitter();
    req.destroy = () => {};
    queueMicrotask(() => req.emit("error", Object.assign(new Error("getaddrinfo ENOTFOUND github.com"), { code: "ENOTFOUND" })));
    return req;
  };
  try {
    const target = await updater.rollbackTarget({ current: "0.4.68", previous: "0.4.67", cached: (v) => cache.entry(v, name) });
    assert.strictEqual(target.version, "0.4.67");
    await updater.prepare(target, { method: "appimage", appImage }, null, "0.4.68", { rollback: true, cache });
    assert.strictEqual(fs.readFileSync(appImage, "utf8"), "0.4.67 bytes");
    // A kept copy that changed since is not used.
    const kept = path.join(dir, "rollback", `0.4.67-${name}`);
    fs.writeFileSync(appImage, "0.4.68 bytes");
    fs.rmSync(kept); fs.writeFileSync(kept, "tampered");
    await assert.rejects(updater.prepare(target, { method: "appimage", appImage }, null, "0.4.68", { rollback: true, cache }),
                         /isn't kept on this computer/);
    assert.strictEqual(fs.readFileSync(appImage, "utf8"), "0.4.68 bytes");
  } finally {
    https.get = original;
    s.restore();
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("online, a kept copy is used only if it matches the release's checked digest", async () => {
  const dir = tmp();
  const name = updater.assetName("linux", process.arch, "appimage");
  const appImage = path.join(dir, "F.AppImage");
  fs.writeFileSync(appImage, "current");
  const cache = updater.rollbackCache(path.join(dir, "rollback"));
  fs.writeFileSync(path.join(dir, "src"), "a rebuilt 0.4.67");
  await cache.keep("0.4.67", name, path.join(dir, "src"), sha("a rebuilt 0.4.67"));
  const s = serve(release("0.4.67", { [name]: Buffer.from("published 0.4.67") }));
  try {
    const r = await updater.releaseFor("0.4.67");
    await updater.prepare(r, { method: "appimage", appImage }, null, "0.4.68", { rollback: true, cache });
    assert.strictEqual(fs.readFileSync(appImage, "utf8"), "published 0.4.67");
    assert.ok(s.seen.some((u) => u.endsWith(`/v0.4.67/${name}`)), "downloaded instead of the different kept copy");
  } finally {
    s.restore();
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("the cache keeps the two newest versions", async () => {
  const dir = tmp();
  const cache = updater.rollbackCache(path.join(dir, "rollback"));
  for (const v of ["0.4.60", "0.4.62", "0.4.61", "0.4.67"]) {
    fs.writeFileSync(path.join(dir, "src"), v);
    assert.ok(await cache.keep(v, "Frame-Control-Setup-x64.exe", path.join(dir, "src"), sha(v)));
  }
  assert.deepStrictEqual(fs.readdirSync(path.join(dir, "rollback")).sort(),
                         ["0.4.62-Frame-Control-Setup-x64.exe", "0.4.67-Frame-Control-Setup-x64.exe", "index.json"]);
  assert.ok(await cache.find("0.4.62", "Frame-Control-Setup-x64.exe"));
  assert.strictEqual(await cache.find("0.4.60", "Frame-Control-Setup-x64.exe"), null);
  fs.rmSync(dir, { recursive: true, force: true });
});

test("a withdrawn release is marked in its update.json; rollback_to must be older", async () => {
  const assets = [{ name: "F.exe", digest: `sha256:${"a".repeat(64)}` }];
  const w = updater.fromManifest({ version: "0.4.68", assets, withdrawn: true, rollback_to: "v0.4.67" });
  assert.deepStrictEqual([w.withdrawn, w.rollbackTo], [true, "0.4.67"]);
  assert.strictEqual(updater.fromManifest({ version: "0.4.68", assets, withdrawn: true, rollback_to: "0.4.69" }).rollbackTo, null);
  assert.strictEqual(updater.fromManifest({ version: "0.4.68", assets, withdrawn: "yes" }).withdrawn, false);
  assert.strictEqual(updater.fromManifest({ version: "0.4.68", assets, rollback_to: "0.4.67" }).rollbackTo, null);
  const s = serve({ [`${BASE}/download/v0.4.68/update.json`]: { version: "0.4.68", assets, withdrawn: true, rollback_to: "0.4.67" },
                    [`${BASE}/download/v0.4.67/update.json`]: { version: "0.4.67", assets } });
  try {
    assert.deepStrictEqual(await updater.withdrawal("0.4.68"), { version: "0.4.68", rollbackTo: "0.4.67" });
    assert.strictEqual(await updater.withdrawal("0.4.67"), null);
    assert.strictEqual(await updater.withdrawal("0.4.70"), null, "never published");
  } finally { s.restore(); }
});
