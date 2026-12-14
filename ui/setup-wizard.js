/* Guided 2-step in-app connection & SteamOS Devkit pairing wizard.
 * Uses the shared page's guarded api() helper and keeps Terminal password setup
 * as an explicit fallback when Devkit pairing isn't enabled on the headset. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.FrameSetupWizard = factory();
})(typeof window === 'object' ? window : globalThis, function () {
  'use strict';

  const ALIAS_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
  const HOST_RE = /^[A-Za-z0-9:][A-Za-z0-9.:-]{0,252}(%[A-Za-z0-9._-]{1,32})?$/;
  const DISMISSED_KEY = 'frameControlSetupWizardDismissed';
  const MAX_POLL_MS = 120000;

  function esc(value) {
    return String(value ?? '').replace(/[&<>"']/g, c => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[c]));
  }

  function validateAlias(raw) {
    const alias = String(raw ?? '').trim() || 'frame';
    if (!ALIAS_RE.test(alias)) {
      return {
        ok: false,
        alias,
        error: 'SSH 别名必须以字母或数字开头，且只能使用字母、数字、点、短横线或下划线。',
      };
    }
    return { ok: true, alias, error: null };
  }

  function validatePort(raw) {
    const text = String(raw ?? '').trim();
    if (!text) return { ok: true, port: 22, error: null };
    if (!/^\d+$/.test(text)) return { ok: false, port: 22, error: 'SSH 端口必须是 1 到 65535 之间的数字。' };
    const num = Number(text);
    if (!Number.isInteger(num) || num < 1 || num > 65535) {
      return { ok: false, port: 22, error: 'SSH 端口必须在 1 到 65535 之间。' };
    }
    return { ok: true, port: num, error: null };
  }

  function validateHost(raw) {
    const text = String(raw ?? '').trim();
    if (!text) return { ok: false, host: '', embeddedPort: null, error: "输入你的 Steam Frame 的 IP 地址或主机名。" };
    if (/[\s\x00-\x1f\x7f]/.test(text)) {
      return { ok: false, host: text, embeddedPort: null, error: '输入有效的 IP 地址或主机名，不能含空格。' };
    }
    let host = text;
    let embeddedPort = null;
    if (text.startsWith('[')) {
      const end = text.indexOf(']');
      if (end <= 1) return { ok: false, host: text, embeddedPort: null, error: '输入有效的 IPv6 地址。' };
      host = text.slice(1, end);
      if (!host.includes(':')) {
        return { ok: false, host: text, embeddedPort: null, error: '输入有效的 IPv6 地址。' };
      }
      const rest = text.slice(end + 1);
      if (rest) {
        if (!/^:\d+$/.test(rest)) {
          return { ok: false, host: text, embeddedPort: null, error: '输入有效的 IPv6 地址和端口。' };
        }
        const p = validatePort(rest.slice(1));
        if (!p.ok) return { ok: false, host: text, embeddedPort: null, error: p.error };
        embeddedPort = p.port;
      }
    } else {
      const idx = text.lastIndexOf(':');
      if (idx > 0 && !text.slice(0, idx).includes(':')) {
        const portText = text.slice(idx + 1);
        if (/^\d+$/.test(portText)) {
          const p = validatePort(portText);
          if (!p.ok) return { ok: false, host: text, embeddedPort: null, error: p.error };
          host = text.slice(0, idx);
          embeddedPort = p.port;
        }
      }
    }
    if (!HOST_RE.test(host) || host.includes('..') || (host.includes('%') && !host.split('%')[0].includes(':'))) {
      return { ok: false, host: text, embeddedPort: null, error: `"${text}" 不像是有效的 IP 地址或主机名。` };
    }
    return { ok: true, host, embeddedPort, error: null };
  }

  function candidateRows(candidates, selectedHost) {
    if (!Array.isArray(candidates) || !candidates.length) return '';
    const parsedSel = selectedHost ? validateHost(selectedHost) : null;
    const selNorm = parsedSel && parsedSel.ok ? parsedSel.host : String(selectedHost || '').trim();
    return candidates.map(c => {
      const addr = c.host || c.ip || '';
      const selected = Boolean(selNorm && selNorm === addr);
      const tags = [];
      if (c.devkit_reachable) tags.push('<span class="tag sw-tag-ok">开发机就绪</span>');
      else if (c.ssh_reachable) tags.push('<span class="tag">SSH 已开放</span>');
      else tags.push('<span class="tag">无响应</span>');
      if (c.advertised) tags.push('<span class="tag">mDNS</span>');
      const meta = [
        c.ip && c.ip !== addr ? c.ip : '',
        c.login ? `user ${c.login}` : '',
        c.rtt_ms != null ? `${c.rtt_ms} ms` : '',
      ].filter(Boolean).join(' · ');
      return `<button type="button" class="sw-cand${selected ? ' sel' : ''}" data-sw-host="${esc(addr)}" data-sw-port="${esc(c.port || 22)}" aria-pressed="${selected ? 'true' : 'false'}">`
        + `<span class="dot ${c.devkit_reachable || c.ssh_reachable ? 'on' : ''}"></span>`
        + `<span class="sw-cand-body"><span class="sw-cand-top"><strong>${esc(addr)}</strong> ${tags.join(' ')}</span>`
        + (meta ? `<span class="sub">${esc(meta)}</span>` : '')
        + `</span><span class="sw-cand-pick">${selected ? 'Selected' : 'Use'}</span></button>`;
    }).join('');
  }

  const STYLE_TEXT = `
    .setup-dlg { width: min(620px, 94vw); max-height: calc(100dvh - 40px); overflow: auto; }
    .setup-dlg::backdrop { background: rgba(6, 11, 18, .72); backdrop-filter: blur(4px); }
    .sw-head { display: flex; align-items: flex-start; gap: 12px; margin-bottom: 14px; }
    .sw-head h2 { margin: 0; color: var(--bright, #fff); font-size: 20px; }
    .sw-head p { margin: 4px 0 0; }
    .sw-x { margin-left: auto; width: 32px; height: 32px; padding: 0; border-radius: 50%; flex: none;
            font-size: 20px; line-height: 1; display: inline-flex; align-items: center; justify-content: center; }
    .sw-step { background: rgba(14, 20, 27, .55); border: 1px solid rgba(255,255,255,.08);
               border-radius: 8px; padding: 14px 16px; margin-bottom: 12px; }
    .sw-step-head { display: flex; align-items: center; gap: 10px; margin-bottom: 10px; }
    .sw-step-head h3 { margin: 0; font-size: 15px; color: var(--bright, #fff); text-transform: none; letter-spacing: 0; }
    .sw-badge { width: 24px; height: 24px; border-radius: 50%; background: var(--blue, #1a9fff); color: #fff;
                font-size: 12.5px; font-weight: 700; display: inline-flex; align-items: center; justify-content: center; flex: none; }
    .sw-badge.done { background: var(--green, #59bf40); }
    .sw-discover-bar { display: flex; align-items: center; gap: 10px; margin-bottom: 10px; }
    .sw-cands { display: flex; flex-direction: column; gap: 6px; margin-bottom: 12px; }
    .sw-cand { display: flex; align-items: center; gap: 10px; width: 100%; text-align: left; padding: 9px 11px;
               background: rgba(103,112,123,.14); border: 1px solid rgba(255,255,255,.08); border-radius: 6px; cursor: pointer; }
    .sw-cand:hover { background: rgba(103,112,123,.26); }
    .sw-cand.sel { border-color: var(--blue, #1a9fff); background: rgba(26,159,255,.14); }
    .sw-cand-body { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
    .sw-cand-top { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; color: var(--bright, #fff); }
    .sw-cand-pick { font-size: 12px; color: var(--link, #66c0f4); flex: none; }
    .sw-tag-ok { background: rgba(89,191,64,.22) !important; color: #b7f0a8 !important; }
    .sw-field { display: flex; flex-direction: column; gap: 5px; margin-top: 8px; }
    .sw-field input { width: 100%; }
    .sw-adv { margin-top: 10px; border-top: 1px solid rgba(255,255,255,.06); padding-top: 8px; }
    .sw-adv summary { cursor: pointer; color: var(--muted, #8f98a0); font-size: 13px; }
    .sw-adv-grid { display: grid; grid-template-columns: 1.2fr .7fr 1fr; gap: 10px; margin-top: 8px; }
    @media (max-width: 560px) { .sw-adv-grid { grid-template-columns: 1fr; } }
    .sw-status { margin-top: 10px; padding: 10px 12px; border-radius: 6px; font-size: 13px;
                 background: rgba(103,112,123,.16); border: 1px solid rgba(255,255,255,.08); color: var(--text, #dcdedf); }
    .sw-status.ok { background: rgba(89,191,64,.16); border-color: rgba(89,191,64,.45); color: #c7f3bc; }
    .sw-status.warn { background: rgba(217,162,58,.15); border-color: rgba(217,162,58,.45); color: #f6dca4; }
    .sw-status.err { background: rgba(217,65,38,.16); border-color: rgba(217,65,38,.45); color: #f7b8ae; }
    .sw-fallback { margin-top: 12px; padding-top: 10px; border-top: 1px solid rgba(255,255,255,.07);
                   display: flex; flex-wrap: wrap; align-items: center; gap: 10px; justify-content: space-between; }
    .sw-fallback button.highlight { border: 1px solid var(--link, #66c0f4); color: var(--bright, #fff); }
    .sw-foot { display: flex; align-items: center; justify-content: flex-end; gap: 10px; margin-top: 6px; }
  `;

  function dialogMarkup() {
    return `
      <div class="sw-head">
        <div>
          <h2 id="setupWizardTitle">连接你的 Steam Frame</h2>
          <p class="sub">只批准你自己发起的请求。批准后，此电脑可用免密码 SSH 访问你的头显。</p>
          <details class="sub" style="margin-top:6px">
            <summary style="cursor:pointer">会保存什么，以及如何撤销访问</summary>
            Frame Control 会在此电脑上创建或复用 SSH 密钥，并更新 <code>~/.ssh/config</code> ，批准后把头显保存到「设备」中。
            <strong>设备 → 移除</strong> 在此处忘记它，但不会撤销访问。
            要撤销此配对，只需删除与这台电脑 <code>~/.ssh/id_rsa_frame_devkit.pub</code> from <code>~/.ssh/authorized_keys</code> 中的那一行。
          </details>
        </div>
        <button type="button" id="setupCloseX" class="sw-x" aria-label="Close setup wizard">×</button>
      </div>

      <section class="sw-step" aria-labelledby="setupStep1Title">
        <div class="sw-step-head">
          <span class="sw-badge" id="setupStep1Badge">1</span>
          <h3 id="setupStep1Title">查找你的 Steam Frame</h3>
          <span class="spacer"></span>
          <button type="button" class="small" id="setupRescanBtn">Rescan</button>
        </div>
        <div class="sw-discover-bar">
          <span class="sub" id="setupDiscoverMsg" role="status" aria-live="polite">正在此网络中查找你的 Steam Frame…</span>
        </div>
        <div class="sw-cands" id="setupCandidates"></div>
        <label class="sw-field">
          <span>头显 IP 地址或主机名</span>
          <input type="text" id="setupHost" maxlength="253" autocomplete="off" autocapitalize="none" spellcheck="false"
                 placeholder="e.g. 192.168.1.40 or frame.local">
        </label>
        <p class="sub" style="margin:6px 0 0">在 Steam Frame 快捷设置中查看 IP (<strong>设置 → 网络</strong>). Make sure your headset is awake and on the same Wi-Fi.</p>
        <details class="sw-adv" id="setupAdvanced">
          <summary>高级 (别名、端口 &amp; 用户)</summary>
          <div class="sw-adv-grid">
            <label class="sw-field">
              <span>SSH 别名</span>
              <input type="text" id="setupAlias" maxlength="64" value="frame" autocomplete="off" autocapitalize="none" spellcheck="false">
            </label>
            <label class="sw-field">
              <span>SSH 端口</span>
              <input type="text" id="setupPort" maxlength="5" value="22" inputmode="numeric" autocomplete="off">
            </label>
            <label class="sw-field">
              <span>用户（可选）</span>
              <input type="text" id="setupUser" maxlength="64" placeholder="steamos (auto)" autocomplete="off" autocapitalize="none" spellcheck="false">
            </label>
          </div>
        </details>
      </section>

      <section class="sw-step" aria-labelledby="setupStep2Title">
        <div class="sw-step-head">
          <span class="sw-badge" id="setupStep2Badge">2</span>
          <h3 id="setupStep2Title">一键配对</h3>
        </div>
        <p id="setupPairHelp" class="sub" style="margin:0 0 10px">在你的 Steam Frame 上，打开 <strong>Steam 设置 → 系统 → 启用开发者模式</strong>, then open <strong>Steam 设置 → 开发者 → 配对新的主机</strong>.</p>
        <div class="row" style="gap:10px; align-items:center">
          <button type="button" class="action" id="setupCheckKeyBtn" hidden>检查头显密钥…</button>
          <button type="button" class="action" id="setupPairBtn">与头显配对</button>
          <button type="button" class="small" id="setupPairAgainBtn" hidden>重新配对</button>
          <button type="button" class="small" id="setupCancelPairBtn" hidden>停止等待</button>
        </div>
        <div class="sw-status" id="setupPairStatus" role="status" aria-live="polite" hidden></div>
        <div class="sw-fallback" id="setupFallback">
          <span class="sub">没有开启开发机配对？</span>
          <button type="button" class="small" id="setupTerminalBtn">改用终端以 SSH 密码配对</button>
        </div>
      </section>

      <div class="sw-foot">
        <button type="button" class="small" id="setupDoneBtn">稍后</button>
      </div>
    `;
  }

  function readStorage(storage, key) {
    try { return storage ? storage.getItem(key) : null; } catch { return null; }
  }

  function writeStorage(storage, key, val) {
    try {
      if (!storage) return;
      if (val === null) storage.removeItem(key);
      else storage.setItem(key, val);
    } catch {}
  }

  function mount({
    document,
    api,
    mobile = () => false,
    onPaired = () => {},
    onActivated = () => {},
    onCheckKey = () => {},
    onCloseKey = () => {},
    onLatePair = () => {},
    onTerminalFallback = () => {},
    sleep = ms => new Promise(resolve => setTimeout(resolve, ms)),
    now = () => Date.now(),
    storage = typeof sessionStorage !== 'undefined' ? sessionStorage : null,
  }) {
    const get = id => document.getElementById(id);

    if (document.head && !get('setupWizardStyle')) {
      const style = document.createElement('style');
      style.id = 'setupWizardStyle';
      style.textContent = STYLE_TEXT;
      document.head.appendChild(style);
    }

    let dlg = get('setupWizardDlg');
    if (!dlg) {
      dlg = document.createElement('dialog');
      dlg.id = 'setupWizardDlg';
      dlg.className = 'dlg setup-dlg';
      dlg.setAttribute('aria-labelledby', 'setupWizardTitle');
      document.body.appendChild(dlg);
    }
    dlg.innerHTML = dialogMarkup();

    const state = {
      open: false,
      discovering: false,
      discoverRunId: 0,
      candidates: [],
      pairing: false,
      pairRunId: 0,
      connection: null,
      get paired() { return !!state.connection; },
      fallbackRecommended: false,
      firstRunHandled: false,
      openedReason: 'manual',
    };

    function setPairStatus(text, tone = '') {
      const el = get('setupPairStatus');
      if (!el) return;
      if (!text) {
        el.hidden = true;
        el.textContent = '';
        el.className = 'sw-status';
        return;
      }
      el.hidden = false;
      el.textContent = text;
      el.className = 'sw-status' + (tone ? ' ' + tone : '');
    }

    function updateSteps() {
      const hostVal = get('setupHost').value.trim();
      const hostOk = validateHost(hostVal).ok;
      const b1 = get('setupStep1Badge');
      b1.classList.toggle('done', hostOk);
      b1.textContent = hostOk ? '✓' : '1';

      const phase = state.connection?.phase;
      const connected = phase === 'connected';
      const b2 = get('setupStep2Badge');
      b2.classList.toggle('done', connected);
      b2.textContent = connected ? '✓' : '2';
      get('setupStep2Title').textContent = state.paired ? '连接你的头显' : '一键配对';
      get('setupPairHelp').hidden = state.paired;
      get('setupFallback').hidden = state.paired;
      for (const id of ['setupHost', 'setupAlias', 'setupPort', 'setupUser', 'setupTerminalBtn']) {
        get(id).disabled = state.pairing;
      }
      get('setupCheckKeyBtn').hidden = phase !== 'key';
      get('setupPairBtn').hidden = connected || phase === 'inactive' || phase === 'superseded';
      get('setupPairBtn').disabled = state.pairing || !hostVal || !!state.connection?.retrying;
      get('setupPairBtn').classList.toggle('action', phase !== 'key');
      get('setupPairBtn').textContent = state.pairing ? '正在配对…' : (state.paired ? '重试连接' : '与头显配对');
      get('setupPairAgainBtn').hidden = phase !== 'denied' && phase !== 'superseded';
      get('setupCancelPairBtn').hidden = !state.pairing;
      get('setupRescanBtn').disabled = state.discovering || state.pairing;
      get('setupTerminalBtn').classList.toggle('highlight', state.fallbackRecommended && !state.paired);
      get('setupDoneBtn').textContent = connected ? '完成' : '稍后';
      get('setupDoneBtn').classList.toggle('action', connected);
    }

    function showConnection(phase, message, tone = '') {
      if (state.connection.phase === phase && get('setupPairStatus').textContent === message) return;
      state.connection.phase = phase;
      setPairStatus(message, tone);
      updateSteps();
    }

    function connectionChanged(snapshot, read) {
      const target = state.connection;
      if (!target || !dlg.open || !snapshot?.device || target.generation == null || target.phase === 'superseded') return;
      if (snapshot.route_generation < target.generation) return;
      if (!target.id || snapshot.device.id !== target.id || snapshot.route_generation !== target.generation) {
        showConnection('inactive', `已配对。请在设备中选择 ${target.name} 后连接。`, 'warn');
      } else if (snapshot.phase === 'failed' && snapshot.error?.hostkey) {
        const reason = snapshot.error.hostkey.state === 'missing' ? '已保存的密钥缺失。' : '头显的密钥已变更。';
        showConnection('key', `${reason} 请先与头显上的密钥核对，确认后再信任。`, 'warn');
      } else if (snapshot.phase === 'failed' && snapshot.error?.auth === 'denied') {
        showConnection('denied', '头显没有接受这台电脑的密钥。请在头显上打开 Steam 设置 → 开发者 → 配对新的主机，然后重新配对。', 'warn');
      } else if (snapshot.phase === 'failed' || read === false) {
        const reason = snapshot.error?.message || '头显没有响应。';
        showConnection('failed', `已配对，但未连接。 ${reason} 请唤醒头显并确认它连在同一网络，然后重试。`, 'warn');
      } else if (snapshot.phase === 'connected' &&
          ((snapshot.via?.host !== target.host && snapshot.via?.ip !== target.host) ||
           snapshot.device.port !== target.port || snapshot.device.user !== target.user)) {
        showConnection('failed', '连接到了其他地址。请确认头显已唤醒，然后重试连接。', 'warn');
      } else if (read !== undefined && (!snapshot.status_id || read?.status_id !== snapshot.status_id)) {
        showConnection('waiting', '已配对，但暂时无法确认这次连接。请重试连接。', 'warn');
      } else if (snapshot.phase === 'connected' && read) {
        target.verifiedAttempt = snapshot.attempt;
        target.verifiedStatusId = read.status_id;
        showConnection('connected', `${target.name} 已连接。`, 'ok');
      } else if (snapshot.phase !== 'connected' || target.phase !== 'connected' || target.verifiedAttempt !== snapshot.attempt ||
          target.verifiedStatusId !== snapshot.status_id) {
        showConnection('waiting', '已配对。正在等待头显响应…');
      }
    }

    function activated(target, generation) {
      target.generation = generation;
      showConnection('waiting', '已配对。正在等待头显响应…');
      onActivated(target.id, generation);
    }

    async function retryConnection() {
      const target = state.connection;
      if (!target || target.retrying || ['inactive', 'connected', 'superseded'].includes(target.phase)) return;
      target.retrying = true;
      showConnection('waiting', '已配对。正在重试连接…');
      try {
        const action = target.generation == null ? 'use' : 'retry';
        const result = await api('/api/devices', { action, id: target.id, pairing_id: target.pairingId ?? null });
        if (state.connection !== target || !dlg.open) return;
        if (result.status === 'superseded') {
          showConnection('superseded', result.message, 'warn');
        } else if (action === 'use') {
          if (result.active !== target.id || !Number.isSafeInteger(result.route_generation)) {
            showConnection('deferred', '头显已保存，但未启用。请查看设备并重试连接。', 'warn');
            return;
          }
          activated(target, result.route_generation);
        }
      } catch (err) {
        if (state.connection === target && dlg.open && target.phase === 'waiting') {
          showConnection('failed', `已配对，但无法重试。 ${err.message}`, 'warn');
        }
      } finally {
        target.retrying = false;
        if (state.connection === target && dlg.open) updateSteps();
      }
    }

    function renderCandidates() {
      const el = get('setupCandidates');
      el.innerHTML = candidateRows(state.candidates, get('setupHost').value);
      updateSteps();
    }

    function cancelDiscovery() {
      state.discoverRunId += 1;
      state.discovering = false;
    }

    async function discover() {
      const runId = ++state.discoverRunId;
      state.discovering = true;
      get('setupDiscoverMsg').textContent = '正在此网络中查找你的 Steam Frame…';
      updateSteps();
      const typedHost = get('setupHost').value.trim();
      const portCheck = validatePort(get('setupPort').value);
      const hostCheck = typedHost ? validateHost(typedHost) : null;
      const body = { port: portCheck.ok ? portCheck.port : 22 };
      if (hostCheck && hostCheck.ok) {
        body.host = hostCheck.host;
        if (hostCheck.embeddedPort != null) body.port = hostCheck.embeddedPort;
      }
      try {
        const res = await api('/api/setup/discover', body);
        if (runId !== state.discoverRunId) return res;
        state.candidates = Array.isArray(res.candidates) ? res.candidates : [];
        if (state.candidates.length) {
          const best = state.candidates[0];
          if (!get('setupHost').value.trim() && (best.host || best.ip)) {
            get('setupHost').value = best.host || best.ip;
            get('setupPort').value = String(best.port || 22);
          }
          get('setupDiscoverMsg').textContent = state.candidates.length === 1
            ? '在网络中找到一台 Steam Frame。请在下方选择，或修改 IP。'
            : `Found ${state.candidates.length} 个候选设备。`;
        } else {
          get('setupDiscoverMsg').textContent = res.hint
            || '未自动找到头显。请输入 Steam Frame 快捷设置里的 IP（设置 → 互联网）。';
        }
        renderCandidates();
        return res;
      } catch (err) {
        if (runId !== state.discoverRunId) return null;
        get('setupDiscoverMsg').textContent = err.message || '网络发现失败。请在下方输入头显 IP。';
        return null;
      } finally {
        if (runId === state.discoverRunId) {
          state.discovering = false;
          updateSteps();
        }
      }
    }

    function cancelPairing(silent = false) {
      if (!state.pairing) return;
      state.pairing = false;
      if (!silent) setPairStatus('已停止等待。请拒绝头显上仍挂起的请求。若已在头显上批准，这台电脑的密钥仍可能已保存。', 'warn');
      updateSteps();
    }

    function stoppedResult(runId, host, result) {
      let message;
      if (result?.status === 'approved') message = '头显上已批准访问，但这里没有保存这次配对。停止等待并不会撤销访问权限。';
      else if (result?.ok) message = '配对已获批准。头显已保存到设备。停止等待并不会撤销访问权限。';
      else if (result?.status === 'superseded') message = '访问已获批准，但更新的设置或选择优先。请在设备中查看已保存的头显。';
      else if (result?.status === 'refused') message = '头显拒绝了这次请求。未保存任何配对。';
      else message = 'Frame Control 无法确认配对。请拒绝头显上仍挂起的请求，并查看设备。';
      const text = `${host}: ${message}`;
      if (dlg.open && state.pairRunId === runId) setPairStatus(text, 'warn');
      else onLatePair(text);
      return { ok: false, stopped: true };
    }

    async function pair() {
      const hostCheck = validateHost(get('setupHost').value);
      if (!hostCheck.ok) {
        setPairStatus(hostCheck.error, 'err');
        get('setupHost').focus?.();
        return { ok: false, error: hostCheck.error };
      }
      const aliasCheck = validateAlias(get('setupAlias').value);
      if (!aliasCheck.ok) {
        setPairStatus(aliasCheck.error, 'err');
        get('setupAdvanced').open = true;
        get('setupAlias').focus?.();
        return { ok: false, error: aliasCheck.error };
      }
      let effectivePort = hostCheck.embeddedPort;
      if (effectivePort == null) {
        const portCheck = validatePort(get('setupPort').value);
        if (!portCheck.ok) {
          setPairStatus(portCheck.error, 'err');
          get('setupAdvanced').open = true;
          get('setupPort').focus?.();
          return { ok: false, error: portCheck.error };
        }
        effectivePort = portCheck.port;
      }
      const userVal = get('setupUser').value.trim();

      const runId = ++state.pairRunId;
      state.pairing = true;
      state.connection = null;
      state.fallbackRecommended = false;
      setPairStatus(`正在联系开发机服务 ${hostCheck.host}…`);
      updateSteps();

      const deadline = now() + MAX_POLL_MS;
      try {
        while (state.pairing && runId === state.pairRunId) {
          const payload = {
            host: hostCheck.host,
            alias: aliasCheck.alias,
            port: effectivePort,
            ...(userVal ? { user: userVal } : {}),
            wait_for_pairing_mode: false,
            defer_activation: true,
          };
          let res = await api('/api/setup/pair-devkit', payload);
          if (!state.pairing || !dlg.open || runId !== state.pairRunId) return stoppedResult(runId, hostCheck.host, res);
          if (res.status === 'approved') {
            get('setupCancelPairBtn').hidden = true;
            setPairStatus('已批准。正在保存此头显…');
            res = await api('/api/setup/pair-devkit', { approval: res.approval });
            if (!state.pairing || !dlg.open || runId !== state.pairRunId) return stoppedResult(runId, hostCheck.host, res);
          }

          if (res.ok) {
            state.pairing = false;
            state.connection = { id: res.device?.id, name: res.device?.name || 'Steam Frame',
              pairingId: res.pairing_id, host: res.host || hostCheck.host, port: res.port, user: res.user };
            state.fallbackRecommended = false;
            writeStorage(storage, DISMISSED_KEY, null);
            if (Number.isSafeInteger(res.route_generation)) {
              activated(state.connection, res.route_generation);
            } else {
              showConnection('deferred', '头显已保存。请等当前任务结束后重试连接。', 'warn');
            }
            await onPaired(res);
            return res;
          }

          if (res.status === 'waiting_for_pairing_mode') {
            const leftSec = Math.max(0, Math.ceil((deadline - now()) / 1000));
            if (leftSec <= 0) {
              state.pairing = false;
              state.fallbackRecommended = true;
              setPairStatus('等待头显进入配对新的主机模式超时。请重试，或在终端用 SSH 密码配对。', 'warn');
              updateSteps();
              return res;
            }
            setPairStatus(
              `请在头显上批准配对… 打开 Steam 设置 → 开发者 → 配对新的主机（${leftSec}秒后结束）。`,
              'warn',
            );
            await sleep(Number(res.retry_after_ms) || 2500);
            continue;
          }

          state.pairing = false;
          state.fallbackRecommended = res.fallback_recommended !== false;
          setPairStatus(res.error || '开发机配对未完成。请重试，或使用下方的终端设置。', 'err');
          updateSteps();
          return res;
        }
        return { ok: false, stopped: true };
      } catch (err) {
        if (runId === state.pairRunId && state.paired) {
          showConnection('failed', `已配对，但连接检查失败。 ${err.message}`, 'warn');
          return { ok: false, error: err.message };
        }
        if (!state.pairing || !dlg.open || runId !== state.pairRunId) return stoppedResult(runId, hostCheck.host);
        state.pairing = false;
        state.fallbackRecommended = true;
        setPairStatus(err.message || '配对失败。请重试，或使用下方的终端设置。', 'err');
        updateSteps();
        return { ok: false, error: err.message };
      }
    }

    async function open(opts = {}) {
      if (mobile()) return false;
      const reason = opts.reason || 'manual';
      if (reason === 'first-run') {
        if (state.firstRunHandled || state.open || readStorage(storage, DISMISSED_KEY) === '1') return false;
        state.firstRunHandled = true;
      }
      cancelDiscovery();
      cancelPairing(true);
      if (state.connection) onCloseKey();
      state.pairRunId += 1;
      state.openedReason = reason;
      state.connection = null;
      state.fallbackRecommended = false;
      state.candidates = [];
      setPairStatus('');

      get('setupHost').value = '';
      get('setupAlias').value = 'frame';
      get('setupPort').value = '22';
      get('setupUser').value = '';
      get('setupAdvanced').open = false;
      get('setupCandidates').innerHTML = '';
      get('setupDiscoverMsg').textContent = opts.autoDiscover !== false
        ? '正在此网络中查找你的 Steam Frame…'
        : '点击重新扫描，或在下方输入头显 IP。';

      if (opts.alias) get('setupAlias').value = opts.alias;
      if (opts.host !== undefined) get('setupHost').value = opts.host || '';
      if (opts.port) get('setupPort').value = String(opts.port);
      if (opts.user !== undefined) get('setupUser').value = opts.user || '';
      if (opts.isNew) get('setupAdvanced').open = true;

      state.open = true;
      if (!dlg.open) dlg.showModal();
      updateSteps();
      if (opts.autoDiscover !== false) discover();
      return true;
    }

    function close() {
      cancelDiscovery();
      cancelPairing(true);
      if (state.openedReason === 'first-run' && !state.paired) {
        writeStorage(storage, DISMISSED_KEY, '1');
      }
      state.open = false;
      if (dlg.open) dlg.close();
    }

    let firstRunPromise = null;
    async function checkFirstRun() {
      if (mobile() || state.firstRunHandled) return null;
      if (readStorage(storage, DISMISSED_KEY) === '1') {
        state.firstRunHandled = true;
        return null;
      }
      if (firstRunPromise) return firstRunPromise;
      firstRunPromise = (async () => {
        try {
          const status = await api('/api/setup/status');
          if (status && !status.local && status.needs_setup && !state.firstRunHandled) {
            await open({ reason: 'first-run', alias: status.active_alias || 'frame' });
          } else {
            state.firstRunHandled = true;
          }
          return status;
        } catch {
          return null;
        } finally {
          firstRunPromise = null;
        }
      })();
      return firstRunPromise;
    }

    get('setupCloseX').onclick = close;
    get('setupDoneBtn').onclick = close;
    get('setupRescanBtn').onclick = discover;
    get('setupPairBtn').onclick = () => state.paired ? retryConnection() : pair();
    get('setupPairAgainBtn').onclick = pair;
    get('setupCheckKeyBtn').onclick = () => onCheckKey(state.connection.id);
    get('setupCancelPairBtn').onclick = () => cancelPairing(false);
    function targetChanged() {
      if (state.connection) onCloseKey();
      cancelPairing(true);
      state.pairRunId += 1;
      state.connection = null;
      state.fallbackRecommended = false;
      setPairStatus('');
      renderCandidates();
    }
    for (const id of ['setupHost', 'setupAlias', 'setupPort', 'setupUser']) get(id).oninput = targetChanged;
    get('setupHost').onkeydown = e => {
      if (e.key === 'Enter' && !state.pairing && get('setupHost').value.trim()) {
        e.preventDefault();
        get('setupPairBtn').click();
      }
    };
    get('setupCandidates').onclick = event => {
      const btn = event.target?.closest?.('[data-sw-host]');
      if (!btn || state.pairing) return;
      get('setupHost').value = btn.dataset.swHost || '';
      get('setupPort').value = btn.dataset.swPort || '22';
      targetChanged();
    };
    get('setupTerminalBtn').onclick = async () => {
      const aliasCheck = validateAlias(get('setupAlias').value);
      if (!aliasCheck.ok) {
        setPairStatus(aliasCheck.error, 'err');
        get('setupAdvanced').open = true;
        return;
      }
      const hostRaw = get('setupHost').value.trim();
      const portCheck = validatePort(get('setupPort').value);
      let hostArg = '';
      let effectivePort = portCheck.ok ? portCheck.port : 22;
      if (hostRaw) {
        const hostCheck = validateHost(hostRaw);
        if (!hostCheck.ok) {
          setPairStatus(hostCheck.error, 'err');
          return;
        }
        hostArg = hostCheck.host;
        if (hostCheck.embeddedPort != null) effectivePort = hostCheck.embeddedPort;
        if (effectivePort !== 22 && !hostArg.includes(':')) {
          hostArg = `${hostArg}:${effectivePort}`;
        }
      }
      cancelPairing(true);
      state.pairRunId += 1;
      try {
        const res = await onTerminalFallback({
          alias: aliasCheck.alias,
          host: hostArg || undefined,
          port: effectivePort,
        });
        if (res) {
          const msg = (typeof res === 'object' && res.message)
            || `已为「${aliasCheck.alias}」打开终端设置，请按终端窗口里的提示操作。`;
          setPairStatus(msg, 'ok');
        } else {
          setPairStatus('无法打开终端设置。', 'err');
        }
      } catch (err) {
        setPairStatus(err.message || '无法打开终端设置。', 'err');
      }
    };
    dlg.addEventListener?.('close', () => {
      if (dlg.open) return;
      if (state.connection) onCloseKey();
      cancelDiscovery();
      cancelPairing(true);
      if (state.openedReason === 'first-run' && !state.paired) {
        writeStorage(storage, DISMISSED_KEY, '1');
      }
      state.open = false;
    });

    return { open, close, discover, pair, cancelPairing, checkFirstRun, connectionChanged, state };
  }

  return { mount, validateAlias, validatePort, validateHost, candidateRows, DISMISSED_KEY };
});
