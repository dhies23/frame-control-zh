// Run by test/clipboard-image.test.js inside real Electron (not plain Node).
// Copies a PNG and a JPEG through writeImageToClipboard, reads each back with
// clipboard.read(), asks the OS clipboard tool what another app would see, and
// prints one JSON line: {"results": [...]} or {"error": "..."}.
const { app, clipboard, ClipboardItem, nativeImage } = require("electron");
const { execFile } = require("child_process");
const { writeImageToClipboard } = require("../../clipboard-image");

// What a non-Electron app sees on the clipboard. Async: the main process must
// keep serving the X selection while xclip asks for it.
function osView() {
  const run = (cmd, args) => new Promise(resolve => execFile(cmd, args, { timeout: 15000 }, (err, stdout) => resolve(err ? `unavailable: ${err.message}` : stdout.trim())));
  if (process.platform === "linux") return run("xclip", ["-selection", "clipboard", "-t", "TARGETS", "-o"]);
  if (process.platform === "darwin") return run("osascript", ["-e", "clipboard info"]);
  if (process.platform === "win32") {
    return run("powershell.exe", ["-NoProfile", "-STA", "-Command",
      "Add-Type -AssemblyName System.Windows.Forms; $i = [System.Windows.Forms.Clipboard]::GetImage(); if ($i) { \"$($i.Width)x$($i.Height)\" } else { 'no image' }"]);
  }
  return Promise.resolve("unsupported platform");
}

async function roundTrip(format) {
  const width = 37, height = 23;
  const pixels = Buffer.alloc(width * height * 4);
  for (let i = 0; i < pixels.length; i += 4) pixels.set([40, 120, 200, 255], i); // BGRA
  const source = nativeImage.createFromBitmap(pixels, { width, height });
  const bytes = new Uint8Array(format === "jpeg" ? source.toJPEG(90) : source.toPNG());
  await writeImageToClipboard({ clipboard, ClipboardItem, nativeImage }, bytes);
  const items = await clipboard.read();
  const item = items.find(it => it.types.includes("image/png"));
  if (!item) return { format, types: items.flatMap(it => it.types) };
  const back = nativeImage.createFromBuffer(Buffer.from(await (await item.getType("image/png")).arrayBuffer()));
  return { format, types: item.types, size: back.getSize(), os: await osView() };
}

app.whenReady().then(async () => {
  try {
    const results = [await roundTrip("png"), await roundTrip("jpeg")];
    let rejected = null;
    try { await writeImageToClipboard({ clipboard, ClipboardItem, nativeImage }, new Uint8Array([1, 2, 3])); }
    catch (err) { rejected = err.message; }
    console.log(JSON.stringify({ electron: process.versions.electron, platform: process.platform, results, rejected }));
  } catch (err) {
    console.log(JSON.stringify({ error: String(err && err.stack || err) }));
  }
  app.quit();
});
