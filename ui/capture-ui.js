/* Headset view & VR capture, live H.264 streaming, desktop panel picker,
 * Steam screenshots, auto-sync, screen recording, OBS relay, and Steam clips. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.FrameCaptureUI = factory();
})(typeof window === 'object' ? window : globalThis, function () {
  'use strict';

  const HINTS = {
    headset: "镜片里看到的画面，由 SteamVR 合成：房间、悬浮面板、仪表盘和控制器。实时会以视频形式传输（单眼，约 30 fps）；截图会拍下双眼的静止画面。截图会包含屏幕上的所有内容，包括隐私内容。",
    flat: "头显中正在使用的应用面板，平铺且静止：佩戴者转头时画面不会移动。换一个面板即可观看。控制模式下可以直接在画面上点按或点击。",
  };
  const SOURCE_LABEL = { steamvr: "头显画面", gamescope: "桌面面板", panel: "桌面", shot: "截图" };
  const STREAM_QUERY = "h=720&fps=30";
  const STREAM_FPS = 30;
  const STEAMVR_APPID = "250820";
  const SHOTS_POLL_MS = 8000;

  function defaultEsc(s) {
    return String(s ?? "").replace(/[&<>"']/g, c => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
  }

  function startCode(b, i) {
    return b[i] === 0 && b[i + 1] === 0 && b[i + 2] === 1;
  }

  function nalTypes(au) {
    const types = [];
    for (let i = 0; i + 3 < au.length; i++) if (startCode(au, i)) { types.push(au[i + 3] & 0x1f); i += 3; }
    return types;
  }

  function panelKey(p) {
    return p ? `${p.display}/${p.window}` : null;
  }

  function clock(t) {
    return `${Math.floor(t / 60)}:${String(Math.floor(t % 60)).padStart(2, "0")}`;
  }

  function megabytes(n) {
    return n >= 1e9 ? `${(n / 1e9).toFixed(1)} GB` : `${Math.max(1, Math.round(n / 1e6))} MB`;
  }

  function shotTime(t) {
    return new Date(t * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
  }

  function syncWhen(t) {
    return new Date(t * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
  }

  // A sleeping headset renders a flat near-black frame; sample a grid to spot it.
  function isBlank(ctx, w, h) {
    const px = ctx.getImageData(0, 0, w, h).data;
    let min = 255, max = 0;
    for (let y = 0; y < 16; y++) for (let x = 0; x < 16; x++) {
      const i = (Math.floor((y + .5) * h / 16) * w + Math.floor((x + .5) * w / 16)) * 4;
      const l = (px[i] + px[i + 1] + px[i + 2]) / 3;
      min = Math.min(min, l); max = Math.max(max, l);
    }
    return max - min < 6;
  }

  function mount(deps = {}) {
    const doc = deps.document || (typeof document === "object" ? document : null);
    const win = deps.window || (typeof window === "object" ? window : globalThis);
    const loc = deps.location !== undefined ? deps.location : (win && win.location);
    const $ = deps.$ || (id => (doc ? doc.getElementById(id) : null));
    const esc = deps.esc || defaultEsc;
    const log = deps.log || (() => {});
    const toast = deps.toast || (() => {});
    const api = deps.api || (async () => ({}));
    const act = deps.act || (async (_label, fn) => fn());
    const failed = deps.failed || ((el, e) => { if (el && !e?.stale) el.innerHTML = `<div class="sub">${esc(e?.message || e)}</div>`; });
    const fetchFn = deps.fetch || (typeof fetch === "function" ? fetch : null);
    const URLApi = deps.URL || (typeof URL !== "undefined" ? URL : null);
    const ImageCtor = deps.Image || (typeof Image !== "undefined" ? Image : null);
    const AbortCtl = deps.AbortController || (typeof AbortController !== "undefined" ? AbortController : null);
    const perf = deps.performance || (typeof performance !== "undefined" ? performance : { now: () => Date.now() });
    const nav = deps.navigator || (typeof navigator !== "undefined" ? navigator : {});
    const setTimer = deps.setTimeout || setTimeout;
    const clearTimer = deps.clearTimeout || clearTimeout;
    const setInt = deps.setInterval || setInterval;
    const clearInt = deps.clearInterval || clearInterval;
    const HOST = deps.HOST || { computer: "computer" };
    const getUiKey = typeof deps.getUiKey === "function" ? deps.getUiKey : (() => deps.UI_KEY || "1");
    const savesToDevice = deps.savesToDevice || (() => !!(win.frameApp && win.frameApp.saveImages));
    const saveToDevice = deps.saveToDevice || (async () => {});
    const isTouch = typeof deps.isTouch === "function" ? deps.isTouch
      : (() => typeof matchMedia === "function" ? matchMedia("(hover: none)").matches : false);
    const shared = deps.shared || { state: null, online: null };
    const hooks = deps.hooks || {};

    let view = "headset", eye = "left", live = false, liveTimer = null;
    let lastImg = null, lastSource = null, lastShot = null, viewGen = 0;
    let zoom = 1, panX = 0, panY = 0;
    let liveFailures = 0, liveGen = 0;
    const video = { ctl: null, dec: null, gen: 0 };
    const desk = { panels: [], focus: null, pick: "", timer: null, loaded: false, shown: null, why: "", error: "", request: 0, watch: 0 };
    const shots = { list: [], sig: null, thumbs: new Map(), loading: null, gen: 0, fill: 0 };
    const autoSync = { s: null, copied: null };
    const rec = { state: "idle", timer: null };
    const clipsState = { list: [], gen: 0, exporting: new Set() };
    let shotsPollInterval = null;
    let autoSyncInterval = null;

    const getPage = () => (hooks.getPage ? hooks.getPage() : "capture");
    const getTabDirty = () => (hooks.getTabDirty ? hooks.getTabDirty() : null);
    const isCtrlOn = () => !!(hooks.isCtrlOn ? hooks.isCtrlOn() : false);
    const ctrlShow = () => { if (hooks.ctrlShow) hooks.ctrlShow(); };

    // ---- View & zoom/pan ----
    function setView(v) {
      const changed = v !== view;
      view = v;
      if (doc?.querySelectorAll) doc.querySelectorAll("[data-view]").forEach(b => b.classList.toggle("on", b.dataset.view === v));
      if ($("eyeSeg")) {
        $("eyeSeg").style.visibility = v === "headset" && !video.ctl ? "visible" : "hidden";
        $("eyeSeg").style.display = v === "flat" ? "none" : "";
      }
      if ($("viewHint")) $("viewHint").textContent = HINTS[v];
      if ($("panelPick")) $("panelPick").hidden = v !== "flat";
      if (v === "flat") watchPanels(); else clearTimer(desk.timer);
      if (live && changed) { toggleLive(false); toggleLive(true); }
      ctrlShow();
    }

    function setEye(e) {
      eye = e;
      if (doc?.querySelectorAll) doc.querySelectorAll("[data-eye]").forEach(b => b.classList.toggle("on", b.dataset.eye === e));
      if (lastImg) draw();
    }

    function setZoom(z, cx, cy) {
      const viewer = $("viewer");
      if (!viewer) return;
      const v = viewer.getBoundingClientRect();
      z = Math.min(8, Math.max(1, z));
      cx ??= v.width / 2; cy ??= v.height / 2;
      panX = cx - (cx - panX) * z / zoom; panY = cy - (cy - panY) * z / zoom;
      zoom = z;
      if (zoom === 1) panX = panY = 0;
      panX = Math.min(0, Math.max(v.width - v.width * zoom, panX));
      panY = Math.min(0, Math.max(v.height - v.height * zoom, panY));
      if ($("canvas")) $("canvas").style.transform = `translate(${panX}px, ${panY}px) scale(${zoom})`;
      if ($("zoomFit")) $("zoomFit").textContent = zoom === 1 ? "适应" : `${Math.round(zoom * 100)}%`;
      viewer.classList.toggle("zoomed", zoom > 1);
    }

    function draw() {
      const img = lastImg, c = $("canvas");
      if (!img || !c) return;
      const sbs = lastSource === "steamvr" && img.naturalWidth >= img.naturalHeight * 1.5;
      const crop = sbs && eye === "left";
      const sw = crop ? img.naturalWidth / 2 : img.naturalWidth, sh = img.naturalHeight;
      if (c.width !== sw || c.height !== sh) {
        c.width = sw; c.height = sh;
        if ($("viewer")) $("viewer").style.aspectRatio = `${sw} / ${sh}`;
        setZoom(1);
      }
      const ctx = c.getContext("2d");
      ctx.drawImage(img, 0, 0, sw, sh, 0, 0, sw, sh);
      if ($("asleep")) $("asleep").hidden = lastSource !== "steamvr" || !isBlank(ctx, sw, sh);
      c.hidden = false;
      if ($("viewerEmpty")) $("viewerEmpty").hidden = true;
      if ($("zoombar")) $("zoombar").hidden = false;
      if ($("srcBadge")) {
        $("srcBadge").hidden = false;
        $("srcBadge").textContent = SOURCE_LABEL[lastSource] + (crop ? " · 左眼" : "");
      }
    }

    async function capture() {
      if (video.ctl) toggleLive(false);
      const gen = viewGen;
      if (!live) $("viewer")?.classList.add("busy");
      let url = null;
      try {
        let url_ = "/api/screenshot?view=headset";
        let shotPanel = null;
        if (view === "flat") {
          shotPanel = deskPanel() || (await loadPanels(), deskPanel());
          if (!shotPanel) throw new Error(noPanelWhy());
          url_ = `/api/screenshot?view=panel&window=${shotPanel.window}&display=${encodeURIComponent(shotPanel.display)}`;
        }
        const r = await fetchFn(url_, { headers: { "X-Frame-UI": getUiKey() } });
        if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || `HTTP ${r.status}`);
        const source = r.headers.get("X-Capture-Source") || "gamescope";
        url = URLApi.createObjectURL(await r.blob());
        const img = new ImageCtor();
        await new Promise((ok, bad) => { img.onload = ok; img.onerror = () => bad(new Error("不是图片")); img.src = url; });
        if (gen !== viewGen) return true;
        lastImg = img; lastSource = source; lastShot = null;
        draw();
        desk.shown = source === "panel" ? panelKey(shotPanel) : null;
        if (source === "panel" && $("srcBadge")) $("srcBadge").textContent = `桌面 · ${shotPanel?.name || "panel"}`;
        ctrlShow();
        if ($("stamp")) { $("stamp").hidden = false; $("stamp").textContent = new Date().toLocaleTimeString(); }
        if ($("saveBtn")) $("saveBtn").disabled = false;
        if ($("copyBtn")) $("copyBtn").disabled = false;
        return true;
      } catch (e) {
        log("截图失败： " + e.message, "e");
        if (!live) toast("截图失败： " + e.message, true);
        return false;
      } finally {
        if (url) URLApi.revokeObjectURL(url);
        $("viewer")?.classList?.remove("busy");
      }
    }

    async function liveLoop(gen = liveGen) {
      if (!live || gen !== liveGen) return;
      const ok = await capture();
      if (gen !== liveGen) return;
      liveFailures = ok ? 0 : liveFailures + 1;
      if (liveFailures >= 5) {
        toggleLive(false);
        toast(view === "flat" ? "实时画面已停止：无法截取面板。" : "连续 5 次截取失败，实时画面已停止。头显开着吗？", true);
        return;
      }
      if (live) liveTimer = setTimer(() => liveLoop(gen), view === "headset" ? 300 : 700);
    }

    function toggleLive(on) {
      live = on;
      liveGen++;
      liveFailures = 0;
      $("liveBtn")?.classList.toggle("on", live);
      if ($("liveBadge")) $("liveBadge").hidden = !live;
      clearTimer(liveTimer);
      stopVideo();
      if (!live) return;
      if ("VideoDecoder" in win && (view === "headset" || deskPanel())) {
        const started = startVideo();
        const ctl = video.ctl;
        started.catch(e => {
          if (!live || ctl !== video.ctl || e.name === "AbortError") return;
          log("实时视频失败： " + e.message, "e");
          toast("实时视频失败，改用单次截图： " + e.message, true);
          stopVideo();
          liveLoop();
        });
      } else liveLoop();
    }

    async function startVideo() {
      const gen = ++video.gen, ctl = new AbortCtl();
      video.ctl = ctl;
      if ($("eyeSeg")) $("eyeSeg").style.visibility = "hidden";
      if (!lastImg) $("viewer")?.classList.add("busy");
      let frames = 0, shown = 0, second = perf.now(), needKey = true, ts = 0;
      const c = $("canvas"), ctx = c.getContext("2d");
      const VideoDecoderCtor = win.VideoDecoder;
      const EncodedVideoChunkCtor = win.EncodedVideoChunk;
      const dec = video.dec = new VideoDecoderCtor({
        output: frame => {
          if (gen !== video.gen) return frame.close();
          if (c.width !== frame.displayWidth || c.height !== frame.displayHeight) {
            c.width = frame.displayWidth; c.height = frame.displayHeight;
            $("viewer").style.aspectRatio = `${c.width} / ${c.height}`;
            setZoom(1);
          }
          ctx.drawImage(frame, 0, 0);
          frame.close();
          if (!shown++) {
            viewGen++;
            lastImg = null; lastSource = "video"; lastShot = null;
            desk.shown = panelKey(panel); ctrlShow();
            $("viewer").classList.remove("busy");
            c.hidden = false; $("viewerEmpty").hidden = true; $("zoombar").hidden = false; $("asleep").hidden = true;
            $("srcBadge").hidden = false; $("srcBadge").textContent = `${video.label} · video`;
            $("stamp").hidden = false; $("saveBtn").disabled = $("copyBtn").disabled = false;
          }
          frames++;
          const now = perf.now();
          if (now - second >= 1000) {
            $("stamp").textContent = `${Math.round(frames * 1000 / (now - second))} fps`;
            frames = 0; second = now;
          }
        },
        error: e => log("视频解码器： " + e.message, "e"),
      });
      const panel = view === "flat" ? deskPanel() : null;
      desk.shown = null;
      video.label = panel ? `桌面 · ${panel.name || "panel"}` : "头显画面";
      const query = panel ? `src=panel&window=${panel.window}&display=${encodeURIComponent(panel.display)}&${STREAM_QUERY}` : STREAM_QUERY;
      const r = await fetchFn(`/api/stream?${query}`, { headers: { "X-Frame-UI": getUiKey() }, signal: ctl.signal });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || `HTTP ${r.status}`);
      const reader = r.body.getReader();
      let buf = new Uint8Array(0), scan = 0, auStart = -1;
      const onAU = au => {
        const types = nalTypes(au), key = types.includes(5);
        if (dec.state === "unconfigured") {
          const sps = types.indexOf(7);
          if (sps < 0) return;
          let i = 0, n = -1;
          for (; i + 3 < au.length; i++) if (startCode(au, i) && ++n === sps) break;
          if (i + 6 >= au.length) return;
          const hex = [au[i + 4], au[i + 5], au[i + 6]].map(b => b.toString(16).padStart(2, "0")).join("");
          dec.configure({ codec: `avc1.${hex}`, optimizeForLatency: true });
        }
        if (dec.decodeQueueSize > 3) needKey = true;
        if (needKey && !key) return;
        needKey = false;
        dec.decode(new EncodedVideoChunkCtor({ type: key ? "key" : "delta", timestamp: ts, data: au }));
        ts += 1e6 / STREAM_FPS;
      };
      for (;;) {
        const { value, done } = await reader.read();
        if (done || gen !== video.gen) break;
        const next = new Uint8Array(buf.length + value.length);
        next.set(buf); next.set(value, buf.length);
        buf = next;
        if (buf.length > 8 << 20) throw new Error("视频流没有按帧切分");
        for (; scan + 3 < buf.length; scan++) {
          if (!startCode(buf, scan) || (buf[scan + 3] & 0x1f) !== 9) continue;
          if (auStart >= 0) onAU(buf.subarray(auStart, scan));
          auStart = scan;
          scan += 3;
        }
        if (auStart > 0) { buf = buf.slice(auStart); scan -= auStart; auStart = 0; }
      }
      if (gen === video.gen && live) throw new Error(shown ? "视频流已结束" : "没有收到视频");
    }

    function stopVideo() {
      video.gen++;
      if (video.ctl) video.ctl.abort();
      if (video.dec && video.dec.state !== "closed") video.dec.close();
      video.ctl = video.dec = null;
      $("viewer")?.classList?.remove("busy");
      if (lastSource === "video") {
        if ($("srcBadge")) $("srcBadge").textContent = `${video.label || "头显画面"} · 视频（已停止）`;
        if ($("stamp")) $("stamp").hidden = true;
      }
      if ($("eyeSeg")?.style) $("eyeSeg").style.visibility = view === "headset" ? "visible" : "hidden";
    }

    function clearViewerState() {
      viewGen++;
      lastImg = null; lastShot = null;
      if ($("canvas")) $("canvas").hidden = true;
      if ($("viewerEmpty")) $("viewerEmpty").hidden = false;
      if ($("zoombar")) $("zoombar").hidden = true;
      ["stamp", "srcBadge", "asleep"].forEach(id => { if ($(id)) $(id).hidden = true; });
      if ($("saveBtn")) $("saveBtn").disabled = true;
      if ($("copyBtn")) $("copyBtn").disabled = true;
    }

    async function copyImage(blob) {
      if (win.frameApp?.writeImage) {
        if (!await win.frameApp.writeImage(new Uint8Array(await (await blob).arrayBuffer()))) throw new Error("应用拒绝了这张图片");
        return { message: "已复制图片" };
      }
      if (!nav.clipboard?.write || !win.ClipboardItem) throw new Error("此浏览器无法在这里复制图片");
      await nav.clipboard.write([new win.ClipboardItem({ "image/png": Promise.resolve(blob).then(pngBlob) })]);
      return { message: "已复制图片" };
    }

    async function pngBlob(blob) {
      if (blob.type === "image/png") return blob;
      const bmp = await win.createImageBitmap(blob);
      const c = doc.createElement("canvas");
      c.width = bmp.width; c.height = bmp.height;
      c.getContext("2d").drawImage(bmp, 0, 0);
      bmp.close();
      return new Promise((ok, bad) => c.toBlob(b => b ? ok(b) : bad(new Error("无法编码图片")), "image/png"));
    }

    function download(blob, name) {
      if (savesToDevice()) return act("保存图片", () => saveToDevice([{ blob, name }]));
      const a = doc.createElement("a");
      a.href = URLApi.createObjectURL(blob);
      a.download = name;
      a.click();
      setTimer(() => URLApi.revokeObjectURL(a.href), 1000);
    }

    const copyViewer = () => act("复制图片", () => copyImage(lastShot ? lastShot.blob
      : new Promise((ok, bad) => $("canvas").toBlob(b => b ? ok(b) : bad(new Error("无法编码图片")), "image/png"))));

    function copyText(text) {
      if (!nav.clipboard?.writeText) throw new Error("这个浏览器无法复制");
      return nav.clipboard.writeText(text);
    }

    // ---- Desktop panel picker ----
    function noPanelWhy() {
      if (desk.error) return "无法列出头显的面板： " + desk.error;
      return desk.why || "头显里没有打开的面板。先在头显里打开桌面或应用，然后重试。";
    }

    function deskPanel() {
      const want = desk.pick || desk.focus;
      return desk.panels.find(p => panelKey(p) === want) || (!desk.pick && !desk.focus && desk.panels[0]) || null;
    }

    async function loadPanels() {
      const request = ++desk.request;
      try {
        const before = panelKey(deskPanel());
        const r = await api("/api/panels");
        if (request !== desk.request) return;
        desk.panels = r.panels || []; desk.loaded = true; desk.error = "";
        desk.why = r.why || "";
        desk.focus = r.focus ? `${r.focus_display}/${r.focus}` : null;
        if (desk.pick && !desk.panels.some(p => panelKey(p) === desk.pick)) desk.pick = "";
        renderPanelPick();
        const now = panelKey(deskPanel());
        if (view === "flat" && live && now !== before) { toggleLive(false); toggleLive(true); }
        ctrlShow();
      } catch (e) {
        if (request !== desk.request || e.stale) return;
        if (!e.offline && e.message !== desk.error) log("无法列出头显的面板： " + e.message, "e");
        desk.error = e.message;
        ctrlShow();
      }
    }

    function watchPanels() {
      const watch = ++desk.watch;
      clearTimer(desk.timer);
      if (view !== "flat") return;
      loadPanels().finally(() => {
        if (view === "flat" && watch === desk.watch) {
          desk.timer = setTimer(watchPanels, doc && doc.hidden ? 10000 : 3000);
        }
      });
    }

    function renderPanelPick() {
      const sel = $("panelPick");
      if (!sel) return;
      sel.innerHTML = `<option value="">${desk.focus ? "使用中的面板" : "使用中的面板（暂无）"}</option>` +
        desk.panels.map(p => `<option value="${esc(panelKey(p))}">${esc(p.name || "未命名")}${p.focused ? " （使用中）" : ""}</option>`).join("");
      sel.value = desk.pick;
    }

    // ---- Steam screenshots & context menu ----
    function shotApp(appid) {
      if (appid === STEAMVR_APPID) return "SteamVR";
      const g = shared.state?.games?.find(x => x.appid === appid);
      return g ? g.name : `App ${appid}`;
    }

    async function shotBlob(id, thumb) {
      const r = await fetchFn(`/api/shots/image?id=${encodeURIComponent(id)}${thumb ? "&thumb=1" : ""}`,
        { headers: { "X-Frame-UI": getUiKey() } });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || `HTTP ${r.status}`);
      return r.blob();
    }

    function shotThumb(id) {
      const thumbs = shots.thumbs;
      if (!thumbs.has(id)) {
        const p = shotBlob(id, true).then(b => URLApi.createObjectURL(b));
        p.catch(() => { if (thumbs.get(id) === p) thumbs.delete(id); });
        thumbs.set(id, p);
      }
      return thumbs.get(id);
    }

    function loadShots(quiet) {
      if (shots.loading) {
        const again = () => loadShots();
        return quiet === true ? shots.loading : shots.loading.then(again, again);
      }
      const p = readShots(quiet === true).finally(() => { if (shots.loading === p) shots.loading = null; });
      return shots.loading = p;
    }

    function resetShots() {
      closeMenu();
      shots.gen++; shots.fill++; shots.loading = null; shots.list = []; shots.sig = null;
      for (const p of shots.thumbs.values()) p.then(u => URLApi.revokeObjectURL(u), () => {});
      shots.thumbs = new Map();
    }

    async function readShots(quiet) {
      const dirty = getTabDirty();
      if (dirty) dirty.shots = false;
      const gen = shots.gen;
      if (!quiet && $("shotsRefresh")) $("shotsRefresh").disabled = true;
      let got;
      try {
        got = await api("/api/shots");
      } catch (e) {
        if (gen === shots.gen) {
          if (dirty && (!quiet || shots.sig === null)) dirty.shots = true;
          if (!quiet) { shots.sig = null; if ($("shotGrid")) failed($("shotGrid"), e); }
        }
        return;
      } finally { if ($("shotsRefresh")) $("shotsRefresh").disabled = false; }
      if (gen !== shots.gen) return;
      ({ shots: shots.list, folder: shots.folder } = got);
      const sig = JSON.stringify(shots.list.map(s => [s.id, s.saved, shotApp(s.appid)]));
      if (sig !== shots.sig) { shots.sig = sig; drawShots(); }
      fillThumbs(quiet);
    }

    async function fillThumbs(quiet) {
      if (!doc) return;
      const run = ++shots.fill;
      if (!quiet) for (const img of doc.querySelectorAll("#shotGrid img[data-failed]")) delete img.dataset.failed;
      for (const img of doc.querySelectorAll("#shotGrid img[data-shot]:not([src])" + (quiet ? ":not([data-failed])" : ""))) {
        const s = shots.list[+img.dataset.shot];
        let url;
        try { url = await shotThumb(s.id); } catch { img.alt = "预览失败"; img.dataset.failed = 1; }
        if (run !== shots.fill) return;
        if (url) img.src = url;
      }
    }

    function drawShots() {
      const ids = new Set(shots.list.map(s => s.id));
      for (const [id, p] of shots.thumbs) {
        if (!ids.has(id)) { shots.thumbs.delete(id); p.then(u => URLApi.revokeObjectURL(u), () => {}); }
      }
      const unsaved = shots.list.filter(s => !s.saved).length;
      if ($("shotCount")) {
        $("shotCount").textContent = shots.list.length ? `${shots.list.length} 在 Frame 上` + (unsaved && !HOST.mobile ? ` · ${unsaved} 未保存到这台 ${HOST.computer}` : "") : "";
      }
      if ($("shotsSaveNew")) $("shotsSaveNew").disabled = HOST.mobile ? !shots.list.length : !unsaved;
      if ($("shotGrid")) {
        $("shotGrid").innerHTML = shots.list.length ? shots.list.map((s, i) => `<div class="shot-card" data-card="${i}">
            <img class="thumb" data-shot="${i}" alt="截图来自 ${esc(shotApp(s.appid))}" title="Open in the viewer (right-click for more)">
            <div class="row"><div class="grow">
                <div class="t">${esc(shotApp(s.appid))}</div>
                <div class="s" title="${esc(new Date(s.time * 1000).toLocaleString())}">${esc(shotTime(s.time))}</div></div>
              <button class="small" data-shot-copy="${i}" title="Copy the image to the clipboard">复制</button>
              ${s.saved && !HOST.mobile ? `<span class="tag">On ${HOST.computer}</span>` : `<button class="small" data-shot-save="${i}">保存</button>`}
            </div></div>`).join("")
          : `<div class="sub">Frame 上还没有截图。</div>`;
      }
    }

    async function openShot(s) {
      if (live) toggleLive(false);
      const gen = ++viewGen;
      $("viewer")?.classList.add("busy");
      let url = null;
      try {
        const blob = await shotBlob(s.id, false);
        url = URLApi.createObjectURL(blob);
        const img = new ImageCtor();
        await new Promise((ok, bad) => { img.onload = ok; img.onerror = () => bad(new Error("不是图片")); img.src = url; });
        if (gen !== viewGen) return;
        lastImg = img; lastSource = "shot"; lastShot = { blob, file: s.file };
        desk.shown = null;
        draw();
        if ($("srcBadge")) $("srcBadge").textContent = `截图 · ${shotApp(s.appid)}`;
        if ($("stamp")) { $("stamp").hidden = false; $("stamp").textContent = new Date(s.time * 1000).toLocaleString(); }
        if ($("saveBtn")) $("saveBtn").disabled = false;
        if ($("copyBtn")) $("copyBtn").disabled = false;
        if (loc) loc.hash = "view";
        if (hooks.showPage) hooks.showPage();
      } catch (e) {
        if (gen === viewGen) toast("无法打开截图： " + e.message, true);
      } finally {
        if (url) URLApi.revokeObjectURL(url);
        if (gen === viewGen) $("viewer")?.classList.remove("busy");
      }
    }

    async function saveShots(list, btn) {
      if (!list.length) return;
      if (HOST.mobile && savesToDevice()) {
        return act(`保存 ${list.length} screenshot${list.length === 1 ? "" : "s"}`,
          async () => saveToDevice(await Promise.all(list.map(async s => ({ blob: await shotBlob(s.id, false), name: s.file })))), btn);
      }
      const res = await act(`保存 ${list.length} screenshot${list.length === 1 ? "" : "s"}`,
        () => api("/api/shots/save", { ids: list.map(s => s.id) }), btn);
      if (res) loadShots();
    }

    const copyShot = (s, btn) => act("复制截图", () => copyImage(shotBlob(s.id, false)), btn);

    function closeMenu(back) {
      if (!doc || !doc.querySelector) return;
      const menu = doc.querySelector(".ctx-menu");
      if (!menu) return;
      menu.remove();
      if (back === true && menu.opener?.isConnected) menu.opener.focus();
    }

    function showMenu(e, items) {
      if (!doc) return;
      closeMenu();
      const menu = doc.createElement("div");
      menu.className = "ctx-menu";
      menu.setAttribute("role", "menu");
      menu.opener = doc.activeElement;
      for (const it of items) {
        if (!it) { menu.append(doc.createElement("hr")); continue; }
        const b = doc.createElement("button");
        b.textContent = it[0];
        b.setAttribute("role", "menuitem");
        b.onclick = () => { closeMenu(); it[1](); };
        menu.append(b);
      }
      (doc.fullscreenElement || doc.body).append(menu);
      const r = menu.getBoundingClientRect();
      menu.style.left = Math.max(4, Math.min(e.clientX, win.innerWidth - r.width - 4)) + "px";
      menu.style.top = Math.max(4, Math.min(e.clientY, win.innerHeight - r.height - 4)) + "px";
      menu.querySelector("button").focus();
    }

    function shouldPollShots() {
      return !(doc && doc.hidden) && !!shared.online && (getPage() === "capture" || !!(autoSync.s && autoSync.s.screenshots));
    }

    // ---- Auto-sync ----
    function renderAutoSync(s) {
      autoSync.s = s;
      if ($("syncShots")) $("syncShots").checked = s.screenshots;
      if ($("syncClips")) $("syncClips").checked = s.clips;
      if ($("syncResume")) $("syncResume").hidden = !(s.paused || s.error);
      const on = s.screenshots || s.clips, lines = [];
      if (s.paused) lines.push(s.paused);
      else if (s.error) lines.push(`上次问题： ${s.error}`);
      if (s.running || s.pending) lines.push("正在复制…");
      if (s.copied_time) lines.push(`上次复制于 ${s.copied} file${s.copied === 1 ? "" : "s"} on ${syncWhen(s.copied_time)}.`);
      if (on && s.checked) lines.push(`上次检查于 ${syncWhen(s.checked)}.`);
      if (on && s.waiting) lines.push(`${s.waiting} clip${s.waiting === 1 ? " is" : "都"} 仍在写入中，Steam 结束后会复制。`);
      for (const [key, kind, label] of [["screenshots", "shots", "screenshots"], ["clips", "clips", "Steam 片段"]]) {
        const since = s.sinceByKind?.[kind] ?? s.since;
        if (s[key] && since) lines.push(`正在复制新的 ${label} since ${syncWhen(since)}.`);
      }
      if ($("syncStatus")) $("syncStatus").textContent = lines.length ? lines.join(" ") : "已关闭。";
      for (const [id, key, what] of [["shotsSyncNote", "screenshots", "新截图"], ["clipsSyncNote", "clips", "新的 Steam 片段"]]) {
        if ($(id)) {
          $(id).hidden = !s[key] || !!HOST.mobile;
          $(id).innerHTML = s.paused ? `${esc(s.paused)} <a href="#autoSync">设置</a>`
            : `${what} 会自动复制到这台 ${esc(HOST.computer)} automatically${s.copied_time ? `；上次复制于 ${esc(syncWhen(s.copied_time))}` : ""}. <a href="#autoSync">更改</a>`;
        }
      }
      if (autoSync.copied !== null && s.copied_time !== autoSync.copied) {
        if (getPage() === "capture") { loadShots(true); if (!HOST.mobile) loadClips(); }
        else {
          const dirty = getTabDirty();
          if (dirty) { dirty.shots = true; dirty.clips = true; }
        }
      }
      autoSync.copied = s.copied_time;
    }

    async function loadAutoSync() {
      try { renderAutoSync(await api("/api/autosync")); } catch {}
    }

    async function setAutoSync(body, label) {
      try { renderAutoSync(await api("/api/autosync", body)); }
      catch (e) { toast(`${label} failed: ${e.message}`, true); loadAutoSync(); }
    }

    // ---- Recording & OBS relay ----
    function showRec(s) {
      const was = rec.state;
      rec.state = s.state;
      const busy = ["starting", "recording", "stopping", "saving"].includes(s.state);
      const b = $("recBtn");
      if (b) {
        b.textContent = s.state === "recording" ? "停止" : "录制";
        b.classList.toggle("on", s.state === "recording");
        b.disabled = busy && s.state !== "recording";
      }
      const line = $("recStatus");
      if (line) {
        line.textContent = s.state === "recording" ? `正在录制 ${clock(s.elapsed || 0)} (自动停止时间 ${clock(s.limit)})` +
          (s.audio ? "" : ". 没有声音：读不到 Frame 的音频，所以这段只有画面。")
          : s.state === "starting" ? "正在开始录制…"
          : s.state === "stopping" ? "正在停止录制…"
          : s.state === "saving" ? `正在把录制内容复制到这台 ${HOST.computer}…`
          : s.state === "saved" ? s.message
          : s.state === "failed" ? `录制失败： ${s.error}` : "";
        line.hidden = !line.textContent;
      }
      if (was !== s.state && was !== "idle" && s.state === "saved") { log(s.message, "ok"); toast(s.message); }
      if (was !== s.state && was !== "idle" && was !== "starting" && s.state === "failed") {
        const msg = line ? line.textContent : `录制失败： ${s.error}`;
        log(msg, "e"); toast(msg, true);
      }
      clearTimer(rec.timer);
      if (busy) rec.timer = setTimer(pollRec, 1000);
    }

    async function pollRec() {
      if (HOST.mobile) return;
      clearTimer(rec.timer);
      let s;
      try { s = await api("/api/record"); }
      catch { if (rec.state !== "idle") rec.timer = setTimer(pollRec, 3000); return; }
      showRec(s);
    }

    // ---- Steam clips ----
    async function loadClips() {
      if (HOST.mobile) return;
      const dirty = getTabDirty();
      if (dirty) dirty.clips = false;
      const gen = clipsState.gen;
      if ($("clipsRefresh")) $("clipsRefresh").disabled = true;
      let got;
      try { got = await api("/api/clips"); }
      catch (e) {
        if (gen === clipsState.gen) {
          if (dirty) dirty.clips = true;
          if ($("clipList")) failed($("clipList"), e);
        }
        return;
      } finally { if ($("clipsRefresh")) $("clipsRefresh").disabled = false; }
      if (gen !== clipsState.gen) return;
      clipsState.list = got.clips;
      drawClips();
    }

    function resetClips() {
      clipsState.gen++; clipsState.list = [];
      if ($("clipCount")) $("clipCount").textContent = "";
      if ($("clipList")) $("clipList").innerHTML = `<div class="sub">正在加载…</div>`;
    }

    function drawClips() {
      const list = clipsState.list;
      if ($("clipCount")) $("clipCount").textContent = list.length ? `${list.length} 在 Frame 上` : "";
      if ($("clipList")) {
        $("clipList").innerHTML = list.length ? list.map((c, i) => `<div class="item"><div class="grow">
            <div class="t">${esc(c.appid ? shotApp(c.appid) : "Steam 录制")} · ${c.kind === "clip" ? "片段" : "后台录制"}</div>
            <div class="s" title="${esc(new Date(c.time * 1000).toLocaleString())}">${esc([shotTime(c.time), c.duration ? clock(c.duration) : "",
              megabytes(c.size), c.gaps ? `${c.gaps} 段缺失` : ""].filter(Boolean).join(" · "))}</div></div>
            ${c.saved ? `<span class="tag">On ${HOST.computer}</span>` : ""}
            <button class="small" data-clip-export="${i}"${clipsState.exporting.has(c.id) ? " disabled" : ""}>${c.saved ? "再次导出" : "导出"}</button>
          </div>`).join("")
          : `<div class="sub">Frame 上没有 Steam 片段或后台录制。</div>`;
      }
    }

    async function exportClip(c, btn) {
      const label = `正在导出 ${c.file}`;
      clipsState.exporting.add(c.id); if (btn) btn.disabled = true;
      log(label + "…"); toast(label + "…");
      try {
        const { job } = await api("/api/clips/export", { id: c.id });
        for (let misses = 0; ;) {
          await new Promise(ok => setTimer(ok, 1500));
          let j;
          try { j = await api(`/api/job?id=${encodeURIComponent(job)}`); misses = 0; }
          catch (e) { if (++misses >= 20 || /no such job/.test(e.message)) throw e; continue; }
          if (!j.done) continue;
          if (j.error) throw new Error(j.error);
          log(j.message, "ok"); toast(j.message);
          break;
        }
      } catch (e) {
        log(`${label} failed: ${e.message}`, "e"); toast(`${label} failed: ${e.message}`, true);
      } finally { clipsState.exporting.delete(c.id); loadClips(); }
    }

    function bindEvents() {
      if ($("zoomIn")) $("zoomIn").onclick = () => setZoom(zoom * 1.5);
      if ($("zoomOut")) $("zoomOut").onclick = () => setZoom(zoom / 1.5);
      if ($("zoomFit")) $("zoomFit").onclick = () => setZoom(1);
      if ($("fullBtn")) {
        $("fullBtn").onclick = () => {
          if (doc?.fullscreenElement) return doc.exitFullscreen();
          if ($("viewer")?.requestFullscreen && !isTouch()) return $("viewer").requestFullscreen().catch(() => $("viewer").classList.toggle("immersive"));
          $("viewer")?.classList.toggle("immersive");
          setZoom(1);
        };
      }
      if (doc?.addEventListener) {
        doc.addEventListener("fullscreenchange", () => { setZoom(1); closeMenu(); });
        doc.addEventListener("keydown", e => {
          const menu = doc.querySelector?.(".ctx-menu");
          if (menu) {
            if (e.key === "Escape" || e.key === "Tab") { e.preventDefault(); return closeMenu(true); }
            if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
            e.preventDefault();
            const items = [...menu.querySelectorAll("button")];
            const at = items.indexOf(doc.activeElement), step = e.key === "ArrowDown" ? 1 : -1;
            items[at < 0 ? (step > 0 ? 0 : items.length - 1) : (at + step + items.length) % items.length].focus();
            return;
          }
          if (getPage() !== "capture" || /INPUT|TEXTAREA|SELECT/.test(doc.activeElement?.tagName || "") || e.metaKey || e.ctrlKey) return;
          if (isCtrlOn() && doc.activeElement === $("viewer")) return;
          if (e.key === "c") return $("ctrlBtn")?.click();
          if ($("canvas")?.hidden) return;
          if (e.key === "+" || e.key === "=") setZoom(zoom * 1.5);
          else if (e.key === "-") setZoom(zoom / 1.5);
          else if (e.key === "0") setZoom(1);
          else if (e.key === "f") $("fullBtn")?.click();
        });
        doc.addEventListener("pointerdown", e => { if (!e.target?.closest?.(".ctx-menu")) closeMenu(); }, true);
        doc.addEventListener("visibilitychange", () => { if (shouldPollShots()) loadShots(true); });
      }
      if ($("viewer")?.addEventListener) {
        $("viewer").addEventListener("wheel", e => {
          if ($("canvas")?.hidden || isCtrlOn()) return;
          e.preventDefault();
          const v = $("viewer").getBoundingClientRect();
          setZoom(zoom * Math.exp(-e.deltaY * 0.002), e.clientX - v.left, e.clientY - v.top);
        }, { passive: false });
      }
      if ($("canvas")?.addEventListener) {
        $("canvas").addEventListener("dblclick", e => {
          if (isCtrlOn()) return;
          const v = $("viewer").getBoundingClientRect();
          setZoom(zoom > 1 ? 1 : 2.5, e.clientX - v.left, e.clientY - v.top);
        });
        $("canvas").addEventListener("pointerdown", e => {
          if (zoom === 1 || isCtrlOn()) return;
          const start = { x: e.clientX - panX, y: e.clientY - panY };
          $("viewer").classList.add("panning");
          $("canvas").setPointerCapture(e.pointerId);
          const move = ev => { panX = ev.clientX - start.x; panY = ev.clientY - start.y; setZoom(zoom); };
          const up = () => { $("viewer").classList.remove("panning"); $("canvas").removeEventListener("pointermove", move); };
          $("canvas").addEventListener("pointermove", move);
          $("canvas").addEventListener("pointerup", up, { once: true });
        });
        $("canvas").oncontextmenu = e => {
          if (isCtrlOn() || $("saveBtn")?.disabled) return;
          e.preventDefault();
          showMenu(e, [["复制图片", copyViewer], ["保存图片", () => $("saveBtn").click()]]);
        };
      }
      if ($("shotBtn")) $("shotBtn").onclick = () => capture();
      if ($("liveBtn")) $("liveBtn").onclick = () => toggleLive(!live);
      if ($("saveBtn")) {
        $("saveBtn").onclick = () => lastShot ? download(lastShot.blob, lastShot.file) : $("canvas").toBlob(b => {
          if (!b) return toast("无法编码图片", true);
          download(b, `frame-${view}-${new Date().toISOString().replace(/[:.]/g, "-")}.png`);
        }, "image/png");
      }
      if ($("copyBtn")) $("copyBtn").onclick = copyViewer;
      if (doc?.querySelectorAll) {
        doc.querySelectorAll("[data-view]").forEach(b => b.onclick = () => setView(b.dataset.view));
        doc.querySelectorAll("[data-eye]").forEach(b => b.onclick = () => setEye(b.dataset.eye));
      }
      if ($("panelPick")) {
        $("panelPick").onchange = () => {
          desk.pick = $("panelPick").value;
          ctrlShow();
          if (live) { toggleLive(false); toggleLive(true); } else if (lastImg || lastSource) capture();
        };
      }
      if ($("shotGrid")) {
        $("shotGrid").onclick = e => {
          const img = e.target.closest("img[data-shot]");
          if (img) return openShot(shots.list[+img.dataset.shot]);
          const c = e.target.closest("[data-shot-copy]");
          if (c) return copyShot(shots.list[+c.dataset.shotCopy], c);
          const b = e.target.closest("[data-shot-save]");
          if (b) saveShots([shots.list[+b.dataset.shotSave]], b);
        };
        $("shotGrid").oncontextmenu = e => {
          const card = e.target.closest("[data-card]");
          if (!card) return;
          e.preventDefault();
          const s = shots.list[+card.dataset.card];
          const items = [
            ["在查看器中打开", () => openShot(s)],
            ["复制图片", () => copyShot(s)],
          ];
          if (!s.saved || HOST.mobile) items.push(null, [`保存到 ${HOST.computer}`, () => saveShots([s])]);
          else {
            const sep = shots.folder.includes("\\") ? "\\" : "/";
            items.push(null);
            items.push([`显示于 ${!HOST.fileManager || HOST.fileManager === "your file manager" ? "folder" : HOST.fileManager}`,
              () => act("打开截图", () => api("/api/open", { what: "shot", id: s.id }))]);
            items.push(["复制文件路径", () => act("复制文件路径", async () => {
              await copyText(shots.folder + sep + s.file);
              return { message: "已复制文件路径" };
            })]);
          }
          items.push(null, ["复制文件名", () => act("复制文件名", async () => {
            await copyText(s.file);
            return { message: "已复制 " + s.file };
          })]);
          showMenu(e, items);
        };
      }
      if (win?.addEventListener) {
        win.addEventListener("blur", closeMenu);
        win.addEventListener("scroll", closeMenu, true);
      }
      if ($("shotsRefresh")) $("shotsRefresh").onclick = () => loadShots();
      if ($("shotsSaveNew")) $("shotsSaveNew").onclick = e => saveShots(shots.list.filter(s => !s.saved), e.currentTarget);
      if ($("shotsFolder")) $("shotsFolder").onclick = e => act($("shotsFolder").textContent, () => api("/api/open", { what: "shots" }), e.currentTarget);
      if ($("syncShots")) $("syncShots").onchange = e => setAutoSync({ action: "settings", screenshots: e.target.checked }, "正在保存");
      if ($("syncClips")) $("syncClips").onchange = e => setAutoSync({ action: "settings", clips: e.target.checked }, "正在保存");
      if ($("syncNow")) $("syncNow").onclick = async e => { const r = await act("立即全部复制", () => api("/api/autosync", { action: "now" }), e.currentTarget); if (r) renderAutoSync(r); };
      if ($("syncResume")) $("syncResume").onclick = async e => { const r = await act("恢复复制", () => api("/api/autosync", { action: "resume" }), e.currentTarget); if (r) renderAutoSync(r); };
      if ($("recBtn")) {
        $("recBtn").onclick = async e => {
          const start = rec.state !== "recording";
          const res = await act(start ? "开始录制" : "停止录制",
            () => api("/api/record", { action: start ? "start" : "stop" }), e.currentTarget);
          if (res) showRec(res); else pollRec();
        };
      }
      if (win.frameApp?.obs && $("obsControl")) {
        const obs = win.frameApp.obs;
        const wrap = $("obsControl"), button = $("obsBtn"), status = $("obsStatus");
        let obsState = { state: "idle" };
        const port = $("obsPort"), input = $("obsUrl");
        port.oninput = () => { input.value = `udp://127.0.0.1:${port.value}`; };
        $("obsCopyUrl").onclick = e => act("复制 OBS URL", () => copyText(input.value), e.currentTarget);
        $("obsCopyFormat").onclick = e => act("复制 OBS 格式", () => copyText("mpegts"), e.currentTarget);
        const showObs = next => {
          if (!next) return;
          obsState = next;
          wrap.hidden = !next.supported;
          const active = next.state === "starting" || next.state === "running";
          button.textContent = active ? "停止 OBS 源" : "启动 OBS 源";
          button.disabled = next.state === "stopping";
          port.disabled = active || next.state === "stopping";
          if (port.disabled && next.port) { port.value = next.port; port.oninput(); }
          status.textContent = next.state === "starting" ? "正在连接 Frame 并等待画面…"
            : next.state === "running" ? `正在发送 ${next.alias} view and sound to udp://127.0.0.1:${next.port || 15099}`
            : next.state === "stopping" ? "正在停止 OBS 源…"
            : next.state === "failed" ? next.error : "";
        };
        obs.onState(showObs);
        obs.status().then(showObs).catch(() => {});
        button.onclick = async e => {
          const stopping = obsState.state === "starting" || obsState.state === "running";
          if (!stopping && !port.reportValidity()) return;
          const result = await act(stopping ? "停止 OBS 源" : "启动 OBS 源",
            () => stopping ? obs.stop() : obs.start(Number(port.value)), e.currentTarget);
          if (result) showObs(result);
        };
      }
      if ($("clipList")) {
        $("clipList").onclick = e => {
          const b = e.target.closest("[data-clip-export]");
          if (b) exportClip(clipsState.list[+b.dataset.clipExport], b);
        };
      }
      if ($("clipsRefresh")) $("clipsRefresh").onclick = () => loadClips();
      if ($("videosFolder")) $("videosFolder").onclick = e => act($("videosFolder").textContent, () => api("/api/open", { what: "videos" }), e.currentTarget);
      if (deps.startPolling !== false) {
        shotsPollInterval = setInt(() => { if (shouldPollShots()) loadShots(true); }, SHOTS_POLL_MS);
        autoSyncInterval = setInt(() => {
          const s = autoSync.s;
          if (!(doc && doc.hidden) && s && (s.screenshots || s.clips || s.pending || s.running)) loadAutoSync();
        }, 20000);
        if (shotsPollInterval && typeof shotsPollInterval.unref === "function") shotsPollInterval.unref();
        if (autoSyncInterval && typeof autoSyncInterval.unref === "function") autoSyncInterval.unref();
      }
    }

    function destroy() {
      clearTimer(liveTimer); liveTimer = null;
      clearTimer(desk.timer); desk.timer = null;
      clearTimer(rec.timer); rec.timer = null;
      clearInt(shotsPollInterval); shotsPollInterval = null;
      clearInt(autoSyncInterval); autoSyncInterval = null;
      stopVideo();
    }

    if (deps.bind !== false) bindEvents();

    return {
      HINTS, SOURCE_LABEL, STREAM_QUERY, STREAM_FPS, STEAMVR_APPID, SHOTS_POLL_MS,
      video, desk, shots, autoSync, rec, clipsState,
      get view() { return view; },
      set view(v) { view = v; },
      get eye() { return eye; },
      set eye(v) { eye = v; },
      get live() { return live; },
      set live(v) { live = !!v; },
      get viewGen() { return viewGen; },
      set viewGen(v) { viewGen = v; },
      bumpViewGen() { return ++viewGen; },
      get lastImg() { return lastImg; },
      set lastImg(v) { lastImg = v; },
      get lastSource() { return lastSource; },
      set lastSource(v) { lastSource = v; },
      get lastShot() { return lastShot; },
      set lastShot(v) { lastShot = v; },
      setView, setEye, setZoom, draw, isBlank, capture, liveLoop, toggleLive,
      startVideo, stopVideo, clearViewerState,
      copyViewer, copyImage, pngBlob, download, copyText, closeMenu, showMenu,
      panelKey, noPanelWhy, deskPanel, loadPanels, watchPanels, renderPanelPick,
      shotApp, shotBlob, shotThumb, loadShots, resetShots, readShots, fillThumbs, shotTime, drawShots, openShot, saveShots, copyShot, shouldPollShots,
      syncWhen, renderAutoSync, loadAutoSync, setAutoSync,
      clock, showRec, pollRec,
      loadClips, resetClips, megabytes, drawClips, exportClip,
      destroy,
    };
  }

  return {
    HINTS,
    SOURCE_LABEL,
    STREAM_QUERY,
    STREAM_FPS,
    STEAMVR_APPID,
    SHOTS_POLL_MS,
    startCode,
    nalTypes,
    panelKey,
    clock,
    megabytes,
    shotTime,
    syncWhen,
    isBlank,
    mount,
    create: mount,
  };
});
