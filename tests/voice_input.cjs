// Voice input (ui/voice-input.js): one-time model download, microphone permission,
// listen/stop, and the words added where the cursor is. The real speech-to-text runs in
// ui/voice-worker.js; here it's a stand-in. Run: node --test tests/voice_input.cjs
const { test } = require("node:test");
const assert = require("node:assert/strict");

const Voice = require("../ui/voice-input.js");

function el(extra = {}) {
  return { textContent: "", disabled: false, attrs: {}, setAttribute(k, v) { this.attrs[k] = v; }, ...extra };
}

function setup({ model = ["ready"], mic = true, audio = new Float32Array(16000 * 3), words = "Hello there",
                 startError = null, transcribeError = null, value = "", cursor = null } = {}) {
  const button = el(), status = el();
  const field = { value, selectionStart: cursor ?? value.length, selectionEnd: cursor ?? value.length, focused: false, focus() { this.focused = true; } };
  const calls = [], statuses = [];
  const states = [...model];
  let recorder = null, timer = null;
  const v = Voice.mount({
    button, field, status,
    api: async (url, body) => {
      calls.push([url, body]);
      const s = states.length > 1 ? states.shift() : states[0];
      return typeof s === "string" ? { status: s, bytes: 43613734, done: 21000000, error: s === "error" ? "Couldn't download the speech model: offline" : undefined } : s;
    },
    micAccess: async () => mic,
    startRecording: async () => {
      if (startError) throw startError;
      recorder = { stopped: false, async stop() { this.stopped = true; return audio; } };
      return recorder;
    },
    transcribe: async a => { if (transcribeError) throw transcribeError; assert.equal(a, audio); return words; },
    sleep: async () => { statuses.push(status.textContent); },
    setTimer: (fn, ms) => { timer = { fn, ms }; return 1; },
    clearTimer: () => { timer = null; },
  });
  return { v, button, status, field, calls, statuses, recorder: () => recorder, timer: () => timer };
}

test("first press downloads the model once, showing progress, then listens", async () => {
  const t = setup({ model: ["missing", "downloading", "downloading", "ready"] });
  assert.equal(t.button.textContent, "Speak");
  await t.v.start();
  assert.deepEqual(t.calls.map(c => c[1] && c[1].action), [undefined, "download", undefined, undefined]);
  assert.match(t.statuses[0], /downloading the speech model, 21 MB of 44 MB \(once only\)/);
  assert.equal(t.v.state.phase, "recording");
  assert.equal(t.button.textContent, "Stop");
  assert.equal(t.button.attrs["aria-pressed"], "true");
  assert.equal(t.timer().ms, Voice.MAX_SECONDS * 1000, "it stops by itself after a while");
});

test("Stop turns the speech into text and adds it where the cursor is", async () => {
  const t = setup({ value: "I'd like.", cursor: 8, words: "  more panels  " });
  await t.v.start();
  assert.equal(t.button.attrs["aria-disabled"], "false");
  t.button.onclick();  // Stop
  assert.equal(t.button.textContent, "Working…");
  assert.equal(t.button.attrs["aria-disabled"], "true");
  assert.equal(t.button.disabled, false, "never disabled, so it keeps keyboard focus");
  t.button.onclick();  // a second press while busy does nothing
  assert.equal(t.v.state.phase, "transcribing");
  await new Promise(r => setImmediate(r));
  assert.equal(t.recorder().stopped, true);
  assert.equal(t.field.value, "I'd like more panels.");
  assert.equal(t.field.selectionStart, "I'd like more panels".length);
  assert.equal(t.status.textContent, "Added. Check it, then send.");
  assert.equal(t.button.textContent, "Speak");
  assert.equal(t.button.attrs["aria-pressed"], "false");
  assert.equal(t.field.focused, true);
});

test("no permission, no microphone, failed download: it says why and stays usable", async () => {
  const denied = setup({ mic: false });
  await denied.v.start();
  assert.match(denied.status.textContent, /isn't allowed to use the microphone/);
  assert.equal(denied.v.state.phase, "idle");
  assert.equal(denied.button.attrs["aria-disabled"], "false");

  const none = setup({ startError: Object.assign(new Error("Requested device not found"), { name: "NotFoundError" }) });
  await none.v.start();
  assert.equal(none.status.textContent, "No microphone found.");

  const blocked = setup({ startError: Object.assign(new Error("Permission denied"), { name: "NotAllowedError" }) });
  await blocked.v.start();
  assert.match(blocked.status.textContent, /isn't allowed to use the microphone/);

  const offline = setup({ model: ["missing", "error"] });
  await offline.v.start();
  assert.equal(offline.status.textContent, "Couldn't download the speech model: offline");
  assert.equal(offline.v.state.phase, "idle");
});

test("too short, silence, or a failed transcription adds nothing", async () => {
  const short = setup({ audio: new Float32Array(4000) });
  await short.v.start(); await short.v.stop();
  assert.match(short.status.textContent, /too short/);
  assert.equal(short.field.value, "");

  for (const words of ["", "[BLANK_AUDIO]", " (silence) "]) {
    const quiet = setup({ words });
    await quiet.v.start(); await quiet.v.stop();
    assert.match(quiet.status.textContent, /Didn't catch any words/);
    assert.equal(quiet.field.value, "");
  }

  const broken = setup({ transcribeError: new Error("out of memory") });
  await broken.v.start(); await broken.v.stop();
  assert.equal(broken.status.textContent, "Couldn't turn that into text: out of memory");
  assert.equal(broken.v.state.phase, "idle");
});

test("closing the card stops listening and keeps nothing", async () => {
  const t = setup();
  await t.v.start();
  t.v.cancel();
  await new Promise(r => setImmediate(r));
  assert.equal(t.recorder().stopped, true);
  assert.equal(t.v.state.phase, "idle");
  assert.equal(t.field.value, "");
  assert.equal(t.timer(), null);
});

test("closing the card while it gets ready or transcribes: no microphone, no timer, no words", async () => {
  // Mid-download: the model arrives after the card closed.
  let downloaded = false, opened = 0, timers = 0;
  const button = el(), status = el();
  const d = Voice.mount({
    button, status, field: { value: "", selectionStart: 0, selectionEnd: 0, focus() {} },
    api: async () => ({ status: downloaded ? "ready" : "downloading", bytes: 43613734, done: 1 }),
    micAccess: async () => true,
    startRecording: async () => { opened++; return { async stop() { return new Float32Array(0); } }; },
    transcribe: async () => "never", sleep: () => new Promise(r => setTimeout(r, 5)),
    setTimer: () => { timers++; return 1; }, clearTimer: () => {},
  });
  const started = d.start();
  await new Promise(r => setTimeout(r, 20));
  assert.equal(d.state.phase, "preparing");
  d.cancel();
  assert.equal(button.textContent, "Speak");
  downloaded = true;
  await started;
  await new Promise(r => setTimeout(r, 20));
  assert.deepEqual([opened, timers, d.state.phase, button.textContent], [0, 0, "idle", "Speak"], "the microphone never opened");

  // The microphone opening just as it closes: it's stopped straight away.
  let release;
  const late = {};
  const gate = new Promise(r => { release = r; });
  const s2 = Voice.mount({
    button: el(), field: { value: "", focus() {} }, status: el(), api: async () => ({ status: "ready" }),
    micAccess: async () => { await gate; return true; },
    startRecording: async () => { const r = { stopped: false, async stop() { this.stopped = true; return new Float32Array(0); } }; late.opened = r; return r; },
    transcribe: async () => "never", setTimer: () => 1, clearTimer: () => {},
  });
  const p = s2.start();
  await new Promise(r => setImmediate(r));
  s2.cancel();
  release();
  await p;
  assert.equal(late.opened, undefined, "permission came after closing: never opened");

  // A transcription that finishes after the card closed writes nothing.
  let finish;
  const slow = Voice.mount({
    button: el(), status: el(), field: { value: "", selectionStart: 0, selectionEnd: 0, focus() {} },
    api: async () => ({ status: "ready" }), micAccess: async () => true,
    startRecording: async () => ({ async stop() { return new Float32Array(16000 * 2); } }),
    transcribe: () => new Promise(r => { finish = r; }), setTimer: () => 1, clearTimer: () => {},
  });
  await slow.start();
  const stopping = slow.stop();
  await new Promise(r => setImmediate(r));
  slow.cancel();
  finish("too late");
  await stopping;
  assert.equal(slow.state.phase, "idle");
});

test("spoken words never push the field past its maxlength", async () => {
  const t = setup({ value: "x".repeat(4990), words: "and a much longer sentence" });
  t.field.maxLength = 5000;
  await t.v.start(); await t.v.stop();
  assert.equal(t.field.value.length, 5000);
  assert.equal(t.field.value, "x".repeat(4990) + " and a muc");
  assert.equal(t.status.textContent, "Not all of it fitted: the field holds 5000 characters.");
  // An emoji on the cut is dropped whole, never split (a lone half can't be sent).
  const emoji = setup({ value: "x".repeat(4990), words: "Hello th😀 more" });
  emoji.field.maxLength = 5000;
  await emoji.v.start(); await emoji.v.stop();
  assert.equal(emoji.field.value, "x".repeat(4990) + " Hello th");
  assert.equal(emoji.field.value.isWellFormed(), true);
  // A flag is two code points: kept whole or not at all.
  const flag = setup({ value: "x".repeat(4990), words: "Hello 🇦🇺 mate" });
  flag.field.maxLength = 5000;
  await flag.v.start(); await flag.v.stop();
  assert.equal(flag.field.value, "x".repeat(4990) + " Hello ");
  // Nothing fits: the field is left exactly as it was (no stray space).
  const none = setup({ value: "x".repeat(4998), words: "😀 sounds great" });
  none.field.maxLength = 5000;
  await none.v.start(); await none.v.stop();
  assert.equal(none.field.value, "x".repeat(4998));
  const full = setup({ value: "x".repeat(5000) });
  full.field.maxLength = 5000;
  await full.v.start(); await full.v.stop();
  assert.equal(full.field.value.length, 5000);
});

test("the worker bridge starts one module worker, matches answers to requests, and survives a crash", async () => {
  const made = [];
  class FakeWorker {
    constructor(url, opts) { this.url = url; this.opts = opts; this.posted = []; made.push(this); }
    postMessage(msg, transfer) { this.posted.push([msg, transfer]); }
  }
  const transcribe = Voice.workerTranscriber(FakeWorker);
  const a = new Float32Array(10), b = new Float32Array(10);
  const pa = transcribe(a), pb = transcribe(b);
  assert.equal(made.length, 1);
  assert.deepEqual([made[0].url, made[0].opts], ["/voice-worker.js", { type: "module" }]);
  const [[m1, t1], [m2]] = made[0].posted;
  assert.equal(t1[0], a.buffer, "the audio is moved, not copied");
  assert.equal(m1.language, undefined, "no language hint: the system's language isn't what's spoken");
  made[0].onmessage({ data: { id: m2.id, text: "second" } });
  made[0].onmessage({ data: { id: m1.id, error: "bad model" } });
  assert.equal(await pb, "second");
  await assert.rejects(pa, /bad model/);
  const pc = transcribe(new Float32Array(10));
  made[0].onerror({ message: "worker died" });
  await assert.rejects(pc, /worker died/);
  transcribe(new Float32Array(10));
  assert.equal(made.length, 2, "a new worker after a crash");
});
