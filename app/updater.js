// Update checks and self-update for the desktop app (docs/releasing.md).
//
// The newest version is GitHub's "latest" release of saphid/frame-control. Drafts
// and pre-releases never count, so a build reaches people only when the
// maintainer publishes it after testing (scripts/publish-release.sh). That
// script attaches update.json (version, notes, each asset's SHA-256), read
// through github.com's latest/download link: the REST API allows only 60
// unauthenticated requests an hour per IP address, shared by everyone behind
// the same router, so it's only the fallback.
//
// Every download is checked against the SHA-256 digest GitHub records for the
// asset before anything is replaced. How the update is applied:
//   macOS     the .zip: unpacked next to the running app, swapped in by a small
//             script once the app has quit, then reopened.
//   Windows   the NSIS installer, run silently over the current install; it
//             reopens the app. A copy unpacked from the .zip is updated by hand.
//   Linux     the AppImage replaces itself; .deb installs are updated by hand.
// When the app can't update itself it opens the release page instead.
//
// Rolling back installs an older published release the same way, after checking the
// installer's digest in that release's update.json against its SHA256SUMS too. The
// previous AppImage, and the Windows installers and macOS zips the updater downloaded, are kept in
// a small cache so a rollback to them works at once and offline. A release can be
// withdrawn (scripts/withdraw-release.py): its update.json then says so, and copies
// running it offer the rollback (docs/releasing.md).
const { execFile, spawn } = require("child_process");
const crypto = require("crypto");
const fs = require("fs");
const https = require("https");
const os = require("os");
const path = require("path");
const { Transform } = require("stream");
const { pipeline } = require("stream/promises");

const REPO = "saphid/frame-control";  // renamed from saphid/steam-frame; GitHub redirects the old name
const LATEST = `https://api.github.com/repos/${REPO}/releases/latest`;
const MANIFEST = `https://github.com/${REPO}/releases/latest/download/update.json`;
const RELEASES = `https://github.com/${REPO}/releases`;
const API_RELEASES = `https://api.github.com/repos/${REPO}/releases`;

// "0.3.1" or "v0.3.1" -> [0, 3, 1]; pre-release suffixes sort before the release.
function parseVersion(v) {
  const m = String(v || "").trim().replace(/^v/i, "").match(/^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$/);
  return m ? { nums: [+m[1], +m[2], +m[3]], pre: m[4] || null } : null;
}

function isNewer(candidate, current) {
  const a = parseVersion(candidate), b = parseVersion(current);
  if (!a || !b) return false;
  for (let i = 0; i < 3; i++) if (a.nums[i] !== b.nums[i]) return a.nums[i] > b.nums[i];
  if (a.pre === b.pre) return false;
  if (!a.pre) return true;   // 1.0.0 is newer than 1.0.0-beta
  if (!b.pre) return false;
  return a.pre > b.pre;
}

// The asset this copy of the app updates from, by the names electron-builder gives them.
function assetName(platform, arch, method) {
  if (method === "mac-zip") return `Frame-Control-mac-${arch}.zip`;
  if (method === "nsis") return `Frame-Control-Setup-${arch}.exe`;
  if (method === "appimage") return `Frame-Control-linux-${arch === "x64" ? "x86_64" : arch}.AppImage`;
  return null;
}

// How this copy can update itself: mac-zip, nsis, appimage, or manual (with why).
function updateMethod({ platform, isPackaged, execPath, env, exists, writable }) {
  if (!isPackaged) return { method: "manual", why: "正在从源码目录运行" };
  if (platform === "darwin") {
    const bundle = macBundle(execPath);
    if (!bundle) return { method: "manual", why: "找不到应用包" };
    if (bundle.includes("/AppTranslocation/") || bundle.startsWith("/Volumes/")) {
      return { method: "manual", why: "请先把 Frame Control 移到「应用程序」" };
    }
    if (!writable(path.dirname(bundle))) return { method: "manual", why: `${path.dirname(bundle)} 不可写` };
    return { method: "mac-zip", bundle };
  }
  if (platform === "win32") {
    // electron-builder's NSIS install puts its uninstaller next to the app.
    const dir = path.dirname(execPath);
    if (exists(path.join(dir, "Uninstall Frame Control.exe"))) return { method: "nsis" };
    return { method: "manual", why: "不是用安装程序安装的" };
  }
  if (platform === "linux" && env.APPIMAGE) {
    if (!writable(path.dirname(env.APPIMAGE))) return { method: "manual", why: "AppImage 所在文件夹不可写" };
    return { method: "appimage", appImage: env.APPIMAGE };
  }
  return { method: "manual", why: "由软件包安装" };
}

function macBundle(execPath) {
  if (typeof execPath !== "string") return null;
  const i = execPath.indexOf(".app/Contents/MacOS/");
  return i < 0 ? null : execPath.slice(0, i + 4);
}

const MAX_JSON_BYTES = 2 * 1024 * 1024;

function get(url, { headers = {}, timeout = 20000, redirects = 5 } = {}) {
  return new Promise((resolve, reject) => {
    const req = https.get(url, { headers: { "user-agent": "FrameControl-updater", ...headers }, timeout }, (res) => {
      if ([301, 302, 303, 307, 308].includes(res.statusCode) && res.headers.location && redirects > 0) {
        res.resume();
        let next;
        try { next = new URL(res.headers.location, url); } catch (e) { return reject(e); }
        if (next.protocol !== "https:") return reject(new Error("拒绝非 HTTPS 重定向"));
        return resolve(get(next.href, { headers, timeout, redirects: redirects - 1 }));
      }
      if (res.statusCode !== 200) { res.resume(); return reject(new Error(`HTTP ${res.statusCode} from ${new URL(url).host}`)); }
      resolve(res);
    });
    req.on("timeout", () => req.destroy(new Error("timed out")));
    // GitHub couldn't be reached at all (not an HTTP error): only then may a rollback
    // fall back to a kept installer (rollbackTarget).
    req.on("error", (e) => { if (e && typeof e === "object") e.offline = true; reject(e); });
  });
}

async function getBody(url, headers) {
  const res = await get(url, { headers });
  const chunks = [];
  let bytes = 0;
  try {
    for await (const chunk of res) {
      const buf = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
      bytes += buf.length;
      if (bytes > MAX_JSON_BYTES) {
        res.destroy();
        throw new Error("update metadata response too large");
      }
      chunks.push(buf);
    }
  } catch (e) {
    // The connection dropped or stalled after the headers: GitHub couldn't be reached either.
    if (e && typeof e === "object" && e.message !== "update metadata response too large") e.offline = true;
    throw e;
  }
  return Buffer.concat(chunks).toString("utf8");
}

async function getJson(url, headers) {
  return JSON.parse(await getBody(url, headers));
}

// The release page the banner links to. update.json for 0.4.0 carried the draft's
// address (releases/tag/untagged-...), which is dead once the release is published,
// and a page from the manifest could also be steered elsewhere (e.g. tag/..\..\other/repo
// normalizes to another repository) before shell.openExternal. So the given page is
// ignored: the link is always this repository's tag page, built from a valid version.
function releasePage(version) {
  const v = parseVersion(version);
  if (!v) return RELEASES;
  return `${RELEASES}/tag/v${v.nums.join(".")}${v.pre ? "-" + v.pre : ""}`;
}

// update.json and the API's release both become { version, notes, page, assets }.
function fromManifest(m) {
  if (!m || typeof m !== "object" || Array.isArray(m) || !parseVersion(m.version) || !Array.isArray(m.assets)) {
    throw new Error("update.json 格式错误");
  }
  const version = String(m.version).trim().replace(/^v/i, "");
  const base = `https://github.com/${REPO}/releases/download/v${version}/`;
  const assets = m.assets.map((a) => {
    if (!a || typeof a !== "object" || typeof a.name !== "string" || !a.name) {
      throw new Error("update.json 格式错误");
    }
    return {
      name: a.name,
      url: base + encodeURIComponent(a.name),
      size: typeof a.size === "number" && Number.isFinite(a.size) && a.size >= 0 ? a.size : 0,
      digest: typeof a.digest === "string" ? a.digest : null,
    };
  });
  // A withdrawn release (scripts/withdraw-release.py) is never offered, and copies running
  // it offer a rollback, to rollback_to when that names an older version.
  const withdrawn = m.withdrawn === true;
  const rollbackTo = withdrawn && parseVersion(m.rollback_to) && isNewer(version, m.rollback_to)
    ? String(m.rollback_to).trim().replace(/^v/i, "") : null;
  return { version, notes: String(m.notes || "").slice(0, 4000),
           page: releasePage(version),
           // Assets always come from this repository's release, whatever the manifest says.
           assets, withdrawn, rollbackTo };
}

function fromApi(r) {
  if (!r || typeof r !== "object" || Array.isArray(r)) throw new Error("GitHub 发行版响应格式错误");
  if (r.draft || r.prerelease) throw new Error("GitHub 返回了未发布的发行版");
  const version = String(r.tag_name || "").trim().replace(/^v/i, "");
  const rawAssets = Array.isArray(r.assets) ? r.assets : [];
  const assets = rawAssets
    .filter((a) => a && typeof a === "object" && typeof a.name === "string" && typeof a.browser_download_url === "string")
    .map((a) => ({ name: a.name, url: a.browser_download_url, size: a.size,
                   digest: typeof a.digest === "string" ? a.digest : null }));
  return { version, notes: String(r.body || "").slice(0, 4000),
           page: releasePage(version),
           assets, withdrawn: WITHDRAWN_NOTE.test(String(r.body || "")), rollbackTo: null };
}

// The notice scripts/withdraw-release.py puts first in a withdrawn release's notes
// (scripts/publish-release.sh refuses a draft that starts with it).
const WITHDRAWN_NOTE = /^\s*> \*\*WITHDRAWN/;

async function latestRelease() {
  try {
    return fromManifest(await getJson(MANIFEST));
  } catch (e) {
    if (!/HTTP 404/.test(e.message)) throw e;  // releases before update.json existed
  }
  return fromApi(await getJson(LATEST, { accept: "application/vnd.github+json" }));
}

// Whether the release this copy is running has been withdrawn: its own update.json,
// read like the latest one (no REST API). null for a version that was never published.
async function withdrawal(current) {
  const v = parseVersion(current);
  if (!v) return null;
  let m;
  try {
    m = fromManifest(await getJson(`${RELEASES}/download/v${encodeURIComponent(String(current).replace(/^v/i, ""))}/update.json`));
  } catch (e) {
    if (/HTTP 404/.test(e.message)) return null;
    throw e;
  }
  return m.withdrawn ? { version: m.version, rollbackTo: m.rollbackTo } : null;
}

// A published release by version, for a rollback: its update.json (or the REST API for
// one without), plus its SHA256SUMS, which every installer's digest must match too.
async function releaseFor(version) {
  const parsed = parseVersion(version);
  if (!parsed) throw new Error(`${version} 不是有效版本号`);
  const v = String(version).trim().replace(/^v/i, "");
  const base = `${RELEASES}/download/v${encodeURIComponent(v)}/`;
  let release;
  try {
    release = fromManifest(await getJson(base + "update.json"));
  } catch (e) {
    if (!/HTTP 404/.test(e.message)) throw e;
    release = fromApi(await getJson(`${API_RELEASES}/tags/v${encodeURIComponent(v)}`,
                                    { accept: "application/vnd.github+json" }));
  }
  if (release.version !== v) throw new Error(`版本 ${v} 的发布信息显示是 ${release.version}`);
  let sums;
  try {
    sums = parseSums(await getBody(base + "SHA256SUMS"));
  } catch (e) {
    if (/HTTP 404/.test(e.message)) throw new Error(`${v} 没有 SHA256SUMS，无法校验`);
    throw e;
  }
  return { ...release, sums };
}

// "<64 hex>  <name>" lines, as scripts/release-checksums.py writes them.
function parseSums(text) {
  const sums = new Map();
  for (const line of String(text).split(/\r?\n/)) {
    const m = /^([0-9a-fA-F]{64}) [ *]?(\S.*)$/.exec(line.trim());
    if (m) sums.set(m[2], m[1].toLowerCase());
  }
  if (!sums.size) throw new Error("SHA256SUMS 为空或格式错误");
  return sums;
}

// A rollback's installer must have the same digest in update.json (or GitHub's
// record) and in SHA256SUMS; download() then checks the bytes against it.
function checkSums(release, asset) {
  if (!release.sums) return;  // an offline rollback to a cached copy: checked against the cache
  const want = release.sums.get(asset.name);
  if (!want) throw new Error(`版本 ${release.version} 的 SHA256SUMS 中没有列出 ${asset.name}`);
  if (String(asset.digest || "").toLowerCase() !== `sha256:${want}`) {
    throw new Error(`${asset.name}的摘要与 SHA256SUMS 中记录的不一致，对应版本 ${release.version}；未做任何更改`);
  }
}

// The newest published release older than `current` that isn't withdrawn or
// skipped. One REST API request, only when the app doesn't know which version came before.
async function previousPublished(current, skip = []) {
  const list = await getJson(`${API_RELEASES}?per_page=50`, { accept: "application/vnd.github+json" });
  if (!Array.isArray(list)) throw new Error("GitHub 的发布列表格式错误");
  let best = null;
  for (const r of list) {
    if (!r || typeof r !== "object" || r.draft || r.prerelease) continue;
    const v = String(r.tag_name || "").trim().replace(/^v/i, "");
    if (!parseVersion(v) || !isNewer(current, v) || skip.includes(v)) continue;
    if (WITHDRAWN_NOTE.test(String(r.body || ""))) continue;
    if (!best || isNewer(v, best)) best = v;
  }
  return best;
}

// Which release to roll back to: a withdrawn release's rollback_to, then the version
// this copy updated from, then the newest older published release. Returns the release
// (with its SHA256SUMS), or a cached copy's stand-in when GitHub can't be reached.
async function rollbackTarget({ current, rollbackTo = null, previous = null, skip = [], cached = () => null,
                                fetchRelease = releaseFor, listPrevious = previousPublished }) {
  const tried = new Set();
  const candidates = [rollbackTo, previous].filter((v) => v && parseVersion(v) && isNewer(current, v));
  // Only a withdrawn release is passed over. Any failure stops the rollback with its reason,
  // rather than quietly installing another version: a kept copy stands in only when GitHub
  // can't be reached, never when it answers and the release fails its checks.
  const attempt = async (v) => {
    if (tried.has(v) || skip.includes(v)) return null;
    tried.add(v);
    try {
      const r = await fetchRelease(v);
      return r.withdrawn ? null : r;
    } catch (e) {
      const c = e && e.offline ? cached(v) : null;
      if (c) return c;
      throw e;
    }
  };
  for (const v of candidates) {
    const r = await attempt(v);
    if (r) return r;
  }
  // The release list may name a release whose update.json says it was withdrawn: skip it
  // and ask for the next older one.
  for (let i = 0; i < 5; i++) {
    const v = await listPrevious(current, [...skip, ...tried]);
    if (!v || tried.has(v)) break;
    const r = await attempt(v);
    if (r) return r;
  }
  throw new Error(`没有早于 ${current} 的已发布版本可回滚`);
}

// Kept installers for instant, offline rollbacks: <userData>/rollback, with an index of
// each file's version and SHA-256. At most KEEP_CACHED files; the newest stay.
const KEEP_CACHED = 2;
function rollbackCache(dir) {
  const indexFile = path.join(dir, "index.json");
  const readIndex = () => {
    try {
      const list = JSON.parse(fs.readFileSync(indexFile, "utf8"));
      return Array.isArray(list) ? list.filter((e) => e && parseVersion(e.version) && typeof e.name === "string"
        && /^[0-9a-f]{64}$/.test(e.sha256) && typeof e.file === "string" && path.basename(e.file) === e.file) : [];
    } catch { return []; }
  };
  const writeIndex = (list) => {
    fs.writeFileSync(indexFile + ".tmp", JSON.stringify(list, null, 1));
    fs.renameSync(indexFile + ".tmp", indexFile);
  };
  return {
    dir,
    // Copies a verified file in (a copy, not a link: the source may later change in place).
    // Never throws: a failed copy only costs the offline rollback.
    async keep(version, name, src, sha256) {
      try {
        fs.mkdirSync(dir, { recursive: true });
        const file = `${version}-${name}`;
        const dest = path.join(dir, file);
        fs.rmSync(dest, { force: true });
        fs.copyFileSync(src, dest);
        let list = readIndex().filter((e) => !(e.version === version && e.name === name));
        list.push({ version, name, file, sha256 });
        list.sort((a, b) => (isNewer(a.version, b.version) ? -1 : isNewer(b.version, a.version) ? 1 : 0));
        for (const old of list.slice(KEEP_CACHED)) fs.rmSync(path.join(dir, old.file), { force: true });
        writeIndex(list.slice(0, KEEP_CACHED));
        return true;
      } catch { return false; }
    },
    // The cached file for this version and asset, if its bytes still match the index.
    async find(version, name) {
      const e = readIndex().find((x) => x.version === version && x.name === name);
      if (!e) return null;
      const file = path.join(dir, e.file);
      try {
        if ((await sha256File(file)) !== e.sha256) return null;
      } catch { return null; }
      return { ...e, path: file };
    },
    // A stand-in release for a cached file, when GitHub can't be reached.
    entry(version, name) {
      const e = readIndex().find((x) => x.version === version && x.name === name);
      return e ? { version, notes: "", page: releasePage(version), withdrawn: false, rollbackTo: null, sums: null,
                   assets: [{ name, url: null, size: 0, digest: `sha256:${e.sha256}` }] } : null;
    },
  };
}

async function sha256File(file) {
  const hash = crypto.createHash("sha256");
  await pipeline(fs.createReadStream(file), hash);
  return hash.digest("hex");
}

// Puts the installer at dest: a cached copy whose digest matches, else a download.
async function fetchAsset(asset, dest, onProgress, cache, version) {
  const m = /^sha256:([0-9a-f]{64})$/i.exec(asset.digest || "");
  const hit = cache && m && await cache.find(version, asset.name);
  if (hit && hit.sha256 === m[1].toLowerCase()) {
    fs.copyFileSync(hit.path, dest, fs.constants.COPYFILE_EXCL);
    if ((await sha256File(dest)) === hit.sha256) { if (onProgress) onProgress(1, 1); return; }
    fs.rmSync(dest, { force: true });
  }
  if (!asset.url) throw new Error(`${asset.name} for ${version} 未保存在本机，而且连不上 GitHub`);
  await download(asset, dest, onProgress);
}

async function download(asset, dest, onProgress) {
  const m = /^sha256:([0-9a-f]{64})$/i.exec(asset.digest || "");
  if (!m) throw new Error(`GitHub 没有 ${asset.name}，无法校验`);
  const expectedSha = m[1].toLowerCase();
  const res = await get(asset.url, { timeout: 60000 });
  const headerLen = Number(res.headers["content-length"]);
  const assetSize = Number(asset.size);
  const total = (Number.isFinite(headerLen) && headerLen > 0) ? headerLen
    : (Number.isFinite(assetSize) && assetSize > 0 ? assetSize : 0);
  const hash = crypto.createHash("sha256");
  // "wx": a new file only, never through an existing file or symlink at that path.
  const out = fs.createWriteStream(dest, { mode: 0o755, flags: "wx" });
  let opened = false;
  out.on("open", () => { opened = true; });
  let done = 0;
  const meter = new Transform({
    transform(chunk, _encoding, callback) {
      try {
        hash.update(chunk);
        done += chunk.length;
        if (onProgress) onProgress(done, total);
        callback(null, chunk);
      } catch (err) {
        callback(err);
      }
    },
  });
  try {
    await pipeline(res, meter, out);
    if (res.complete === false) {
      throw new Error(`${asset.name} 下载被中断，未做任何更改`);
    }
    if (hash.digest("hex") !== expectedSha) {
      throw new Error(`${asset.name} 的 SHA-256 不匹配，未做任何更改`);
    }
  } catch (e) {
    if (opened) {
      try { fs.rmSync(dest, { force: true }); } catch {}
    }
    throw e;
  }
}

const run = (cmd, args) => new Promise((resolve, reject) =>
  execFile(cmd, args, { timeout: 120000 }, (err, stdout, stderr) => err ? reject(new Error((stderr || err.message).trim())) : resolve(stdout)));

// Waits for this process to exit, swaps the new bundle in (putting the old one
// back if that fails), and reopens the app.
const MAC_SWAP = `set -u
pid="$1"; app="$2"; new="$3"; stage="$4"
while kill -0 "$pid" 2>/dev/null; do sleep 0.2; done
old="$stage/old.app"
if mv "$app" "$old"; then
  if mv "$new" "$app"; then rm -rf "$old"; else mv "$old" "$app"; fi
fi
rm -rf "$stage"
open "$app"
`;

// The installer this copy needs from a release; for a rollback, also checked against SHA256SUMS.
function pickAsset(release, method, opts) {
  const name = assetName(process.platform, process.arch, method);
  const asset = release.assets.find((a) => a.name === name);
  if (!asset) throw new Error(`发行版中没有 ${name}`);
  if (opts.rollback) checkSums(release, asset);
  return asset;
}

async function applyMac(release, bundle, onProgress, opts = {}) {
  const asset = pickAsset(release, "mac-zip", opts);
  // Staged beside the app, so the final move stays on one volume.
  const stage = fs.mkdtempSync(path.join(path.dirname(bundle), ".frame-control-update-"));
  try {
    const zip = path.join(stage, asset.name);
    await fetchAsset(asset, zip, onProgress, opts.cache, release.version);
    if (opts.cache && !opts.rollback) await opts.cache.keep(release.version, asset.name, zip, asset.digest.slice(7).toLowerCase());
    await run("/usr/bin/ditto", ["-x", "-k", zip, stage]);
    fs.rmSync(zip, { force: true });
    const name = fs.readdirSync(stage).find((n) => {
      if (!n.endsWith(".app")) return false;
      try { return fs.lstatSync(path.join(stage, n)).isDirectory(); } catch { return false; }
    });
    if (!name) throw new Error("下载内容里没有应用");
    const fresh = path.join(stage, name);
    const version = (await run("/usr/bin/plutil", ["-extract", "CFBundleShortVersionString", "raw",
                                                   path.join(fresh, "Contents", "Info.plist")])).trim();
    if (version !== release.version) throw new Error(`下载的版本是 ${version}, not ${release.version}`);
    const script = path.join(stage, "swap.sh");
    fs.writeFileSync(script, MAC_SWAP);
    return () => spawn("/bin/sh", [script, String(process.pid), bundle, fresh, stage],
                       { detached: true, stdio: "ignore" }).unref();
  } catch (e) {
    try { fs.rmSync(stage, { recursive: true, force: true }); } catch {}
    throw e;
  }
}

async function applyNsis(release, onProgress, opts = {}) {
  const asset = pickAsset(release, "nsis", opts);
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "frame-control-update-"));
  try {
    const exe = path.join(dir, asset.name);
    await fetchAsset(asset, exe, onProgress, opts.cache, release.version);
    // Kept so a later rollback to this version needs no download.
    if (opts.cache && !opts.rollback) await opts.cache.keep(release.version, asset.name, exe, asset.digest.slice(7).toLowerCase());
    // /S: silent, into the existing install. --force-run: open the app afterwards.
    return () => spawn(exe, ["--updated", "/S", "--force-run"], { detached: true, stdio: "ignore" }).unref();
  } catch (e) {
    try { fs.rmSync(dir, { recursive: true, force: true }); } catch {}
    throw e;
  }
}

async function applyAppImage(release, appImage, onProgress, opts = {}) {
  const asset = pickAsset(release, "appimage", opts);
  // A private folder beside the AppImage, so the final rename stays on one filesystem.
  const stage = fs.mkdtempSync(path.join(path.dirname(appImage), ".frame-control-update-"));
  try {
    const next = path.join(stage, asset.name);
    await fetchAsset(asset, next, onProgress, opts.cache, release.version);
    fs.chmodSync(next, 0o755);
    // The AppImage being replaced is kept, so rolling back to it is instant and offline.
    if (opts.cache && !opts.rollback && opts.current) {
      await opts.cache.keep(opts.current, asset.name, appImage, await sha256File(appImage));
    }
    fs.renameSync(next, appImage);  // the running copy keeps its open file
  } finally {
    try { fs.rmSync(stage, { recursive: true, force: true }); } catch {}
  }
  // Without FUSE the AppImage runs extracted (--appimage-extract-and-run, which isn't passed
  // on to the app); a FUSE mount lives under /tmp/.mount_*. Keep the same mode on restart.
  const extracted = process.env.APPIMAGE_EXTRACT_AND_RUN === "1" || !process.execPath.includes("/.mount_");
  const env = { ...process.env, APPIMAGE: appImage, ...(extracted ? { APPIMAGE_EXTRACT_AND_RUN: "1" } : {}) };
  // Started only once this process has exited, or the new copy would lose the single-instance lock.
  return () => spawn("/bin/sh", ["-c", 'while kill -0 "$1" 2>/dev/null; do sleep 0.2; done; exec "$2"',
                                 "sh", String(process.pid), appImage], { detached: true, stdio: "ignore", env }).unref();
}

// Downloads and prepares the update, or with { rollback: true } the older release;
// returns a function that starts the swap, to be called just before the app quits.
// opts.cache (rollbackCache) keeps installers for later rollbacks and supplies them.
async function prepare(release, how, onProgress, current, opts = {}) {
  if (opts.rollback) {
    if (!isNewer(current, release.version)) throw new Error(`${release.version} 不早于 ${current}`);
  } else if (!isNewer(release.version, current)) {
    throw new Error(`${release.version} 不新于 ${current}`);
  }
  const o = { ...opts, current };
  if (how.method === "mac-zip") return applyMac(release, how.bundle, onProgress, o);
  if (how.method === "nsis") return applyNsis(release, onProgress, o);
  if (how.method === "appimage") return applyAppImage(release, how.appImage, onProgress, o);
  throw new Error(how.why || "此副本无法自行更新");
}

function writable(dir) {
  try { fs.accessSync(dir, fs.constants.W_OK); return true; } catch { return false; }
}

module.exports = { REPO, RELEASES, parseVersion, isNewer, assetName, updateMethod, macBundle, latestRelease,
                   fromManifest, fromApi, withdrawal, releaseFor, parseSums, checkSums, previousPublished, rollbackTarget,
                   rollbackCache, releasePage, download, prepare, writable };
