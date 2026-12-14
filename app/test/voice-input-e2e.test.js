// Voice input end to end, on the computer it runs on: the real local server downloads
// and verifies the speech model (ui/frame_voice.py), and real Electron turns a short
// recording, played through Chromium's fake microphone, into text with the page's own
// voice input. CI runs it on Windows (.github/workflows/checks.yml, voice-windows).
// It downloads 44 MB from Hugging Face, so it only runs with FRAME_VOICE_E2E=1.
//   FRAME_VOICE_E2E=1 node --test app/test/voice-input-e2e.test.js   (Linux: under xvfb-run)
const test = require("node:test");
const assert = require("node:assert/strict");
const { spawn, spawnSync } = require("node:child_process");
const fs = require("node:fs");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");

const ROOT = path.resolve(__dirname, "..", "..");
const KEY = "voice-e2e";

function electronBinary() {
  try { return require("electron"); } catch { return null; }
}
const binary = electronBinary();
const hasDisplay = process.platform !== "linux" || !!process.env.DISPLAY || !!process.env.WAYLAND_DISPLAY;
const skip = process.env.FRAME_VOICE_E2E !== "1" ? "set FRAME_VOICE_E2E=1 (downloads the 44 MB speech model)"
  : !binary ? "electron is not installed" : !hasDisplay ? "no display (try xvfb-run)" : false;

const freePort = () => new Promise((resolve, reject) => {
  const s = net.createServer().listen(0, "127.0.0.1", () => { const { port } = s.address(); s.close(() => resolve(port)); });
  s.on("error", reject);
});

async function api(port, pathname, body) {
  const res = await fetch(`http://127.0.0.1:${port}${pathname}`, {
    method: body ? "POST" : "GET", body: body ? JSON.stringify(body) : undefined,
    headers: { "X-Frame-UI": KEY, "Content-Type": "application/json" },
  });
  return res.json();
}

test("voice input turns speech into text on this computer, with the downloaded model", { skip, timeout: 600000 }, async t => {
  const data = fs.mkdtempSync(path.join(os.tmpdir(), "frame-voice-e2e-"));
  const port = await freePort();
  const env = { ...process.env, FRAME_CONTROL_DATA_DIR: data, FRAME_UI_KEY: KEY, FRAME_ALIAS: "frame-voice-e2e.invalid",
                FRAME_CONTROL_TELEMETRY: "0", FRAME_CONTROL_NO_UPDATE_CHECK: "1", FRAME_COMPAT_DB_URL: "http://127.0.0.1:9",
                FRAME_COMPAT_SEARCH_REPORTS: "0", PYTHONDONTWRITEBYTECODE: "1" };
  const python = process.env.PYTHON || (process.platform === "win32" ? "python" : "python3");
  const server = spawn(python, [path.join(ROOT, "ui", "server.py"), "--port", String(port)], { env, stdio: ["ignore", "pipe", "pipe"] });
  let log = "";
  server.stdout.on("data", d => { log += d; });
  server.stderr.on("data", d => { log += d; });
  // Stop the server and anything it started, and let go of its pipes, so the test can end.
  t.after(() => {
    server.stdout.destroy(); server.stderr.destroy();
    if (process.platform === "win32") spawnSync("taskkill", ["/pid", String(server.pid), "/T", "/F"], { stdio: "ignore" });
    else server.kill();
    // After the server is gone (Windows won't delete files it still has open); a leftover temp
    // folder isn't a test failure.
    try { fs.rmSync(data, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 }); }
    catch (e) { console.log(`left ${data}: ${e.code}`); }
  });

  let up = false;
  for (let i = 0; i < 200 && !up; i++) {
    try { up = (await fetch(`http://127.0.0.1:${port}/`)).ok; } catch { await new Promise(r => setTimeout(r, 100)); }
  }
  assert.ok(up, "server didn't start:\n" + log);

  // The one-time download, exactly as the page's first press of Speak asks for it.
  let s = await api(port, "/api/voice", { action: "download" });
  const started = Date.now();
  while (s.status === "downloading" && Date.now() - started < 300000) {
    await new Promise(r => setTimeout(r, 1000));
    s = await api(port, "/api/voice");
  }
  assert.equal(s.status, "ready", JSON.stringify(s));
  console.log(`model downloaded and verified in ${Math.round((Date.now() - started) / 1000)} s`);

  const wav = path.join(ROOT, "tests", "fixtures", "voice", "ask-not.wav");
  const resultFile = path.join(data, "result.json");
  const config = path.join(data, "e2e-config.json");
  fs.writeFileSync(config, JSON.stringify({ url: `http://127.0.0.1:${port}/`, wav, key: KEY, resultFile }));
  // A German system: English speech must still come out as English (a language hint taken
  // from the system's locale once turned it into German).
  const args = [...(process.platform === "linux" ? ["--no-sandbox"] : []), "--enable-logging=stderr", "--disable-gpu", "--lang=de",
                path.join(__dirname, "electron", "voice-input-e2e.js"), config];
  const out = await new Promise((resolve, reject) => {
    // Not the test runner's own NODE_* variables (its child-process context): on Windows,
    // Electron launched with them exits before running any script.
    const dropped = Object.keys(process.env).filter(k => /^NODE_/i.test(k) || k === "ELECTRON_RUN_AS_NODE");
    const electronEnv = Object.fromEntries(Object.entries(process.env).filter(([k]) => !dropped.includes(k)));
    electronEnv.ELECTRON_ENABLE_LOGGING = "1";
    console.log("launching Electron without: " + (dropped.join(", ") || "nothing"));
    // Its output goes straight to this test's (the CI log); the answer comes back in resultFile.
    const child = spawn(binary, args, { env: electronEnv, cwd: path.dirname(binary), stdio: ["ignore", "inherit", "inherit"] });
    const killer = setTimeout(() => child.kill(), 300000);
    child.on("error", e => { clearTimeout(killer); reject(e); });
    child.on("exit", (code, signal) => {
      clearTimeout(killer);
      const err = code ? { code, signal } : signal ? { code, signal } : null;
      let result = null;
      try { result = JSON.parse(fs.readFileSync(resultFile, "utf8")); } catch {}
      if (!result) {
        let steps = "(none: its script never ran)";
        try { steps = fs.readFileSync(resultFile + ".steps", "utf8"); } catch {}
        return reject(new Error(`no result from Electron (exit ${err ? err.code : 0}, signal ${err ? err.signal : "none"})\n`
          + `binary: ${binary} (exists: ${fs.existsSync(binary)})\nsteps:\n${steps}\n(its output is above)`));
      }
      resolve(result);
    });
  });
  console.log(JSON.stringify(out));
  assert.equal(out.error, undefined, out.error);
  assert.match(out.text, /fellow american/i, "the recording's words are in the field");
  assert.equal(out.status, "Added. Check it, then send.");
});
