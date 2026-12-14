// Frame Control community card: once per app version, invite people to the
// Discord and to star the repo on GitHub.
//
// Desktop app only. It shows after a new user's first run (once the Setup
// Wizard and the privacy notice are out of the way, so connecting the headset
// comes first) and on the first launch after each update. The version it was
// shown for is saved in the desktop app's preferences (app/preferences.js)
// before it appears, so it shows at most once per version and never nags.
// No telemetry. The other one-off cards (ui/thanks-card.js, ui/what-next-card.js) reuse its pattern.
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.FrameCommunityCard = factory();
})(typeof window === 'object' ? window : globalThis, function () {
  const DISCORD_URL = 'https://discord.gg/eq8VMhqGYw';  // permanent invite
  const GITHUB_URL = 'https://github.com/saphid/frame-control';
  const PREF_KEY = 'communityCardSeen';
  // The same shape app/preferences.js accepts for PREF_KEY.
  const VERSION_RE = /^\d{1,4}\.\d{1,4}\.\d{1,4}(?:-[0-9A-Za-z.-]{1,32})?$/;

  const validVersion = v => typeof v === 'string' && VERSION_RE.test(v);

  // a newer than b, ordered as app/updater.js isNewer orders releases.
  function newer(a, b) {
    const parse = v => { const m = v.match(/^(\d+)\.(\d+)\.(\d+)(?:-(.+))?$/); return { nums: [+m[1], +m[2], +m[3]], pre: m[4] || null }; };
    const x = parse(a), y = parse(b);
    for (let i = 0; i < 3; i++) if (x.nums[i] !== y.nums[i]) return x.nums[i] > y.nums[i];
    if (x.pre === y.pre) return false;
    if (!x.pre) return true;   // 1.0.0 is newer than 1.0.0-beta
    if (!y.pre) return false;
    return x.pre > y.pre;
  }

  // null: don't show. 'welcome': never shown before (a new user, or the first
  // version with this card). 'update': shown only for an older version. Going back
  // to an older build shows nothing, so the saved version only ever goes up.
  function cardMode(seen, current) {
    if (!validVersion(current)) return null;
    if (!validVersion(seen)) return 'welcome';
    return newer(current, seen) ? 'update' : null;
  }

  function releasePage(version) {
    return `${GITHUB_URL}/releases/tag/v${version}`;
  }

  function esc(value) {
    return String(value).replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[ch]);
  }

  function message(mode, version) {
    const ask = '有疑问、心得，或者想晒一晒？来 Discord 聊聊吧。 '
      + '如果 Frame Control 对你有用，在 GitHub 点个星能帮更多人发现它。';
    return mode === 'update'
      ? `<b>Frame Control is now ${esc(version)}.</b> ${ask}`
      : `<b>和其他 Steam Frame 用户打个招呼。</b> ${ask}`;
  }

  // Shared by the app's one-off cards (this one, ui/thanks-card.js, ui/what-next-card.js).

  // Resolves once blocked() is false: checked now and whenever onChange(fn) calls back.
  // onChange may return a function that stops it.
  function whenClear(blocked, onChange) {
    return new Promise(resolve => {
      let done = false, stop = null;
      const check = () => {
        if (done || blocked()) return;
        done = true;
        if (stop) stop();
        resolve();
      };
      stop = onChange(check) || null;
      check();
    });
  }

  // Escape closes a card from inside it, or when nothing has focus (cards never take
  // focus themselves). Escape in a text field, or while a dialog or a popover such as the
  // headset details is open (even one that lost focus to the page), keeps its usual
  // meaning. Manual popovers (the toast) don't take Escape, so they don't count.
  const OVERLAY = 'dialog[open], [popover]:not([popover="manual"]):popover-open';
  function escapeCloser(document, card, close) {
    function onKey(e) {
      if (e.key !== 'Escape' || card.hidden || e.defaultPrevented) return;
      if (document.querySelector(OVERLAY)) return;
      const t = e.target;
      if (!(card.contains(t) || t === document.body || t === document.documentElement || t === document)) return;
      if (t && /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName || '')) return;
      e.preventDefault();
      close();
    }
    return {
      on: () => document.addEventListener('keydown', onKey),
      off: () => document.removeEventListener('keydown', onKey),
    };
  }

  // ready: resolves once the first-run checks (Setup Wizard, privacy notice) have run.
  // blocked(): true while something the user should deal with first is on screen.
  // onChange(fn): calls fn whenever that might have changed; may return a function that stops it.
  // askedElsewhere(): resolves true when another card should have this launch (ui/what-next-card.js).
  // onClaim(): takes this launch's ask; returns false if something else already has it.
  function mount({
    document,
    preferences,
    version,
    ready = Promise.resolve(),
    blocked = () => false,
    onChange = () => {},
    askedElsewhere = async () => false,
    onClaim = () => true,
    openExternal,
  }) {
    const get = id => document.getElementById(id);
    const card = get('communityNotice');
    const state = { mode: null, version: null, shown: false };

    const escape = escapeCloser(document, card, () => hide());

    function hide() {
      card.hidden = true;
      escape.off();
    }

    function show(mode, current) {
      state.mode = mode;
      state.version = current;
      state.shown = true;
      get('communityText').innerHTML = message(mode, current);
      get('communityNotes').hidden = mode !== 'update';
      get('communityLater').textContent = '以后再说';
      card.hidden = false;
      escape.on();
    }

    const opened = url => {
      openExternal(url);
      get('communityLater').textContent = 'Close';
    };
    get('communityDiscord').onclick = () => opened(DISCORD_URL);
    get('communityStar').onclick = () => opened(GITHUB_URL);
    get('communityNotes').onclick = () => openExternal(releasePage(state.version));
    get('communityLater').onclick = hide;

    async function run() {
      if (!preferences || !version) return false;
      await ready;
      const current = await version();
      let saved;
      try { saved = await preferences.read(); } catch { return false; }
      const mode = cardMode(saved && saved[PREF_KEY], current);
      if (!mode) return false;
      await whenClear(blocked, onChange);
      // A launch that another card wants keeps this one for the next launch (not saved).
      if (await askedElsewhere() || onClaim() === false) return false;
      // Saved before it shows: if saving fails, it never shows (so it can't repeat).
      try {
        if (await preferences.write(PREF_KEY, current) !== true) return false;
      } catch { return false; }
      show(mode, current);
      return true;
    }

    // Resolves true if the card showed in this visit, false if it won't.
    const decided = run().catch(() => false);

    return { decided, state, hide };
  }

  return { mount, cardMode, releasePage, message, validVersion, whenClear, escapeCloser, OVERLAY, DISCORD_URL, GITHUB_URL, PREF_KEY };
});
