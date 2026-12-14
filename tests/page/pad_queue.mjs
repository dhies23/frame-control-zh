// The page's input queue, run in node against the real module ui/input-pad.js.
import { createRequire } from "module";
const require = createRequire(import.meta.url);
const InputPad = require("../../ui/input-pad.js");
const fail = msg => { console.log("FAIL " + msg); process.exit(1); };

function page(api) {
  const shown = [];
  const elements = {};
  const $ = id => elements[id] ||= { classList: { toggle() {} }, textContent: "", disabled: false, hidden: false };
  const ui = InputPad.mount({
    $,
    api,
    setTimeout: () => 1,
    clearTimeout: () => {},
    shared: { devGen: 0 },
    bind: false,
  });
  ui.pad.state = "ready";
  // Observe padShow state transitions via $ elements and ui.pad.state.
  const origSend = ui.padSend;
  const origFlush = ui.padFlush;
  // Also allow tracking raw responses by wrapping api.
  const wrapped = InputPad.mount({
    $,
    api: async (p, body) => {
      const res = await api(p, body);
      shown.push(res);
      return res;
    },
    setTimeout: () => 1,
    clearTimeout: () => {},
    shared: { devGen: 0 },
    bind: false,
  });
  wrapped.pad.state = "ready";
  void origSend; void origFlush; void ui;
  return { pad: wrapped.pad, shown, padSend: wrapped.padSend, padFlush: wrapped.padFlush, padShow: wrapped.padShow, elements };
}

// While a request is in flight, events queue by these rules.
{
  const { pad, padSend } = page(() => new Promise(() => {}));  // a request that never returns
  const send = (state, e) => { pad.state = state; padSend(e); };
  send("ready", { singlehold: true });     // goes out, and stays in flight
  send("error", { dx: 3 });                // dropped: a stale move while broken
  send("error", { singlerelease: true });  // kept
  send("off", { singlerelease: true });    // off: nothing was held
  send("pairing", { key: "a" });           // kept while reconnecting
  send("pairing", { dx: 1 });              // dropped
  for (let i = 0; i < 250; i++) send("pairing", { key: "x" });
  send("pairing", { singlerelease: true }); // kept past the 200 cap
  const q = pad.queue;
  if (!(q[0].singlerelease && q[1].key === "a" && q.at(-1).singlerelease && !q.some(e => "dx" in e)
        && q.filter(e => e.singlerelease).length === 2)) fail("queueing " + JSON.stringify(q.slice(0, 3)) + " len " + q.length);
}

// A request that fails, or reaches a link that had dropped, keeps its keys and releases.
for (const [label, api] of [["request failed", async () => { throw new Error("offline"); }],
                            ["not sent", async () => ({ state: "starting", sent: false })],
                            ["queue full", async () => ({ state: "waiting", sent: false })]]) {
  const { pad, padSend } = page(api);
  padSend({ dx: 5 });  // sent and lost: a move, fine to drop
  await new Promise(r => setTimeout(r, 0));
  pad.state = "ready";
  padSend({ singlerelease: true });
  padSend({ dx: 7 });  // queued while that request is in flight: stale once it fails
  padSend({ key: "b" });
  await new Promise(r => setTimeout(r, 0));
  const q = pad.queue;
  if (!(q.some(e => e.singlerelease) && q.some(e => e.key === "b") && !q.some(e => "dx" in e)))
    fail(label + ": " + JSON.stringify(q));
  if (pad.state === "ready") fail(label + ": state not shown");
}

// Physical key releases survive focus loss during a failed/reconnecting request,
// including a full queue. A lost keyup must not strand Ctrl/Alt/Super on the Frame.
{
  const { pad, padSend } = page(() => new Promise(() => {}));
  padSend({ keyCode: 29, down: true });
  pad.state = 'pairing';
  for (let i = 0; i < 250; i++) padSend({ key: 'x' });
  pad.state = 'error';
  for (const code of [20, 56, 29, 125]) padSend({ keyCode: code, down: false });
  if (pad.queue.filter(e => e.keyCode && e.down === false).length !== 4) fail('physical releases lost at queue cap');
}
for (const api of [async () => { throw Error('offline'); }, async () => ({ state: 'starting', sent: false })]) {
  const { pad, padSend } = page(api);
  padSend({ keyCode: 29, down: false });
  await new Promise(r => setTimeout(r, 0));
  if (!pad.queue.some(e => e.keyCode === 29 && e.down === false)) fail('unacknowledged physical release was lost');
}

// Acknowledged text is removed locally, but its pending status must reach padShow
// so failures reported after acceptance are polled without another keypress.
{
  const { pad, padSend, shown } = page(async () => ({ state: "ready", sent: true, queued: 1 }));
  padSend({ key: "é" });
  await new Promise(r => setTimeout(r, 0));
  if (pad.queue.length || shown.at(-1)?.queued !== 1) fail("accepted text is not polled");
}

// Exercise the real status/poll function: queued text leaves pointer controls
// usable, still polls, shows an eventual error, and does not silently retry it.
{
  const elements = {};
  let poll = null;
  const ui = InputPad.mount({
    $: id => elements[id] ||= { classList: { toggle() {} }, textContent: "" },
    api: async () => ({ state: "error", message: "Text is retained; try again." }),
    setTimeout: fn => { poll = fn; return 1; },
    clearTimeout: () => { poll = null; },
    shared: { devGen: 0 },
    bind: false,
  });
  ui.pad.state = "ready";
  ui.padShow({ state: "ready", queued: 1 });
  if (ui.pad.state !== "ready" || !poll) fail("pending text disabled pointer or skipped poll");
  await poll();
  if (ui.pad.state !== "error" || poll || !elements.padHint.textContent.includes("retained"))
    fail("asynchronous error not surfaced");
  ui.destroy();
}
console.log("queue rules ok");
