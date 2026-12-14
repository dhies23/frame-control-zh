// Run by test/voice-input-e2e.test.js inside real Electron (not plain Node).
// Opens the app's page from a running local server, feeds a recording through
// Chromium's fake microphone, and drives the page's own voice input
// (ui/voice-input.js: getUserMedia, AudioWorklet, the Whisper worker and the model
// the server serves). Writes one JSON object, {"text", "status", ...} or {"error"},
// to the result file (a file, not stdout: Electron's stdout isn't reliable on Windows).
//   electron voice-input-e2e.js <config.json>   ({url, wav, key, resultFile}: one file
//   path, no URL on the command line, which Electron on Windows didn't start with)
const { app, BrowserWindow, systemPreferences } = require("electron");
const fs = require("fs");

const { url, wav, key, resultFile } = JSON.parse(fs.readFileSync(process.argv[process.argv.length - 1], "utf8"));
// Each stage reached goes to <result file>.steps, so a failure shows how far it got.
const step = name => { try { fs.appendFileSync(resultFile + ".steps", `${new Date().toISOString()} ${name}\n`); } catch {} };
step(`started: electron ${process.versions.electron} on ${process.platform}`);
app.commandLine.appendSwitch("use-fake-device-for-media-stream");
app.commandLine.appendSwitch("use-file-for-fake-audio-capture", wav);
app.commandLine.appendSwitch("use-fake-ui-for-media-stream");

const done = out => { fs.writeFileSync(resultFile, JSON.stringify(out)); app.exit(0); };
process.on("uncaughtException", e => done({ error: "uncaught: " + String((e && e.stack) || e) }));

app.on("child-process-gone", (_e, d) => step("child process gone: " + JSON.stringify(d)));
app.whenReady().then(async () => {
  step("ready");
  const timer = setTimeout(() => done({ error: "timed out" }), 240000);
  try {
    const win = new BrowserWindow({ show: false, webPreferences: { contextIsolation: true, sandbox: true, backgroundThrottling: false } });
    win.webContents.on("render-process-gone", (_e, d) => done({ error: "renderer gone: " + JSON.stringify(d) }));
    win.webContents.on("console-message", e => { if (e.level === "error") process.stderr.write("page: " + e.message + "\n"); });
    await win.loadURL(url);
    step("page loaded");
    const result = await win.webContents.executeJavaScript(`(async () => {
      const field = document.createElement("textarea"), button = document.createElement("button"), status = document.createElement("div");
      field.maxLength = 5000;
      document.body.append(field, button, status);
      const api = async (path, body) => (await fetch(path, { method: body ? "POST" : "GET", body: body ? JSON.stringify(body) : undefined,
        headers: { "X-Frame-UI": ${JSON.stringify(key)}, "Content-Type": "application/json" } })).json();
      const voice = FrameVoiceInput.mount({ button, field, status, api, micAccess: async () => true,
        startRecording: () => FrameVoiceInput.record(c => navigator.mediaDevices.getUserMedia(c), AudioContext),
        transcribe: FrameVoiceInput.workerTranscriber(Worker) });
      const t0 = performance.now();
      await voice.start();
      console.log("voice phase after start: " + voice.state.phase);
      if (voice.state.phase !== "recording") return { error: "didn't start listening: " + status.textContent };
      await new Promise(r => setTimeout(r, 5000));
      await voice.stop();
      return { text: field.value, status: status.textContent, ms: Math.round(performance.now() - t0) };
    })()`);
    clearTimeout(timer);
    step("transcribed");
    // What the app's voice:mic-access check (app/main.js) would see here.
    const mic = process.platform === "linux" ? "n/a" : systemPreferences.getMediaAccessStatus("microphone");
    done({ ...result, platform: process.platform, micAccessStatus: mic });
  } catch (e) {
    done({ error: String((e && e.stack) || e) });
  }
});
