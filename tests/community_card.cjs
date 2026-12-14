// The community card (ui/community-card.js): Discord and GitHub star, once per app
// version, after first-run setup and on the first launch after an update.
// Run: node --test tests/community_card.cjs
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const Card = require("../ui/community-card.js");
const ROOT = path.resolve(__dirname, "..");

function makeDom() {
  const elements = new Map();
  const ids = ["communityNotice", "communityText", "communityNotes", "communityDiscord", "communityStar", "communityLater"];
  for (const id of ids) elements.set(id, { id, hidden: id === "communityNotice" || id === "communityNotes", innerHTML: "", textContent: "" });
  const inCard = new Set(ids.filter(id => id !== "communityNotice").map(id => elements.get(id)));
  elements.get("communityNotice").contains = node => node === elements.get("communityNotice") || inCard.has(node);
  const keydown = new Set();
  let dialogOpen = false;
  const body = { tagName: "BODY" }, documentElement = { tagName: "HTML" };
  return {
    body, documentElement,
    getElementById: id => elements.get(id) || null, el: id => elements.get(id),
    addEventListener(type, fn) { if (type === "keydown") keydown.add(fn); },
    removeEventListener(type, fn) { if (type === "keydown") keydown.delete(fn); },
    listening: () => keydown.size,
    querySelector: sel => (sel === 'dialog[open], [popover]:not([popover="manual"]):popover-open' && dialogOpen ? { tagName: "DIALOG" } : null),
    setDialogOpen(on) { dialogOpen = on; },
    // A key press as the browser delivers it: to the focused element, bubbling to the document.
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

// Something that can block the card (the Setup Wizard, the privacy notice) and tell it when that changes.
function makeBlocker(on = false) {
  const watchers = new Set();
  let stopped = 0;
  return {
    get on() { return on; },
    get stopped() { return stopped; },
    get watching() { return watchers.size; },
    blocked: () => on,
    onChange(fn) { watchers.add(fn); return () => { watchers.delete(fn); stopped++; }; },
    set(value) { on = value; for (const fn of [...watchers]) fn(); },
  };
}

function mount({ saved, current = "0.4.68", ready, blocker = makeBlocker(), failWrite } = {}) {
  const document = makeDom();
  const preferences = makePrefs(saved, { failWrite });
  const opened = [];
  const card = Card.mount({
    document, preferences, ready,
    version: async () => current,
    blocked: blocker.blocked,
    onChange: blocker.onChange,
    openExternal: url => opened.push(url),
  });
  return { card, document, preferences, opened, blocker, el: document.el };
}

const tick = () => new Promise(resolve => setImmediate(resolve));

test("shows once per version: welcome when never shown, update after an earlier version", () => {
  assert.equal(Card.cardMode(undefined, "0.4.68"), "welcome");
  assert.equal(Card.cardMode("garbage", "0.4.68"), "welcome");
  assert.equal(Card.cardMode("0.4.67", "0.4.68"), "update");
  assert.equal(Card.cardMode("0.4.68", "0.4.68"), null);
  assert.equal(Card.cardMode("0.4.9", "0.4.68"), "update", "compared as numbers, not text");
  assert.equal(Card.cardMode("0.5.0-beta.1", "0.5.0"), "update");
  assert.equal(Card.cardMode("0.5.0-beta.1", "0.5.0-beta.2"), "update");
  assert.equal(Card.cardMode("0.5.0", "0.4.68"), null, "going back to an older build");
  assert.equal(Card.cardMode("0.5.0", "0.5.0-beta.2"), null);
  assert.equal(Card.cardMode(undefined, ""), null);
  assert.equal(Card.cardMode(undefined, undefined), null);
  assert.equal(Card.cardMode(undefined, "0.4.68<script>"), null);
});

test("a new user sees it only after first-run setup is done or dismissed, then never again for that version", async () => {
  let setupChecked;
  const ready = new Promise(resolve => { setupChecked = resolve; });
  const blocker = makeBlocker(false);
  const t = mount({ saved: {}, ready, blocker });
  await tick();
  assert.equal(t.el("communityNotice").hidden, true, "waits for the first-run checks");
  assert.deepEqual(t.preferences.writes, []);

  blocker.set(true);  // the first-run check opened the Setup Wizard
  setupChecked();
  await tick();
  assert.equal(t.el("communityNotice").hidden, true, "never on top of the Setup Wizard");
  assert.deepEqual(t.preferences.writes, []);
  assert.equal(blocker.watching, 1);

  blocker.set(false);  // the wizard closed (paired, or dismissed)
  assert.equal(await t.card.decided, true);
  assert.equal(t.el("communityNotice").hidden, false);
  assert.equal(t.card.state.mode, "welcome");
  assert.match(t.el("communityText").innerHTML, /Say hi to other Steam Frame owners/);
  assert.equal(t.el("communityNotes").hidden, true, "no What's new for a new user");
  assert.deepEqual(t.preferences.writes, [[Card.PREF_KEY, "0.4.68"]]);
  assert.equal(blocker.watching, 0, "stops watching once it has shown");

  // Next launch, same version: nothing.
  const again = mount({ saved: t.preferences.saved });
  assert.equal(await again.card.decided, false);
  assert.equal(again.el("communityNotice").hidden, true);
  assert.deepEqual(again.preferences.writes, []);
});

test("a launch another card wants or has claimed keeps it for the next launch, unsaved", async () => {
  for (const [askedElsewhere, onClaim] of [[async () => true, () => true], [async () => false, () => false]]) {
    const document = makeDom();
    const preferences = makePrefs({});
    const card = Card.mount({ document, preferences, version: async () => "0.4.68", askedElsewhere, onClaim, openExternal() {} });
    assert.equal(await card.decided, false);
    assert.equal(document.el("communityNotice").hidden, true);
    assert.deepEqual(preferences.writes, [], "still 'welcome' next launch");
  }
});

test("the first launch after an update shows it with What's new, once", async () => {
  const t = mount({ saved: { communityCardSeen: "0.4.67", padUsed: "1" }, current: "0.4.68" });
  assert.equal(await t.card.decided, true);
  assert.equal(t.card.state.mode, "update");
  assert.match(t.el("communityText").innerHTML, /Frame Control is now 0\.4\.68\./);
  assert.equal(t.el("communityNotes").hidden, false);
  t.el("communityNotes").onclick();
  assert.deepEqual(t.opened, ["https://github.com/saphid/frame-control/releases/tag/v0.4.68"]);
  assert.equal(t.preferences.saved.communityCardSeen, "0.4.68");
  assert.equal(t.preferences.saved.padUsed, "1");

  const next = mount({ saved: t.preferences.saved, current: "0.4.68" });
  assert.equal(await next.card.decided, false);
  const later = mount({ saved: t.preferences.saved, current: "0.4.69" });
  assert.equal(await later.card.decided, true);
  assert.equal(later.card.state.mode, "update");
});

test("going back to an older build and forward again never shows it twice for one version", async () => {
  const saved = {};
  const launches = [];
  for (const current of ["0.4.67", "0.4.68", "0.4.67", "0.4.68", "0.4.69"]) {
    const t = mount({ saved, current });
    launches.push([current, await t.card.decided, t.card.state.mode]);
  }
  assert.deepEqual(launches, [
    ["0.4.67", true, "welcome"], ["0.4.68", true, "update"],
    ["0.4.67", false, null], ["0.4.68", false, null], ["0.4.69", true, "update"],
  ]);
  assert.equal(saved.communityCardSeen, "0.4.69");
});

test("it is saved as seen before it shows, so a failed save means it never shows (no nag loop)", async () => {
  const t = mount({ saved: {}, failWrite: true });
  assert.equal(await t.card.decided, false);
  assert.equal(t.el("communityNotice").hidden, true);

  const document = makeDom();
  const card = Card.mount({
    document, version: async () => "0.4.68", openExternal() {},
    preferences: { read: async () => ({}), write: async () => false },
  });
  assert.equal(await card.decided, false);
  assert.equal(document.el("communityNotice").hidden, true);
});

test("buttons open the Discord invite and the repo; Not now and Escape close it", async () => {
  const t = mount({ saved: {} });
  await t.card.decided;
  assert.equal(t.el("communityLater").textContent, "Not now");
  t.el("communityDiscord").onclick();
  t.el("communityStar").onclick();
  assert.deepEqual(t.opened, ["https://discord.gg/eq8VMhqGYw", "https://github.com/saphid/frame-control"]);
  assert.equal(t.el("communityNotice").hidden, false, "stays so both can be used");
  assert.equal(t.el("communityLater").textContent, "Close");
  t.el("communityLater").onclick();
  assert.equal(t.el("communityNotice").hidden, true);

  const k = mount({ saved: {} });
  await k.card.decided;
  const doc = k.document;
  assert.equal(doc.key("Tab").defaultPrevented, false);
  assert.equal(k.el("communityNotice").hidden, false);
  const field = { tagName: "INPUT" };  // focus in a text field or a dialog elsewhere: Escape is theirs
  assert.equal(doc.key("Escape", field).defaultPrevented, false);
  assert.equal(k.el("communityNotice").hidden, false);
  // A modal dialog or the headset popover is open but focus fell to the page (a clicked
  // button went away, or text was clicked): Escape still belongs to it.
  doc.setDialogOpen(true);
  assert.equal(doc.key("Escape").defaultPrevented, false);
  assert.equal(k.el("communityNotice").hidden, false);
  doc.setDialogOpen(false);
  // Nothing focused (the card never takes focus): Escape closes it.
  assert.equal(doc.key("Escape").defaultPrevented, true);
  assert.equal(k.el("communityNotice").hidden, true);
  assert.equal(doc.listening(), 0, "stops listening once closed");

  const inside = mount({ saved: {} });
  await inside.card.decided;
  inside.document.key("Escape", inside.el("communityStar"));
  assert.equal(inside.el("communityNotice").hidden, true, "Escape from a focused card button");
  const hidden = mount({ saved: { communityCardSeen: "0.4.68" } });
  await hidden.card.decided;
  assert.equal(hidden.document.listening(), 0, "no key handling when it doesn't show");
});

test("it stays away when the first-run checks fail, the version is unknown, or there's no desktop bridge", async () => {
  const failed = mount({ saved: {}, ready: Promise.reject(new Error("no server")) });
  assert.equal(await failed.card.decided, false);
  const unknown = mount({ saved: {}, current: null });
  assert.equal(await unknown.card.decided, false);
  assert.deepEqual(unknown.preferences.writes, []);
  const document = makeDom();
  const noBridge = Card.mount({ document, version: async () => "0.4.68", openExternal() {} });
  assert.equal(await noBridge.decided, false);
});

test("the version in the text is escaped", () => {
  assert.match(Card.message("update", "<img src=x>"), /Frame Control is now &lt;img src=x&gt;\./);
});

test("the page loads it on the desktop app only, after first-run setup, and before the contact prompt", () => {
  const html = fs.readFileSync(path.join(ROOT, "ui", "index.html"), "utf8");
  for (const id of ["communityNotice", "communityText", "communityNotes", "communityDiscord", "communityStar", "communityLater"]) {
    assert.ok(html.includes(`id="${id}"`), `markup has #${id}`);
  }
  assert.match(html, /<div class="notice" id="communityNotice" role="region" aria-label="[^"]+" hidden>/);
  const wizard = html.indexOf('<script src="/setup-wizard.js"></script>');
  const card = html.indexOf('<script src="/community-card.js"></script>');
  assert.ok(wizard > 0 && card > wizard, "loads after the Setup Wizard");
  const wiring = html.slice(card);
  assert.match(wiring, /window\.frameApp\?\.update/, "desktop app only");
  assert.match(wiring, /ready: Promise\.all\(\[setupFirstRun, telemetryLoaded\]\)/);
  assert.match(wiring, /\$\("setupWizardDlg"\), \$\("privacyNotice"\)/);
  assert.match(html, /const setupFirstRun = window\.frameSetupWizard\.checkFirstRun\(\);/);
  assert.match(html, /if \(await communityShown \|\| oneOffCardShown\) return;/, "no contact prompt in a visit that showed the card");
  assert.match(wiring, /resolveCommunityShown\(Promise\.all\(\[card\.decided, thanks\.decided\]\)\.then\(\(\[a, b\]\) => a \|\| b\)\)/);
  assert.match(wiring, /catch \{ resolveCommunityShown\(false\); \}/);

  const server = fs.readFileSync(path.join(ROOT, "ui", "server.py"), "utf8");
  assert.match(server, /path == "\/community-card\.js"/);
  const resources = fs.readFileSync(path.join(ROOT, "app", "build", "check-resources.js"), "utf8");
  assert.ok(resources.includes('"ui/community-card.js"'), "the packaged-app resource check covers it");
});
