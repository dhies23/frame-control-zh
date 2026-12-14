import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const bridgePath = path.resolve(here, '../app/src/main/res/raw/android_bridge.js');
const bridgeSource = fs.readFileSync(bridgePath, 'utf8');

function createHarness() {
  const listeners = new Map();
  const calls = [];
  const toasts = [];
  const blobs = new Map();
  const textNodes = [
    { nodeValue: 'Battery alerts appear on companions. iOS may suspend phone notifications in the background.' },
    { nodeValue: 'On iPhone and iPad, the server runs on your Frame, so network folders must be mounted there.' },
  ];

  class FakeFileReader {
    readAsDataURL(blob) {
      blob.arrayBuffer().then((buf) => {
        const b64 = Buffer.from(buf).toString('base64');
        this.result = `data:${blob.type || 'application/octet-stream'};base64,${b64}`;
        this.onload?.();
      }, (err) => this.onerror?.(err));
    }
  }

  class FakeAnchor {
    constructor(href, download) {
      this.href = href;
      this.download = download;
      this.nativeClicks = 0;
    }
    hasAttribute(name) {
      return name === 'download' && this.download != null;
    }
    click() {
      this.nativeClicks++;
    }
  }

  const context = {
    URL,
    Blob,
    Uint8Array,
    atob: (s) => Buffer.from(s, 'base64').toString('binary'),
    FileReader: FakeFileReader,
    HTMLAnchorElement: FakeAnchor,
    NodeFilter: { SHOW_TEXT: 4 },
    location: { href: 'http://127.0.0.1:41234/', origin: 'http://127.0.0.1:41234' },
    alert: (msg) => toasts.push({ msg, alert: true }),
    fetch: async (url) => {
      const blob = blobs.get(url);
      if (!blob) return { ok: false, status: 404 };
      return { ok: true, status: 200, blob: async () => blob };
    },
    document: {
      body: {},
      addEventListener: (type, fn) => {
        if (!listeners.has(type)) listeners.set(type, []);
        listeners.get(type).push(fn);
      },
      createTreeWalker: () => {
        let idx = 0;
        return { nextNode: () => textNodes[idx++] || null };
      },
    },
    FrameNative: {
      postMessage: (raw) => {
        const msg = JSON.parse(raw);
        calls.push(msg);
        queueMicrotask(() => {
          if (msg.name === 'startSave') {
            context.window.__frameReply(
              msg.id,
              true,
              JSON.stringify({
                token: 'tok-1',
                fileName: msg.arg.name,
                location: msg.arg.image ? 'Pictures/Frame Control' : 'Downloads/Frame Control',
              })
            );
          } else if (msg.name === 'saveChunk') {
            context.window.__frameReply(msg.id, true, JSON.stringify(true));
          } else if (msg.name === 'finishSave') {
            context.window.__frameReply(
              msg.id,
              true,
              JSON.stringify({ fileName: 'frame-power-7.html', location: 'Downloads/Frame Control' })
            );
          } else if (msg.name === 'abortSave') {
            context.window.__frameReply(msg.id, true, JSON.stringify(true));
          } else {
            context.window.__frameReply(msg.id, true, JSON.stringify(true));
          }
        });
      },
    },
  };
  context.window = context;
  context.toast = (msg, err) => toasts.push({ msg, err: !!err });
  context.api = async () => {
    throw new Error("Frame Control's local server isn't running. Restart the app (Frame → Restart Server).");
  };

  vm.runInNewContext(bridgeSource, context);
  return { context, listeners, calls, toasts, blobs, textNodes, FakeAnchor };
}

// 1. Detached <a download href="blob:..."> triggers chunked non-image save to Downloads/Frame Control.
{
  const { context, calls, toasts, blobs, FakeAnchor } = createHarness();
  const blobUrl = 'blob:http://127.0.0.1:41234/report-uuid';
  blobs.set(blobUrl, new Blob(['<html>power report</html>'], { type: 'text/html' }));

  const a = new FakeAnchor(blobUrl, 'frame-power-7.html');
  a.click();
  assert.equal(a.nativeClicks, 0, 'Detached local blob download must be intercepted before native anchor click');

  await new Promise((r) => setTimeout(r, 30));
  assert.deepEqual(
    calls.map((c) => c.name),
    ['startSave', 'saveChunk', 'finishSave']
  );
  assert.equal(calls[0].arg.image, false);
  assert.equal(calls[0].arg.name, 'frame-power-7.html');
  assert.equal(calls[0].arg.mime, 'text/html');
  assert.ok(toasts.some((t) => t.msg.includes('Downloads/Frame Control')));
}

// 2. DOMContentLoaded rewrites desktop reconnect error and iOS-only copy for Android.
{
  const { context, listeners, textNodes } = createHarness();
  for (const fn of listeners.get('DOMContentLoaded') || []) fn();

  await assert.rejects(
    () => context.window.api('/api/status'),
    /Lost the connection to the Frame\. Wake the headset, check Wi-Fi or Tailscale/
  );
  assert.ok(textNodes[0].nodeValue.includes('Android battery optimization'));
  assert.ok(!textNodes[0].nodeValue.includes('iOS'));
  assert.ok(textNodes[1].nodeValue.includes('On Android, the server runs on your Frame'));
  assert.ok(!textNodes[1].nodeValue.includes('iPhone'));
}

// 3. __frameDownloadBlob rejects non-local origins.
{
  const { context } = createHarness();
  await assert.rejects(
    () => context.window.__frameDownloadBlob('blob:https://evil.example/id', 'bad.bin', 'application/octet-stream'),
    /Blocked blob download origin/
  );
}

console.log('android_bridge.js tests passed');
