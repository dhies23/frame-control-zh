/* Connection status, SSE event stream, device switching, comfort/status polling,
 * and workspace tab routing / lazy-loading / telemetry orchestration.
 * Uses the shared page's guarded api() helper and UMD/DI module pattern. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.FrameConnectionUI = factory();
})(typeof window === 'object' ? window : globalThis, function () {
  'use strict';

  const PAGES = ["apps", "games", "tools", "settings"];
  const SECONDARY_PAGES = ["home", "capture", "devices", "control"];
  const SECTION_PAGE = {
    library: "games", discover: "apps", android: "apps", view: "capture", shots: "capture", device: "home",
    steamPipewire: "tools", vrTools: "tools", comfort: "tools", assistant: "tools", pad: "tools",
    sideloaded: "games", getgames: "games", steamStore: "games", androidLibrary: "apps", appStore: "apps", linuxApps: "apps",
    display: "settings", androidSettings: "settings", transfer: "tools", media: "tools",
    artworkSettings: "settings", autoSync: "settings", power: "settings", macview: "tools", privacy: "settings",
    panels: "tools", storage: "tools", wireless: "tools", powerReport: "tools", backup: "tools",
    extensions: "tools", decky: "tools", headsetPanel: "tools",
  };
  const DEFAULT_TOOL_TITLES = {
    steamPipewire: "Steam 桌面共享", transfer: "发送到 Frame", media: "媒体播放器",
    artworkSettings: "库封面", autoSync: "复制到这台电脑",
    pad: "在头显上打字", panels: "面板切换", vrTools: "VR 工具",
    comfort: "家庭与舒适度", androidSettings: "应用显示与报告",
    power: "遥控与电源", macview: "头显里的 Mac", privacy: "隐私与更新",
    storage: "游戏存储", wireless: "无线适配器诊断", powerReport: "功耗与发热报告",
    backup: "备份与恢复", extensions: "扩展", decky: "Decky Loader",
    headsetPanel: "VR 里的 Frame Control",
  };
  const STAGE_ICON = { done: "✓", failed: "✕", pending: "", active: "", skipped: "–" };
  const KIND_TAG = { lan: "LAN", mdns: "mDNS", tailscale: "Tailscale", manual: "其他" };
  const PRIVATE_V4 = /^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)\d{1,3}\.\d{1,3}(\.\d{1,3})?$/;
  const HOST_KEY_FILE = { "ssh-ed25519": "ed25519", "ssh-rsa": "rsa", "ssh-dss": "dsa" };

  function defaultEsc(s) {
    return String(s ?? "").replace(/[&<>"']/g, c => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
  }

  function sameSubnet(a, b) {
    return !!a && !!b && a.split(".").slice(0, 3).join(".") === b.split(".").slice(0, 3).join(".");
  }

  function activeStage(s) {
    return (s.stages || []).find(x => x.state === "active") || (s.stages || []).filter(x => x.state === "failed").pop();
  }

  function netLabel(s) {
    const n = s.network;
    if (s.via && s.via.kind === "tailscale") return "Tailscale";
    return n ? n.name : "正在检查网络";
  }

  function viaText(v) {
    return v ? v.host + (v.ip && v.ip !== v.host ? ` (${v.ip})` : "") : "";
  }

  function failureReason(s) {
    const err = s.error || {};
    if (err.short) return err.short;
    const st = (s.stages || []).find(x => x.id === err.stage);
    return st ? `${st.label} failed` : "未连接";
  }

  function asClause(text) {
    const t = String(text || "").trim().replace(/[.\s]+$/, "");
    return /^[A-Z][a-z]/.test(t) ? t[0].toLowerCase() + t.slice(1) : t;
  }

  function primaryPage(next) {
    return next === "capture" ? "tools" : SECONDARY_PAGES.includes(next) ? "settings" : next;
  }

  // Desktop-only low-battery comfort: consumes existing status, never polls.
  class DesktopBatteryAlert {
    constructor() {
      this.pending = null;
      this.latched = false;
      this.lastAlert = -Infinity;
    }
    invalidate() { this.pending = null; }
    sample(b, now) {
      // Require actual drain as well as driver state: plugged-in idle can report Discharging.
      const valid = Number.isFinite(b?.percent) && b.percent >= 0 && b.percent <= 100 &&
        ["Charging", "Discharging", "Full", "Not charging"].includes(b.status);
      const low = valid && b.percent <= 15 && b.status === "Discharging" &&
        Number.isFinite(b.watts) && b.watts < -0.5;
      const recovered = valid && b.percent >= 20;
      const condition = low ? "low" : recovered ? "recovered" : null;
      if (!condition) { this.invalidate(); return false; }
      if (!this.pending || this.pending.condition !== condition || now - this.pending.at > 90000 || now < this.pending.at) {
        this.pending = { condition, at: now };
        return false;
      }
      if (now - this.pending.at < 20000) return false;
      if (recovered) this.latched = false;
      if (!low || this.latched || now - this.lastAlert < 600000) return false;
      this.latched = true;
      this.lastAlert = now;  // latch even when system delivery fails; never retry on each refresh
      return true;
    }
  }

  function mount(deps = {}) {
    const doc = deps.document || (typeof document === "object" ? document : null);
    const win = deps.window || (typeof window === "object" ? window : globalThis);
    const loc = deps.location !== undefined ? deps.location : (win && win.location);
    const hist = deps.history || (win && win.history);
    const $ = deps.$ || (id => (doc ? doc.getElementById(id) : null));
    const esc = deps.esc || defaultEsc;
    const log = deps.log || (() => {});
    const toast = deps.toast || (() => {});
    const api = deps.api || (async () => ({}));
    const act = deps.act || (async (_label, fn) => fn());
    const failed = deps.failed || ((el, e) => { if (el && !e?.stale) el.innerHTML = `<div class="sub">${esc(e?.message || e)}</div>`; });
    const confirmFn = deps.confirm || (typeof confirm === "function" ? (msg => confirm(msg)) : (() => true));
    const perf = deps.performance || (typeof performance !== "undefined" ? performance : { now: () => Date.now() });
    const cssEscape = deps.cssEscape || (typeof CSS !== "undefined" && CSS.escape ? (v => CSS.escape(v)) : (v => String(v).replace(/["\\]/g, "\\$&")));
    const setTimer = deps.setTimeout || setTimeout;
    const clearTimer = deps.clearTimeout || clearTimeout;
    const setInt = deps.setInterval || setInterval;
    const clearInt = deps.clearInterval || clearInterval;
    const raf = deps.requestAnimationFrame || (typeof requestAnimationFrame === "function" ? requestAnimationFrame : (fn => fn()));
    const fetchFn = deps.fetch || (typeof fetch === "function" ? fetch : null);
    const AbortCtl = deps.AbortController || (typeof AbortController !== "undefined" ? AbortController : null);
    const TextDec = deps.TextDecoder || (typeof TextDecoder !== "undefined" ? TextDecoder : null);
    const NotificationCtor = deps.Notification !== undefined ? deps.Notification : (typeof Notification !== "undefined" ? Notification : undefined);
    const HOST = deps.HOST || { computer: "computer" };
    const getUiKey = typeof deps.getUiKey === "function" ? deps.getUiKey : (() => deps.UI_KEY || "1");
    const scroller = deps.scroller || (() => ({ scrollTop: 0, scrollTo() {} }));
    const scrollToY = deps.scrollToY || (() => {});
    const closeDevPop = deps.closeDevPop || (() => {});
    const renderStatus = deps.render || (() => {});
    const renderPerformance = deps.renderPerformance || (() => {});
    const pageEvent = deps.pageEvent || (() => {});
    const checkContactPrompt = deps.checkContactPrompt || (() => {});
    const hooks = deps.hooks || {};

    const shared = deps.shared || {
      state: null,
      stateReceivedAt: null,
      stateRead: { valid: false, error: null },
      online: null,
      devGen: 0,
      statusReady: false,
      telemetryReady: false,
      volTimer: null,
      jobsRunning: 0,
      runningGames: [],
      runningSeq: 0,
      titlesSeq: 0,
    };

    const TOOL_TITLES = { ...DEFAULT_TOOL_TITLES, ...(deps.TOOL_TITLES || {}) };
    const workspace = { source: "all", scope: "installed", apps: "installed", scroll: new Map(), key: null, hash: null, y: 0, tool: null };
    const tabDirty = { titles: true, owned: true, android: true, displays: true, shots: true, clips: true };
    const tabsSeen = new Set();
    const tabsPending = new Set();
    let page = "apps";

    const link = { s: null, offset: 0, live: false, phase: null, device: null, rev: -1, lastData: 0, reload: false };
    const dv = { list: [], sel: null, data: null, found: null, editing: null };
    const cd = { editing: null, editDev: null, session: 0, sig: "", phase: null };
    let devicesSeq = 0;

    let refreshing = null, pollTimer = null;
    let comfortBusy = false, comfortSeen = new Set(), comfortSession = null, comfortHydrated = false, comfortActive = false;
    let comfortRevision = 0, comfortChanging = 0;
    let comfortGeneration = null;
    let comfortTimer = null;
    let retryInterval = null;

    const desktopBattery = new DesktopBatteryAlert();

    const sleep = ms => new Promise(ok => setTimer(ok, ms));
    const serverNow = deps.serverNow || (() => Date.now() / 1000 - link.offset);

    function ago(t) {
      if (!t) return "never";
      const s = Math.max(0, serverNow() - t);
      return s < 60 ? "刚刚" : s < 3600 ? `${Math.round(s / 60)} 分钟前` : s < 86400 ? `${Math.round(s / 3600)} 小时前`
        : `${Math.round(s / 86400)} 天前`;
    }

    function secs(a, b) {
      return a && b ? `${Math.max(0, b - a).toFixed(1)} s` : a ? `${Math.max(0, serverNow() - a).toFixed(0)} s` : "";
    }

    function routeLabel(s) {
      if (s.via && s.via.kind === "tailscale") return "Tailscale";
      const named = s.network && dv.data && dv.data.networks.find(x => x.id === s.network.id && x.name);
      return named ? named.name : "此网络";
    }

    // ---- Connection status & polling ----
    function setConn(ok, text) {
      if (win.connPill && win.connPill()) return;
      const el = $("conn");
      if (el) el.innerHTML = `<span class="dot ${ok ? "on" : "off"}"></span><span>${esc(text)}</span>`;
    }

    function setOnline(ok, why) {
      const was = shared.online;
      shared.online = ok;
      if (!ok && link.phase === 'connected') win.frameSetupWizard?.connectionChanged(link.s, false);
      win.frameControlCenter?.connection(ok);
      renderHome();
      if (hooks.renderFirstDay) hooks.renderFirstDay();
      if (hooks.wiConnectionUpdated) hooks.wiConnectionUpdated();
      if (HOST.mobile && $("mobileConnectionStatus")) {
        $("mobileConnectionStatus").textContent = ok
          ? "已连接到为当前会话提供服务的 Frame。"
          : "Frame 已断开。请重试，或在连接设置中检查它的地址。";
      }
      if ($("offline")) $("offline").hidden = ok;
      if (!ok) {
        desktopBattery.invalidate();
        if ($("offMsg")) $("offMsg").textContent = why || "无法连接 Frame";
        setConn(false, "离线");
        if ($("battChip")) $("battChip").hidden = true;
        closeDevPop();
        if ($("nowState")) $("nowState").textContent = "正在等待 Frame…";
        if (was !== false) { log(why || "无法连接 Frame", "e"); schedule(); }
        if (win.connBanner) win.connBanner();
      } else if (was === false) {
        log("已重新连接到 Frame", "ok");
        reloadAll();
      }
      // The headset answered after not answering (or for the first time in this visit).
      if (ok && was !== true && hooks.onOnline) hooks.onOnline();
    }

    function reloadAll() {
      markTabsDirty();
      loadActiveTab();
    }

    function schedule() {  // every 30 s while connected, every 8 s while not
      clearTimer(pollTimer);
      pollTimer = setTimer(() => {
        if (doc && doc.hidden) schedule(); else refresh();
      }, shared.online === false ? 8000 : 30000);
      if (pollTimer && typeof pollTimer.unref === "function") pollTimer.unref();
    }

    function finishRefresh() {
      refreshing = null;
      if ($("refreshAll")) $("refreshAll").disabled = false;
      if ($("offRetry")) $("offRetry").disabled = false;
      schedule();
    }

    function invalidateStatus() {
      shared.devGen++;
      shared.state = null;
      shared.stateReceivedAt = null;
      shared.stateRead = { valid: false, error: null };
      shared.online = null;
      if (refreshing) finishRefresh();
      resetComfort();
      desktopBattery.invalidate();
      win.frameControlCenter?.reset();
    }

    function pairedDevice(id, generation) {
      if (link.s?.route_generation >= generation) {
        win.frameSetupWizard?.connectionChanged(link.s);
        if (link.s.route_generation === generation && link.s.device?.id === id && link.s.phase === 'connected') {
          if (refreshing) invalidateStatus();
          refresh();
        }
        return;
      }
      closeTrust();
      invalidateStatus();
    }

    function refresh() {
      if (refreshing) return refreshing;
      const generation = shared.devGen;
      const route = link.s;
      const setup = win.frameSetupWizard?.state;
      const verify = setup?.open && setup.connection?.generation != null && route?.phase === 'connected';
      if ($("refreshAll")) $("refreshAll").disabled = true;
      if ($("offRetry")) $("offRetry").disabled = true;
      refreshing = (async () => {
        try {
          const result = verify
            ? await api("/api/status", undefined, route.device.id, route.status_id)
            : await api("/api/status");
          if (generation !== shared.devGen) return;
          if (verify && (!route.status_id || result?.status_id !== route.status_id ||
              link.s?.status_id !== route.status_id || !result.sample)) {
            win.frameSetupWizard?.connectionChanged(route, null);
            return;
          }
          const sample = verify ? result.sample : result;
          shared.state = sample;
          shared.stateReceivedAt = Date.now();
          shared.stateRead = { valid: true, error: null };
          renderStatus(shared.state);
          setConn(true, shared.state.hostname);
          setOnline(true);
          if (verify && link.s?.phase === 'connected' && route.attempt === link.s.attempt) {
            win.frameSetupWizard?.connectionChanged(route, result);
          }
          syncComfortPolling(shared.state);
        } catch (e) {
          if (generation !== shared.devGen || e.stale) return;
          desktopBattery.invalidate();
          renderPerformance(null);
          shared.stateRead = { valid: false, error: e };
          if (!e.offline) win.frameSetupWizard?.connectionChanged(link.s, false);
          renderHome();
          win.frameControlCenter?.unavailable(e);
          if (!e.offline) { setConn(false, "Error"); log("状态获取失败： " + e.message, "e"); }
          if (!shared.state) ["games", "flatpaks"].forEach(id => { if ($(id)) failed($(id), e); });
        } finally {
          if (generation === shared.devGen) finishRefresh();
        }
      })();
      return refreshing;
    }

    async function refreshAfterAudio() {
      // A request already underway may contain pre-command audio. Preserve normal
      // poll deduplication, but drain it before requesting the command's readback.
      if (refreshing) await refreshing;
      return refresh();
    }

    // ---- Comfort polling & notifications ----
    async function localNotification(message, request = false) {
      try {
        if (win.frameApp?.notify) await win.frameApp.notify(message, request);
        else {
          if (!NotificationCtor && !("Notification" in win)) throw new Error("此浏览器不支持通知；请使用 Frame Control 应用。");
          const N = NotificationCtor || win.Notification;
          const permission = request ? await N.requestPermission() : N.permission;
          if (permission !== "granted") throw new Error("通知已关闭。请在系统设置中启用。");
          new N("Frame Control", { body: message });
        }
        if ($("comfortNotificationStatus")) $("comfortNotificationStatus").hidden = true;
      } catch (e) {
        if ($("comfortNotificationStatus")) {
          $("comfortNotificationStatus").hidden = false;
          $("comfortNotificationStatus").textContent = "此设备不支持通知。请检查系统通知设置，然后使用启用 / 测试通知。会话进行中头显提醒仍会继续。";
        }
        throw e;
      }
    }

    function renderComfort(s) {
      // Switching away and back also starts a new history snapshot for that headset.
      const firstSnapshot = !comfortHydrated || comfortGeneration !== shared.devGen;
      comfortGeneration = shared.devGen;
      comfortHydrated = true;
      if ($("sessionStart")) $("sessionStart").disabled = !!s.active;
      for (const id of ["sessionMinutes", "breakMinutes", "stillMinutes", "batteryAlert", "heatAlert"]) {
        if ($(id)) $(id).disabled = !!s.active;
      }
      if ($("sessionCancel")) $("sessionCancel").disabled = !s.active;
      if (s.id !== comfortSession) {
        comfortSession = s.id;
        comfortSeen.clear();
        // A finished session's settings (a one-minute test, say) mustn't replace the defaults.
        if (s.active && s.options) {
          for (const [key, value] of Object.entries(s.options)) {
            const el = $(key === "minutes" ? "sessionMinutes" : key);
            if (!el) continue;
            if (el.type === "checkbox") el.checked = value; else el.value = value;
          }
        }
      }
      // When the running session ends, the form goes back to the page's defaults for the next one.
      if (comfortActive && !s.active) {
        for (const id of ["sessionMinutes", "breakMinutes", "stillMinutes", "batteryAlert", "heatAlert"]) {
          const el = $(id);
          if (!el) continue;
          if (el.type === "checkbox") el.checked = el.defaultChecked; else el.value = el.defaultValue;
        }
      }
      comfortActive = !!s.active;
      let statusText = s.error || (s.active
        ? `${Math.ceil(s.remaining / 60)} 分钟后进入 Steam Home · ${s.activity == null ? "活动状态未知" : s.activity === 3 ? "头显待机中" : "monitoring"}`
        : "没有正在进行的会话。");
      if (s.active && s.unavailable?.length) {
        statusText += " · 无读数： " + s.unavailable.join(", ");
      }
      if ($("comfortStatus") && $("comfortStatus").textContent !== statusText) $("comfortStatus").textContent = statusText;
      let latest = null;
      for (const e of s.events || []) {
        if (comfortSeen.has(e.id)) continue;
        comfortSeen.add(e.id);
        // Historical events remain visible but never produce a burst on reconnect.
        if (!firstSnapshot && s.time - e.time >= 0 && s.time - e.time < 30 && !["started", "cancelled"].includes(e.kind)) {
          latest = e.message;
          log(e.message); toast(e.message, e.kind === "error");
          localNotification(e.message).catch(() => {});  // the notification status keeps the failure visible
        }
      }
      // Keep only the server's bounded history; a new page seeds it without replay.
      comfortSeen = new Set((s.events || []).map(e => e.id));
      if (latest !== null && $("comfortAnnouncement")) $("comfortAnnouncement").textContent = latest;
      const at = t => new Date(t * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
      const history = (s.events || []).slice(-3).map(e => `${at(e.time)} ${e.message}`).join(" · ");
      if ($("comfortEvents") && $("comfortEvents").textContent !== history) $("comfortEvents").textContent = history;
    }

    async function changeComfort(label, body, button) {
      // A status request already in flight describes the state before this action.
      const revision = ++comfortRevision, generation = shared.devGen;
      comfortChanging++;
      try {
        const result = await act(label, () => api("/api/comfort", body), button);
        if (result && revision === comfortRevision && generation === shared.devGen) {
          renderComfort(result);
          scheduleComfortPoll();
        }
      } finally { comfortChanging--; }
    }

    function comfortViewOpen() {
      return !!loc && loc.hash === "#comfort";
    }

    function comfortShouldPoll() {
      return comfortActive || comfortViewOpen();
    }

    function scheduleComfortPoll(delay) {
      if (comfortTimer) {
        clearTimer(comfortTimer);
        comfortTimer = null;
      }
      const standalone = !loc;
      const hidden = !!(doc && doc.hidden);
      const open = comfortViewOpen();
      if (!standalone && !comfortActive && !open) return;
      if (!standalone && hidden && !comfortActive) return;
      const ms = delay ?? (hidden ? 30000 : 5000);
      comfortTimer = setTimer(pollComfort, ms);
    }

    async function pollComfort(forceArg) {
      const force = forceArg === true;
      if (comfortTimer) {
        clearTimer(comfortTimer);
        comfortTimer = null;
      }
      const standalone = !loc;
      const hidden = !!(doc && doc.hidden);
      const open = !standalone && loc.hash === "#comfort";
      if (!standalone && !force && !comfortActive && !open) return;
      if (!standalone && !force && hidden && !comfortActive) return;
      // Not while the Frame can't be reached: each poll would be another ssh attempt waiting to
      // time out, and the banner already says why. Status checks bring it back (setOnline).
      if (shared.online === false) {
        const message = "连接 Frame 后会显示会话状态。";
        if ($("comfortStatus") && $("comfortStatus").textContent !== message) $("comfortStatus").textContent = message;
      } else if (!comfortBusy && !comfortChanging) {
        comfortBusy = true;
        const revision = comfortRevision, generation = shared.devGen;
        try {
          const result = await api("/api/comfort", { action: "status" });
          if (revision === comfortRevision && generation === shared.devGen) renderComfort(result);
        } catch (e) {
          if (!e.stale && revision === comfortRevision && generation === shared.devGen) {
            const message = "会话状态不可用： " + e.message;
            if ($("comfortStatus") && $("comfortStatus").textContent !== message) $("comfortStatus").textContent = message;
          }
        } finally {
          if (generation === shared.devGen) comfortBusy = false;
        }
        if (generation !== shared.devGen) return;
      }
      scheduleComfortPoll();
    }

    function resetComfort() {
      if (comfortTimer) { clearTimer(comfortTimer); comfortTimer = null; }
      comfortBusy = false;
      comfortActive = false;
      comfortHydrated = false;
      comfortSession = null;
      comfortSeen.clear();
      for (const id of ["sessionMinutes", "breakMinutes", "stillMinutes", "batteryAlert", "heatAlert"]) {
        const el = $(id);
        if (!el) continue;
        el.disabled = false;
        if (el.type === "checkbox") el.checked = el.defaultChecked; else el.value = el.defaultValue;
      }
      if ($("sessionStart")) $("sessionStart").disabled = false;
      if ($("sessionCancel")) $("sessionCancel").disabled = true;
      if ($("comfortEvents")) $("comfortEvents").textContent = "";
      if ($("comfortAnnouncement")) $("comfortAnnouncement").textContent = "";
      if ($("comfortStatus")) $("comfortStatus").textContent = "正在检查会话…";
      if (comfortViewOpen()) scheduleComfortPoll();
    }

    function syncComfortPolling(s) {
      if (!s) return;
      if (s.comfortActive === true) {
        if (!comfortTimer && !comfortBusy) pollComfort(true);
      } else if (s.comfortActive === false && !comfortActive && !comfortViewOpen()) {
        if (comfortTimer) { clearTimer(comfortTimer); comfortTimer = null; }
        if (!comfortHydrated) {
          const idleMsg = "没有正在进行的会话。";
          if ($("comfortStatus") && $("comfortStatus").textContent !== idleMsg) $("comfortStatus").textContent = idleMsg;
        }
      }
    }

    function syncComfortForPage(tool) {
      if (tool === "comfort") {
        if (!comfortBusy && (!comfortTimer || !comfortHydrated)) pollComfort();
      } else if (!comfortActive && comfortTimer) {
        clearTimer(comfortTimer);
        comfortTimer = null;
      }
    }

    function handleComfortVisibility() {
      if (!doc) return;
      if (doc.hidden) {
        if (comfortActive) scheduleComfortPoll(30000);
        else if (comfortTimer) { clearTimer(comfortTimer); comfortTimer = null; }
      } else if (comfortShouldPoll()) {
        if (!comfortBusy) pollComfort();
      }
    }

    function desktopBatterySample(b) {
      const alertEl = $("desktopBatteryAlert");
      if (!alertEl?.checked || HOST.mobile || !win.frameApp?.notify || (doc && doc.hidden) ||
          (comfortActive && $("batteryAlert")?.checked)) {
        desktopBattery.invalidate();
        return;
      }
      if (!desktopBattery.sample(b, perf.now())) return;
      const message = `Frame 电量低（${b.percent}%) 且仍在放电。建议充电或休息一下。`;
      if ($("desktopBatteryStatus")) $("desktopBatteryStatus").textContent = message;
      toast(message);
      // Desktop bridge only: never prompt or send a phone/browser push from a status refresh.
      const generation = shared.devGen;
      win.frameApp.notify(message, false).catch(() => {
        if (generation !== shared.devGen || !$("desktopBatteryAlert")?.checked) return;
        if ($("desktopBatteryStatus")) {
          $("desktopBatteryStatus").textContent = message + " 系统通知未能确认送达。请检查系统设置，或使用下方的启用 / 测试通知。";
        }
      });
    }

    // ---- Workspace routing, lazy tab loading, and tab_viewed telemetry ----
    function recordTabViewed(tab) {
      if (!tab || tabsSeen.has(tab)) return;
      if (!shared.telemetryReady) { tabsPending.add(tab); return; }
      tabsSeen.add(tab);
      pageEvent("tab_viewed", { tab });
    }

    function flushPendingTabs() {
      if (!shared.telemetryReady) return;
      for (const tab of tabsPending) {
        tabsPending.delete(tab);
        recordTabViewed(tab);
      }
    }

    function markTabsDirty() {
      for (const k of Object.keys(tabDirty)) tabDirty[k] = true;
    }

    function loadActiveTab() {
      const gm = hooks.getGm ? hooks.getGm() : null;
      if (page === "games") {
        if (workspace.scope === "installed" && tabDirty.titles && hooks.loadTitles) { tabDirty.titles = false; hooks.loadTitles(); }
        if (workspace.scope === "owned" && tabDirty.owned && hooks.loadOwned) { tabDirty.owned = false; hooks.loadOwned(); }
        if (workspace.scope === "store" && tabDirty.owned) {
          if (hooks.searchStore && gm && (!gm.country || gm.error || (!gm.browseLoaded && !gm.storeQ)) && !gm.loading) hooks.searchStore();
          else if (hooks.loadOwned) { tabDirty.owned = false; hooks.loadOwned(); }
        }
      } else if (page === "apps") {
        if ((workspace.apps === "installed" || workspace.apps === "browse") && tabDirty.android && hooks.loadAndroid) { tabDirty.android = false; hooks.loadAndroid(); }
      } else if (page === "home") {
        if (tabDirty.android && hooks.loadAndroid) { tabDirty.android = false; hooks.loadAndroid(); }
      } else if (page === "capture") {
        if (tabDirty.shots && hooks.loadShots) { tabDirty.shots = false; hooks.loadShots(); }
        if (tabDirty.clips && hooks.loadClips) { tabDirty.clips = false; hooks.loadClips(); }
      } else if (page === "settings") {
        if (workspace.tool === "androidSettings" && tabDirty.displays && hooks.loadDisplays) { tabDirty.displays = false; hooks.loadDisplays(); }
      } else if (page === "tools") {
        if (workspace.tool === "comfort") syncComfortForPage("comfort");
      }
    }

    function saveWorkspaceScroll() {
      if (workspace.key) workspace.scroll.set(workspace.key, workspace.y);
    }

    function restoreWorkspaceScroll(key, section) {
      const y = workspace.scroll.get(key);
      raf(() => {
        // A second navigation can win before the next frame.
        if (workspace.key !== key) return;
        if (section) section.scrollIntoView({ behavior: "instant", block: "start" });
        else if (y !== undefined) scrollToY(y);
        else scrollToY(0);
        workspace.y = scroller().scrollTop;
      });
    }

    function selectLibrary(source = workspace.source, scope = workspace.scope, restore = true) {
      if (restore) saveWorkspaceScroll();
      workspace.source = ["all", "steam", "sideloaded"].includes(source) ? source : "all";
      workspace.scope = ["installed", "owned", "store"].includes(scope) ? scope : "installed";
      const installed = workspace.scope === "installed", store = workspace.scope === "store";
      if ($("library")) $("library").hidden = !installed || !["all", "steam"].includes(workspace.source);
      if ($("sideloaded")) $("sideloaded").hidden = !installed || !["all", "sideloaded"].includes(workspace.source);
      if ($("librarySources")) $("librarySources").hidden = !installed;
      if ($("libraryStoreSearch")) $("libraryStoreSearch").hidden = store;
      if ($("libraryOwned")) $("libraryOwned").hidden = installed || store;
      if ($("steamDiscover")) $("steamDiscover").hidden = !store;
      if (doc?.querySelectorAll) {
        doc.querySelectorAll("[data-library-source]").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.librarySource === workspace.source)));
        doc.querySelectorAll("[data-scope]").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.scope === workspace.scope)));
      }
      const gm = hooks.getGm ? hooks.getGm() : null;
      if (!installed) {
        const host = $(store ? "steamDiscover" : "libraryOwned");
        if (host && $("getgames")) host.append($("getgames"));
        const src = store ? "store" : "owned";
        if (gm && gm.src !== src && hooks.setGameSource) hooks.setGameSource(src);
      }
      if (workspace.scope === "installed" && tabDirty.titles && hooks.loadTitles) { tabDirty.titles = false; hooks.loadTitles(); }
      if (workspace.scope === "owned" && tabDirty.owned && hooks.loadOwned) { tabDirty.owned = false; hooks.loadOwned(); }
      if (workspace.scope === "store" && tabDirty.owned) {
        if (hooks.searchStore && gm && (!gm.country || gm.error || (!gm.browseLoaded && !gm.storeQ)) && !gm.loading) hooks.searchStore();
        else if (hooks.loadOwned) { tabDirty.owned = false; hooks.loadOwned(); }
      }
      if ($("getgames")) $("getgames").hidden = installed;
      if ($("steamScopeTitle")) $("steamScopeTitle").textContent = store ? "Steam 商店" : "已拥有，未安装";
      if (restore) { workspace.key = `games:${workspace.scope}:${workspace.source}`; restoreWorkspaceScroll(workspace.key); }
    }

    function selectApps(view = workspace.apps, restore = true) {
      if (restore) saveWorkspaceScroll();
      workspace.apps = ["installed", "browse", "linux"].includes(view) ? view : "installed";
      if ($("appsInstalled")) $("appsInstalled").hidden = workspace.apps !== "installed";
      if ($("androidLibrary")) $("androidLibrary").hidden = workspace.apps !== "installed";
      if ($("appStore")) $("appStore").hidden = workspace.apps !== "browse";
      if ($("appBrowseHeading")) $("appBrowseHeading").hidden = workspace.apps !== "browse";
      if ($("appsLinux")) $("appsLinux").hidden = workspace.apps !== "linux";
      if (doc?.querySelectorAll) {
        doc.querySelectorAll("[data-app-view]").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.appView === workspace.apps)));
      }
      if (restore) {
        if ((workspace.apps === "installed" || (workspace.apps === "browse" && tabDirty.android)) && hooks.loadAndroid) {
          tabDirty.android = false;
          hooks.loadAndroid();
        }
        workspace.key = `apps:${workspace.apps}`;
        restoreWorkspaceScroll(workspace.key);
      }
    }

    function selectDiscover(source = "android") {
      if (loc) loc.hash = source === "steam" ? "steamStore" : "appStore";
      showPage();
    }

    function showPage(e) {
      saveWorkspaceScroll();
      const id = loc ? loc.hash.slice(1) : "", previousPage = page;
      const next = PAGES.includes(id) || SECONDARY_PAGES.includes(id) ? id : SECTION_PAGE[id] || "apps";
      if (next !== page && page === "capture") {
        if (hooks.bumpViewGen) hooks.bumpViewGen();
        $("viewer")?.classList.remove("busy");
        if (hooks.getLive && hooks.getLive() && hooks.toggleLive) hooks.toggleLive(false);
      }
      page = next;
      if (id === "library") workspace.scope = "installed";
      if (id === "sideloaded") { workspace.source = "sideloaded"; workspace.scope = "installed"; }
      if (id === "getgames") workspace.scope = "owned";
      if (id === "steamStore") workspace.scope = "store";
      if (["discover", "android", "appStore"].includes(id)) workspace.apps = "browse";
      if (id === "androidLibrary") workspace.apps = "installed";
      if (id === "linuxApps") workspace.apps = "linux";
      if (doc?.querySelectorAll) {
        doc.querySelectorAll(".page").forEach(p => p.classList.toggle("on", p.dataset.page === page));
        doc.querySelectorAll("#nav a").forEach(a => {
          const selected = a.getAttribute("href") === "#" + primaryPage(page);
          a.classList.toggle("on", selected);
          if (selected) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
        });
      }
      const titlesWereDirty = tabDirty.titles;
      if (page === "games") selectLibrary(workspace.source, workspace.scope, false);
      // Another computer may have added or removed a title: phones have no Refresh button. Only
      // on navigating here (e: the hashchange); at startup the first load is already on its way.
      if (e && page === "games" && previousPage !== "games") {
        if (!titlesWereDirty && workspace.scope === "installed" && hooks.loadTitles) { tabDirty.titles = false; hooks.loadTitles(); }
        if (hooks.loadRunning) hooks.loadRunning().catch(() => {});
      }
      if (page === "apps") {
        selectApps(workspace.apps, false);
        if (((workspace.apps === "installed" && (tabDirty.android || previousPage !== "apps" || id === "androidLibrary")) ||
             (workspace.apps === "browse" && tabDirty.android)) && hooks.loadAndroid) {
          tabDirty.android = false;
          hooks.loadAndroid();
        }
      }
      if (page === "home" && tabDirty.android && hooks.loadAndroid) {
        tabDirty.android = false;
        hooks.loadAndroid();
      }
      if (page === "capture" && shared.statusReady) {
        if (tabDirty.shots && hooks.loadShots) { tabDirty.shots = false; hooks.loadShots(); }
        if (tabDirty.clips && hooks.loadClips) { tabDirty.clips = false; hooks.loadClips(); }
      }
      const previousTool = workspace.tool;
      const tool = id === "display" ? "androidSettings" : TOOL_TITLES[id] ? id : null;
      workspace.tool = tool;
      Object.keys(TOOL_TITLES).forEach(key => { if ($(key)) $(key).hidden = key !== tool; });
      for (const kind of ["tools", "settings"]) {
        const activeTool = page === kind ? tool : null;
        if ($(kind === "tools" ? "toolDirectory" : "settingsDirectory")) $(kind === "tools" ? "toolDirectory" : "settingsDirectory").hidden = !!activeTool;
        if ($(kind === "tools" ? "toolWorkspace" : "settingsWorkspace")) $(kind === "tools" ? "toolWorkspace" : "settingsWorkspace").hidden = !activeTool;
        if ($(kind === "tools" ? "toolBack" : "settingsBack")) $(kind === "tools" ? "toolBack" : "settingsBack").hidden = !activeTool;
        if ($(kind === "tools" ? "toolTitle" : "settingsTitle")) $(kind === "tools" ? "toolTitle" : "settingsTitle").textContent = TOOL_TITLES[activeTool] || (kind === "tools" ? "工具" : "设置");
        if ($(kind === "tools" ? "toolSubtitle" : "settingsSubtitle")) $(kind === "tools" ? "toolSubtitle" : "settingsSubtitle").hidden = !!activeTool;
        // Moving the panel again would drop focus inside it (a second showPage follows every shortcut).
        const host = $(kind === "tools" ? "toolWorkspace" : "settingsWorkspace");
        if (activeTool && host && $(activeTool) && $(activeTool).parentNode !== host) host.append($(activeTool));
      }
      if (tool === "steamPipewire" && hooks.loadSteamPipewire) hooks.loadSteamPipewire();
      if (tool === "macview" && hooks.loadMacView) hooks.loadMacView();
      if (tool === "panels" && hooks.loadPanelSwitcher) hooks.loadPanelSwitcher();
      if (tool === "extensions" && hooks.loadExtensions) hooks.loadExtensions();
      if (tool === "decky" && hooks.loadDecky) hooks.loadDecky();
      if (tool === "headsetPanel" && hooks.loadHeadsetPanel) hooks.loadHeadsetPanel();
      if (tool === "backup" && hooks.loadBackups) hooks.loadBackups();
      if (tool === "storage" && hooks.loadStorage) hooks.loadStorage();
      if (tool === "powerReport" && hooks.loadPower) hooks.loadPower();
      if (tool === "androidSettings") {
        if ($("repNew")) {
          $("repNew").hidden = false;
          $("androidSettings")?.prepend($("repNew"));
        }
        if ((tabDirty.displays || previousTool !== "androidSettings") && hooks.loadDisplays) {
          tabDirty.displays = false;
          hooks.loadDisplays();
        }
      }
      if (shared.statusReady) {
        syncComfortForPage(tool);
      }
      if (doc) {
        doc.title = `${tool ? TOOL_TITLES[tool] : page === "home" ? "Frame 活动" : page[0].toUpperCase() + page.slice(1)} · Frame Control`;
      }
      recordTabViewed(page);
      workspace.hash = loc ? loc.hash : "";
      workspace.key = page === "games" ? `games:${workspace.scope}:${workspace.source}` : page === "apps" ? `apps:${workspace.apps}` : tool ? `${page}:${tool}` : page;
      const section = ["view", "shots", "device", "display"].includes(id) ? $(id) : null;
      restoreWorkspaceScroll(workspace.key, section);
    }

    function showNow(to) {
      if (loc && loc.hash !== "#" + to && hist?.pushState) hist.pushState(null, "", "#" + to);
      else if (loc && loc.hash !== "#" + to) loc.hash = "#" + to;
      showPage();
    }

    function typeOnHeadset() {
      showNow("pad");
      const padState = hooks.getPadState ? hooks.getPadState() : "off";
      if ((padState === "off" || padState === "error") && hooks.padStart) hooks.padStart();
      $("padType")?.focus({ preventScroll: true });
    }

    function renderHome(sample = shared.state) {
      if (!$("homeTitle")) return;
      const valid = sample && shared.stateRead.valid && shared.online !== false;
      $("homeTitle").textContent = valid ? "随时可以开始" : shared.online === false ? "重新连接你的 Frame" : "开始连接";
      $("homeReadiness").textContent = valid
        ? `${sample.hostname || "Steam Frame"} connected${sample.battery?.percent != null ? ` · ${sample.battery.percent}% battery` : ""}`
        : shared.online === false ? "检查连接，查看当前动态和打开的应用。" : "正在检查头显…";
      const androidApps = hooks.getAndroidApps ? hooks.getAndroidApps() : [];
      const running = valid ? androidApps.filter(a => a.running) : [];
      $("homeActivity").textContent = running.length ? `${running.length} app${running.length === 1 ? "" : "s"} running` : valid ? "选择接下来要打开的内容" : "当前动态不可用";
      $("homeActivityNote").textContent = running.length ? "此 Frame 上正在运行的 Android 应用。" : valid ? "打开应用或游戏，选择接下来要用的内容。" : "连接你的 Frame 即可读取当前状态。";
      $("homeRunning").innerHTML = running.map(a => `<button data-app-details="${esc(a.package)}">${esc(a.label || a.package)} <small>查看应用 →</small></button>`).join("");
      const gm = hooks.getGm ? hooks.getGm() : null;
      const d = valid && gm ? gm.dl : null;
      const taskCount = shared.jobsRunning + (d ? 1 : 0);
      $("homeJobs").textContent = taskCount ? `${taskCount} task${taskCount === 1 ? "" : "s"} 进行中` : "没有进行中的任务";
      $("homeDownload").textContent = valid && d ? `${d.paused ? "已暂停" : "正在下载"} ${gm.byId?.get(d.appid)?.name || d.appid} · ${d.percent ?? 0}%` : "安装进度会留在这里，你尽管去逛。";
    }

    // ---- Connection pill, banner, dialog, SSE stream & Devices tab ----
    function renderPill() {
      const s = link.s;
      if (!link.live || !s) return false;
      const dev = s.device ? s.device.name : "Frame";
      let dot = "wait", word, via, detail;
      if (s.phase === "connected") {
        dot = "on"; word = "已连接"; via = routeLabel(s);
        detail = `连接方式： ${viaText(s.via)}` + (s.via && s.via.rtt_ms != null ? `, ${s.via.rtt_ms} ms` : "");
      } else if (s.phase === "failed") {
        dot = "off"; word = "离线";
        const left = s.retry_at ? Math.max(0, Math.ceil(s.retry_at - serverNow())) : null;
        via = left != null ? `即将重试，剩余 ${left} s` : "";
        detail = s.error ? s.error.message : "未连接";
      } else {
        word = "正在连接…";
        const st = activeStage(s);
        via = st ? st.label.toLowerCase() : "";
        detail = via || "connecting";
      }
      if ($("conn")) {
        $("conn").innerHTML = `<span class="dot ${dot}"></span><span class="pt"><b>${esc(dev)}</b><span>${esc(word)}` +
          `${via ? `<span class="via"> · ${esc(via)}</span>` : ""}</span></span>`;
        $("conn").title = `${dev}: ${detail.replace(/[.\s]+$/, "")}。点击可查看或修改它的地址。`;
      }
      return true;
    }

    function renderBanner() {
      const s = link.s;
      if (!link.live || !s) return;
      if ($("offDetails")) $("offDetails").hidden = false;
      // A changed host key: never accepted by itself. The person checks the new key and decides.
      const hk = s.phase === "failed" && s.error && s.error.hostkey && s.device ? s.device.id : null;
      if ($("offTrust")) {
        $("offTrust").hidden = !hk;
        if (hk) $("offTrust").onclick = () => openTrust(hk);
      }
      if (s.phase === "failed" && s.error) {
        if ($("offline")) $("offline").hidden = false;
        if ($("offMsg")) $("offMsg").textContent = s.error.message;
        const tried = (s.probes || []).map(p => `${p.host}: ${asClause(p.detail)}`).join("; ");
        const left = s.retry_at ? Math.max(0, Math.ceil(s.retry_at - serverNow())) : null;
        if ($("offDetail")) {
          $("offDetail").textContent = `${s.device ? s.device.name : "Frame"} on ${netLabel(s)}. ${tried ? "已尝试 " + tried + ". " : ""}` +
            (left != null ? `即将重试，剩余 ${left} s.` : "");
        }
      } else if (s.phase === "connecting" && shared.online === false) {
        const st = activeStage(s);
        if ($("offDetail")) {
          $("offDetail").textContent = `正在重试： ${st ? asClause(st.label) + (st.detail ? " (" + st.detail + ")" : "") : "connecting"}…`;
        }
      }
    }

    function lanOffer(s, d) {
      const ip = shared.state && shared.state.ip, n = s.network || {};
      if (!d || d.transient || !ip || !PRIVATE_V4.test(ip) || ip === n.local_ip || !sameSubnet(ip, n.local_ip)) return null;
      if (d.addresses.some(a => a.host === ip) || (s.probes || []).some(p => p.ip === ip && p.kind !== "tailscale")) return null;
      const named = dv.data && dv.data.networks.find(x => x.id === n.id && x.name);
      return { ip, label: named ? named.name : n.ssid || "" };
    }

    function activeDevice() {
      const s = link.s;
      return s && s.device ? dv.list.find(x => x.id === s.device.id) : null;
    }

    function testQuietly(id) {
      api("/api/devices", { action: "test", id }).catch(() => {});
    }

    function renderConnAddrs() {
      const s = link.s, d = activeDevice(), list = $("connAddrs");
      if (!list) return;
      const offer = s && lanOffer(s, d);
      if ($("connOffer")) $("connOffer").hidden = !offer;
      if (offer && $("connOffer")) {
        const key = JSON.stringify([d.id, offer.ip, offer.label]);
        if ($("connOffer").dataset.key !== key) {
          $("connOffer").dataset.key = key;
          $("connOffer").innerHTML = `<div class="grow">Frame 的地址是 <b>${esc(offer.ip)}</b> 在这个网络上。添加后，
            Frame Control 会优先在这里尝试连接，直接连到头显。</div>
            <button class="small action" id="connOfferAdd">Add ${esc(offer.ip)}</button>`;
          $("connOfferAdd").onclick = e => devAction(`添加 ${offer.ip}`, {
            action: "address-add", id: d.id, host: offer.ip,
            kind: "lan", label: offer.label, first: true,
          }, e.currentTarget).then(res => res && testQuietly(d.id));
        }
      } else if ($("connOffer")) {
        $("connOffer").dataset.key = "";
      }
      if ($("connAdd")) $("connAdd").hidden = !d || !!d.transient;
      if (!d) { list.innerHTML = `<div class="sub">正在加载…</div>`; cd.sig = ""; return; }
      if (d.transient) {
        list.innerHTML = `<div class="sub">这个头显还没有在 Frame Control 中设置，所以由 ssh 自己的设置决定连到哪里。
          设置连接会把它的地址加到这里。</div>`;
        cd.sig = "";
        return;
      }
      const probes = new Map((s.probes || []).map(p => [p.host, p]));
      const tested = new Map((((s.tests || {})[d.id] || {}).rows || []).map(r => [r.host, r]));
      const inUse = s.phase === "connected" && s.via ? s.via.host : null;
      const sig = JSON.stringify([d.id, d.addresses, [...probes.values(), ...tested.values()].map(p => [p.host, p.state, p.ssh, p.detail]), cd.editing, inUse]);
      if (sig === cd.sig || (cd.editing && $("ceHost") && cd.editDev === d.id && d.addresses.some(a => a.host === cd.editing))) return;
      cd.sig = sig;
      const held = doc && list.contains(doc.activeElement) && doc.activeElement.closest("[data-host]");
      const refocus = cd.refocus ? [cd.refocus, "[data-ed]"]
        : held ? [held.dataset.host, ["[data-mv='-1']", "[data-mv='1']", "[data-ed]", "[data-rm]"].find(q => doc.activeElement.matches(q))] : null;
      cd.refocus = null;
      list.innerHTML = d.addresses.map((a, i) => {
        if (cd.editing === a.host && cd.editDev === d.id) return `<div class="item addr"><div class="addr-edit conn-edit">
          <input type="text" id="ceHost" value="${esc(a.host)}" maxlength="253" aria-label="Address">
          <input type="text" id="ceLabel" value="${esc(a.label)}" maxlength="60" placeholder="Label" aria-label="Label">
          <button class="small action" id="ceSave">保存</button><button class="small" id="ceCancel">取消</button></div></div>`;
        const p = probes.get(a.host), t = tested.get(a.host);
        const result = a.host === inUse ? `<span class="res-ok">In use${p && p.detail ? " · " + esc(p.detail.toLowerCase()) : ""}</span>`
          : t ? `<span class="res-${esc(t.ssh || t.state)}">${esc(t.detail)}${t.ssh === "checking" ? " · 正在检查 SSH…" : ""}</span>`
          : p ? `<span class="res-${esc(p.state)}">${esc(p.detail)}</span>`
          : a.last_ok ? `上次可用 ${esc(ago(a.last_ok))}` : "未在此网络尝试";
        return `<div class="item addr" data-host="${esc(a.host)}">
          <div class="grow"><div class="t">${esc(a.host)} <span class="tag">${esc(KIND_TAG[a.kind] || a.kind)}</span>${a.label ? ` <span class="sub">${esc(a.label)}</span>` : ""}</div>
            <div class="s">${result}</div></div>
          <button class="small" data-mv="-1" title="Try earlier" aria-label="Move ${esc(a.host)} up"${i ? "" : " disabled"}>↑</button>
          <button class="small" data-mv="1" title="Try later" aria-label="Move ${esc(a.host)} down"${i < d.addresses.length - 1 ? "" : " disabled"}>↓</button>
          <button class="small" data-ed>编辑</button><button class="small danger" data-rm>移除</button></div>`;
      }).join("") || `<div class="sub">还没有地址。在下面添加 Frame 的 IP 地址。</div>`;
      if (refocus) {
        const row = list.querySelector(`[data-host="${cssEscape(refocus[0])}"]`);
        const again = row && refocus[1] && row.querySelector(refocus[1]);
        if (row) (again && !again.disabled ? again : row.querySelector("[data-ed]")).focus();
      }
      list.querySelectorAll("[data-host]").forEach(row => {
        const host = row.dataset.host;
        row.querySelectorAll("[data-mv]").forEach(b => b.onclick = () =>
          devAction("Move " + host, { action: "address-move", id: d.id, host, delta: +b.dataset.mv }, b));
        row.querySelector("[data-ed]").onclick = () => {
          cd.editing = host; cd.editDev = d.id; cd.session++; renderConnAddrs(); $("ceHost").focus();
        };
        row.querySelector("[data-rm]").onclick = e => {
          if (host === inUse && !confirmFn(`${host} 是 Frame Control 当前连接头显用的地址。要移除它吗？`)) return;
          devAction(`移除 ${host}`, { action: "address-remove", id: d.id, host }, e.currentTarget);
        };
      });
      if ($("ceSave")) {
        const host = cd.editing, a = d.addresses.find(x => x.host === host), session = cd.session;
        let saving = false;
        const save = async e => {
          e.preventDefault();
          if (saving) return;
          const newHost = $("ceHost").value.trim(), label = $("ceLabel").value;
          if (!newHost) return $("ceHost").focus();
          saving = true;
          const res = await devAction(`保存 ${host}`, { action: "address-update", id: d.id, host, newHost, kind: a.kind, label }, $("ceSave"));
          saving = false;
          if (res) testQuietly(d.id);
          if (!res || cd.session !== session) return;
          cd.editing = null; cd.sig = ""; cd.refocus = newHost;
          renderConnAddrs();
        };
        $("ceSave").onclick = save;
        [$("ceHost"), $("ceLabel")].forEach(i => i.onkeydown = e => { if (e.key === "Enter") save(e); if (e.key === "Escape") { e.preventDefault(); $("ceCancel").click(); } });
        $("ceCancel").onclick = () => { cd.editing = null; cd.session++; cd.sig = ""; cd.refocus = host; renderConnAddrs(); };
      }
    }

    function renderConnDlg() {
      const s = link.s;
      if (!s || !$("connDlg")?.open) return;
      $("connTitle").textContent = s.device ? s.device.name : "连接";
      const connected = s.phase === "connected", isFailed = s.phase === "failed";
      $("connDot").className = "dot " + (connected ? "on" : isFailed ? "off" : "wait");
      $("connState").textContent = connected ? `连接方式： ${routeLabel(s)}` : isFailed ? "离线" : "正在连接…";
      $("connWhy").textContent = connected ? viaText(s.via) + (s.via && s.via.rtt_ms != null ? ` · 响应耗时 ${s.via.rtt_ms} ms` : "")
        : isFailed ? (s.error ? s.error.message : "未连接")
        : `${s.reason || "正在连接"}…`;
      if (s.phase !== cd.phase) { $("connMore").open = !connected; cd.phase = s.phase; }
      $("connRetryBtn").hidden = !isFailed && !connected;
      $("connRetryBtn").classList.toggle("action", isFailed);
      $("connRetryBtn").textContent = isFailed ? "立即重试" : "重新连接";
      $("connRetryBtn").title = isFailed ? "" : "按顺序重试各个地址";
      $("connSetup").hidden = connected;
      const n = s.network || {}, ts = n.tailscale || {};
      const facts = [["网络", n.ssid || n.name || "—"],
        ["这台电脑", n.local_ip || "—"], ["路由器", n.gateway || "无默认路由"],
        ["Tailscale", ts.up ? `已开启${ts.ip ? " · " + ts.ip : ""}` : ts.installed ? "已安装，未运行" : "未安装"]];
      $("connNet").innerHTML = facts.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("");
      $("connStages").innerHTML = (s.stages || []).map(st => `<li class="${st.state}"><span class="ic">${STAGE_ICON[st.state] || ""}</span>
        <span class="lb">${esc(st.id === "login" && s.device && s.device.user ? "正在登录： " + s.device.user : st.label)}</span>
        <span class="tm">${esc(st.state === "pending" ? "" : secs(st.started, st.ended))}</span>
        ${st.detail ? `<span class="dt">${esc(st.detail)}</span>` : ""}</li>`).join("") +
        (s.phase === "connected" ? `<li class="done"><span class="ic">✓</span><span class="lb">已连接</span><span class="tm"></span>
          <span class="dt">${esc(`via ${netLabel(s)}, ${viaText(s.via)}` + (s.via && s.via.rtt_ms != null ? `, ${s.via.rtt_ms} ms` : ""))}</span></li>` : "");
      renderConnAddrs();
      const left = s.phase === "failed" && s.retry_at ? Math.max(0, Math.ceil(s.retry_at - serverNow())) : null;
      $("connRetry").textContent = left != null ? `即将重试，剩余 ${left} s` : s.finished && s.phase === "connected" ? `已连接 ${ago(s.finished)}` : "";
    }

    function onConnection(s) {
      const prev = link.s;
      link.s = s; link.live = !s.local; link.lastData = Date.now();
      link.offset = Date.now() / 1000 - s.now;
      if (!link.live) return;
      const devId = s.device && s.device.id;
      const routeChanged = prev && s.route_generation !== prev.route_generation;
      const newAttempt = win.frameSetupWizard?.state?.open && (s.attempt !== prev?.attempt || s.status_id !== prev?.status_id);
      const changed = routeChanged || newAttempt || s.phase !== link.phase || devId !== link.device;
      win.connDevice = devId || null;
      win.connName = s.device ? s.device.name : null;
      if (link.device !== null && devId !== link.device) {
        closeTrust();
        log(`现在使用 ${s.device.name}`, "ok");
        invalidateStatus();
        if ($("desktopBatteryAlert")) $("desktopBatteryAlert").checked = false;
        // Keep the cooldown across switches, but a new headset can start its own charge episode.
        desktopBattery.latched = false;
        if ($("desktopBatteryStatus")) $("desktopBatteryStatus").textContent = "已关闭。头显已更换；如需要，可为此头显开启。";
        markTabsDirty();
        if (hooks.padReset) hooks.padReset();
        if (hooks.ctrlReset) hooks.ctrlReset();
        if (hooks.getLive && hooks.getLive() && hooks.toggleLive) hooks.toggleLive(false);
        clearTimer(shared.volTimer); shared.volTimer = null;
        if (hooks.clearViewerState) hooks.clearViewerState();
        // Lists and their buttons (Remove, Launch…) were the other headset's: clear them
        // before anyone clicks one, until the new headset's arrive.
        ["games", "titleList", "andApps", "flatpaks", "shotGrid", "gmGrid", "panelList"].forEach(id => {
          if ($(id)) $(id).innerHTML = `<div class="wait">Waiting for ${esc(s.device.name)}</div>`;
        });
        const disp = hooks.getDisp ? hooks.getDisp() : null;
        if (disp) { disp.list = []; disp.port = null; disp.seq++; }
        if (hooks.clearStoreOnSwitch) hooks.clearStoreOnSwitch();
        win.frameCustomArtwork?.close();
        if (hooks.resetShots) hooks.resetShots();
        if (hooks.resetClips) hooks.resetClips();
        renderHome();
        shared.titlesSeq++;
        shared.runningSeq++;
        if ($("storageResult")) $("storageResult").textContent = "头显已更换。打开游戏存储或刷新以读取这个头显。";
        shared.runningGames = [];
        if ($("nowRunning")) $("nowRunning").hidden = true;
        if ($("runningList")) $("runningList").innerHTML = "";
        ["titleDlg", "apkAltDlg", "pwDlg", "repDlg"].forEach(id => { if ($(id) && $(id).open) $(id).close(); });
        const wi = hooks.getWi ? hooks.getWi() : null;
        const preserveQueuedWi = wi && wi.open && wi.waitConnect && (!prev?.device || prev.device.id === "none" || !!prev.device.transient);
        if ($("wiDlg")?.open && (!wi || (!wi.job && !wi.starting && !preserveQueuedWi))) $("wiDlg").close();
        if ($("dispSel")) { $("dispSel").innerHTML = "<option>正在加载…</option>"; $("dispSel").disabled = true; }
        if ($("dispCtl")) $("dispCtl").hidden = true;
        link.reload = true;     // everything on the page was the other headset's
        if ($("battChip")) $("battChip").hidden = true;
        closeDevPop();
      } else if (routeChanged || (refreshing && changed && win.frameSetupWizard?.state?.open)) {
        if (routeChanged) closeTrust();
        invalidateStatus();
      }
      // After the other headset's status is cleared: the dialog's offer reads it.
      renderPill(); renderConnDlg();
      win.frameSetupWizard?.connectionChanged(s);
      if (changed) {
        if (s.phase === "connected") {
          log(`已连接到 ${s.device.name} via ${viaText(s.via)} on ${netLabel(s)}`, "ok");
          if ($("offline")) $("offline").hidden = true;
          const reload = link.reload;
          link.reload = false;
          const generation = shared.devGen;
          refresh().then(() => {
            if (generation !== shared.devGen) return;
            if (reload) reloadAll();
            checkContactPrompt();
          });
        } else if (s.phase === "failed" && s.error) {
          setOnline(false, s.error.message);
        } else if (s.phase === "connecting" && prev && prev.phase === "connected") {
          log(`${s.reason || "正在重新连接"}; reconnecting…`);
        }
      }
      renderBanner();
      if (hooks.renderFirstDay) hooks.renderFirstDay();
      if (hooks.wiConnectionUpdated) hooks.wiConnectionUpdated();
      const netId = s.network ? s.network.id || s.network.gateway || "" : null;
      if (s.devices_rev !== link.rev || devId !== link.device || (netId !== null && netId !== link.net)) {
        link.rev = s.devices_rev; link.net = netId;
        loadDevices();
      }
      link.phase = s.phase; link.device = devId;
      const problem = s.phase === "failed" && s.error ? (s.error.hostkey ? "hostkey" : s.error.auth || "") : "";
      if (problem !== link.problem) { link.problem = problem; renderDevices(); }
      if (page === "devices") renderTests();
    }

    async function watchConnection() {
      for (;;) {
        const ctl = AbortCtl ? new AbortCtl() : { signal: undefined, abort() {} };
        const watchdog = setInt(() => { if (Date.now() - link.lastData > 40000) ctl.abort(); }, 5000);
        try {
          link.lastData = Date.now();
          if (!fetchFn) throw new Error("无法获取数据");
          const r = await fetchFn("/api/connection/events", { headers: { "X-Frame-UI": getUiKey() }, signal: ctl.signal });
          if (!r.ok || !r.body) throw new Error(`HTTP ${r.status}`);
          const reader = r.body.getReader(), dec = new TextDec();
          let buf = "";
          for (;;) {
            const { value, done } = await reader.read();
            if (done) break;
            link.lastData = Date.now();
            buf += dec.decode(value, { stream: true });
            let i;
            while ((i = buf.indexOf("\n\n")) >= 0) {
              const chunk = buf.slice(0, i); buf = buf.slice(i + 2);
              if (chunk.startsWith("data: ")) onConnection(JSON.parse(chunk.slice(6)));
            }
          }
        } catch {
          try { onConnection(await api("/api/connection")); } catch {}
        } finally { clearInt(watchdog); }
        if (link.s && link.s.local) return;
        await sleep(2000);
      }
    }

    async function retryNow() {
      try { await api("/api/devices", { action: "retry" }); } catch (e) { toast(e.message, true); }
    }

    async function setUpHeadset(alias, host) {
      return act(`设置连接： ${alias}`, () => api("/api/devices", { action: "setup", alias, ...(host ? { host } : {}) }));
    }

    function openSetupWizard(alias, opts = {}) {
      if (HOST.mobile && win.frameApp && win.frameApp.setUpConnection) return win.frameApp.setUpConnection();
      if ($("connDlg")?.open) $("connDlg").close();
      if (win.frameSetupWizard) return win.frameSetupWizard.open({ alias: alias || "frame", ...opts });
      return setUpHeadset(alias || "frame", opts.host);
    }

    function setUpActive() {
      const s = link.s;
      return openSetupWizard(s && s.device ? s.device.alias : "frame");
    }

    // ---- Devices tab ----
    async function loadDevices() {
      if (!link.live) return;
      const seq = ++devicesSeq;
      let data;
      try { data = await api("/api/devices"); } catch (e) { if (seq === devicesSeq && $("devList")) failed($("devList"), e); return; }
      if (seq !== devicesSeq) return;
      dv.data = data;
      dv.list = dv.data.devices;
      if (trustReview && trustReview.target !== trustTarget(trustReview.id)) closeTrust();
      if (!dv.list.some(d => d.id === dv.sel)) dv.sel = dv.data.active;
      const sel = $("devSel");
      if (sel) {
        sel.hidden = dv.list.length < 2;
        sel.innerHTML = dv.list.map(d => `<option value="${esc(d.id)}"${d.active ? " selected" : ""}>${esc(d.name)}</option>`).join("");
      }
      if (win.frameApp && win.frameApp.devicesChanged) {
        win.frameApp.devicesChanged(dv.list.map(d => ({ id: d.id, name: d.name, alias: d.alias, active: !!d.active })));
      }
      renderDevices();
    }

    async function useDevice(id) {
      const d = dv.list.find(x => x.id === id);
      if (!d || d.active) return;
      const res = await act(`切换到 ${d.name}`, () => api("/api/devices", { action: "use", id }));
      if (!res) {  // refused (an install is running): show the headset still in use
        const current = dv.list.find(x => x.active);
        if (current && $("devSel")) $("devSel").value = current.id;
        return;
      }
      // The Devices tab shows the headset now in use, not the one it was showing before.
      if (dv.sel !== id) { dv.sel = id; dv.found = null; dv.editing = null; renderDevices(); }
    }

    async function devAction(label, body, btn) {
      const res = await act(label, () => api("/api/devices", body), btn);
      if (res) loadDevices();
      return res;
    }

    function deviceStatus(d) {
      const s = link.s;
      if (d.active && s) {
        return s.phase === "connected" ? ["on", `连接方式： ${routeLabel(s)}`]
          : s.phase === "failed" ? ["off", s.error ? s.error.short || s.error.message : "离线", s.error && s.error.message] : ["", "正在连接…"];
      }
      const last = Math.max(0, ...d.addresses.map(a => a.last_ok || 0));
      return ["", d.transient ? "未在 Frame Control 中设置" : last ? `上次连接 ${ago(last)}` : "尚未连接"];
    }

    function renderDevices() {
      if (!dv.data) return;
      const focus = doc?.activeElement?.closest?.("[data-dev-details], [data-use]");
      const focusedId = focus?.dataset.devDetails || focus?.dataset.use;
      const focusedAction = focus?.dataset.devDetails ? "data-dev-details" : "data-use";
      if ($("devCount")) $("devCount").textContent = dv.list.length;
      if ($("devList")) {
        $("devList").innerHTML = dv.list.map(d => {
          const [dot, text, full] = deviceStatus(d);
          return `<div class="item dev-item${d.id === dv.sel ? " sel" : ""}" data-dev="${esc(d.id)}">
            <button class="dev-details grow" data-dev-details="${esc(d.id)}" aria-pressed="${d.id === dv.sel}" aria-label="详细信息： ${esc(d.name)}"><span class="dot ${dot}"></span><span><span class="t">${esc(d.name)} ${d.active ? '<span class="tag">使用中</span>' : ''}</span>
            <span class="s"${full ? ` title="${esc(full)}"` : ''}>${esc(text)}</span></span></button>
            ${d.active ? "" : `<button class="small" data-use="${esc(d.id)}">使用这个头显</button>`}</div>`;
        }).join("") || `<div class="sub">还没有头显。添加一个即可开始。</div>`;
        $("devList").querySelectorAll("[data-dev]").forEach(el => el.onclick = e => {
          if (e.target.closest("[data-use]")) return useDevice(e.target.closest("[data-use]").dataset.use);
          if (e.target.closest("[data-dev-details]")) {
            dv.sel = el.dataset.dev; dv.found = null; dv.editing = null; renderDevices();
          }
        });
        if (focusedId) [...$("devList").querySelectorAll(`[${focusedAction}]`)].find(b => (b.dataset.devDetails || b.dataset.use) === focusedId)?.focus();
      }
      const n = dv.data.network;
      if ($("netNow")) {
        $("netNow").textContent = n ? `${n.name}${n.gateway && !n.name.includes(n.gateway) ? ` (router ${n.gateway})` : ""}${n.tailscale && n.tailscale.up ? " · Tailscale 已开启" : ""}` : "正在检查…";
      }
      if ($("netName") && (!doc || doc.activeElement !== $("netName"))) {
        const known = n && dv.data.networks.find(x => x.id === n.id);
        $("netName").value = known ? known.name || "" : "";
        $("netName").disabled = $("netSave").disabled = !(n && n.id);
      }
      renderDetail();
      renderConnDlg();
    }

    function renderDetail() {
      const d = dv.list.find(x => x.id === dv.sel), el = $("devDetail");
      if (!el) return;
      if (!d) { el.innerHTML = `<div class="sub">选择一台头显。</div>`; return; }
      if (doc && el.contains(doc.activeElement) && doc.activeElement.matches("input, select") && el.dataset.dev === d.id) {
        renderTests(); return;
      }
      el.dataset.dev = d.id;
      if (d.transient) {
        el.innerHTML = `<div class="shelf-head"><h2>${esc(d.name)}</h2></div>
          <div class="sub">这是 <code>${esc(d.alias)}</code> SSH 别名，还没有用设置连接配置过，所以
            ssh 自己的设置决定连到哪里。运行设置连接可以在这里管理它的地址。</div>
          <div class="row" style="margin-top:14px"><button class="action small" id="dvSetup">设置连接…</button></div>`;
        $("dvSetup").onclick = () => openSetupWizard(d.alias);
        return;
      }
      const kinds = Object.entries(dv.data.kinds);
      const kindSel = (id, v) => `<select id="${id}">${kinds.map(([k, label]) => `<option value="${k}"${k === v ? " selected" : ""}>${esc(label)}</option>`).join("")}</select>`;
      const rows = d.addresses.map((a, i) => dv.editing === a.host ? `<div class="item addr"><div class="addr-edit">
          <input type="text" id="edHost" value="${esc(a.host)}" maxlength="253" aria-label="地址">${kindSel("edKind", a.kind)}
          <input type="text" id="edLabel" value="${esc(a.label)}" maxlength="60" placeholder="Label" aria-label="Label">
          <button class="small action" id="edSave">保存</button><button class="small" id="edCancel">取消</button></div></div>`
        : `<div class="item addr" data-host="${esc(a.host)}">
          <div class="grow"><div class="t">${esc(a.host)} <span class="tag">${esc(KIND_TAG[a.kind] || a.kind)}</span>${a.label ? ` <span class="sub">${esc(a.label)}</span>` : ""}</div>
            <div class="s">${a.network_names.length ? "可用网络： " + esc(a.network_names.join(", ")) : "还没有在任何网络可用过"}
              · 上次正常 ${esc(ago(a.last_ok))}${a.last_rtt_ms != null ? ` (${esc(a.last_rtt_ms)} ms)` : ""}</div>
            <div class="s test" data-test="${esc(a.host)}"></div></div>
          <button class="small" data-mv="-1" title="Try earlier"${i ? "" : " disabled"}>↑</button>
          <button class="small" data-mv="1" title="Try later"${i < d.addresses.length - 1 ? "" : " disabled"}>↓</button>
          <button class="small" data-ed>编辑</button><button class="small danger" data-rm>移除</button></div>`).join("");
      const err = d.active && link.s && link.s.phase === "failed" ? link.s.error : null;
      const problem = err && err.hostkey ? `<div class="item dev-problem" role="alert"><div class="grow"><div class="t">${err.hostkey.state === "missing"
            ? "它保存的 SSH 身份丢失了" : "它的 SSH 身份已变化"}</div>
            <div class="s">${esc(err.message)}</div></div><button class="small action" id="dvTrustNow">检查新的密钥…</button></div>`
        : err && err.auth === "denied" ? `<div class="item dev-problem" role="alert"><div class="grow"><div class="t">头显没有接受这台电脑的密钥</div>
            <div class="s">设置连接会重新配对这台电脑。头显上的开发者模式必须开启。</div></div>
            <button class="small action" id="dvPair">设置连接…</button></div>` : "";
      el.innerHTML = `<div class="shelf-head"><h2>${esc(d.name)}</h2>${d.active ? '<span class="count">使用中</span>' : ""}<span class="spacer"></span>
          ${d.active ? "" : `<button class="small action" id="dvUse">使用这个头显</button>`}</div>${problem}
        <form class="dev-name" id="dvNameForm">
          <label>名称<input type="text" id="dvName" value="${esc(d.name)}" maxlength="60"></label>
          <button class="small" type="submit">重命名</button></form>
        <h3>地址 <span class="h3-note">同时尝试所有地址；平手时列表中靠前的优先</span></h3>
        <div class="list" id="dvAddrs">${rows || '<div class="sub">还没有地址：添加一个，或在下面查找。</div>'}</div>
        <form class="addr-add" id="dvAdd">
          <input type="text" id="adHost" maxlength="253" placeholder="IP address or host name" aria-label="New address">
          <input type="text" id="adLabel" maxlength="60" placeholder="Label, e.g. Office" aria-label="Label">
          <button class="small" type="submit">添加</button></form>
        <div class="row" style="margin-top:14px">
          <button class="small action" id="dvTest"${d.addresses.length ? "" : " disabled"}>立即测试</button>
          <button class="small" id="dvTs">在 Tailscale 上查找</button>
          <button class="small" id="dvMdns">在此网络查找</button>
          <span class="spacer"></span>
          <button class="small danger" id="dvRemove">移除头显…</button></div>
        <div class="found" id="dvFound"></div>
        <details class="adv"${dv.adv ? " open" : ""}><summary>高级</summary>
          <form class="dev-form" id="dvForm">
            <label>SSH 别名<input type="text" value="${esc(d.alias)}" readonly title="终端：ssh ${esc(d.alias)}"></label>
            <label>User<input type="text" id="dvUser" value="${esc(d.user)}" maxlength="64"></label>
            <label>Port<input type="text" id="dvPort" value="${esc(d.port)}" maxlength="5" inputmode="numeric"></label>
          </form>
          <div class="row" style="margin-top:10px"><button class="small" id="dvSave">保存</button>
            <span class="sub">在终端里是 <code>ssh ${esc(d.alias)}</code>。用户和端口会写进它的配置块，位置在 <code>~/.ssh/config</code> 中。</span></div>
          <div class="row" style="margin-top:14px"><button class="small" id="dvTrust" title="After reinstalling SteamOS the headset shows a new identity">检查它的密钥…</button>
            <span class="sub">Identity: ${d.pinned ? "已保存。若这些地址中有其他设备应答，会被拒绝。"
              : d.identity_lost ? "保存的密钥丢失或无法读取，所以在检查它的密钥之前，不会信任任何东西。"
              : "尚未保存；下次连接时会保存。"}</span></div>
          <div class="hint">SteamOS 0.5.6 不再发布 mDNS 名称。如果 <code>.local</code> 名称失效，Frame Control 会尝试同一网络里它最后已知的 IP。在本网络查找会扫描附近的 IP；你也可以在上方输入头显的 IP，或用它的 SSH 别名。找到的 SSH 端口在使用前会先与头显已保存的身份核对。</div>
          <div class="hint">地址的类型由地址本身判断： <code>.local</code> 名称是 mDNS， <code>100.x</code> and
            <code>.ts.net</code> 属于 Tailscale，其他 IP 属于本网络。编辑地址即可自行设置。</div>
        </details>`;
      el.querySelector(".adv").ontoggle = e => { dv.adv = e.target.open; };
      if ($("dvUse")) $("dvUse").onclick = () => useDevice(d.id);
      const saveDev = btn => devAction(`保存 ${d.name}`, {
        action: "update", id: d.id, name: $("dvName").value,
        user: $("dvUser").value, port: $("dvPort").value,
      }, btn);
      $("dvSave").onclick = e => saveDev(e.currentTarget);
      $("dvNameForm").onsubmit = e => { e.preventDefault(); saveDev(e.submitter); };
      $("dvAdd").onsubmit = e => {
        e.preventDefault();
        const host = $("adHost").value.trim();
        if (!host) return $("adHost").focus();
        devAction(`添加 ${host}`, { action: "address-add", id: d.id, host, kind: "", label: $("adLabel").value });
      };
      el.querySelectorAll("[data-host]").forEach(row => {
        const host = row.dataset.host;
        row.querySelectorAll("[data-mv]").forEach(b => b.onclick = () =>
          devAction("Move " + host, { action: "address-move", id: d.id, host, delta: +b.dataset.mv }, b));
        row.querySelector("[data-ed]").onclick = () => { dv.editing = host; el.dataset.dev = ""; renderDetail(); $("edHost").focus(); };
        row.querySelector("[data-rm]").onclick = e => devAction(`Remove ${host}`, { action: "address-remove", id: d.id, host }, e.currentTarget);
      });
      if ($("edSave")) {
        const host = dv.editing;
        $("edSave").onclick = async e => {
          dv.editing = null;
          await devAction(`保存 ${host}`, {
            action: "address-update", id: d.id, host, newHost: $("edHost").value.trim(),
            kind: $("edKind").value, label: $("edLabel").value,
          }, e.currentTarget);
        };
        $("edCancel").onclick = () => { dv.editing = null; el.dataset.dev = ""; renderDetail(); };
      }
      $("dvTest").onclick = e => devAction(`Test ${d.name} 的地址`, { action: "test", id: d.id }, e.currentTarget);
      $("dvTs").onclick = e => findOn("tailscale", d, e.currentTarget);
      $("dvMdns").onclick = e => findOn("mdns", d, e.currentTarget);
      $("dvTrust").onclick = () => openTrust(d.id);
      if ($("dvTrustNow")) $("dvTrustNow").onclick = () => openTrust(d.id);
      if ($("dvPair")) $("dvPair").onclick = () => openSetupWizard(d.alias);
      $("dvRemove").onclick = () => askRemove(d);
      renderFound(d);
      renderTests();
    }

    function renderTests() {
      if (!doc) return;
      const d = dv.list.find(x => x.id === dv.sel), t = d && link.s && (link.s.tests || {})[d.id];
      doc.querySelectorAll("#dvAddrs [data-test]").forEach(el => {
        const row = t && t.rows.find(r => r.host === el.dataset.test);
        el.className = "s test" + (row ? ` res-${row.ssh || row.state}` : "");
        el.textContent = row ? `测试： ${row.detail}${row.ssh === "checking" ? " · 正在检查 SSH…" : ""}` : "";
      });
    }

    async function findOn(where, d, btn) {
      btn.disabled = true;
      $("dvFound").innerHTML = `<div class="wait">${where === "tailscale" ? "正在向 Tailscale 询问设备…" : "正在本网络内查找头显…"}</div>`;
      try {
        dv.found = { where, dev: d.id, data: await api(`/api/devices/${where}?id=${encodeURIComponent(d.id)}`) };
      } catch (e) { dv.found = { where, dev: d.id, error: e.message }; }
      finally { btn.disabled = false; }
      if (dv.sel === d.id) renderFound(d);
    }

    function renderFound(d) {
      const f = dv.found, el = $("dvFound");
      if (!el) return;
      if (!f || f.dev !== d.id) { el.innerHTML = ""; return; }
      if (f.error) { el.innerHTML = `<div class="sub">${esc(f.error)}</div>`; return; }
      const add = (host, kind, label, done) => done ? `<span class="sub">已添加</span>`
        : `<button class="small" data-add="${esc(host)}" data-kind="${kind}" data-label="${esc(label)}">添加 ${esc(host)}</button>`;
      let rows;
      if (f.where === "tailscale") {
        if (!f.data.up) { el.innerHTML = `<div class="sub">${esc(f.data.message)}</div>`; return; }
        rows = f.data.peers.slice(0, 20).map(p => `<div class="item"><span class="dot ${p.online ? "on" : ""}"></span>
          <div class="grow"><div class="t">${esc(p.name)} ${p.likely ? '<span class="tag">疑似</span>' : ""}</div>
          <div class="s">${esc(p.dns)} · ${esc(p.ip || "")} · ${esc(p.os || "?")} · ${p.online ? "online" : "offline"}</div></div>
          ${p.added ? '<span class="sub">已添加</span>' : add(p.dns || p.ip, "tailscale", "Tailscale", false) + (p.ip && p.dns ? add(p.ip, "tailscale", "Tailscale IP", false) : "")}</div>`);
      } else {
        rows = f.data.hosts.map(h => `<div class="item"><span class="dot ${h.state === "answered" ? "on" : ""}"></span>
          <div class="grow"><div class="t">${esc(h.host)} ${h.advertised ? '<span class="tag">SteamOS 开发机</span>' : ""}</div>
          <div class="s res-${esc(h.state)}">${esc(h.detail)}${h.ip ? " · " + esc(h.ip) : ""}</div></div>
          ${add(h.host, h.host.endsWith(".local") ? "mdns" : "lan", h.host.endsWith(".local") ? "mDNS" : "本地网络", h.added)}${h.ip && h.ip !== h.host && !h.ip.includes(":") && !h.added ? add(h.ip, "lan", "", false) : ""}</div>`);
        if (!f.data.tool) rows.push(`<div class="sub">安装 Bonjour（Windows）或 avahi（Linux）才能搜索 SteamOS 开发机的服务。</div>`);
        rows.push(`<div class="sub">${f.data.scan_requires_pin ? "先在上方输入这台头显的 IP 完成配对。子网搜索会在保存它的 SSH 身份后开始。" : `已检查 ${Number(f.data.scanned || 0)} 个附近 IP，与这台头显已保存的 SSH 身份比对。`} A device may be absent if SSH is off or this computer is on another subnet.</div>`);
      }
      el.innerHTML = `<h3>${f.where === "tailscale" ? "你的 Tailscale 网络" : "本网络"}</h3>` +
        (rows.length ? `<div class="list">${rows.join("")}</div>` : `<div class="sub">没找到任何设备。</div>`);
      el.querySelectorAll("[data-add]").forEach(b => b.onclick = async () => {
        const res = await devAction(`添加 ${b.dataset.add}`, {
          action: "address-add", id: d.id, host: b.dataset.add,
          kind: b.dataset.kind, label: b.dataset.label,
        }, b);
        if (res && doc) { b.replaceWith(Object.assign(doc.createElement("span"), { className: "sub", textContent: "已添加" })); }
      });
    }

    let trustReview = null;

    function trustTarget(id) {
      const device = dv.list.find(item => item.id === id);
      return device && JSON.stringify([device.user, device.port, device.addresses?.map(address => address.host)]);
    }

    function closeTrust() {
      if (!trustReview) return;
      trustReview = null;
      $("trustGo").disabled = true;
      if ($("trustDlg").open) $("trustDlg").close();
    }

    async function openTrust(id) {
      const dialog = $("trustDlg");
      const review = { id, target: trustTarget(id) };
      trustReview = review;
      const current = () => trustReview === review && dialog.open && review.target === trustTarget(id);
      const d = dv.list.find(x => x.id === id);
      const name = d ? d.name : "这台头显";
      $("trustTitle").textContent = `检查 ${name} 的密钥`;
      $("trustText").textContent = "正在向头显索取密钥…";
      $("trustKeys").innerHTML = ""; $("trustMsg").textContent = "";
      $("trustHow").hidden = true; $("trustGo").disabled = true;
      $("trustCancel").onclick = closeTrust;
      dialog.oncancel = closeTrust;
      dialog.onclose = () => { if (!dialog.open) closeTrust(); };
      $("trustForm").onsubmit = e => e.preventDefault();
      if (!dialog.open) dialog.showModal();
      let res;
      try { res = await api("/api/devices", { action: "identity-scan", id }); }
      catch (e) { if (current()) $("trustText").textContent = e.message; return; }
      if (!current()) return;
      const scan = res.scan;
      const fingerprint = scan.fingerprint;
      const saved = (scan.saved || []).map(k => `${k.type} ${k.fingerprint}`).join("\n")
        || ((scan.recorded || []).length ? `${scan.recorded.join("\n")}\n（已记录；保存的文件缺失或无法读取）` : "None");
      $("trustKeys").innerHTML = [["已保存密钥", saved], ["当前显示", `${scan.type} ${scan.fingerprint}`], ["时间", scan.host]]
        .map(([k, v]) => `<dt>${esc(k)}</dt><dd style="white-space:pre-wrap; word-break:break-all"><code>${esc(v)}</code></dd>`).join("");
      if (scan.matches) {
        $("trustText").textContent = `${name} 显示的密钥已保存过，无需更改。如果仍连不上，试试立即测试。`;
        return;
      }
      $("trustText").textContent = scan.recorded_match
        ? `${name} 显示的是之前记录过的密钥，但保存的副本缺失或无法读取。信任它即可重新保存。`
        : (scan.saved || []).length || (scan.recorded || []).length
        ? `${name} 现在显示的 SSH 密钥与已保存的不同。SteamOS 重装或重置后，或同一地址换了新头显，都会这样。如果这些都没发生，不要信任它：可能是别的设备在冒名应答。`
        : `尚未保存 ${name} 的密钥。如果这是你的头显，就信任它。`;
      $("trustCmd").textContent = `ssh-keygen -lf /etc/ssh/ssh_host_${HOST_KEY_FILE[scan.type] || "ecdsa"}_key.pub`;
      $("trustHow").hidden = false;
      $("trustGo").disabled = false;
      $("trustForm").onsubmit = async e => {
        e.preventDefault();
        if (!current() || $("trustGo").disabled) return;
        $("trustGo").disabled = true;
        try {
          const result = await api("/api/devices", { action: "identity-trust", id, fingerprint });
          if (!current()) return;
          closeTrust();
          log(result.message, "ok"); toast(result.message);
          loadDevices();
        } catch (error) {
          if (current()) $("trustMsg").textContent = `未保存。 ${error.message} 关闭这个窗口，再检查一次密钥。`;
        }
      };
    }

    function askRemove(d) {
      $("rmDevTitle").textContent = `移除 ${d.name}?`;
      $("rmDevText").textContent = `Frame Control 会忘记这台头显、它的 ${d.addresses.length} address${d.addresses.length === 1 ? "" : "es"} 和已保存的身份。SSH 密钥会保留。`;
      $("rmDevConfigText").textContent = `同时移除 ${d.alias} 条目（~/.ssh/config，Terminal 里的 ssh ${d.alias} 将失效）`;
      $("rmDevConfig").checked = dv.list.filter(x => !x.transient).length === 1; $("rmMsg").textContent = "";
      $("rmDevConfig").parentElement.hidden = !d.managed;
      $("rmCancel").onclick = () => $("rmDevDlg").close();
      $("rmDevForm").onsubmit = async e => {
        e.preventDefault();
        const res = await devAction(`移除 ${d.name}`, { action: "remove", id: d.id, config: $("rmDevConfig").checked }, $("rmGo"));
        if (res) $("rmDevDlg").close();
      };
      $("rmDevDlg").showModal();
    }

    function bindEvents() {
      win.connPill = renderPill;
      win.connBanner = renderBanner;

      if ($("offSetup") && win.frameApp && win.frameApp.setUpConnection) {
        $("offSetup").hidden = false;
        $("offSetup").onclick = () => win.frameApp.setUpConnection();
      }
      if ($("conn")) {
        $("conn").onclick = () => {
          if (!link.live) { if (shared.online === false) refresh(); return; }
          cd.editing = null; cd.sig = ""; cd.phase = null;
          $("connDlg")?.showModal(); renderConnDlg();
          if (!dv.data) loadDevices();
        };
      }
      if ($("offDetails")) $("offDetails").onclick = () => $("conn")?.click();
      if ($("connClose")) $("connClose").onclick = () => $("connDlg")?.close();
      if ($("connDevices")) $("connDevices").onclick = () => { $("connDlg")?.close(); if (loc) loc.hash = "devices"; };
      if ($("connRetryBtn")) $("connRetryBtn").onclick = retryNow;
      if ($("offRetry")) $("offRetry").onclick = () => { if (link.live) retryNow(); else refresh(); };
      if ($("connSetup")) $("connSetup").onclick = setUpActive;
      if ($("connAdd")) {
        $("connAdd").onsubmit = async e => {
          e.preventDefault();
          const d = activeDevice(), host = $("caHost").value.trim();
          if (!d) return;
          if (!host) return $("caHost").focus();
          const res = await devAction(`添加 ${host}`, { action: "address-add", id: d.id, host, kind: "", label: $("caLabel").value });
          if (res) { $("caHost").value = ""; $("caLabel").value = ""; testQuietly(d.id); }
        };
      }
      if ($("devSel")) $("devSel").onchange = e => useDevice(e.target.value);
      if ($("netSave")) {
        $("netSave").onclick = e => {
          const n = dv.data && dv.data.network;
          if (n && n.id) devAction("命名此网络", { action: "name-network", network: n.id, name: $("netName").value }, e.currentTarget);
        };
      }
      if ($("devAdd")) {
        $("devAdd").onclick = () => {
          const alias = (dv.data && dv.data.nextAlias) || "frame-2";
          if (win.frameSetupWizard) {
            win.frameSetupWizard.open({ alias, host: "", isNew: true });
            return;
          }
          $("addAlias").value = alias;
          $("addHost").value = ""; $("addMsg").textContent = "";
          $("addCancel").onclick = () => $("addDevDlg").close();
          $("addDevDlg").showModal();
          $("addAlias").select();
        };
      }
      if ($("addDevForm")) {
        $("addDevForm").onsubmit = async e => {
          e.preventDefault();
          const alias = $("addAlias").value.trim(), host = $("addHost").value.trim();
          $("addGo").disabled = true;
          try {
            const res = await api("/api/devices", { action: "setup", alias, ...(host ? { host } : {}) });
            log(res.message, "ok"); toast(res.message);
            $("addDevDlg").close();
          } catch (err) { $("addMsg").textContent = err.message; }
          finally { $("addGo").disabled = false; }
        };
      }
      if ($("comfortForm")) {
        $("comfortForm").onsubmit = async e => {
          e.preventDefault();
          await changeComfort("开始会话", {
            action: "start", minutes: Number($("sessionMinutes").value), breakMinutes: Number($("breakMinutes").value),
            stillMinutes: Number($("stillMinutes").value), batteryAlert: $("batteryAlert").checked, heatAlert: $("heatAlert").checked,
          }, $("sessionStart"));
        };
      }
      if ($("sessionCancel")) {
        $("sessionCancel").onclick = async () => {
          await changeComfort("取消会话", { action: "cancel" }, $("sessionCancel"));
        };
      }
      if ($("testNotification")) {
        $("testNotification").onclick = () => act("测试通知", async () => {
          await localNotification("此设备已启用舒适度通知。", true);
          return { message: "已发送测试通知。若没有出现，请检查设备的通知设置。" };
        });
      }
      if ($("desktopBatteryAlert")) {
        $("desktopBatteryAlert").onchange = () => {
          desktopBattery.invalidate();
          if ($("desktopBatteryStatus")) {
            $("desktopBatteryStatus").textContent = $("desktopBatteryAlert").checked
              ? "已开启。正在等待两次新的状态读数确认电量低且在放电。"
              : "已关闭。";
          }
        };
      }
      if (doc?.querySelectorAll) {
        doc.querySelectorAll("[data-go]").forEach(b => b.onclick = () => {
          const to = b.dataset.go;
          if (to === "pad") return typeOnHeadset();
          showNow(to);
        });
      }
      if ($("nowSend")) $("nowSend").onclick = () => $("fileInput")?.click();
      if ($("castBtn")) {
        $("castBtn").onclick = () => {
          showNow("capture");
          if (hooks.setView) hooks.setView("headset");
          if (hooks.getLive && !hooks.getLive() && hooks.toggleLive) hooks.toggleLive(true);
          $("viewer")?.scrollIntoView({ behavior: "smooth", block: "center" });
          $("viewer")?.requestFullscreen?.().catch(() => {});
        };
      }
      if ($("appsInstalled")?.append && $("androidLibrary")) $("appsInstalled").append($("androidLibrary"));
      if ($("appsLinux")?.append && $("apps")) $("appsLinux").append($("apps"));
      for (const target of [win, $("scroll")]) {
        if (target?.addEventListener) {
          target.addEventListener("scroll", () => {
            if (loc && workspace.hash === loc.hash) workspace.y = scroller().scrollTop;
          }, { passive: true });
        }
      }
      if ($("libraryScope")) $("libraryScope").onclick = e => { const b = e.target.closest("[data-scope]"); if (b) selectLibrary(workspace.source, b.dataset.scope); };
      if ($("librarySources")) $("librarySources").onclick = e => { const b = e.target.closest("[data-library-source]"); if (b) selectLibrary(b.dataset.librarySource); };
      if ($("appViews")) $("appViews").onclick = e => { const b = e.target.closest("[data-app-view]"); if (b) selectApps(b.dataset.appView); };
      if ($("homeLog")) $("homeLog").onclick = () => $("drawer")?.classList.toggle("open");
      if ($("closeLog")) $("closeLog").onclick = () => $("drawer")?.classList.remove("open");
      if (win?.addEventListener) {
        win.addEventListener("hashchange", showPage);
        win.addEventListener("hashchange", () => { if (loc && loc.hash === "#devices") loadDevices(); });
      }
      if (doc?.addEventListener) {
        doc.addEventListener("visibilitychange", () => {
          desktopBattery.invalidate();
          if (!doc.hidden && shared.online === false) refresh();
          handleComfortVisibility();
        });
      }
      if (win.frameApp && win.frameApp.onUseDevice) {
        win.frameApp.onUseDevice(id => useDevice(id));
      }
      if (deps.startPolling !== false) {
        retryInterval = setInt(() => {
          if (link.live && link.s && link.s.phase === "failed") {
            renderPill(); renderBanner(); renderConnDlg();
          }
        }, 1000);
        if (retryInterval && typeof retryInterval.unref === "function") retryInterval.unref();
      }
    }

    function destroy() {
      closeTrust();
      clearTimer(pollTimer); pollTimer = null;
      clearTimer(comfortTimer); comfortTimer = null;
      clearInt(retryInterval); retryInterval = null;
    }

    if (deps.bind !== false) bindEvents();

    return {
      PAGES, SECONDARY_PAGES, SECTION_PAGE, TOOL_TITLES,
      link, dv, cd, workspace, tabDirty, tabsSeen, tabsPending, desktopBattery, shared,
      get page() { return page; },
      set page(v) { page = v; },
      get comfortActive() { return comfortActive; },
      set comfortActive(v) { comfortActive = !!v; },
      get comfortHydrated() { return comfortHydrated; },
      get comfortBusy() { return comfortBusy; },
      get comfortTimer() { return comfortTimer; },
      get comfortSession() { return comfortSession; },
      get comfortSeen() { return comfortSeen; },
      ago, secs, routeLabel, netLabel, viaText, failureReason, asClause, activeStage, primaryPage,
      setConn, setOnline, reloadAll, schedule, refresh, refreshAfterAudio,
      localNotification, renderComfort, changeComfort, pollComfort,
      comfortViewOpen, comfortShouldPoll, scheduleComfortPoll, resetComfort,
      syncComfortPolling, syncComfortForPage, handleComfortVisibility, desktopBatterySample,
      recordTabViewed, flushPendingTabs, markTabsDirty, loadActiveTab,
      saveWorkspaceScroll, restoreWorkspaceScroll, selectLibrary, selectApps, selectDiscover,
      showPage, showNow, typeOnHeadset, renderHome,
      renderPill, renderBanner, renderConnDlg, renderConnAddrs, lanOffer, activeDevice, testQuietly,
      onConnection, watchConnection, pairedDevice, retryNow, setUpHeadset, openSetupWizard, setUpActive,
      loadDevices, useDevice, devAction, deviceStatus, renderDevices, renderDetail, renderTests,
      findOn, renderFound, openTrust, closeTrust, askRemove,
      destroy,
    };
  }

  return {
    PAGES,
    SECONDARY_PAGES,
    SECTION_PAGE,
    TOOL_TITLES: DEFAULT_TOOL_TITLES,
    STAGE_ICON,
    KIND_TAG,
    PRIVATE_V4,
    HOST_KEY_FILE,
    DesktopBatteryAlert,
    sameSubnet,
    activeStage,
    netLabel,
    viaText,
    failureReason,
    asClause,
    primaryPage,
    mount,
    create: mount,
  };
});
