// The Android store's app page, run in node against the real module ui/store-ui.js.
// Issue #68: clicking an app opened an empty dialog (a bare horizontal line), because the
// Devices page's renderDetail replaced the store's. The store's is renderAppDetail now.
import { createRequire } from "module";
const require = createRequire(import.meta.url);
const StoreUI = require("../../ui/store-ui.js");
const fail = msg => { console.log("FAIL " + msg); process.exit(1); };

// A fake page: elements by id. The install panel's elements exist only while
// #detailBody holds the real app page, as in the browser.
function page(api = async () => ({}), androidApps = []) {
  const els = { appDetail: { open: false, scrollTop: 0, showModal() { this.open = true; } } };
  const inPage = id => ["detailInstall", "detailInstallNote", "detailProgress", "detailOffers"].includes(id);
  const $ = id => inPage(id) && !(els.detailBody?.innerHTML || "").includes(`id="${id}"`) ? null
    : (els[id] ||= { innerHTML: "", textContent: "", hidden: false, value: 0, setAttribute() {}, removeAttribute() {}, querySelectorAll: () => [] });
  const document = { activeElement: null, querySelector: () => null };
  const consoleObj = { error() {} };
  const calls = [];
  const ui = StoreUI.mount({
    document,
    window: { open() { fail("an in-app installation opened an external page"); } },
    $,
    console: consoleObj,
    api: (...a) => { calls.push(a); return api(...a); },
    runJob: async (_title, _key, work) => work(),
    act: async (_title, work) => work(),
    shared: { devGen: 0 },
    bind: false,
  });
  ui.androidApps = androidApps;
  return {
    els,
    sourceState: ui.sourceState,
    calls,
    renderAppDetail: ui.renderAppDetail,
    openStoreApp: ui.openStoreApp,
    storeCard: ui.storeCard,
    storeRow: ui.storeRow,
    storePickEligible: StoreUI.storePickEligible,
  };
}

const offer = { source: "fdroid", id: "org.example.brush", source_name: "F-Droid", name: "Open Brush", summary: "Paint in VR",
                description: "Paint in 3D.", version: "2.1", version_code: 21, package: "org.example.brush",
                artwork: { icon: "/source-image/abc", screenshots: [] }, downloadable: true, verdict: { tone: "works", label: "Works" } };

// An app from the catalogue: its page renders, with its name, install and sources.
{
  const p = page();
  p.sourceState.detail = { app: { name: "Open Brush", offers: [{ ...offer }] }, choice: 0 };
  if (p.renderAppDetail() !== true) fail("a good listing reported a render failure");
  const html = p.els.detailBody.innerHTML;
  if (!html.includes('id="detailTitle">Open Brush<')) fail("app page has no title: " + html.slice(0, 200));
  if (!html.includes('id="detailInstall"') || !html.includes("Get it from")) fail("app page has no install panel");
  if (html.includes('role="alert"')) fail("a good listing showed the error state");
}

// A catalogue listing that is already installed offers its management page.
{
  const p = page(undefined, [{ package: offer.package }]);
  p.sourceState.detail = { app: { name: offer.name, offers: [{ ...offer }] }, choice: 0 };
  if (p.renderAppDetail() !== true) fail("an installed listing reported a render failure");
  if (p.els.detailInstall.textContent !== "View installed app") fail("installed listing offered another install");
}

// A listing that can't render (no offer to show) gets a clear message, not an empty dialog.
{
  const p = page();
  p.sourceState.detail = { app: { name: "Broken <App>", offers: [] }, choice: 0 };
  if (p.renderAppDetail() !== false) fail("a broken listing reported success");
  const html = p.els.detailBody.innerHTML;
  if (!html.includes('role="alert"') || !html.includes("We couldn't show Broken &lt;App&gt;")) fail("no error state: " + html);
  if (!html.includes('data-close="appDetail"')) fail("error state has no way to close");
}

// Opening a listing that can't render: the error stays up, no details request, nothing thrown.
{
  const p = page(async () => { throw new Error("offline"); });
  p.sourceState.apps = [{ name: "Broken", offers: [] }];
  await p.openStoreApp(0, true);
  if (!p.els.appDetail.open || !p.els.detailBody.innerHTML.includes('role="alert"')) fail("broken listing didn't open with the error");
  if (p.calls.length) fail("asked for details of a listing that couldn't render");
}

// Opening a good listing: the dialog opens with its page, and fresher details fill it in.
{
  const p = page(async () => ({ description: "Fresh description." }));
  p.sourceState.apps = [{ name: "Open Brush", offers: [{ ...offer }] }];
  await p.openStoreApp(0);
  if (!p.els.appDetail.open || !p.els.detailBody.innerHTML.includes("Fresh description.")) fail("details didn't fill in the page");
  if (!String(p.calls[0]?.[0]).startsWith("/api/sources/details?")) fail("no details request: " + JSON.stringify(p.calls));
}

// A good listing whose details request fails keeps its page, with a note.
{
  const p = page(async () => { throw new Error("offline"); });
  p.sourceState.apps = [{ name: "Open Brush", offers: [{ ...offer }] }];
  await p.openStoreApp(0);
  if (!p.els.detailBody.innerHTML.includes('id="detailTitle">Open Brush<')) fail("page lost after a failed details request");
  if (!p.els.detailInstallNote.textContent.includes("couldn't be refreshed")) fail("no note after a failed details request");
}
// The featured Install starts a new or failed job, while a job already running or
// installed opens its details without another install or a launch command.
for (const [job, expected] of [[null, 1], [{ done: false }, 0],
    [{ done: true, result: { package: offer.package } }, 0], [{ done: true, error: "offline" }, 1]]) {
  const p = page(async path => path === "/api/sources/install" ? { package: offer.package } : path === "/api/android" ? { apps: [] } : {});
  p.sourceState.apps = [{ name: "Open Brush", offers: [{ ...offer }] }];
  if (job) p.sourceState.jobs.set(`${offer.source}:${offer.id}`, job);
  await p.openStoreApp(0, true);
  if (!p.els.appDetail.open || !p.els.detailBody.innerHTML.includes('id="detailInstall"')) fail("hero installation didn't open details");
  const installs = p.calls.filter(([path]) => path === "/api/sources/install");
  if (installs.length !== expected) fail(`expected ${expected} installation requests, got ${installs.length}`);
  if (installs.some(([, body]) => body.source !== offer.source || body.id !== offer.id)) fail("installed a different offer");
  if (p.calls.some(([path]) => path === "/api/android" && path !== undefined)) {
    // Only /api/android refreshes (without body) are allowed after install; no launch command.
    if (p.calls.some(([path, body]) => path === "/api/android" && body)) fail("hero Install launched an already installed app");
  }
}

// Report warnings appear on real cards, shelves and details; they are advisory.
for (const [kind, tone, label] of [['no', 'warning', 'Reported not working'], ['maybe', 'issues', 'Reported issues']]) {
  const p = page();
  const o = { ...offer, verdict: { tone, label: label + ' on the Frame' },
    compat_report: { verdict: kind, lines: ['Reported <unsafe> notes', '2 reports, 0 working'] } };
  const app = { name: o.name, offers: [o] };
  p.sourceState.apps = [app];
  p.sourceState.detail = { app, choice: 0 };
  const card = p.storeCard(app), shelf = p.storeRow('VR picks', 'Synthetic fixtures', [app]);
  if (!card.includes('>' + label + '</span>') || !shelf.includes('>' + label + '</span>')) fail('warning missing on card or shelf');
  if (!p.renderAppDetail()) fail('report detail did not render');
  const html = p.els.detailBody.innerHTML;
  if (!html.includes('Saved compatibility reports') || !html.includes('Reported &lt;unsafe&gt; notes')) fail('report evidence missing or unescaped');
  if (html.includes('Reported <unsafe>')) fail('report notes injected HTML');
  if (p.els.detailInstall.disabled || p.els.detailInstall.textContent !== 'Install on the Frame') fail('report disabled installation');
  if (kind === 'no' && p.storePickEligible(o)) fail('broken report is eligible for featured/VR picks');
  // A positive report cannot remove a hard blocker. Negative evidence stays visible too.
  for (const reportKind of [kind, 'works']) {
    const blocked = { ...o, verdict: { tone: 'blocked', label: 'No arm64 build' }, compat_report: { ...o.compat_report, verdict: reportKind } };
    app.offers = [blocked];
    if (!p.renderAppDetail() || !p.els.detailInstall.disabled) fail('report overrode hard blocker');
    if (p.storePickEligible(blocked)) fail('blocked app eligible for picks');
    if (reportKind !== 'works' && !p.storeCard(app).includes('>' + label + '</span>')) fail('hard blocker hid report warning');
  }
}

console.log("ok");
