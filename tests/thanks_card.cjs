// The day-5 thank-you card (ui/thanks-card.js): counting distinct days, showing once ever,
// never in a visit with another ask, and sending the answer like Report a problem.
// Run: node --test tests/thanks_card.cjs
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const Thanks = require("../ui/thanks-card.js");
const ROOT = path.resolve(__dirname, "..");

function makeDom() {
  const elements = new Map();
  const ids = ["thanksNotice", "thanksText", "thanksMsg", "thanksLater", "thanksSend"];
  for (const id of ids) {
    elements.set(id, { id, tagName: id === "thanksText" ? "TEXTAREA" : id === "thanksNotice" ? "FORM" : "BUTTON",
                       hidden: id === "thanksNotice", value: "", textContent: id === "thanksSend" ? "Send" : "", disabled: false,
                       listeners: {}, addEventListener(t, fn) { this.listeners[t] = fn; }, focus() {},
                       attrs: {}, setAttribute(k, v) { this.attrs[k] = v; } });
  }
  const card = elements.get("thanksNotice");
  card.contains = node => ids.some(id => elements.get(id) === node);
  card.requestSubmit = () => card.onsubmit({ preventDefault() {} });
  const keydown = new Set();
  const body = { tagName: "BODY" };
  return {
    body, documentElement: { tagName: "HTML" },
    getElementById: id => elements.get(id) || null, el: id => elements.get(id),
    addEventListener(t, fn) { if (t === "keydown") keydown.add(fn); },
    removeEventListener(t, fn) { if (t === "keydown") keydown.delete(fn); },
    querySelector: () => null,
    key(key, target = body, extra = {}) {
      const e = { key, target, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, ...extra };
      for (const fn of [...keydown]) fn(e);
      return e;
    },
  };
}

function makePrefs(saved = {}, { failOn = null } = {}) {
  const writes = [];
  return {
    saved, writes,
    async read() { return { ...saved }; },
    async write(key, value) {
      if (key === failOn) throw new Error("disk full");
      writes.push([key, value]);
      saved[key] = value;
      return true;
    },
  };
}

function mount({ saved = {}, today = "2026-12-11", asked = false, blocked = () => false, onChange = () => {}, ready,
                 send = async () => ({}), failOn } = {}) {
  const document = makeDom();
  const preferences = makePrefs(saved, { failOn });
  const visible = [];
  const sent = [];
  let sentHook = 0;
  const card = Thanks.mount({
    onSent: () => { sentHook++; },
    document, preferences, ready, blocked, onChange,
    today: typeof today === "function" ? today : () => today,
    askedElsewhere: async () => (typeof asked === "function" ? asked() : asked),
    onVisible: fn => visible.push(fn),
    send: async text => { sent.push(text); return send(text); },
  });
  return { card, document, preferences, el: document.el, visible, sent, sentHook: () => sentHook };
}

const tick = () => new Promise(resolve => setImmediate(resolve));

test("each distinct local day counts once", () => {
  assert.deepEqual(Thanks.countDay({}, "2026-12-11"), { activeDays: 1, lastActiveDay: "2026-12-11", changed: true });
  assert.deepEqual(Thanks.countDay({ activeDays: "3", lastActiveDay: "2026-12-10" }, "2026-12-11"),
                   { activeDays: 4, lastActiveDay: "2026-12-11", changed: true });
  assert.deepEqual(Thanks.countDay({ activeDays: "3", lastActiveDay: "2026-12-11" }, "2026-12-11"),
                   { activeDays: 3, changed: false });
  assert.deepEqual(Thanks.countDay({ activeDays: "junk" }, "2026-12-11").activeDays, 1);
  assert.equal(Thanks.countDay({ activeDays: "99999", lastActiveDay: "2026-12-10" }, "2026-12-11").activeDays, 99999);
  // A clock going back and forth (travel, a wrong clock) counts each real day once.
  let saved = {};
  for (const day of ["2026-12-10", "2026-12-11", "2026-12-10", "2026-12-11", "2026-12-10"]) {
    const c = Thanks.countDay(saved, day);
    if (c.changed) saved = { activeDays: String(c.activeDays), lastActiveDay: c.lastActiveDay };
  }
  assert.deepEqual(saved, { activeDays: "2", lastActiveDay: "2026-12-11" });
  assert.equal(Thanks.localDay(new Date(2026, 0, 5, 23, 59)), "2026-01-05", "the person's own calendar day");
});

test("it shows on the fifth distinct day, not before, and only once ever", async () => {
  const saved = {};
  const shown = [];
  for (const day of ["2026-12-01", "2026-12-01", "2026-12-03", "2026-12-04", "2026-12-04", "2026-12-08", "2026-12-09", "2026-12-20"]) {
    const t = mount({ saved, today: day });
    shown.push([day, await t.card.decided, saved.activeDays]);
  }
  assert.deepEqual(shown, [
    ["2026-12-01", false, "1"], ["2026-12-01", false, "1"], ["2026-12-03", false, "2"], ["2026-12-04", false, "3"],
    ["2026-12-04", false, "3"], ["2026-12-08", false, "4"], ["2026-12-09", true, "5"], ["2026-12-20", false, "6"],
  ]);
  assert.equal(saved.thanksCardShown, "1");
});

test("shown is saved before it appears; a failed save means it never appears", async () => {
  const t = mount({ saved: { activeDays: "4", lastActiveDay: "2026-12-10" } });
  assert.equal(await t.card.decided, true);
  assert.deepEqual(t.preferences.writes.map(w => w[0]), ["lastActiveDay", "activeDays", "thanksCardShown"]);
  assert.equal(t.el("thanksNotice").hidden, false);

  const failed = mount({ saved: { activeDays: "4", lastActiveDay: "2026-12-10" }, failOn: "thanksCardShown" });
  assert.equal(await failed.card.decided, false);
  assert.equal(failed.el("thanksNotice").hidden, true);
  const saved = { activeDays: "4", lastActiveDay: "2026-12-10" };
  const noCount = mount({ saved, failOn: "activeDays" });
  assert.equal(await noCount.card.decided, false, "if the day can't be counted, nothing shows");
  const again = mount({ saved });  // same day: a half-saved count never counts it twice
  assert.equal(await again.card.decided, false);
  assert.equal(saved.activeDays, "4");
});

test("a launch with another ask (community card, privacy notice, contact prompt) waits for a later one", async () => {
  const saved = { activeDays: "4", lastActiveDay: "2026-12-10" };
  const first = mount({ saved, asked: true });
  assert.equal(await first.card.decided, false);
  assert.equal(saved.activeDays, "5", "the day still counts");
  assert.equal(saved.thanksCardShown, undefined);
  const next = mount({ saved });  // the next launch, same day
  assert.equal(await next.card.decided, true);
});

test("an ask that comes up while it waits (the contact prompt) takes the visit", async () => {
  let on = true, asked = false;
  const watchers = new Set();
  const t = mount({
    saved: { activeDays: "4", lastActiveDay: "2026-12-10" }, asked: () => asked,
    blocked: () => on, onChange: fn => { watchers.add(fn); return () => watchers.delete(fn); },
  });
  await tick();
  asked = true;  // the Frame connected behind the wizard and the contact prompt showed
  on = false;
  for (const fn of [...watchers]) fn();
  assert.equal(await t.card.decided, false);
  assert.equal(t.el("thanksNotice").hidden, true);
  assert.equal(t.preferences.saved.thanksCardShown, undefined, "still due for a later visit");
});

test("it claims the visit before saving, so a prompt checking meanwhile stands back", async () => {
  let release, claimed = false, claimedBeforeSave = null;
  const document = makeDom();
  const saved = { activeDays: "4", lastActiveDay: "2026-12-10" };
  const preferences = {
    async read() { return { ...saved }; },
    async write(key, value) {
      if (key === "thanksCardShown") { claimedBeforeSave = claimed; await new Promise(r => { release = r; }); }
      saved[key] = value;
      return true;
    },
  };
  const card = Thanks.mount({ document, preferences, today: () => "2026-12-11", send: async () => ({}), onClaim: () => { claimed = true; } });
  await tick(); await tick(); await tick();
  assert.equal(claimedBeforeSave, true, "a contact prompt checking now sees the visit taken");
  release();
  assert.equal(await card.decided, true);
});

test("a claim another card already took (the what-next card) keeps it due for a later visit", async () => {
  const document = makeDom();
  const preferences = makePrefs({ activeDays: "4", lastActiveDay: "2026-12-10" });
  const card = Thanks.mount({ document, preferences, today: () => "2026-12-11", send: async () => ({}), onClaim: () => false });
  assert.equal(await card.decided, false);
  assert.equal(document.el("thanksNotice").hidden, true);
  assert.equal(preferences.saved.thanksCardShown, undefined);
});

test("it waits for the first-run checks and for the Setup Wizard or notices to close", async () => {
  let release;
  const ready = new Promise(resolve => { release = resolve; });
  let on = true;
  const watchers = new Set();
  const t = mount({
    saved: { activeDays: "4", lastActiveDay: "2026-12-10" }, ready,
    blocked: () => on, onChange: fn => { watchers.add(fn); return () => watchers.delete(fn); },
  });
  await tick();
  assert.equal(t.el("thanksNotice").hidden, true);
  release();
  await tick();
  assert.equal(t.el("thanksNotice").hidden, true, "never on top of the wizard");
  assert.equal(t.preferences.saved.thanksCardShown, undefined);
  on = false;
  for (const fn of [...watchers]) fn();
  assert.equal(await t.card.decided, true);
  assert.equal(watchers.size, 0);
});

test("bringing the window back on a new day counts it, and can show the card then", async () => {
  let day = "2026-12-10";
  let asked = false;
  const t = mount({ saved: { activeDays: "3", lastActiveDay: "2026-12-09" }, today: () => day, asked: () => asked });
  assert.equal(await t.card.decided, false);
  assert.equal(t.preferences.saved.activeDays, "4");
  await tick();
  assert.equal(t.visible.length, 1);
  t.visible[0]();  // same day: nothing new
  await tick(); await tick();
  assert.equal(t.preferences.saved.activeDays, "4");
  day = "2026-12-11";
  asked = true;  // e.g. the contact prompt showed earlier in this long visit
  t.visible[0]();
  await tick(); await tick(); await tick();
  assert.equal(t.preferences.saved.activeDays, "5");
  assert.equal(t.el("thanksNotice").hidden, true, "one ask per visit");
  asked = false;
  t.visible[0]();
  await tick(); await tick(); await tick(); await tick();
  assert.equal(t.el("thanksNotice").hidden, false);
  assert.equal(t.preferences.saved.thanksCardShown, "1");
});

test("Send posts the answer, confirms, and keeps the words if it fails", async () => {
  let fail = true;
  const t = mount({ saved: { activeDays: "4", lastActiveDay: "2026-12-10" },
                    send: async () => { if (fail) throw new Error("couldn't reach PostHog"); return {}; } });
  await t.card.decided;
  const submit = () => t.el("thanksNotice").onsubmit({ preventDefault() {} });
  t.el("thanksText").value = "short";
  await submit();
  assert.match(t.el("thanksMsg").textContent, /at least 10 characters/);
  assert.deepEqual(t.sent, []);

  t.el("thanksText").value = "  A way to sort my library by size, please.  ";
  await submit();
  assert.deepEqual(t.sent, ["A way to sort my library by size, please."]);
  assert.match(t.el("thanksMsg").textContent, /^Couldn't send it right now\. Check your internet connection.*Report a problem\. Your words are still here\.$/);
  assert.equal(t.el("thanksText").value, "  A way to sort my library by size, please.  ", "nothing typed is lost");
  assert.equal(t.el("thanksNotice").hidden, false);

  assert.ok(!t.el("thanksMsg").title, "no raw error on the status line (it would become its accessible name)");
  fail = false;
  await submit();
  assert.match(t.el("thanksMsg").textContent, /Thank you! It went privately/);
  assert.equal(t.el("thanksSend").textContent, "Close");
  assert.equal(t.el("thanksLater").hidden, true);
  assert.equal(t.el("thanksText").readOnly, true, "read-only, not disabled: focus stays put");
  assert.equal(t.sentHook(), 1, "the page hides voice input once it's sent");
  await submit();  // Close
  assert.equal(t.el("thanksNotice").hidden, true);
  assert.equal(t.sent.length, 2);
});

test("pressing Send (or Ctrl+Enter) again while it's sending sends it once", async () => {
  let finish;
  const t = mount({ saved: { activeDays: "4", lastActiveDay: "2026-12-10" }, send: () => new Promise(r => { finish = r; }) });
  await t.card.decided;
  t.el("thanksText").value = "Please add more panels to it.";
  const a = t.el("thanksNotice").onsubmit({ preventDefault() {} });
  const b = t.el("thanksNotice").onsubmit({ preventDefault() {} });
  finish({});
  await a; await b;
  assert.equal(t.sent.length, 1);
  assert.match(t.el("thanksMsg").textContent, /^Thank you!/);
});

test("the report goes as an idea through the existing report endpoint", async () => {
  const calls = [];
  await Thanks.sendReport(async (url, body) => { calls.push([url, body]); return {}; }, "More panels please, they're great.");
  assert.deepEqual(calls, [["/api/report", { kind: "idea", title: "Feedback from the thank-you card", message: "More panels please, they're great." }]]);
});

test("keyboard: Ctrl or Cmd+Enter sends; Escape closes it but not while typing", async () => {
  const t = mount({ saved: { activeDays: "4", lastActiveDay: "2026-12-10" } });
  await t.card.decided;
  t.el("thanksText").value = "Please add a dark mode for the store page.";
  let prevented = false;
  t.el("thanksText").listeners.keydown({ key: "Enter", ctrlKey: true, preventDefault() { prevented = true; } });
  await tick();
  assert.equal(prevented, true);
  assert.equal(t.sent.length, 1);

  const k = mount({ saved: { activeDays: "4", lastActiveDay: "2026-12-10" } });
  await k.card.decided;
  assert.equal(k.document.key("Escape", k.el("thanksText")).defaultPrevented, false);
  assert.equal(k.el("thanksNotice").hidden, false, "Escape in the text field keeps the words");
  k.document.key("Escape", k.el("thanksLater"));
  assert.equal(k.el("thanksNotice").hidden, true);
});

test("the page wires it on the desktop app with the voice button, the later routes, and one ask per visit", () => {
  const html = fs.readFileSync(path.join(ROOT, "ui", "index.html"), "utf8");
  for (const id of ["thanksNotice", "thanksText", "thanksMic", "thanksMicNote", "thanksVoiceMsg", "thanksMsg", "thanksLater", "thanksSend"]) {
    assert.ok(html.includes(`id="${id}"`), `markup has #${id}`);
  }
  assert.match(html, /<b id="thanksTitle">Thanks for using Frame Control!<\/b> <span id="thanksAsk">I'd love to hear what you'd like to see or improve\.<\/span>/);
  assert.match(html, /<textarea id="thanksText"[^>]* aria-labelledby="thanksAsk"/, "the field is named by what to write");
  assert.match(html, /onVisible: fn => window\.addEventListener\("focus", fn\)/, "visibilitychange never fires with backgroundThrottling off");
  assert.match(html, /onClaim: claimAsk,/);
  assert.match(html, /Or later: <button type="button" class="linkish" data-report>Help → Report a Problem…<\/button>/);
  assert.ok(html.includes('href="https://framecontrol.fun/feedback/"'));
  assert.match(html, /never sent anywhere\. The first time, it downloads a 44 MB speech model from Hugging Face\./);
  const scripts = ["/community-card.js", "/voice-input.js", "/thanks-card.js"].map(s => html.indexOf(`<script src="${s}"></script>`));
  assert.ok(scripts.every(i => i > 0) && scripts[0] < scripts[1] && scripts[1] < scripts[2]);
  const wiring = html.slice(scripts[2]);
  assert.match(wiring, /askedElsewhere: async \(\) => \(await card\.decided\) \|\| privacyNoticeShown \|\| contactPromptShown/);
  assert.match(wiring, /\$\("communityNotice"\), \$\("contactNotice"\)/);
  assert.match(wiring, /send: text => FrameThanksCard\.sendReport\(api, text\)/);
  assert.match(wiring, /resolveCommunityShown\(Promise\.all\(\[card\.decided, thanks\.decided\]\)/);
  assert.match(wiring, /if \(voice \|\| !window\.frameApp\.voice/, "voice only where the desktop app can ask for the microphone");
  assert.match(html, /contactNotice"\)\.hidden = false;\n  contactPromptShown = true;/);
});
