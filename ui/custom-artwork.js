/* Custom Steam library artwork manager for sideloaded titles and installed Android apps.
 * Uses the host page's authenticated api() and fetch helpers (X-Frame-UI + X-Frame-Device). */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.FrameCustomArtwork = factory();
})(typeof window === 'object' ? window : globalThis, function () {
  'use strict';

  const MAX_BYTES = 12 * 1024 * 1024;
  const ALLOWED_MIMES = new Set(['image/png', 'image/jpeg', 'image/jpg', 'image/gif']);
  const ALLOWED_EXTS = /\.(png|jpe?g|gif)$/i;
  const DEFAULT_SLOTS = [
    {slot: 'grid', label: '竖版封面（网格）', width: 600, height: 900, aspect: '2:3', description: '库网格图块'},
    {slot: 'wide', label: '宽版胶囊图', width: 920, height: 430, aspect: '92:43', description: '最近游戏与页首横幅'},
    {slot: 'hero', label: '主视觉背景', width: 3840, height: 1240, aspect: '96:31', description: '游戏详情背景大图'},
    {slot: 'logo', label: 'Logo', width: 1280, height: 480, aspect: '8:3', description: '透明标题图层'},
    {slot: 'icon', label: 'Icon', width: 256, height: 256, aspect: '1:1', description: '小型列表与快捷方式图标'},
  ];

  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));

  function formatBytes(bytes) {
    if (!Number.isFinite(bytes) || bytes < 0) return '';
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
    return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
  }

  function validateFile(file, limits) {
    const maxBytes = (limits && Number.isFinite(limits.max_bytes)) ? limits.max_bytes : MAX_BYTES;
    if (!file || typeof file.size !== 'number') {
      return '请选择 PNG、JPEG 或 GIF 图片文件';
    }
    if (file.size <= 0) {
      return '图片文件是空的，请选择 PNG、JPEG 或 GIF 图片。';
    }
    if (file.size > maxBytes) {
      return `图片过大（${formatBytes(file.size)}）。最大文件大小为 ${Math.round(maxBytes / (1024 * 1024))} MiB。`;
    }
    const type = String(file.type || '').trim().toLowerCase();
    const name = String(file.name || '').trim();
    if (type && !ALLOWED_MIMES.has(type)) {
      return '不支持的图片格式，请上传 PNG、JPEG 或 GIF 图片。';
    }
    if (!type && name && !ALLOWED_EXTS.test(name)) {
      return '不支持的图片格式，请上传 PNG、JPEG 或 GIF 图片。';
    }
    return null;
  }

  function slotCardMarkup(slotInfo, busy) {
    const slot = esc(slotInfo.slot);
    const isCustom = slotInfo.source === 'custom';
    const hasImage = !!slotInfo.has_image;
    const dims = `${slotInfo.width}×${slotInfo.height}`;
    const meta = [dims, slotInfo.aspect, slotInfo.size_bytes ? formatBytes(slotInfo.size_bytes) : ''].filter(Boolean).join(' · ');
    const badgeClass = isCustom ? 'ca-badge ca-badge-custom' : 'ca-badge ca-badge-auto';
    const badgeLabel = isCustom ? 'Custom' : 'Auto';
    const transparent = slotInfo.slot === 'logo' || slotInfo.slot === 'icon';
    return `<section class="ca-card${isCustom ? ' is-custom' : ''}" data-art-slot="${slot}" data-art-drop="${slot}">
      <div class="ca-card-head">
        <div>
          <strong class="ca-slot-name">${esc(slotInfo.label)}</strong>
          <div class="ca-slot-meta">${esc(meta)}</div>
        </div>
        <span class="${badgeClass}">${badgeLabel}</span>
      </div>
      <div class="ca-preview ca-preview-${slot}${transparent ? ' ca-checker' : ''}" data-art-preview="${slot}" role="button" tabindex="0" aria-label="拖放或选择图片，用于 ${esc(slotInfo.label)}">
        <span class="ca-placeholder">${hasImage ? '正在加载预览…' : '将 PNG、JPEG 或 GIF 拖到此处'}</span>
      </div>
      <p class="ca-desc">${esc(slotInfo.description || '')}</p>
      <div class="ca-actions">
        <input type="file" accept="image/png,image/jpeg,image/gif" hidden data-art-file="${slot}">
        <button type="button" class="small action" data-art-pick="${slot}" ${busy ? 'disabled' : ''}>${isCustom || hasImage ? 'Replace' : 'Upload'}</button>
        <button type="button" class="small" data-art-reset="${slot}" ${busy || !isCustom ? 'disabled' : ''} title="${isCustom ? '将此封面槽位恢复为自动封面' : '已在用自动封面'}">恢复为自动</button>
      </div>
    </section>`;
  }

  function summaryText(data) {
    const slots = (data && Array.isArray(data.slots)) ? data.slots : DEFAULT_SLOTS;
    const customCount = slots.filter(s => s.source === 'custom').length;
    if (!customCount) return '全部 5 个槽位都使用自动封面（SteamGridDB / 来源 / 生成）。';
    return `${customCount} of ${slots.length} slot${customCount === 1 ? '' : 's'} 个自定义 · 自动刷新与回填时受到保护。`;
  }

  const STYLES = `
    .custom-art-dlg { width:min(920px, calc(100vw - 32px)); max-width:none; }
    .custom-art-dlg h2 { margin:0 0 6px; }
    .ca-sub { margin:0 0 14px; color:var(--muted, #9bb0c4); font-size:13px; line-height:1.45; }
    .ca-toolbar { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:10px; margin:0 0 14px; padding:10px 12px; border:1px solid #ffffff1a; border-radius:10px; background:#ffffff08; }
    .ca-summary { font-size:13px; color:var(--text, #eef4fa); }
    .ca-status { margin:0 0 14px; min-height:20px; font-size:13px; color:var(--muted, #9bb0c4); }
    .ca-status.is-error { color:#ff8e8e; }
    .ca-status.is-ok { color:#7de2a3; }
    .ca-grid { display:grid; grid-template-columns:repeat(auto-fill, minmax(250px, 1fr)); gap:14px; }
    .ca-card { display:flex; flex-direction:column; gap:10px; padding:12px; border:1px solid #ffffff1a; border-radius:12px; background:#0f1823; transition:border-color .15s, background .15s; }
    .ca-card.is-custom { border-color:#58b0ff66; }
    .ca-card.is-dragover { border-color:#58b0ff; background:#162638; }
    .ca-card-head { display:flex; align-items:flex-start; justify-content:space-between; gap:8px; }
    .ca-slot-name { display:block; font-size:14px; line-height:1.25; }
    .ca-slot-meta { font-size:12px; color:var(--muted, #9bb0c4); margin-top:2px; }
    .ca-badge { font-size:11px; font-weight:600; padding:2px 8px; border-radius:999px; white-space:nowrap; letter-spacing:.02em; }
    .ca-badge-custom { background:#2a6db0; color:#fff; }
    .ca-badge-auto { background:#ffffff14; color:var(--muted, #9bb0c4); }
    .ca-preview { position:relative; display:flex; align-items:center; justify-content:center; width:100%; height:150px; border-radius:8px; overflow:hidden; background:#091018; border:1px dashed #ffffff24; cursor:pointer; }
    .ca-preview.ca-checker { background-image:linear-gradient(45deg, #1b2735 25%, transparent 25%), linear-gradient(-45deg, #1b2735 25%, transparent 25%), linear-gradient(45deg, transparent 75%, #1b2735 75%), linear-gradient(-45deg, transparent 75%, #1b2735 75%); background-size:16px 16px; background-position:0 0, 0 8px, 8px -8px, -8px 0; }
    .ca-preview img { max-width:100%; max-height:100%; width:auto; height:auto; object-fit:contain; display:block; }
    .ca-preview-grid img, .ca-preview-wide img, .ca-preview-hero img { width:100%; height:100%; object-fit:cover; }
    .ca-placeholder { font-size:12px; color:var(--muted, #9bb0c4); text-align:center; padding:8px; }
    .ca-desc { margin:0; font-size:12px; color:var(--muted, #9bb0c4); }
    .ca-actions { display:flex; flex-wrap:wrap; gap:8px; margin-top:auto; }
    @media (max-width: 600px) { .ca-grid { grid-template-columns:1fr; } }
  `;

  function ensureStyles(document) {
    if (!document.head || document.getElementById('customArtStyles')) return;
    const style = document.createElement('style');
    style.id = 'customArtStyles';
    style.textContent = STYLES;
    document.head.appendChild(style);
  }

  function ensureDialog(document) {
    let dlg = document.getElementById('customArtDlg');
    if (dlg) return dlg;
    dlg = document.createElement('dialog');
    dlg.id = 'customArtDlg';
    dlg.className = 'dlg installed-detail custom-art-dlg';
    dlg.setAttribute('aria-labelledby', 'customArtTitle');
    dlg.innerHTML = `
      <button class="store-close" type="button" id="customArtClose" aria-label="Close custom artwork">×</button>
      <span class="eyebrow" id="customArtKind">自定义封面</span>
      <h2 id="customArtTitle">自定义封面</h2>
      <p class="ca-sub">可为任意 Steam 库槽位上传 PNG、JPEG 或 GIF 图片（最大 12 MiB）。把图片拖到槽位上，或选择文件。自定义槽位在自动刷新和回填时不会被覆盖，直到你恢复为自动。</p>
      <div class="ca-toolbar">
        <span class="ca-summary" id="customArtSummary"></span>
        <button type="button" class="small danger" id="customArtResetAll" disabled>全部恢复为自动</button>
      </div>
      <p class="ca-status" id="customArtStatus" role="status" aria-live="polite"></p>
      <div class="ca-grid" id="customArtGrid"></div>`;
    document.body.appendChild(dlg);
    return dlg;
  }

  function mount({
    document,
    api,
    fetchRaw,
    getContext = () => ({generation: 0, device: undefined}),
    onUpdated = () => {},
    confirm = text => globalThis.confirm(text),
    toast = () => {},
    urlApi = globalThis.URL,
  }) {
    ensureStyles(document);
    const dlg = ensureDialog(document);
    const get = id => document.getElementById(id);

    const state = {
      kind: null,
      id: null,
      name: '',
      data: null,
      busy: false,
      seq: 0,
      objectUrls: [],
    };

    function revokePreviews() {
      for (const u of state.objectUrls) {
        try { urlApi?.revokeObjectURL?.(u); } catch {}
      }
      state.objectUrls = [];
    }

    function setStatus(message, tone = '') {
      const el = get('customArtStatus');
      if (!el) return;
      el.textContent = message || '';
      el.className = 'ca-status' + (tone === 'error' ? ' is-error' : tone === 'ok' ? ' is-ok' : '');
    }

    function render() {
      const slots = state.data?.slots || DEFAULT_SLOTS.map(s => ({...s, source: 'auto', has_image: false}));
      const customCount = slots.filter(s => s.source === 'custom').length;
      get('customArtKind').textContent = state.kind === 'android' ? 'Android 应用 · Steam 封面' : '侧载游戏 · Steam 封面';
      get('customArtTitle').textContent = state.name ? `封面 · ${state.name}` : '自定义封面';
      get('customArtSummary').textContent = state.data ? summaryText(state.data) : '正在加载封面槽位…';
      get('customArtResetAll').disabled = state.busy || !state.data || customCount === 0;
      get('customArtGrid').innerHTML = slots.map(s => slotCardMarkup(s, state.busy)).join('');
    }

    async function loadPreviews(seq, gen, device) {
      revokePreviews();
      const slots = state.data?.slots || [];
      await Promise.all(slots.map(async s => {
        if (!s.has_image) return;
        const box = dlg.querySelector(`[data-art-preview="${s.slot}"]`);
        if (!box) return;
        try {
          const q = `kind=${encodeURIComponent(state.kind)}&id=${encodeURIComponent(state.id)}&slot=${encodeURIComponent(s.slot)}&v=${encodeURIComponent(String(s.mtime || Date.now()))}`;
          const res = await fetchRaw(`/api/artwork/custom/image?${q}`, {method: 'GET', device});
          if (seq !== state.seq || getContext().generation !== gen) return;
          if (!res.ok) {
            box.innerHTML = '<span class="ca-placeholder">预览不可用</span>';
            return;
          }
          const blob = await res.blob();
          if (seq !== state.seq || getContext().generation !== gen) return;
          const objectUrl = urlApi.createObjectURL(blob);
          state.objectUrls.push(objectUrl);
          box.innerHTML = `<img src="${esc(objectUrl)}" alt="${esc(s.label)} preview">`;
        } catch {
          if (seq === state.seq) {
            box.innerHTML = '<span class="ca-placeholder">预览不可用</span>';
          }
        }
      }));
    }

    async function refreshSlots(keepStatus = false) {
      if (!state.kind || !state.id) return null;
      const seq = ++state.seq;
      const ctx = getContext();
      if (!keepStatus) setStatus('正在从 Frame 加载封面…');
      try {
        const q = `kind=${encodeURIComponent(state.kind)}&id=${encodeURIComponent(state.id)}`;
        const data = await api(`/api/artwork/custom?${q}`, undefined, ctx.device);
        if (seq !== state.seq || getContext().generation !== ctx.generation) return null;
        state.data = data;
        if (data.name) state.name = data.name;
        render();
        if (!keepStatus) setStatus('');
        await loadPreviews(seq, ctx.generation, ctx.device);
        return data;
      } catch (error) {
        if (seq !== state.seq || error?.stale) return null;
        setStatus(error.message || '无法加载封面。', 'error');
        return null;
      }
    }

    async function uploadSlot(slot, file) {
      if (state.busy || !state.kind || !state.id) return false;
      const validationError = validateFile(file, state.data?.limits);
      if (validationError) {
        setStatus(validationError, 'error');
        return false;
      }
      const ctx = getContext();
      const slotMeta = (state.data?.slots || DEFAULT_SLOTS).find(s => s.slot === slot);
      const label = slotMeta ? slotMeta.label : slot;
      state.busy = true;
      render();
      setStatus(`正在上传并应用 ${label}…`);
      try {
        const q = `kind=${encodeURIComponent(state.kind)}&id=${encodeURIComponent(state.id)}&slot=${encodeURIComponent(slot)}`;
        const res = await fetchRaw(`/api/artwork/custom?${q}`, {
          method: 'POST',
          device: ctx.device,
          contentType: file.type || 'application/octet-stream',
          filename: file.name || `${slot}.png`,
          body: file,
        });
        const payload = await res.json().catch(() => ({error: `HTTP ${res.status}`}));
        if (getContext().generation !== ctx.generation) return false;
        if (!res.ok) throw new Error(payload.error || `HTTP ${res.status}`);
        state.data = payload;
        if (payload.name) state.name = payload.name;
        state.busy = false;
        render();
        const warnText = Array.isArray(payload.warnings) && payload.warnings.length ? ` (${payload.warnings.join('; ')})` : '';
        const msg = (payload.message || `Updated ${label}.`) + warnText;
        setStatus(msg, 'ok');
        toast(payload.message || `Updated ${label}`);
        const seq = ++state.seq;
        await loadPreviews(seq, ctx.generation, ctx.device);
        onUpdated(state.kind, state.id);
        return true;
      } catch (error) {
        state.busy = false;
        render();
        setStatus(error.message || `无法上传 ${label}.`, 'error');
        const seq = ++state.seq;
        loadPreviews(seq, ctx.generation, ctx.device);
        return false;
      }
    }

    async function resetSlot(slot) {
      if (state.busy || !state.kind || !state.id) return false;
      const isAll = slot === 'all';
      if (isAll && !confirm(`要把 ${state.name || state.id} 的全部自定义封面槽位恢复为自动封面吗？`)) {
        return false;
      }
      const ctx = getContext();
      const slotMeta = !isAll && (state.data?.slots || DEFAULT_SLOTS).find(s => s.slot === slot);
      const label = isAll ? '全部槽位' : (slotMeta ? slotMeta.label : slot);
      state.busy = true;
      render();
      setStatus(`Resetting ${label} 恢复为自动…`);
      try {
        const body = isAll
          ? {action: 'reset', kind: state.kind, id: state.id, all: true}
          : {action: 'reset', kind: state.kind, id: state.id, slot};
        const payload = await api('/api/artwork/custom', body, ctx.device);
        if (getContext().generation !== ctx.generation) return false;
        state.data = payload;
        if (payload.name) state.name = payload.name;
        state.busy = false;
        render();
        const msg = payload.message || `重置 ${label} 恢复为自动。`;
        setStatus(msg, 'ok');
        toast(msg);
        const seq = ++state.seq;
        await loadPreviews(seq, ctx.generation, ctx.device);
        onUpdated(state.kind, state.id);
        return true;
      } catch (error) {
        state.busy = false;
        render();
        if (!error?.stale) setStatus(error.message || `无法重置 ${label}.`, 'error');
        const seq = ++state.seq;
        loadPreviews(seq, ctx.generation, ctx.device);
        return false;
      }
    }

    async function open({kind, id, name = ''}) {
      state.kind = kind;
      state.id = id;
      state.name = name || id;
      state.data = null;
      state.busy = false;
      revokePreviews();
      render();
      if (!dlg.open) dlg.showModal();
      return refreshSlots();
    }

    function close() {
      state.seq++;
      revokePreviews();
      if (dlg.open) dlg.close();
    }

    get('customArtClose').onclick = close;
    dlg.addEventListener('close', () => {
      state.seq++;
      revokePreviews();
    });
    get('customArtResetAll').onclick = () => resetSlot('all');

    const grid = get('customArtGrid');
    grid.addEventListener('click', event => {
      if (state.busy) return;
      const pick = event.target.closest('[data-art-pick]');
      if (pick) {
        const input = dlg.querySelector(`[data-art-file="${pick.dataset.artPick}"]`);
        if (input) { input.value = ''; input.click(); }
        return;
      }
      const preview = event.target.closest('[data-art-preview]');
      if (preview) {
        const input = dlg.querySelector(`[data-art-file="${preview.dataset.artPreview}"]`);
        if (input) { input.value = ''; input.click(); }
        return;
      }
      const reset = event.target.closest('[data-art-reset]');
      if (reset && !reset.disabled) {
        resetSlot(reset.dataset.artReset);
      }
    });

    grid.addEventListener('keydown', event => {
      if (state.busy || (event.key !== 'Enter' && event.key !== ' ')) return;
      const preview = event.target.closest('[data-art-preview]');
      if (!preview) return;
      event.preventDefault();
      const input = dlg.querySelector(`[data-art-file="${preview.dataset.artPreview}"]`);
      if (input) { input.value = ''; input.click(); }
    });

    grid.addEventListener('change', event => {
      const input = event.target.closest('[data-art-file]');
      if (!input || !input.files || !input.files[0]) return;
      uploadSlot(input.dataset.artFile, input.files[0]);
    });

    grid.addEventListener('dragover', event => {
      const card = event.target.closest('[data-art-drop]');
      if (!card || state.busy) return;
      event.preventDefault();
      card.classList.add('is-dragover');
    });

    grid.addEventListener('dragleave', event => {
      const card = event.target.closest('[data-art-drop]');
      if (card && !card.contains(event.relatedTarget)) card.classList.remove('is-dragover');
    });

    grid.addEventListener('drop', event => {
      const card = event.target.closest('[data-art-drop]');
      if (!card) return;
      event.preventDefault();
      card.classList.remove('is-dragover');
      if (state.busy) return;
      const file = event.dataTransfer?.files?.[0];
      if (file) uploadSlot(card.dataset.artDrop, file);
    });

    return {open, close, refresh: refreshSlots, uploadSlot, resetSlot, state};
  }

  return {mount, validateFile, slotCardMarkup, summaryText, formatBytes, DEFAULT_SLOTS, MAX_BYTES};
});
