// The what-next card (ui/what-next-card.js): once, after someone's first successful
// headset connection; never on reconnects, after they've already done something, for
// people who were set up before, or in a launch with another one-off card or prompt.
// Run: node --test tests/what_next_card.cjs
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const WhatNext = require("../ui/what-next-card.js");
const Community = require("../ui/community-card.js");
const Thanks = require("../ui/thanks-card.js");
const ROOT = path.resolve(__dirname, "..");

const CARD_IDS = {
  whatNext: ["whatNextNotice", "whatNextInstall", "whatNextSend", "whatNextHelp", "whatNextReport", "whatNextClose"],
  community: ["communityNotice", "communityText", "communityNotes", "communityDiscord", "communityStar", "communityLater"],
  thanks: ["thanksNotice", "thanksText", "thanksMsg", "thanksLater", "thanksSend"],
};
const NOTICES = new Set(["whatNextNotice", "communityNotice", "thanksNotice"]);

function makeDom(ids = CARD_IDS.whatNext) {
  const elements = new Map();
  for (const id of ids) {
    elements.set(id, {
      id, tagName: id === "thanksText" ? "TEXTAREA" : "BUTTON", hidden: NOTICES.has(id) || id === "communityNotes",
      value: "", textContent: "", innerHTML: "", listeners: {}, attrs: {},
      addEventListener(type, fn) { this.listeners[type] = fn; }, setAttribute(k, v) { this.attrs[k] = v; }, focus() {},
      click() { if (this.onclick) this.onclick(); if (this.listeners.click) this.listeners.click(); },
    });
  }
  for (const id of NOTICES) {
    const card = elements.get(id);
    if (card) card.contains = node => node === card;
  }
  const keydown = new Set();
  const body = { tagName: "BODY" };
  return {
    body, documentElement: { tagName: "HTML" },
    getElementById: id => elements.get(id) || null, el: id => elements.get(id),
    addEventListener(type, fn) { if (type === "keydown") keydown.add(fn); },
    removeEventListener(type, fn) { if (type === "keydown") keydown.delete(fn); },
    querySelector: () => null,
    key(key, target = body) {
      const event = { key, target, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; } };
      for (const fn of [...keydown]) fn(event);
      return event;
    },
  };
}

// The desktop app's preference store, as window.frameApp.preferences exposes it.
function makePrefs(saved = {}, { failWrite = false } = {}) {
  const writes = [];
  return {
    saved, writes,
    async read() { return { ...saved }; },
    async write(key, value) {
      if (failWrite) throw new Error("disk full");
      writes.push([key, value]);
      saved[key] = value;
      return true;
    },
  };
}

// The Setup Wizard or the privacy notice: something the card waits behind.
function makeBlocker(on = false) {
  const watchers = new Set();
  return {
    blocked: () => on,
    onChange(fn) { watchers.add(fn); return () => watchers.delete(fn); },
    set(value) { on = value; for (const fn of [...watchers]) fn(); },
  };
}

// One launch of the app. `link.online` is the headset connection; connect() is what the
// page does when the headset connects.
function launch({ saved = {}, status = { needs_setup: true, local: false }, online = false, paired = false,
                  asked = false, claim = () => true, blocker = makeBlocker(), ready, failWrite, document = makeDom() } = {}) {
  const preferences = saved.read ? saved : makePrefs(saved, { failWrite });
  const link = { online, paired, statusCalls: 0 };
  const opened = { install: 0, transfer: 0, external: [] };
  const card = WhatNext.mount({
    document, preferences, ready,
    setupStatus: async () => { link.statusCalls++; if (status instanceof Error) throw status; return status; },
    connected: () => link.online,
    paired: () => link.paired,
    askedElsewhere: async () => (typeof asked === "function" ? asked() : asked),
    blocked: blocker.blocked,
    onChange: blocker.onChange,
    onClaim: claim,
    openInstall: () => opened.install++,
    openTransfer: () => opened.transfer++,
    openExternal: url => opened.external.push(url),
  });
  const connect = () => { link.online = true; return card.connected(); };
  return { card, document, preferences, link, opened, blocker, connect, el: document.el };
}

const tick = () => new Promise(resolve => setImmediate(resolve));

test("only someone with no headset set up yet is waiting for it; people already set up never are", () => {
  assert.equal(WhatNext.armState({ needs_setup: true, local: false }), "pending");
  assert.equal(WhatNext.armState({ needs_setup: false, local: false }), "done");
  assert.equal(WhatNext.armState({ needs_setup: false, local: true }), "done", "Frame Control running on the headset");
  for (const unknown of [null, undefined, {}, { needs_setup: "yes" }]) assert.equal(WhatNext.armState(unknown), null);
});

test("a new user sees it on their first successful connection, once", async () => {
  const first = launch();
  assert.equal(await first.card.decided, false, "not before the headset connects");
  assert.deepEqual(first.preferences.writes, [["whatNextCard", "pending"]]);
  assert.equal(first.el("whatNextNotice").hidden, true);

  assert.equal(await first.connect(), true);
  assert.equal(first.el("whatNextNotice").hidden, false);
  assert.deepEqual(first.preferences.writes.at(-1), ["whatNextCard", "done"], "saved as done before it shows");

  // Reconnecting in the same launch, or any later launch, never shows it again.
  first.el("whatNextClose").click();
  assert.equal(await first.connect(), false);
  assert.equal(first.el("whatNextNotice").hidden, true);
  const later = launch({ saved: first.preferences.saved, online: true });
  assert.equal(await later.card.decided, false);
  assert.equal(await later.connect(), false);
  assert.equal(later.el("whatNextNotice").hidden, true);
  assert.equal(later.link.statusCalls, 0, "decided once; never asked again");
});

test("a connection already up when the app opens counts as the first one", async () => {
  const run = launch({ saved: { whatNextCard: "pending" }, online: true });
  assert.equal(await run.card.decided, true);
  assert.equal(run.el("whatNextNotice").hidden, false);
});

test("people who were set up before this version (an update) never see it, even on reconnects", async () => {
  const run = launch({ status: { needs_setup: false, local: false }, online: true });
  assert.equal(await run.card.decided, false);
  assert.deepEqual(run.preferences.writes, [["whatNextCard", "done"]]);
  assert.equal(await run.connect(), false);
  assert.equal(run.el("whatNextNotice").hidden, true);
});

test("if setup status can't be read, nothing is saved and the next launch asks again", async () => {
  for (const status of [new Error("server down"), null, { error: "?" }]) {
    const run = launch({ status, online: true });
    assert.equal(await run.card.decided, false);
    assert.equal(await run.connect(), false);
    assert.deepEqual(run.preferences.writes, []);
  }
});

test("having installed something, sent a file or asked for help first means it never shows", async () => {
  const run = launch();
  await run.card.armed;
  run.card.acted();
  await tick();
  assert.deepEqual(run.preferences.writes.at(-1), ["whatNextCard", "done"]);
  assert.equal(await run.connect(), false);
  assert.equal(run.el("whatNextNotice").hidden, true);

  // Even when it happens before the first check has finished deciding.
  const early = launch({ status: { needs_setup: true } });
  early.card.acted();
  assert.equal(await early.card.armed, false);
  await tick();
  assert.equal(early.preferences.saved.whatNextCard, "done");
  assert.equal(await early.connect(), false);
});

test("a launch with another card or prompt keeps it pending for a later launch's connection", async () => {
  const busy = launch({ saved: { whatNextCard: "pending" }, asked: true });
  assert.equal(await busy.connect(), false);
  assert.equal(busy.el("whatNextNotice").hidden, true);
  assert.deepEqual(busy.preferences.writes, [], "still pending");

  // Another card taking this launch's ask after it started waiting (the claim fails).
  const blocker = makeBlocker(true);
  const raced = launch({ saved: { whatNextCard: "pending" }, blocker, claim: () => false });
  const shown = raced.connect();
  blocker.set(false);
  assert.equal(await shown, false);
  assert.equal(raced.el("whatNextNotice").hidden, true);
  assert.deepEqual(raced.preferences.writes, []);

  const next = launch({ saved: busy.preferences.saved });
  assert.equal(await next.connect(), true, "the next launch's connection shows it");
});

test("it waits for the first-run checks and for the Setup Wizard and privacy notice to close", async () => {
  let release;
  const ready = new Promise(resolve => { release = resolve; });
  const blocker = makeBlocker(true);
  const run = launch({ saved: { whatNextCard: "pending" }, ready, blocker });
  const shown = run.connect();
  await tick();
  assert.equal(run.el("whatNextNotice").hidden, true);
  release();
  await tick();
  assert.equal(run.el("whatNextNotice").hidden, true, "the wizard is still open");
  blocker.set(false);
  assert.equal(await shown, true);
  assert.equal(run.el("whatNextNotice").hidden, false);
});

test("a connection that drops while it waits behind a notice keeps it for the next connection", async () => {
  const blocker = makeBlocker(true);  // the privacy notice, still open
  const run = launch({ saved: { whatNextCard: "pending" }, blocker });
  const first = run.connect();
  await tick();
  run.link.online = false;  // the headset went away before the notice closed
  blocker.set(false);
  assert.equal(await first, false, "never says connected while it isn't");
  assert.equal(run.el("whatNextNotice").hidden, true);
  assert.equal(run.preferences.saved.whatNextCard, "pending", "not used up");
  assert.equal(await run.connect(), true, "the next connection shows it");
});

test("a failed save means it never shows (so it can't repeat)", async () => {
  const run = launch({ saved: { whatNextCard: "pending" }, failWrite: true });
  assert.equal(await run.connect(), false);
  assert.equal(run.el("whatNextNotice").hidden, true);
});

test("it wants the launch while waiting for a connection that's up or just paired, and stops wanting it once shown", async () => {
  const run = launch({ saved: { whatNextCard: "pending" } });
  assert.equal(await run.card.wanted(), false, "not connected, nothing paired: other cards can have the launch");
  run.link.paired = true;
  assert.equal(await run.card.wanted(), true, "paired in the Setup Wizard: it connects next");
  run.link.paired = false;
  await run.connect();
  assert.equal(await run.card.wanted(), false);
  const done = launch({ saved: { whatNextCard: "done" }, online: true });
  assert.equal(await done.card.wanted(), false);
});

test("its actions: install, send a file, Discord, Report a problem; Close and Escape dismiss", async () => {
  for (const [button, check] of [
    ["whatNextInstall", o => assert.equal(o.install, 1)],
    ["whatNextSend", o => assert.equal(o.transfer, 1)],
    ["whatNextHelp", o => assert.deepEqual(o.external, [Community.DISCORD_URL])],
    ["whatNextReport", () => {}],
    ["whatNextClose", o => assert.deepEqual(o, { install: 0, transfer: 0, external: [] })],
  ]) {
    const run = launch({ saved: { whatNextCard: "pending" }, online: true });
    assert.equal(await run.card.decided, true);
    run.el(button).click();
    assert.equal(run.el("whatNextNotice").hidden, true, `${button} closes it`);
    check(run.opened);
  }
  const run = launch({ saved: { whatNextCard: "pending" }, online: true });
  await run.card.decided;
  assert.equal(run.document.key("Escape").defaultPrevented, true);
  assert.equal(run.el("whatNextNotice").hidden, true);
});

// The three one-off cards as the page wires them: one shared claim per launch (claimAsk in
// ui/index.html), and the community card standing back for a first connection.
function wholePage({ saved, online = false, paired = false }) {
  const document = makeDom([...CARD_IDS.whatNext, ...CARD_IDS.community, ...CARD_IDS.thanks]);
  const preferences = makePrefs(saved);
  const blocker = makeBlocker(true);  // the Setup Wizard, open at launch
  let taken = false;
  const claimAsk = () => (taken ? false : (taken = true));
  const page = launch({ saved: preferences, online, paired, blocker, document, claim: claimAsk,
                        asked: () => taken });
  const community = Community.mount({
    document, preferences, version: async () => "0.4.70",
    blocked: blocker.blocked, onChange: blocker.onChange,
    askedElsewhere: () => page.card.wanted(), onClaim: claimAsk, openExternal: () => {},
  });
  const thanks = Thanks.mount({
    document, preferences, today: () => "2026-12-16",
    askedElsewhere: async () => (await community.decided) || taken,
    blocked: blocker.blocked, onChange: blocker.onChange, onClaim: claimAsk, send: async () => ({}),
  });
  const visible = () => ["whatNextNotice", "communityNotice", "thanksNotice"].filter(id => !document.el(id).hidden);
  return { ...page, community, thanks, visible };
}

test("never in the same launch as the community or thank-you card", async () => {
  // A new user pairs in the Setup Wizard and closes it: the what-next card has the launch;
  // the community card waits for the next one (not saved as seen).
  const fresh = wholePage({ saved: { activeDays: "4", lastActiveDay: "2026-12-15" }, paired: true });
  const shown = fresh.connect();
  fresh.blocker.set(false);
  assert.equal(await shown, true);
  await fresh.community.decided; await fresh.thanks.decided; await tick();
  assert.deepEqual(fresh.visible(), ["whatNextNotice"]);
  assert.equal(fresh.preferences.saved.communityCardSeen, undefined, "the community card shows next launch instead");
  assert.equal(fresh.preferences.saved.thanksCardShown, undefined);

  // A launch where the community card had the ask before the headset connected: the
  // what-next card stays pending for a later launch.
  const later = wholePage({ saved: { whatNextCard: "pending" } });
  later.blocker.set(false);
  assert.equal(await later.community.decided, true);
  assert.equal(await later.connect(), false);
  await tick();
  assert.deepEqual(later.visible(), ["communityNotice"]);
  assert.equal(later.preferences.saved.whatNextCard, "pending");

  // The fifth day's thank-you had the launch: same.
  const thanksDay = wholePage({ saved: { whatNextCard: "pending", communityCardSeen: "0.4.70",
                                         activeDays: "4", lastActiveDay: "2026-12-15" } });
  thanksDay.blocker.set(false);
  assert.equal(await thanksDay.thanks.decided, true);
  assert.equal(await thanksDay.connect(), false);
  await tick();
  assert.deepEqual(thanksDay.visible(), ["thanksNotice"]);
  assert.equal(thanksDay.preferences.saved.whatNextCard, "pending");
});

test("the page wires it on the desktop app, after a connection, with one ask per visit", () => {
  const html = fs.readFileSync(path.join(ROOT, "ui", "index.html"), "utf8");
  for (const id of CARD_IDS.whatNext) assert.ok(html.includes(`id="${id}"`), `markup has #${id}`);
  assert.match(html, /<div class="notice" id="whatNextNotice" role="region" aria-labelledby="whatNextTitle" hidden>/);
  assert.match(html, /id="whatNextReport" data-report>/, "opens Report a problem like the Help menu");
  const scripts = ["/community-card.js", "/thanks-card.js", "/what-next-card.js"].map(s => html.indexOf(`<script src="${s}"></script>`));
  assert.ok(scripts.every(i => i > 0) && scripts[0] < scripts[1] && scripts[1] < scripts[2]);
  const wiring = html.slice(scripts[2]);
  assert.match(wiring, /window\.frameApp\?\.update \|\| !window\.frameApp\?\.preferences/, "desktop app only");
  assert.match(wiring, /setupStatus: \(\) => api\("\/api\/setup\/status"\)/);
  assert.match(wiring, /connected: \(\) => online === true/);
  assert.match(wiring, /paired: \(\) => !!window\.frameSetupWizard\?\.state\.paired/);
  assert.match(wiring, /openInstall: \(\) => \{ location\.hash = "#apps"; openInstallChooser\(\); \}/);
  assert.match(wiring, /openTransfer: \(\) => \{ location\.hash = "#transfer"; \}/);
  assert.equal((wiring.match(/onClaim: claimAsk,/g) || []).length, 3, "all three one-off cards share one claim");
  assert.match(wiring, /askedElsewhere: \(\) => whatNext\.wanted\(\)/, "the community card stands back for a first connection");
  assert.match(html, /function claimAsk\(\) \{\n  if \(oneOffCardShown \|\| contactPromptShown\) return false;\n  return oneOffCardShown = true;\n\}/);
  assert.match(html, /if \(await window\.frameWhatNext\?\.wanted\(\)\) return;/, "the contact prompt stands back too");
  assert.match(html, /onOnline: \(\) => window\.frameWhatNext\?\.connected\(\),/);
  const conn = fs.readFileSync(path.join(ROOT, "ui", "connection-ui.js"), "utf8");
  assert.match(conn, /if \(ok && was !== true && hooks\.onOnline\) hooks\.onOnline\(\);/, "every first successful status read");
  for (const fn of ["async function runJob(", "function sendFiles(", "function openBugReport("]) {
    const body = html.slice(html.indexOf(fn), html.indexOf("\n}", html.indexOf(fn)));
    assert.match(body, /window\.frameWhatNext\?\.acted\(\);/, `${fn} counts as having done something`);
  }

  const server = fs.readFileSync(path.join(ROOT, "ui", "server.py"), "utf8");
  assert.match(server, /"\/what-next-card\.js"/);
  const resources = fs.readFileSync(path.join(ROOT, "app", "build", "check-resources.js"), "utf8");
  assert.ok(resources.includes('"ui/what-next-card.js"'), "the packaged-app resource check covers it");
});
