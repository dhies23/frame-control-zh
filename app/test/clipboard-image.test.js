const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { execFile } = require("node:child_process");
const { writeImageToClipboard } = require("../clipboard-image");

// Electron 44's clipboard surface: async write() with ClipboardItems, no writeImage (#919).
function fakeElectron({ empty = false, writeError = null } = {}) {
  const writes = [];
  class ClipboardItem {
    constructor(items) { this.items = items; this.types = Object.keys(items); }
  }
  const clipboard = {
    write: async items => {
      if (writeError) throw writeError;
      writes.push(items);
    },
  };
  const nativeImage = {
    createFromBuffer: buf => ({ isEmpty: () => empty, toPNG: () => Buffer.concat([Buffer.from("PNG:"), buf]) }),
  };
  return { electron: { clipboard, ClipboardItem, nativeImage }, writes };
}

test("writes the image as one image/png ClipboardItem", async () => {
  const { electron, writes } = fakeElectron();
  await writeImageToClipboard(electron, new Uint8Array([0xff, 0xd8, 0xff]));
  assert.equal(writes.length, 1);
  assert.equal(writes[0].length, 1);
  const [item] = writes[0];
  assert.ok(item instanceof electron.ClipboardItem);
  assert.deepEqual(item.types, ["image/png"]);
  const blob = item.items["image/png"];
  assert.equal(blob.type, "image/png");
  assert.deepEqual(Buffer.from(await blob.arrayBuffer()), Buffer.from([...Buffer.from("PNG:"), 0xff, 0xd8, 0xff]));
});

test("rejects bytes that are not an image without touching the clipboard", async () => {
  const { electron, writes } = fakeElectron({ empty: true });
  await assert.rejects(writeImageToClipboard(electron, new Uint8Array([1, 2, 3])), /not an image/);
  assert.equal(writes.length, 0);
});

test("a failed clipboard write reaches the caller", async () => {
  const { electron } = fakeElectron({ writeError: new Error("clipboard busy") });
  await assert.rejects(writeImageToClipboard(electron, new Uint8Array([1])), /clipboard busy/);
});

test("main.js calls no clipboard helper Electron 44 removed", () => {
  const main = fs.readFileSync(path.join(__dirname, "..", "main.js"), "utf8");
  const removed = /clipboard\.(availableFormats|readBookmark|writeBookmark|readBuffer|writeBuffer|readFindText|writeFindText|readHTML|writeHTML|readImage|writeImage|readRTF|writeRTF)\b/g;
  assert.deepEqual(main.match(removed) || [], []);
  assert.match(main, /writeImageToClipboard\(\{ clipboard, ClipboardItem, nativeImage \}, bytes\)/);
  const pkg = JSON.parse(fs.readFileSync(path.join(__dirname, "..", "package.json"), "utf8"));
  assert.ok(pkg.build.files.includes("clipboard-image.js"), "clipboard-image.js must ship in the packaged app");
});

// Real Electron, when it is installed (npm ci in app/) and there is a display.
function electronBinary() {
  try { return require("electron"); } catch { return null; }
}
const binary = electronBinary();
const hasDisplay = process.platform !== "linux" || !!(process.env.DISPLAY || process.env.WAYLAND_DISPLAY);
test("real Electron copies PNG and JPEG captures as a PNG image", { skip: !binary ? "electron is not installed" : !hasDisplay ? "no display (try xvfb-run)" : false, timeout: 60000 }, async () => {
  const env = { ...process.env };
  delete env.ELECTRON_RUN_AS_NODE;
  const args = [...(process.platform === "linux" ? ["--no-sandbox"] : []), path.join(__dirname, "electron", "clipboard-image-roundtrip.js")];
  const stdout = await new Promise((resolve, reject) => {
    execFile(binary, args, { env, timeout: 50000 }, (err, out, errOut) => err ? reject(new Error(`${err.message}\n${errOut}`)) : resolve(out));
  });
  const line = stdout.split("\n").find(l => l.startsWith("{"));
  assert.ok(line, `no result from Electron:\n${stdout}`);
  const report = JSON.parse(line);
  console.log(JSON.stringify(report));
  assert.equal(report.error, undefined, report.error);
  for (const r of report.results) {
    assert.ok(r.types.includes("image/png"), `${r.format}: clipboard holds ${r.types}`);
    assert.deepEqual(r.size, { width: 37, height: 23 }, `${r.format}: image size changed`);
  }
  assert.equal(report.rejected, "not an image");
});
