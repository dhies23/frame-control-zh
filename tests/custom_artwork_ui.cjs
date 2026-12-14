const {test} = require('node:test');
const assert = require('node:assert/strict');
const ui = require('../ui/custom-artwork.js');

function fakeDom() {
  const elements = new Map();
  const listeners = new Map();
  function makeEl(id, tag = 'div') {
    const el = {
      id,
      tagName: tag.toUpperCase(),
      className: '',
      innerHTML: '',
      textContent: '',
      disabled: false,
      open: false,
      style: {},
      attributes: {},
      children: [],
      classList: {
        set: new Set(),
        add(c) { this.set.add(c); },
        remove(c) { this.set.delete(c); },
        contains(c) { return this.set.has(c); },
      },
      setAttribute(k, v) { this.attributes[k] = String(v); },
      appendChild(child) {
        this.children.push(child);
        if (child.id) elements.set(child.id, child);
        return child;
      },
      addEventListener(type, fn) {
        if (!listeners.has(id)) listeners.set(id, new Map());
        listeners.get(id).set(type, fn);
      },
      showModal() { this.open = true; },
      close() {
        this.open = false;
        listeners.get(id)?.get('close')?.();
      },
      querySelector(sel) {
        const m = sel.match(/\[data-art-preview="([^"]+)"\]/);
        if (m) return get(`preview:${m[1]}`);
        const f = sel.match(/\[data-art-file="([^"]+)"\]/);
        if (f) return get(`file:${f[1]}`);
        return null;
      },
    };
    return el;
  }
  function get(id) {
    if (!elements.has(id)) elements.set(id, makeEl(id));
    return elements.get(id);
  }
  const head = makeEl('head', 'head');
  const body = makeEl('body', 'body');
  const document = {
    head,
    body,
    getElementById(id) {
      if (id === 'customArtDlg' || id === 'customArtStyles') return elements.get(id) || null;
      return get(id);
    },
    createElement(tag) {
      return makeEl('', tag);
    },
  };
  return {document, elements, listeners, get};
}

function sampleStatus(customSlots = []) {
  const set = new Set(customSlots);
  return {
    kind: 'title',
    id: 'MyGame',
    name: 'My Game',
    limits: {max_bytes: ui.MAX_BYTES, formats: ['png', 'jpg', 'gif']},
    custom_slots: customSlots,
    slots: ui.DEFAULT_SLOTS.map(s => ({
      ...s,
      source: set.has(s.slot) ? 'custom' : 'auto',
      has_image: true,
      ext: 'png',
      size_bytes: 2048,
      mtime: 1700000000,
    })),
  };
}

test('validateFile enforces non-empty, 12 MiB limit, and supported image formats', () => {
  assert.match(ui.validateFile(null), /Choose a PNG/);
  assert.match(ui.validateFile({size: 0, type: 'image/png', name: 'empty.png'}), /empty/i);
  assert.match(ui.validateFile({size: ui.MAX_BYTES + 1, type: 'image/png', name: 'huge.png'}), /too large/i);
  assert.match(ui.validateFile({size: 512, type: 'image/svg+xml', name: 'x.svg'}), /Unsupported image format/);
  assert.match(ui.validateFile({size: 512, type: 'image/webp', name: 'x.webp'}), /Unsupported image format/);
  assert.match(ui.validateFile({size: 512, type: '', name: 'notes.txt'}), /Unsupported image format/);
  assert.equal(ui.validateFile({size: 1024, type: 'image/png', name: 'cover.png'}), null);
  assert.equal(ui.validateFile({size: 1024, type: 'image/jpeg', name: 'hero.jpg'}), null);
  assert.equal(ui.validateFile({size: 1024, type: 'image/gif', name: 'logo.gif'}), null);
  assert.equal(ui.validateFile({size: 1024, type: '', name: 'icon.JPG'}), null);
});

test('slotCardMarkup escapes untrusted metadata and toggles custom/auto badges & reset state', () => {
  const autoHtml = ui.slotCardMarkup({
    slot: 'grid', label: '<img src=x onerror=alert(1)>', width: 600, height: 900, aspect: '2:3',
    description: 'Tile <desc>', source: 'auto', has_image: false,
  }, false);
  assert.match(autoHtml, /&lt;img/);
  assert.doesNotMatch(autoHtml, /<img/);
  assert.match(autoHtml, /ca-badge-auto">Auto</);
  assert.match(autoHtml, />Upload</);
  assert.match(autoHtml, /data-art-reset="grid" disabled/);

  const customHtml = ui.slotCardMarkup({
    slot: 'hero', label: 'Hero background', width: 3840, height: 1240, aspect: '96:31',
    description: 'Backdrop', source: 'custom', has_image: true, size_bytes: 4096,
  }, false);
  assert.match(customHtml, /ca-badge-custom">Custom</);
  assert.match(customHtml, />Replace</);
  assert.doesNotMatch(customHtml, /data-art-reset="hero" disabled/);
});

test('open loads metadata and previews, upload posts raw image, reset reverts, close revokes blob URLs', async () => {
  const dom = fakeDom();
  const apiCalls = [];
  const fetchCalls = [];
  const createdUrls = [];
  const revokedUrls = [];
  const updatedKinds = [];
  let confirmCalls = 0;

  const urlApi = {
    createObjectURL() {
      const u = `blob:mock-${createdUrls.length + 1}`;
      createdUrls.push(u);
      return u;
    },
    revokeObjectURL(u) { revokedUrls.push(u); },
  };

  let currentCustom = [];
  const ctrl = ui.mount({
    document: dom.document,
    api: async (path, body, device) => {
      apiCalls.push({path, body, device});
      if (body && body.action === 'reset') {
        currentCustom = body.all ? [] : currentCustom.filter(s => s !== body.slot);
        return {...sampleStatus(currentCustom), message: body.all ? 'Reset all' : `Reset ${body.slot}`};
      }
      return sampleStatus(currentCustom);
    },
    fetchRaw: async (path, opts) => {
      fetchCalls.push({path, opts});
      if (opts.method === 'POST') {
        const slot = new URL('http://127.0.0.1' + path).searchParams.get('slot');
        currentCustom = [...new Set([...currentCustom, slot])];
        return {
          ok: true,
          status: 200,
          json: async () => ({...sampleStatus(currentCustom), message: `Updated ${slot}`, warnings: []}),
        };
      }
      return {ok: true, status: 200, blob: async () => ({size: 16})};
    },
    getContext: () => ({generation: 1, device: 'dev-1'}),
    onUpdated: (kind, id) => updatedKinds.push([kind, id]),
    confirm: () => { confirmCalls++; return true; },
    urlApi,
  });

  await ctrl.open({kind: 'title', id: 'MyGame', name: 'My Game'});
  assert.equal(dom.get('customArtDlg').open, true);
  assert.equal(apiCalls[0].path, '/api/artwork/custom?kind=title&id=MyGame');
  assert.equal(apiCalls[0].device, 'dev-1');
  assert.equal(createdUrls.length, 5);
  assert.equal(dom.get('customArtResetAll').disabled, true);

  // Reject bad file client-side before hitting server.
  const badOk = await ctrl.uploadSlot('grid', {size: 100, type: 'image/svg+xml', name: 'bad.svg'});
  assert.equal(badOk, false);
  assert.match(dom.get('customArtStatus').textContent, /Unsupported image format/);

  // Valid upload sends binary POST, updates state, revokes previous URLs, triggers onUpdated.
  const ok = await ctrl.uploadSlot('grid', {size: 2048, type: 'image/png', name: 'cover.png'});
  assert.equal(ok, true);
  assert.equal(fetchCalls.some(c => c.opts.method === 'POST' && c.path.includes('slot=grid')), true);
  assert.equal(dom.get('customArtResetAll').disabled, false);
  assert.deepEqual(updatedKinds, [['title', 'MyGame']]);
  assert.ok(revokedUrls.length >= 5);

  // Single-slot reset does not require confirm; full reset does.
  assert.equal(await ctrl.resetSlot('grid'), true);
  assert.equal(confirmCalls, 0);
  assert.deepEqual(apiCalls[apiCalls.length - 1].body, {action: 'reset', kind: 'title', id: 'MyGame', slot: 'grid'});

  await ctrl.uploadSlot('hero', {size: 4096, type: 'image/jpeg', name: 'hero.jpg'});
  assert.equal(await ctrl.resetSlot('all'), true);
  assert.equal(confirmCalls, 1);
  assert.deepEqual(apiCalls[apiCalls.length - 1].body, {action: 'reset', kind: 'title', id: 'MyGame', all: true});

  const beforeCloseRevoked = revokedUrls.length;
  ctrl.close();
  assert.equal(dom.get('customArtDlg').open, false);
  assert.ok(revokedUrls.length > beforeCloseRevoked);
});
