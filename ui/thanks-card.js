// A one-time thank-you on the fifth day someone uses Frame Control, asking what they'd
// like to see or improve, with a field to answer there and then (typed, or spoken with
// ui/voice-input.js) and the usual ways to send feedback later.
//
// Desktop app only. It counts the distinct local calendar days the app is opened or
// brought back, in the desktop app's own preferences (app/preferences.js): no telemetry.
// On the fifth such day it shows once, ever: "shown" is saved before it appears. It never
// appears in a launch that showed another one-off card (ui/community-card.js,
// ui/what-next-card.js) or on top of the Setup Wizard or the privacy notice; it waits for
// the next launch or for them to close.
// The answer goes the same private way as Report a problem (POST /api/report, kind "idea").
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory(require('./community-card.js'));
  else root.FrameThanksCard = factory(root.FrameCommunityCard);
})(typeof window === 'object' ? window : globalThis, function (Community) {
  const DAY_TO_SHOW = 5;
  const MIN_TEXT = 10;      // what /api/report accepts (ui/frame_report.py compose)
  const TITLE = '致谢卡片的反馈';
  const DAY_RE = /^\d{4}-\d{2}-\d{2}$/;

  // The local calendar day, as the person's own clock sees it.
  function localDay(date = new Date()) {
    const pad = n => String(n).padStart(2, '0');
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
  }

  // The saved day count after a visit on `today`: counts each distinct day once.
  function countDay(saved, today) {
    const days = /^\d{1,5}$/.test(saved?.activeDays || '') ? Number(saved.activeDays) : 0;
    if (!DAY_RE.test(today)) return { activeDays: days, changed: false };
    // Only a later day counts: a clock set back (travel, a wrong clock) doesn't count old days again.
    const last = DAY_RE.test(saved?.lastActiveDay || '') ? saved.lastActiveDay : '';
    if (last && today <= last) return { activeDays: days, changed: false };
    return { activeDays: Math.min(days + 1, 99999), lastActiveDay: today, changed: true };
  }

  const due = (activeDays, saved) => activeDays >= DAY_TO_SHOW && saved?.thanksCardShown !== '1';

  // askedElsewhere(): resolves true when another card or prompt had this visit's ask.
  // ready, blocked, onChange: as ui/community-card.js. send(text) posts the answer.
  // onClaim(): takes this visit's ask just before it saves and shows; false if something else has it.
  // onVisible(fn): calls fn when the window is brought back (to count a new day then).
  function mount({
    document,
    preferences,
    today = () => localDay(),
    ready = Promise.resolve(),
    askedElsewhere = async () => false,
    blocked = () => false,
    onChange = () => {},
    onVisible = () => {},
    send,
    onShow = () => {},
    onClaim = () => {},
    onHide = () => {},
    onSent = () => {},
  }) {
    const get = id => document.getElementById(id);
    const card = get('thanksNotice');
    const field = get('thanksText');
    const msg = get('thanksMsg');
    const state = { shown: false, sent: false, sending: false, checking: null };
    const escape = Community.escapeCloser(document, card, () => hide());

    function hide() {
      card.hidden = true;
      escape.off();
      onHide();
    }

    function show() {
      state.shown = true;
      msg.textContent = '';
      card.hidden = false;
      escape.on();
      onShow();
    }

    // Counts today, and shows the card if it's due and nothing is in the way.
    async function check() {
      if (state.shown) return false;
      let saved;
      try { saved = await preferences.read(); } catch { return false; }
      const count = countDay(saved, today());
      if (count.changed) {
        try {
          // The day first: if the count then fails to save, a day goes uncounted rather than twice.
          if (await preferences.write('lastActiveDay', count.lastActiveDay) !== true) return false;
          if (await preferences.write('activeDays', String(count.activeDays)) !== true) return false;
        } catch { return false; }
      }
      if (!due(count.activeDays, saved)) return false;
      await ready;
      if (await askedElsewhere()) return false;  // a later visit, never two asks in one
      await Community.whenClear(blocked, onChange);
      // Again after waiting: another ask (the contact prompt) may have come up meanwhile.
      if (state.shown || await askedElsewhere()) return false;
      // This visit's ask is taken from here on, even while "shown" is being saved. Checked and
      // taken in one step, so another card can't slip in between.
      if (onClaim() === false) return false;
      // Saved before it shows: if saving fails, it never shows (so it can't repeat).
      try {
        if (await preferences.write('thanksCardShown', '1') !== true) return false;
      } catch { return false; }
      show();
      return true;
    }

    function recheck() {
      if (state.shown || state.checking) return;
      state.checking = check().catch(() => false).finally(() => { state.checking = null; });
    }

    get('thanksLater').onclick = hide;
    card.onsubmit = async e => {
      e.preventDefault();
      if (state.sending) return;  // Ctrl+Enter again while it's on its way
      if (state.sent) { hide(); return; }
      const text = field.value.trim();
      if (text.length < MIN_TEXT) { msg.textContent = `再多说一点（至少 ${MIN_TEXT} characters).`; field.focus?.(); return; }
      const button = get('thanksSend');
      state.sending = true;
      button.setAttribute('aria-disabled', 'true');  // not disabled: that would drop focus
      msg.textContent = '正在发送…';
      try {
        await send(text);
        state.sent = true;
        field.readOnly = true;
        msg.textContent = '谢谢你！内容已私密发送给 Frame Control 开发者。';
        button.textContent = 'Close';
        get('thanksLater').hidden = true;
        onSent();
        button.focus?.();
      } catch (err) {
        msg.textContent = "暂时无法发送。请检查网络连接后重试，或稍后用「报告问题」发送。你写的内容还在。";
        console.warn('致谢卡：发送失败：', (err && err.message) || err);  // the detail, for the log only
      } finally {
        state.sending = false;
        button.setAttribute('aria-disabled', 'false');
      }
    };
    field.addEventListener?.('keydown', e => {
      if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); card.requestSubmit?.(); }
    });

    // Resolves true if it showed at launch, false if it won't this launch.
    const decided = (async () => {
      if (!preferences || !send) return false;
      return check();
    })().catch(() => false);
    decided.then(() => onVisible(recheck));

    return { decided, state, hide, recheck };
  }

  async function sendReport(api, text) {
    return api('/api/report', { kind: 'idea', title: TITLE, message: text });
  }

  return { mount, countDay, localDay, sendReport, DAY_TO_SHOW, MIN_TEXT, TITLE };
});
