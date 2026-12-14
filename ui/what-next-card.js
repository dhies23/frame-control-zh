// A one-time "what next" card after someone's first successful headset connection:
// install a game or app, send a file, or get help (issue #946).
//
// Desktop app only. Only people who start with no headset set up are eligible: when
// Frame Control first sees that (the Setup Wizard's /api/setup/status says needs_setup),
// it saves whatNextCard = "pending" in the desktop app's preferences (app/preferences.js).
// Anyone already set up is saved as "done" and never sees it. The first time a pending
// person's headset connects, the card shows once, ever: "done" is saved before it appears.
// Installing something, sending a file or opening Report a problem first also saves "done".
//
// It follows the other one-off cards (ui/community-card.js, ui/thanks-card.js): never on
// top of the Setup Wizard or the privacy notice, and never in a launch that showed another
// one-off card or the contact prompt (it then waits for a later launch's connection).
// No telemetry.
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory(require('./community-card.js'));
  else root.FrameWhatNextCard = factory(root.FrameCommunityCard);
})(typeof window === 'object' ? window : globalThis, function (Community) {
  const PREF_KEY = 'whatNextCard';
  const PENDING = 'pending';
  const DONE = 'done';

  // What to save the first time it's checked: pending for someone with no headset set up
  // yet, done for someone already set up (an update, not a new user). null: unknown, ask later.
  function armState(status) {
    if (!status || typeof status.needs_setup !== 'boolean') return null;
    return status.needs_setup && !status.local ? PENDING : DONE;
  }

  // setupStatus(): resolves to /api/setup/status. connected(): true while the headset answers.
  // paired(): true once the Setup Wizard paired a headset in this launch (it connects next).
  // ready, blocked, onChange: as ui/community-card.js. askedElsewhere(): resolves true when
  // another card or prompt had this launch's ask. onClaim(): takes this launch's ask; returns
  // false if something else already has it. openInstall, openTransfer, openExternal: the actions.
  function mount({
    document,
    preferences,
    setupStatus,
    connected = () => false,
    paired = () => false,
    ready = Promise.resolve(),
    askedElsewhere = async () => false,
    blocked = () => false,
    onChange = () => {},
    onClaim = () => true,
    openInstall = () => {},
    openTransfer = () => {},
    openExternal = () => {},
  }) {
    const get = id => document.getElementById(id);
    const card = get('whatNextNotice');
    const state = { pending: false, acted: false, claimed: false, shown: false, checking: null };
    const escape = Community.escapeCloser(document, card, () => hide());

    function hide() {
      card.hidden = true;
      escape.off();
    }

    function show() {
      state.shown = true;
      card.hidden = false;
      escape.on();
    }

    async function save(value) {
      try { return await preferences.write(PREF_KEY, value) === true; } catch { return false; }
    }

    // Reads (and the first time, decides and saves) whether this person is still waiting for it.
    async function arm() {
      if (!preferences || !setupStatus) return false;
      let saved;
      try { saved = await preferences.read(); } catch { return false; }
      let value = saved && saved[PREF_KEY];
      if (value !== PENDING && value !== DONE) {
        let status = null;
        try { status = await setupStatus(); } catch {}
        value = armState(status);
        if (!value || !await save(value)) return false;
      }
      state.pending = value === PENDING && !state.acted;
      if (value === PENDING && state.acted) await save(DONE);
      return state.pending;
    }
    const armed = arm().catch(() => false);

    // True when this launch's first connection is the card's to take: the community card
    // and the contact prompt stand back for it then.
    async function wanted() {
      await armed;
      return state.pending && !state.acted && !state.shown && (connected() || paired());
    }

    // Shows the card if the headset is connected and the card is still pending.
    async function check() {
      if (state.shown || state.claimed || !await armed) return false;
      if (!state.pending || state.acted || !connected()) return false;
      await ready;
      if (await askedElsewhere()) return false;  // a later launch's connection, never two asks in one
      await Community.whenClear(blocked, onChange);
      // Still connected once the wizard or notice is out of the way: if not, it waits for the next connection.
      if (state.shown || state.claimed || state.acted || !state.pending || !connected()) return false;
      if (await askedElsewhere()) return false;
      if (onClaim() === false) return false;  // checked and taken in one step: nothing else can slip in
      state.claimed = true;
      // Saved before it shows: if saving fails, it never shows (so it can't repeat).
      if (!await save(DONE)) return false;
      state.pending = false;
      show();
      return true;
    }

    // Call whenever the headset starts answering. Resolves true if that showed the card.
    function connectedNow() {
      if (!state.checking) state.checking = check().catch(() => false).finally(() => { state.checking = null; });
      return state.checking;
    }

    // Call when the person installs something, sends a file or asks for help some other
    // way: the card is no longer needed.
    function acted() {
      if (state.acted) return;
      state.acted = true;
      armed.then(() => {
        if (!state.pending || state.claimed) return;
        state.pending = false;
        save(DONE);
      });
    }

    const action = fn => () => { hide(); fn(); };
    get('whatNextInstall').onclick = action(openInstall);
    get('whatNextSend').onclick = action(openTransfer);
    get('whatNextHelp').onclick = action(() => openExternal(Community.DISCORD_URL));
    get('whatNextReport').addEventListener?.('click', hide);  // the page opens Report a problem ([data-report])
    get('whatNextClose').onclick = hide;

    // Resolves true if it showed for a connection already up at launch.
    const decided = armed.then(() => connectedNow());

    return { decided, armed, state, hide, connected: connectedNow, acted, wanted };
  }

  return { mount, armState, PREF_KEY, PENDING, DONE };
});
