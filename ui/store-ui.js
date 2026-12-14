/* Android / SideQuest / GitHub / F-Droid store, Steam owned & store catalog,
 * installed Android apps, Quest/Meta import, install queue, Flatpak ARM64 quick
 * installs, First-Day Essentials onboarding card, and Add/Install chooser. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.FrameStoreUI = factory();
})(typeof window === 'object' ? window : globalThis, function () {
  'use strict';

  const QUICK = [
    ["Remmina", "org.remmina.Remmina"],
    ["Moonlight", "com.moonlight_stream.Moonlight"],
    ["Firefox", "org.mozilla.firefox"],
    ["Chromium", "org.chromium.Chromium"],
    ["VLC", "org.videolan.VLC"],
    ["Vesktop", "dev.vencord.Vesktop"],
    ["Jellyfin", "org.jellyfin.JellyfinDesktop"],
    ["RetroArch", "org.libretro.RetroArch"],
    ["Flatseal", "com.github.tchx84.Flatseal"]
  ];

  const CDN = "https://cdn.cloudflare.steamstatic.com/steam/apps";
  const FLABEL = { 3: "Frame 已验证", 2: "可玩", 1: "不支持", 0: "Frame 未知" };
  const FCLASS = { 3: "v-works", 2: "v-maybe", 1: "v-no", 0: "f-0" };

  // Same live-verified ID allowlist as frame_store.SEARCH_TAGS; the server validates every request.
  const STEAM_TAGS = {"21978": "VR", "4182": "单人", "3859": "多人", "1752": "节奏", "1774": "射击", "19": "动作", "492": "独立", "1664": "解谜", "21": "冒险", "1773": "街机", "1685": "合作", "3843": "在线合作", "3841": "本地合作", "7368": "本地多人", "599": "模拟", "9": "策略", "122": "RPG", "597": "休闲", "699": "竞速", "701": "体育", "1667": "恐怖", "1663": "FPS", "1621": "音乐", "1625": "平台游戏", "1695": "开放世界", "3810": "沙盒", "1662": "生存", "1742": "剧情丰富", "3834": "探索", "1654": "放松", "1716": "Roguelike", "3959": "Roguelite", "3839": "第一人称", "1697": "第三人称", "3942": "科幻", "1684": "奇幻", "1775": "PvP", "6730": "PvE", "493": "抢先体验", "7481": "手柄"};
  const STEAM_TAG_LIMIT = 5;

  const FIRST_DAY_STORAGE_KEY = "frameControl.firstDayDismissed";
  const FIRST_DAY_ITEMS = [
    { id: "moonlight", kind: "flatpak", flatpak: "com.moonlight_stream.Moonlight", name: "Moonlight", desc: "把 PC 游戏串流到浮动面板" },
    { id: "vlc", kind: "flatpak", flatpak: "org.videolan.VLC", name: "VLC", desc: "播放本地视频和网络媒体" },
    { id: "firefox", kind: "flatpak", flatpak: "org.mozilla.firefox", name: "Firefox", desc: "Frame 上的桌面浏览器" },
    { id: "chromium", kind: "flatpak", flatpak: "org.chromium.Chromium", name: "Chromium", desc: "头显里的 Web 应用和 WebXR" },
    { id: "android-browse", kind: "nav", target: "browse", name: "Android 与 F-Droid 商店", desc: "浏览 VR、模拟器和面板 APK", cta: "浏览" },
    { id: "sideload", kind: "action", action: "install", name: "侧载 APK 或游戏", desc: "安装文件、SideQuest 备份或应用清单", cta: "添加并安装" },
  ];

  // The store's categories (ui/apk_sources/_categories.py): what a Frame is good for, not F-Droid's phone-centred list.
  const STORE_CATS = [
    ["", "首页", "适合你 Frame 的 Android 应用", "能在面板里用的 VR 游戏、模拟器、视频和阅读应用。免费，来自开源来源。", '<path d="M4 11.5 12 5l8 6.5V19a1 1 0 0 1-1 1h-4.5v-5h-5v5H5a1 1 0 0 1-1-1z"/>'],
    ["vr", "VR", "为头显打造", "填满整个房间而不是一块面板的 OpenXR 游戏与体验。", '<path d="M3.5 8.5A1.5 1.5 0 0 1 5 7h14a1.5 1.5 0 0 1 1.5 1.5v6A1.5 1.5 0 0 1 19 16h-3.5l-2-2.5h-3l-2 2.5H5a1.5 1.5 0 0 1-1.5-1.5z"/><circle cx="8" cy="11.5" r="1.5"/><circle cx="16" cy="11.5" r="1.5"/>'],
    ["games", "游戏", "在面板中游玩", "在大尺寸悬浮屏上玩得顺手的解谜、策略、卡牌和动作游戏。", '<path d="M7 9h10a4 4 0 0 1 3.9 4.9l-.6 2.6a2 2 0 0 1-3.4.9L14.5 15h-5l-2.4 2.4a2 2 0 0 1-3.4-.9l-.6-2.6A4 4 0 0 1 7 9z"/><path d="M8 11.5v3M6.5 13h3"/><circle cx="15.5" cy="12" r=".6" fill="currentColor"/><circle cx="17" cy="13.6" r=".6" fill="currentColor"/>'],
    ["emulators", "模拟器", "经典游戏，大屏体验", "RetroArch、Dolphin、PPSSPP 等模拟器。游戏自备。", '<rect x="4" y="5" width="16" height="11" rx="1.5"/><path d="M9 20h6M12 16v4"/><path d="M8 10.5h3M9.5 9v3"/><circle cx="15" cy="10.5" r=".8" fill="currentColor"/>'],
    ["watch", "影音", "你的私人影院", "视频播放器、流媒体客户端、音乐和播客。", '<rect x="3.5" y="5.5" width="17" height="11" rx="1.5"/><path d="m10.5 8.5 4 2.5-4 2.5z" fill="currentColor"/><path d="M8 20h8"/>'],
    ["read", "阅读与学习", "书籍、新闻等", "电子书与漫画阅读器、新闻、词典和学习应用。", '<path d="M12 7c-2-1.5-5-2-8-1.5v12c3-.5 6 0 8 1.5 2-1.5 5-2 8-1.5v-12c-3-.5-6 0-8 1.5zM12 7v12"/>'],
    ["create", "创作", "动手做点什么", "绘图、照片编辑、音乐和录音。", '<path d="m14.5 5.5 4 4L9 19H5v-4z"/><path d="m12.5 7.5 4 4"/>'],
    ["work", "办公", "把事情办完", "笔记、任务、文档、日历和计算器。", '<rect x="4" y="7" width="16" height="12" rx="1.5"/><path d="M9 7V5.5A1.5 1.5 0 0 1 10.5 4h3A1.5 1.5 0 0 1 15 5.5V7M4 12h16"/>'],
    ["web", "网页与聊天", "保持联系", "浏览器、邮件、即时通讯和社交应用。", '<circle cx="12" cy="12" r="8"/><path d="M4 12h16M12 4c2.5 2.5 2.5 13.5 0 16M12 4c-2.5 2.5-2.5 13.5 0 16"/>'],
    ["tools", "工具", "实用小工具", "文件管理器、密码、远程访问和开发者工具。", '<path d="M14.5 6.5a4 4 0 0 0-5.3 5.3L4.5 16.5l3 3 4.7-4.7a4 4 0 0 0 5.3-5.3l-2.4 2.4-2.6-.4-.4-2.6z"/>'],
  ];

  const GLYPH_VR = `<svg viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="2.4" aria-hidden="true"><rect x="5" y="15" width="38" height="20" rx="8"/><circle cx="17" cy="25" r="3.5"/><circle cx="31" cy="25" r="3.5"/></svg>`;
  const GLYPH_APP = `<svg viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="2.4" aria-hidden="true"><rect x="8" y="8" width="13" height="13" rx="3.5"/><rect x="27" y="8" width="13" height="13" rx="3.5"/><rect x="8" y="27" width="13" height="13" rx="3.5"/><rect x="27" y="27" width="13" height="13" rx="3.5"/></svg>`;
  const RUNS = {
    works: ["✓ 可在 Frame 上运行", "works"],
    ready: ["应该能安装", "ready"],
    unknown: ["尚未检查", "unknown"],
    blocked: ["可能无法运行", "blocked"],
    warning: ["报告无法运行", "warning"],
    issues: ["报告有问题", "issues"],
  };
  const META_VERDICT = {
    works: ["v-works", "能在 Frame 上运行"],
    maybe: ["v-maybe", "可用但有问题"],
    no: ["v-no", "无法运行"],
  };

  function defaultEsc(s) {
    return String(s ?? "").replace(/[&<>"']/g, c => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
  }

  function defaultGb(n) {
    return n >= 1e12 ? (n / 1e12).toFixed(2) + " TB" : n >= 1e9 ? (n / 1e9).toFixed(1) + " GB" : (n / 1e6).toFixed(0) + " MB";
  }

  function defaultDur(s) {
    const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
    return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : `${m}m`;
  }

  function regionalPriceText(value) {
    return String(value).replace(/\s+/g, " ").trim().replace(/([^\d\s.,-])(?=\d)/g, "$1 ");
  }

  function price(p, esc = defaultEsc) {
    if (!p || !Number.isFinite(p.final ?? p.initial) || (p.final ?? p.initial) < 0) return "价格不可用";
    const f = n => {
      try { return regionalPriceText(new Intl.NumberFormat("en", { style: "currency", currency: p.currency }).format(n / 100)); }
      catch { return `${(n / 100).toFixed(2)} ${p.currency || ""}`; }
    };
    const fin = p.final ?? p.initial ?? 0;
    const finalText = p.final_formatted || f(fin), originalText = p.initial_formatted || f(p.initial);
    return p.initial > fin ? `<s>${esc(regionalPriceText(originalText))}</s>${esc(regionalPriceText(finalText))}` : esc(regionalPriceText(finalText));
  }

  function steamArt(g, extra = "", esc = defaultEsc) {
    const src = g.image || `${CDN}/${g.id}/header.jpg`;
    return `<span class="steam-art ${extra}"><span aria-hidden="true">${esc(g.name)}</span><img loading="lazy" src="${esc(src)}" alt="" data-fallback="${CDN}/${g.id}/header.jpg" onerror="if(this.dataset.fallback){const next=this.dataset.fallback;delete this.dataset.fallback;if(this.src!==next){this.src=next;return;}}this.hidden=true"></span>`;
  }

  function steamType(g) {
    return ({ game: "游戏", dlc: "DLC", demo: "试玩版", music: "原声音轨", package: "包名", bundle: "捆绑包" })[g.type] || "Steam 内容";
  }

  function steamPrice(g, esc = defaultEsc) {
    if (g.free === true) return "免费游玩";
    const discount = g.price?.discount_percent ?? g.discount_percent;
    const badge = Number.isInteger(discount) && discount > 0 && discount <= 100 ? `<span class="steam-discount" aria-label="${discount}% off">−${discount}%</span>` : "";
    if (g.price && (g.price.final != null || g.price.initial != null)) return badge + price(g.price, esc);
    if (g.price_text) return badge + `${g.original_price_text ? `<s>${esc(regionalPriceText(g.original_price_text))}</s>` : ""}${esc(regionalPriceText(g.price_text))}`;
    return "价格不可用";
  }

  function steamMedia(g) {
    const movies = (g.movies || []).filter(m => m.sources?.some(s => /^https:\/\//.test(s.url)));
    return [...movies.map(m => ({ ...m, kind: "movie" })), ...(g.screenshots || []).filter(s => /^https:\/\//.test(s)).map((url, i) => ({ kind: "image", url, thumbnail: url, name: `截图 ${i + 1}` }))];
  }

  const storeCat = id => STORE_CATS.find(c => c[0] === (id || "")) || STORE_CATS[0];
  const catIcon = id => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true">${storeCat(id)[4]}</svg>`;
  const storeName = s => String(s || "").replace(/ \(demo\)$/i, "");
  const storeHue = name => [...String(name)].reduce((n, c) => (n * 31 + c.charCodeAt(0)) >>> 0, 7) % 360;
  const storeInitial = name => [...String(name || "?")][0].toUpperCase();
  const storeText = text => String(text || "").replace(/<[^>]*>/g, " ").replace(/&nbsp;/g, " ");
  const storeOpenSource = o => o.open_source === true || /^(MIT|Apache|[AL]?GPL|BSD|MPL|ISC|CC0|Unlicense)/i.test(o.license || "");
  const storeKind = o => o.vr ? "VR" : o.vr === false ? "平面屏应用" : "Android 应用";
  const storePickEligible = o => o.verdict?.tone !== "blocked" && o.compat_report?.verdict !== "no";

  function sourcePage(url) {
    try { const u = new URL(url); return ["https:", "http:"].includes(u.protocol) ? u.href : ""; }
    catch { return ""; }
  }

  function storeImage(path, alt, eager = false, esc = defaultEsc) {
    return /^\/source-image\/[\w-]+$/.test(path || "") ? `<img src="${esc(path)}" alt="${esc(alt)}" loading="${eager ? "eager" : "lazy"}" decoding="async">` : "";
  }

  function storeArt(o, cls = "", eager = false, path = null, alt = null, extra = "", esc = defaultEsc) {
    const art = o.artwork || {}, label = alt || `${o.name} artwork`, fallback = `<span class="art-glyph">${o.vr ? GLYPH_VR : GLYPH_APP}</span>`;
    const valid = u => /^\/source-image\/[\w-]+$/.test(u || "");
    if (!path && !valid(art.banner) && (art.screenshots || []).some(valid)) {
      const shots = art.screenshots.filter(valid).slice(0, 3);
      return `<span class="store-art shots ${cls}" style="--hue:${storeHue(o.name)}" role="img" aria-label="${esc(label)}">${fallback}${shots.map(u => storeImage(u, "", eager, esc)).join("")}${extra}</span>`;
    }
    if (!path && !valid(art.banner) && valid(art.icon)) {
      return `<span class="store-art icon-art ${cls}" style="--hue:${storeHue(o.name)}" role="img" aria-label="${esc(label)}">${fallback}<img class="art-backdrop" src="${esc(art.icon)}" alt="" loading="${eager ? "eager" : "lazy"}" decoding="async"><img class="art-mark" src="${esc(art.icon)}" alt="" loading="${eager ? "eager" : "lazy"}" decoding="async">${extra}</span>`;
    }
    const image = path || art.banner || art.screenshots?.[0];
    const under = !path && valid(art.icon)
      ? `<img class="art-wash" src="${esc(art.icon)}" alt="" loading="lazy" decoding="async"><img class="art-icon" src="${esc(art.icon)}" alt="" loading="lazy" decoding="async">`
      : fallback;
    return `<span class="store-art ${cls}${image ? "" : " no-image"}" style="--hue:${storeHue(o.name)}">${under}${storeImage(image, label, eager, esc)}${extra}</span>`;
  }

  function storeIcon(o, esc = defaultEsc) {
    return `<span class="store-icon" style="--hue:${storeHue(o.name)}" aria-hidden="true">${esc(storeInitial(o.name))}${storeImage(o.artwork?.icon, "", false, esc)}</span>`;
  }

  function sourceMark(s, esc = defaultEsc) {
    const name = storeName(s);
    return `<span class="offer-mark" style="--hue:${storeHue(name)}" aria-hidden="true">${esc(name === "SideQuest" ? "SQ" : name === "F-Droid" ? "Fd" : name.slice(0, 2))}</span>`;
  }

  function sourceDescription(s) {
    const kinds = {
      fdroid: "自由开源的 Android 应用",
      itch: "独立开发者制作的游戏",
      github: "开发者直接发布的版本",
      sidequest: "VR 游戏和应用。其条款不允许从这里搜索，请到它的网站浏览。",
    };
    return s.description || kinds[s.kind] || "来自此仓库的应用";
  }

  function sourceToken(s, esc = defaultEsc) {
    const t = s.token;
    if (!t) return "";
    const note = t.rejected ? "GitHub 拒绝了这个令牌，搜索将在没有它的情况下继续。请更换或清除。"
      : t.from === "env" ? "正在使用 FRAME_GITHUB_TOKEN 中的令牌。"
      : t.set ? "已保存一个令牌。"
      : "可选：令牌可提高 GitHub 每小时 60 次的请求上限。";
    return `<form class="source-token" data-token="${esc(s.id)}"><input name="token" type="password" autocomplete="off" spellcheck="false" aria-label="${esc(storeName(s.name))} access token" placeholder="${t.set ? "更换访问令牌" : "访问令牌"}"><button class="small">保存</button>${t.from === "saved" ? `<button type="button" class="small" data-clear-token="${esc(s.id)}">清除</button>` : ""}</form><small>${esc(note)}</small>`;
  }

  function storeRuns(o, esc = defaultEsc) {
    const [text, cls] = RUNS[o.verdict?.tone] || RUNS.unknown;
    const report = o.compat_report, extra = o.verdict?.tone === "blocked" && ["no", "maybe"].includes(report?.verdict);
    return `<span class="store-compat-badges"><span class="runs ${cls}" title="${esc(o.verdict?.label || "尚未在 Frame 上检测")}">${text}</span>${extra ? `<span class="runs warning">${report.verdict === "no" ? "报告无法运行" : "报告有问题"}</span>` : ""}</span>`;
  }

  function storeReportDetails(o, esc = defaultEsc) {
    const report = o.compat_report;
    return report ? `<div class="detail-verdict ${report.verdict === "works" ? "works" : "warning"}"><strong>已保存的兼容性报告</strong>${report.lines.map(line => `<p>${esc(line)}</p>`).join("")}<p>报告可能涉及其他版本或运行时。除非此版本存在兼容性阻碍，否则你仍可尝试安装。</p></div>` : "";
  }

  function detailBadges(o, esc = defaultEsc) {
    return `<span class="store-badge">${storeKind(o)}</span>${storeRuns(o, esc)}<span class="store-badge">免费</span>${storeOpenSource(o) ? '<span class="store-badge">开源</span>' : ""}`;
  }

  function storeEmpty(message, esc = defaultEsc) {
    return `<div class="store-empty"><svg viewBox="0 0 120 100" fill="none" aria-hidden="true"><rect x="18" y="25" width="60" height="55" rx="12" fill="currentColor" opacity=".08"/><rect x="29" y="18" width="60" height="55" rx="12" stroke="currentColor" opacity=".35"/><circle cx="61" cy="43" r="15" stroke="currentColor" stroke-width="3"/><path d="m72 55 17 18M17 12v10m-5-5h10m79-4v10m-5-5h10" stroke="currentColor" stroke-width="3" stroke-linecap="round"/></svg><h2>${message ? "无法加载应用" : "再往里看看。"}</h2><p>${message ? esc(message) : "这次没找到应用。换个名称、换个分类，或开启仅限手机的应用。"}</p><button class="action" id="storeReset">${message ? "重试" : "返回商店"}</button></div>`;
  }

  function questSize(bytes) {
    if (bytes == null) return "";
    if (bytes >= 1073741824) return `${(bytes / 1073741824).toFixed(1)} GB`;
    if (bytes >= 1048576) return `${Math.round(bytes / 1048576)} MB`;
    return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  }

  // Percent-decode what decodes; keep any byte sequence that isn't UTF-8 as typed.
  function decodeLenient(s) {
    return s.replace(/(?:%[0-9a-f]{2})+/gi, run => {
      const b = run.match(/%[0-9a-f]{2}/gi);
      let out = "", i = 0;
      while (i < b.length) {
        const v = parseInt(b[i].slice(1), 16);
        const n = v < 0x80 ? 1 : v >= 0xC2 && v < 0xE0 ? 2 : v >= 0xE0 && v < 0xF0 ? 3 : v >= 0xF0 && v < 0xF5 ? 4 : 0;
        if (n) { try { out += decodeURIComponent(b.slice(i, i + n).join("")); i += n; continue; } catch {} }
        out += b[i]; i++;
      }
      return out;
    });
  }

  // Moves a login typed into the address into the login fields.
  function moveLogin(form) {
    const el = form.elements;
    el.url.value = el.url.value.replace(/^[\u0000- ]+|[\u0000- ]+$/g, "").replace(/[\t\n\r]/g, "");
    let u;
    if (el.url.value.includes("@") && el.url.value.includes("\\")) return false;
    try { u = new URL(el.url.value); } catch { return !el.url.value.includes("@"); }
    if (!u.username && !u.password) return true;
    const user = decodeLenient(u.username), pass = decodeLenient(u.password);
    u.username = ""; u.password = ""; el.url.value = u.href;
    if (!el.username.value) el.username.value = user;
    if (!el.password.value) el.password.value = pass;
    el.username.closest("details").open = true;
    return true;
  }

  function installLinkRequest(raw) {
    const value = String(raw || "").trim();
    if (value.length > 4096) throw new Error("链接太长。请粘贴直链，或 Frame Control 安装链接。");
    let link;
    try { link = new URL(value); } catch { throw new Error("Paste a complete https:// download link or Frame Control install link."); }
    let kind = "url", target = value;
    if (link.protocol === "frame-control:") {
      const keys = [...new Set(link.searchParams.keys())];
      if (link.hostname !== "install" || !["", "/"].includes(link.pathname) || keys.length !== 1 || !["url", "manifest"].includes(keys[0]) || link.searchParams.getAll(keys[0]).length !== 1) {
        throw new Error("这个 Frame Control 安装链接无效。");
      }
      kind = keys[0]; target = link.searchParams.get(kind);
      try { link = new URL(target); } catch { throw new Error("安装链接需要完整的下载 URL。"); }
    }
    if (!target || target.length > 2048 || !["https:", "http:"].includes(link.protocol) || link.username || link.password) {
      throw new Error("请使用不带用户名和密码的公开下载 URL。");
    }
    return { kind, target };
  }

  function mount(deps = {}) {
    const doc = deps.document || (typeof document === "object" ? document : null);
    const win = deps.window || (typeof window === "object" ? window : globalThis);
    const loc = deps.location !== undefined ? deps.location : (win && win.location);
    const storage = deps.localStorage !== undefined ? deps.localStorage : (typeof localStorage !== "undefined" ? localStorage : null);
    const $ = deps.$ || (id => (doc ? doc.getElementById(id) : null));
    const esc = deps.esc || defaultEsc;
    const gb = deps.gb || defaultGb;
    const dur = deps.dur || defaultDur;
    const log = deps.log || (() => {});
    const toast = deps.toast || (() => {});
    const api = deps.api || (async () => ({}));
    const act = deps.act || (async (_label, fn) => fn());
    const failed = deps.failed || ((el, e) => { if (el && !e?.stale) el.innerHTML = `<div class="sub">${esc(e?.message || e)}</div>`; });
    const runJob = deps.runJob || (async (_label, _key, start) => start());
    const confirmFn = deps.confirm || (typeof confirm === "function" ? (msg => confirm(msg)) : (() => true));
    const scroller = deps.scroller || (() => ({ scrollTop: 0, scrollTo() {} }));
    const scrollToY = deps.scrollToY || (() => {});
    const setTimer = deps.setTimeout || setTimeout;
    const clearTimer = deps.clearTimeout || clearTimeout;
    const matchMediaFn = deps.matchMedia || (typeof matchMedia === "function" ? matchMedia : (() => ({ matches: false })));
    const consoleObj = deps.console || console;
    const installing = deps.installing || new Set();
    const queued = deps.queued || new Set();
    const shared = deps.shared || { state: null, stateRead: { valid: false }, online: null, devGen: 0 };
    const hooks = deps.hooks || {};

    const getTabDirty = () => (hooks.getTabDirty ? hooks.getTabDirty() : null);
    const getWorkspace = () => (hooks.getWorkspace ? hooks.getWorkspace() : { source: "all", scope: "installed", apps: "installed" });
    const renderHome = () => { if (hooks.renderHome) hooks.renderHome(); };
    const showPage = () => { if (hooks.showPage) hooks.showPage(); };
    const refresh = () => (hooks.refresh ? hooks.refresh() : Promise.resolve());
    const renderStatus = s => { if (hooks.render) hooks.render(s); };
    const selectLibrary = (...a) => { if (hooks.selectLibrary) hooks.selectLibrary(...a); };
    const selectApps = (...a) => { if (hooks.selectApps) hooks.selectApps(...a); };
    const selectDiscover = (...a) => { if (hooks.selectDiscover) hooks.selectDiscover(...a); };
    const openReport = (...a) => { if (hooks.openReport) hooks.openReport(...a); };
    const loadReports = () => { if (hooks.loadReports) hooks.loadReports(); };
    const setTelemetry = (...a) => (hooks.setTelemetry ? hooks.setTelemetry(...a) : Promise.resolve());
    const sendFiles = (...a) => { if (hooks.sendFiles) hooks.sendFiles(...a); };
    const getWi = () => (hooks.getWi ? hooks.getWi() : { queue: [] });
    const wiNext = () => { if (hooks.wiNext) hooks.wiNext(); };

    // ---- Install queue ----
    let queueTimer = null;
    async function loadQueue() {
      clearTimer(queueTimer);
      let jobs;
      try { ({ jobs } = await api("/api/queue")); } catch { jobs = null; }
      if (jobs) {
        if ($("installQueue")) $("installQueue").hidden = !jobs.length;
        if ($("queueCount")) $("queueCount").textContent = jobs.length ? `${jobs.length}` : "";
        if ($("queueList")) {
          $("queueList").innerHTML = jobs.map(j => `<div class="item"><div class="grow"><div class="t">${esc(j.label)}</div>
            <div class="s">${esc(j.queued ? j.stage || "排队中" : `${j.stage || "正在启动"}${j.percent != null ? ` · ${Math.round(j.percent)}%` : ""}`)}</div></div>
            ${j.queued ? `<button class="small" data-unqueue="${esc(j.job)}">移除</button>` : `<span class="tag">正在安装</span>`}</div>`).join("");
        }
      }
      if (!jobs || jobs.length) queueTimer = setTimer(loadQueue, 2000);
    }

    // ---- Flatpak install ----
    function installFlatpak(id) {
      if (installing.has(id)) return;
      const msg = $("fpMsg");
      if (msg) { msg.textContent = `正在检查并安装 ${id}…`; msg.className = "hint"; }
      toast(`正在安装 ${id}。可能需要几分钟…`);
      const done = runJob(
        `安装 ${id}`,
        id,
        () => api("/api/flatpak", { action: "install", id }),
        () => {},
        e => { if (msg) { msg.textContent = e.message; msg.className = "hint err"; } }
      ).then(res => {
        if (res && msg) { msg.textContent = res.message || `Installed ${id}`; msg.className = "hint"; }
        return refresh();
      });
      if (shared.state) renderStatus(shared.state);
      return done;
    }

    // ---- First-day essentials onboarding card ----
    let firstDayHidden = false;
    function firstDayDismissed() {
      if (firstDayHidden) return true;
      try { return storage?.getItem(FIRST_DAY_STORAGE_KEY) === "1"; } catch { return false; }
    }
    function dismissFirstDay() {
      firstDayHidden = true;
      try { storage?.setItem(FIRST_DAY_STORAGE_KEY, "1"); } catch {}
      renderFirstDay();
    }
    function renderFirstDay(sample = shared.state) {
      const card = $("firstDayCard");
      if (!card) return;
      const connected = shared.online !== false && !!(sample && shared.stateRead.valid);
      if (!connected || firstDayDismissed()) { card.hidden = true; return; }
      const have = new Set((sample.flatpaks || []).map(f => f.id));
      const flatpakItems = FIRST_DAY_ITEMS.filter(item => item.kind === "flatpak");
      const installedCount = flatpakItems.filter(item => have.has(item.flatpak)).length;
      const androidCount = Array.isArray(androidApps) ? androidApps.length : 0;
      const prog = $("firstDayProgress");
      if (prog) {
        prog.hidden = installedCount === 0;
        prog.textContent = `${installedCount} of ${flatpakItems.length} installed`;
      }
      const sub = $("firstDaySub");
      if (sub) {
        sub.textContent = installedCount === flatpakItems.length
          ? "入门 Linux 应用都已安装。随时可以浏览 Android 应用或侧载。"
          : `快速安装与工具，面向 ${sample.hostname || "你已连接的 Frame"}.`;
      }
      if ($("firstDayList")) {
        $("firstDayList").innerHTML = FIRST_DAY_ITEMS.map(item => {
          if (item.kind === "flatpak") {
            const done = have.has(item.flatpak);
            const busy = installing.has(item.flatpak);
            const control = done
              ? `<span class="essentials-badge done" aria-label="${esc(item.name)} installed">已安装 ✓</span>`
              : busy
                ? `<button type="button" class="small" disabled>正在安装…</button>`
                : `<button type="button" class="small action" data-quick="${esc(item.flatpak)}">安装</button>`;
            return `<div class="essentials-item${done ? " done" : ""}" data-firstday-item="${esc(item.id)}">
              <div class="grow"><div class="t">${esc(item.name)}</div><div class="s">${esc(item.desc)}</div></div>
              <div class="essentials-act">${control}</div>
            </div>`;
          }
          if (item.kind === "nav") {
            const hasAndroid = androidCount > 0;
            const badge = hasAndroid ? `<span class="essentials-badge done">${androidCount} on Frame</span>` : "";
            return `<div class="essentials-item${hasAndroid ? " done" : ""}" data-firstday-item="${esc(item.id)}">
              <div class="grow"><div class="t">${esc(item.name)}</div><div class="s">${esc(item.desc)}</div></div>
              <div class="essentials-act">${badge}<button type="button" class="small" data-firstday-nav="${esc(item.target)}">${esc(item.cta)}</button></div>
            </div>`;
          }
          return `<div class="essentials-item" data-firstday-item="${esc(item.id)}">
            <div class="grow"><div class="t">${esc(item.name)}</div><div class="s">${esc(item.desc)}</div></div>
            <div class="essentials-act"><button type="button" class="small" data-firstday-action="${esc(item.action)}">${esc(item.cta)}</button></div>
          </div>`;
        }).join("");
      }
      card.hidden = false;
    }

    // ---- Add / Install chooser ----
    function openInstallChooser() {
      if ($("installLinkError")) $("installLinkError").hidden = true;
      if ($("installChooser") && !$("installChooser").open) $("installChooser").showModal();
    }

    // ---- Steam games: owned & store ----
    const gm = {
      src: "owned", owned: null, byId: new Map(), country: null, dl: null, q: "", storeDraft: "",
      filters: { owned: new Set(["3", "2", "0", "1"]), store: new Set(["3", "2", "0", "1"]) },
      results: [], shown: 0, shownBySource: { owned: 0, store: 0 }, store: [], storeQ: null, poll: null, seq: 0,
      type: "all", sort: "relevance", vr: "all", price: "any", discount: false, tags: [], hidef2p: false,
      catalog: false, mediaIndex: 0, start: 0, total: null, pageSize: 50, hasMore: false, browseLoaded: false,
      loading: false, error: "", detail: null, detailSeq: 0,
    };
    let gmTimer = null;
    let steamHls = null, steamMediaSeq = 0, steamHlsLoad = null;

    async function loadOwned() {
      const dirty = getTabDirty();
      if (dirty) dirty.owned = false;
      const generation = shared.devGen;
      if ($("gmReload")) $("gmReload").disabled = true;
      try {
        const r = await api("/api/steam/owned");
        if (generation !== shared.devGen) return;
        gm.owned = r.games; gm.country = r.country || gm.country; gm.dl = r.download;
        gm.byId = new Map(gm.owned.map(g => [g.id, g]));
      } catch (e) {
        if (generation !== shared.devGen) return;
        if (dirty) dirty.owned = true;
        if (!gm.owned && $("gmGrid")) failed($("gmGrid"), e);
        if (!e.offline) log("Steam 库： " + e.message, "e");
        clearTimer(gm.poll);
        if (gm.dl) gm.poll = setTimer(loadOwned, 15000);
        return;
      } finally { if (generation === shared.devGen && $("gmReload")) $("gmReload").disabled = false; }
      const d = gm.dl, name = d && gm.byId.get(d.appid)?.name;
      if ($("gmDl")) {
        $("gmDl").textContent = d ? `${d.paused ? "已暂停" : "正在下载"} ${name || d.appid} · ${d.percent ?? 0}%` +
          (d.eta > 0 && !d.paused ? ` · ${dur(d.eta)} left` : "") : "";
      }
      clearTimer(gm.poll);
      if (d) gm.poll = setTimer(loadOwned, doc && doc.hidden ? 30000 : 5000);
      renderChips(); filterGames(true); renderHome();
      if ($("steamDetail")?.open && gm.detail && $("steamDetailActions")) {
        $("steamDetailActions").innerHTML = gameButtons(gm.detail.id, gm.detail.name, gm.detail.free === true, true);
      }
    }

    function renderChips() {
      const counts = {};
      (gm.src === "owned" ? gm.owned || [] : gm.store).forEach(g => counts[g.frame] = (counts[g.frame] || 0) + 1);
      if ($("gmChips")) {
        $("gmChips").innerHTML = [3, 2, 0, 1].map(k => `<button class="chip vchip ${FCLASS[k]}" data-f="${k}"
          aria-pressed="${gm.filters[gm.src].has(String(k))}">${FLABEL[k]} (${(counts[k] || 0).toLocaleString()})</button>`).join("");
      }
    }

    function renderSteamTagOptions() {
      if (!$("gmTagQ") || !$("gmTagOptions")) return;
      const q = $("gmTagQ").value.trim().toLowerCase();
      const matches = Object.entries(STEAM_TAGS).filter(([, name]) => name.toLowerCase().includes(q)).sort((a, b) => a[1].localeCompare(b[1]));
      $("gmTagOptions").innerHTML = matches.map(([id, name]) => `<label><input type="checkbox" data-steam-tag="${id}" ${gm.tags.includes(id) ? "checked" : ""} ${gm.tags.length >= STEAM_TAG_LIMIT && !gm.tags.includes(id) ? "disabled" : ""}> ${esc(name)}</label>`).join("") || '<span class="sub">没有匹配的标签。</span>';
    }

    function renderSteamFilters() {
      const active = [];
      if (gm.type !== "all") active.push(gm.type === "game" ? "游戏" : "DLC");
      if (gm.vr !== "all") active.push(gm.vr === "required" ? "仅 VR" : "支持 VR");
      if (gm.price !== "any") active.push(gm.price === "free" ? "免费" : `最高 ${gm.price} (${gm.country || "Steam 区域"})`);
      if (gm.discount) active.push("特惠");
      if (gm.hidef2p) active.push("隐藏免费游戏");
      if (gm.tags.length) active.push(`标签： ${gm.tags.map(id => STEAM_TAGS[id]).join(" + ")}`);
      if (gm.sort !== "relevance") active.push(`排序： ${({ name: "名称 A–Z", price: "价格：从低到高", reviews: "用户评测", released: "发行日期" })[gm.sort]}`);
      if ($("gmActiveFilters")) $("gmActiveFilters").hidden = gm.src !== "store" || !active.length;
      if ($("gmFilterSummary")) $("gmFilterSummary").textContent = active.length ? `目录筛选 · ${active.join(" · ")}` : "目录筛选 · 无";
      if ($("gmClearFilters")) $("gmClearFilters").hidden = !active.length;
      if ($("gmTagSummary")) $("gmTagSummary").textContent = gm.tags.length ? `标签 · ${gm.tags.length} selected` : "标签 · 任意";
      if ($("gmTagHint")) $("gmTagHint").textContent = `匹配所有已选标签 · ${gm.tags.length} of ${STEAM_TAG_LIMIT} selected`;
      for (const [id, value] of [["gmType", gm.type], ["gmVR", gm.vr], ["gmPrice", gm.price], ["gmSort", gm.sort]]) {
        if ($(id)) $(id).value = value;
      }
      if ($("gmDiscount")) $("gmDiscount").checked = gm.discount;
      if ($("gmHideF2P")) $("gmHideF2P").checked = gm.hidef2p;
      if (doc) {
        doc.querySelectorAll("[data-steam-tag]").forEach(input => {
          input.checked = gm.tags.includes(input.dataset.steamTag);
          input.disabled = gm.tags.length >= STEAM_TAG_LIMIT && !input.checked;
        });
      }
    }

    function steamOwnership(id) {
      const installed = shared.state?.games?.find(g => String(g.appid) === String(id));
      return gm.byId.get(id) || (installed && { ...installed, installed: true });
    }

    function gameButtons(id, name, free, detail = false) {
      const g = steamOwnership(id), d = gm.dl;
      const metadata = gm.detail && String(gm.detail.id) === String(id) ? gm.detail : gm.store.find(item => String(item.id) === String(id));
      const nativeVROnly = g?.vrOnly || metadata?.vrOnly || metadata?.categories?.includes("VR Only");
      const key = String(id).match(/^(sub|bundle)_(\d+)$/);
      const storeUrl = key ? `https://store.steampowered.com/${key[1]}/${key[2]}/` : `https://store.steampowered.com/app/${id}/`;
      const open = `<button class="small" data-gm="store" data-id="${id}" data-name="${esc(name)}" title="Open the Steam store page in the headset">在头显中打开商店</button>`;
      if (d && d.appid === id) return `<span class="tag">${d.paused ? "已暂停" : "正在下载"} ${d.percent ?? 0}%</span>`;
      if (g && g.installed) return (detail ? `<span class="tag">已安装</span>` : "") +
        `<button class="play small" data-launch="${id}" data-name="${esc(name)}">▶ 游玩</button>` +
        (detail && !nativeVROnly ? `<button class="small" data-mod="${id}" data-name="${esc(name)}" title="Flat-to-VR mod for Unreal Engine games">VR 模组</button>` : "");
      if (g) return `<button class="action small" data-gm="install" data-id="${id}" data-name="${esc(name)}">安装到 Frame</button>`;
      return `<a class="steam-primary" href="${storeUrl}" target="_blank" rel="noopener" title="在浏览器中打开 Steam，购买在那里完成">${free ? "在 Steam 获取" : "在 Steam 查看"} ↗</a>${detail && !key ? open : ""}`;
    }

    function moreGames(count = 48) {
      const next = gm.results.slice(gm.shown, gm.shown + count);
      if ($("gmGrid")) {
        $("gmGrid").insertAdjacentHTML("beforeend", next.map(g => {
          const own = gm.byId.get(g.id), d = gm.dl && gm.dl.appid === g.id ? gm.dl : null;
          if (gm.src === "store") return `<article class="cat-card game-card">
            <button class="steam-art-link" data-steam-detail="${g.id}" aria-label="详细信息： ${esc(g.name)}">${steamArt(g, "", esc)}</button><div class="steam-result-info"><button class="steam-title" data-steam-detail="${g.id}" aria-label="详细信息： ${esc(g.name)}">${esc(g.name)}</button>
            <div class="steam-result-meta"><span>${steamType(g)}</span>${g.release ? `<time>${esc(g.release)}</time>` : ""}${g.review_summary ? `<span class="steam-reviews" title="${esc(g.review_summary)}">${esc(g.review_summary.split("\n")[0])}</span>` : ""}<span class="${FCLASS[g.frame] ?? FCLASS[0]}" title="${g.frame ? "Valve 的 Steam Frame 兼容性评级" : "Frame 兼容性尚未确认"}">${FLABEL[g.frame] ?? FLABEL[0]}</span><span>${own ? (own.installed ? "已安装在 Frame" : "已在你的库中") : (gm.owned ? "不在你的库中" : "拥有情况未检查")}</span></div></div>
            <div class="steam-price price">${steamPrice(g, esc)}</div>
            ${d ? `<div class="bar"><i style="width:${d.percent ?? 0}%"></i></div>` : ""}
            <div class="row">${gameButtons(g.id, g.name, g.free === true)}</div></article>`;
          const sub = gm.src === "owned"
            ? [g.minutes ? `${(g.minutes / 60).toFixed(g.minutes < 600 ? 1 : 0)} 小时` : "从未游玩", g.vrOnly ? "仅 VR" : g.vr ? "VR" : "",
              g.installed && g.size ? gb(g.size) : ""].filter(Boolean).join(" · ")
            : `<span class="price">${own ? "已在你的库中" : price(g.price, esc)}</span>${g.metascore ? ` · Metacritic ${esc(g.metascore)}` : ""}`;
          return `<div class="cat-card game-card">
            ${steamArt(g, "", esc)}
            <div class="top"><div style="min-width:0"><div class="t">${esc(g.name)}</div><div class="s">${sub}</div></div>
              <span class="vbadge ${FCLASS[g.frame] ?? FCLASS[0]}">${FLABEL[g.frame] ?? FLABEL[0]}</span></div>
            ${d ? `<div class="bar"><i style="width:${d.percent ?? 0}%"></i></div>` : ""}
            <div class="row">${gameButtons(g.id, g.name, gm.src === "store" && !g.price)}</div>
          </div>`;
        }).join(""));
      }
      gm.shown += next.length;
      gm.shownBySource[gm.src] = gm.shown;
      if ($("gmMore")) $("gmMore").hidden = gm.shown >= gm.results.length;
    }

    function filterGames(keepScroll) {
      const y = scroller().scrollTop;
      const store = gm.src === "store";
      renderSteamFilters();
      if ($("gmGrid")) {
        $("gmGrid").classList.toggle("steam-results", store);
        $("gmGrid").setAttribute("aria-busy", String(store && !!gm.loading));
      }
      if ($("gmScope")) $("gmScope").textContent = "";
      if (gm.src === "owned") {
        if (!gm.owned) return;
        const terms = gm.q.toLowerCase().split(/\s+/).filter(Boolean);
        gm.results = gm.owned.filter(g => !g.installed && gm.filters.owned.has(String(g.frame)) && terms.every(t => g.name.toLowerCase().includes(t)));
        gm.results.sort((a, b) => (b.installed - a.installed) || (b.lastPlayed - a.lastPlayed) || a.sort.localeCompare(b.sort));
        if ($("gmCount")) $("gmCount").textContent = `${gm.results.length.toLocaleString()} of ${gm.owned.length.toLocaleString()} owned`;
      } else {
        gm.results = gm.store.filter(g => gm.filters.store.has(String(g.frame)) && (gm.catalog || gm.storeQ || gm.type === "all" || !gm.type || g.type === gm.type) &&
          (gm.catalog || gm.storeQ || !gm.vr || gm.vr === "all" || (g.categories || []).some(c => gm.vr === "required" ? c === "VR Only" : /VR Only|VR Supported/.test(c))));
        if (!gm.catalog && !gm.storeQ) {
          if (gm.sort === "name") gm.results.sort((a, b) => a.name.localeCompare(b.name));
          if (gm.sort === "price") gm.results.sort((a, b) => (a.free ? 0 : a.price?.final ?? Infinity) - (b.free ? 0 : b.price?.final ?? Infinity));
          if (gm.sort === "released") gm.results.sort((a, b) => (Date.parse(b.release) || 0) - (Date.parse(a.release) || 0));
          if (gm.sort === "reviews") {
            const positive = g => Number(g.review_summary?.match(/(\d+)%/)?.[1] ?? -1);
            gm.results.sort((a, b) => positive(b) - positive(a));
          }
        }
        const total = gm.total ?? gm.store.length, start = gm.start || 0;
        if ($("gmCount")) $("gmCount").textContent = (gm.catalog || gm.storeQ) ? `${total.toLocaleString()} results` : `${gm.store.length} 个推荐起点`;
        if ($("gmScope")) {
          $("gmScope").innerHTML = (gm.catalog || gm.storeQ)
            ? `${gm.store.length ? `${start + 1}–${start + gm.store.length}` : "0"} of ${total.toLocaleString()} 个 Steam 结果${gm.storeQ ? ` for “${esc(gm.storeQ)}”` : " 覆盖整个目录"}。所有商店筛选都在分页前生效。价格与上限按你的 Steam 区域（${esc(gm.country)}）。Frame 评级筛选只作用于本页（${gm.results.length} shown).${gm.storeQ && gm.discount ? " 当游戏名搜索与「特惠」同时使用时，Steam 可能返回宽松匹配，其中包含无关游戏。数量和排序由 Steam 提供；去掉「特惠」才能对比。" : ""}`
            : "浏览 VR · 一小部分推荐起点，不是排行也不是个性化推荐。其他游戏可在上方搜索。可用情况与价格来自 Steam。";
        }
      }
      if ($("gmPager")) $("gmPager").hidden = !store || !(gm.catalog || gm.storeQ);
      if ($("gmPrev")) $("gmPrev").disabled = gm.loading || !(gm.start > 0);
      if ($("gmNext")) $("gmNext").disabled = gm.loading || !gm.hasMore;
      if ($("gmPageLabel")) $("gmPageLabel").textContent = `页码 ${Math.floor((gm.start || 0) / (gm.pageSize || 50)) + 1} of ${Math.max(1, Math.ceil((gm.total || 0) / (gm.pageSize || 50)))}`;
      const n = Math.max(store && gm.pageSize ? gm.pageSize : 48, keepScroll ? gm.shown : 0);
      if ($("gmGrid")) $("gmGrid").innerHTML = "";
      gm.shown = 0; moreGames(n);
      if (!gm.results.length && $("gmGrid")) {
        $("gmGrid").innerHTML = `<div class="sub">${store
          ? "没有符合当前筛选的结果。试试在本页或下一页勾选更多兼容性评级，或换个类型或搜索。"
          : "没有符合的结果。试试在上方开启更多评级。"}</div>`;
      }
      if (store && gm.loading && $("gmCount")) $("gmCount").textContent = "正在搜索 Steam…";
      if (store && gm.loading && $("gmGrid")) $("gmGrid").innerHTML = '<div class="sub" role="status">正在加载 Steam 条目…</div>';
      if (store && gm.error && $("gmGrid")) $("gmGrid").innerHTML = `<div class="sub" role="alert">${esc(gm.error)} <button class="small" data-steam-retry>重试</button></div>`;
      if (keepScroll) scrollToY(y);
    }

    async function searchStore(start = 0, query = $("gmQ")?.value) {
      const seq = ++gm.seq;
      const q = String(query || "").trim().slice(0, 100);
      if (arguments.length < 2) gm.storeDraft = q;
      gm.catalog = !!(q || (gm.type && gm.type !== "all") || (gm.sort && gm.sort !== "relevance") || (gm.vr && gm.vr !== "all") || (gm.price && gm.price !== "any") || gm.discount || gm.hidef2p || gm.tags.length);
      gm.store = []; gm.storeQ = q || null; gm.start = start; gm.total = null; gm.hasMore = false; gm.loading = true; gm.error = "";
      if (gm.src === "store") { renderChips(); filterGames(); }
      try {
        if (!gm.country) await loadOwned();
        if (seq !== gm.seq) return;
        if (!gm.country) throw Error("无法读取你的 Steam 商店区域。请连接 Frame 后重试。");
        const path = gm.catalog ? `/api/steam/search?q=${encodeURIComponent(q)}&cc=${gm.country}&start=${start}&type=${gm.type}&sort=${gm.sort}&vr=${gm.vr || "all"}&price=${gm.price || "any"}&discount=${gm.discount ? "1" : "0"}&tags=${encodeURIComponent(gm.tags.join(","))}&hidef2p=${gm.hidef2p ? "1" : "0"}` : `/api/steam/browse?cc=${gm.country}`;
        const r = await api(path);
        if (seq !== gm.seq) return;
        gm.store = r.results; gm.total = r.total ?? r.results.length; gm.start = r.start ?? start; gm.pageSize = r.page_size || 50; gm.hasMore = !!r.has_more;
        if (!gm.catalog) gm.browseLoaded = true;
        gm.shownBySource.store = 0;
      } catch (e) {
        if (seq !== gm.seq) return;
        gm.error = e.message;
      } finally {
        if (seq === gm.seq) {
          gm.loading = false;
          if (gm.src === "store") { renderChips(); filterGames(); }
        }
      }
    }

    function setGameSource(src) {
      if ($("gmQ")) {
        if (gm.src === "owned") gm.q = $("gmQ").value;
        else gm.storeDraft = $("gmQ").value;
      }
      gm.shownBySource[gm.src] = gm.shown;
      gm.src = src;
      gm.shown = gm.shownBySource[src] || 0;
      if (doc?.querySelectorAll) doc.querySelectorAll("[data-src]").forEach(b => b.classList.toggle("on", b.dataset.src === src));
      if ($("gmQ")) {
        $("gmQ").placeholder = src === "owned" ? "筛选你的游戏…" : "搜索 Steam 商店…";
        $("gmQ").setAttribute("aria-label", src === "owned" ? "筛选已拥有的游戏" : "搜索 Steam 商店");
        $("gmQ").value = src === "owned" ? gm.q : gm.storeDraft;
      }
      if ($("gmSearchButton")) $("gmSearchButton").hidden = src !== "store";
      if ($("gmStoreControls")) $("gmStoreControls").hidden = src !== "store";
      if ($("gmRatingFilters")) $("gmRatingFilters").open = src !== "store";
      if ($("libraryStoreSearch")) $("libraryStoreSearch").hidden = src === "store";
      renderChips(); filterGames(true);
      if (src === "store" && !gm.browseLoaded && !gm.storeQ && !gm.loading) searchStore();
    }

    function stopSteamMedia() {
      ++steamMediaSeq;
      if (steamHls) { steamHls.destroy(); steamHls = null; }
      const video = $("steamTrailer");
      if (video?.pause) { video.pause(); video.removeAttribute("src"); video.load(); }
    }

    function loadSteamHls() {
      if (deps.loadSteamHls) return deps.loadSteamHls();
      if (win.Hls) return Promise.resolve(win.Hls);
      if (!steamHlsLoad) {
        steamHlsLoad = new Promise((resolve, reject) => {
          const script = doc.createElement("script"); script.src = "/steam-hls.js";
          script.onload = () => win.Hls ? resolve(win.Hls) : reject(Error("预告片播放器不可用"));
          script.onerror = () => { script.remove(); steamHlsLoad = null; reject(Error("预告片播放器加载失败")); };
          doc.head.append(script);
        });
      }
      return steamHlsLoad;
    }

    async function selectSteamMedia(index, focus = false) {
      const items = steamMedia(gm.detail || {});
      stopSteamMedia();
      if (!items.length) return;
      const seq = steamMediaSeq;
      gm.mediaIndex = (Number(index) + items.length) % items.length;
      const item = items[gm.mediaIndex];
      if ($("steamMediaLabel")) $("steamMediaLabel").textContent = `${gm.mediaIndex + 1} / ${items.length} · ${item.name}`;
      if (doc?.querySelectorAll) doc.querySelectorAll("[data-steam-media]").forEach(b => b.setAttribute("aria-pressed", String(Number(b.dataset.steamMedia) === gm.mediaIndex)));
      if ($("steamMediaError")) $("steamMediaError").textContent = "";
      if (item.kind === "image") {
        if ($("steamMediaStage")) $("steamMediaStage").innerHTML = `<img src="${esc(item.url)}" alt="${esc((gm.detail?.name || "") + " " + item.name)}">`;
      } else {
        const sources = item.sources.filter(s => /^https:\/\//.test(s.url));
        if ($("steamMediaStage")) $("steamMediaStage").innerHTML = `<video id="steamTrailer" controls playsinline preload="none" ${/^https:\/\//.test(item.thumbnail || "") ? `poster="${esc(item.thumbnail)}"` : ""} aria-label="${esc(item.name)}"></video>`;
        const video = $("steamTrailer");
        const unavailable = () => { if (seq === steamMediaSeq && $("steamMediaError")) $("steamMediaError").textContent = "此处无法播放预告片。请打开 Steam 页面观看。"; };
        video?.addEventListener?.("error", unavailable);
        try {
          const direct = sources.find(s => s.type !== "application/vnd.apple.mpegurl" && video?.canPlayType(s.type));
          const hls = sources.find(s => s.type === "application/vnd.apple.mpegurl");
          if (direct) video.src = direct.url;
          else if (hls && video?.canPlayType(hls.type)) video.src = hls.url;
          else if (hls) {
            const Hls = await loadSteamHls();
            if (seq !== steamMediaSeq) return;
            if (!Hls.isSupported()) return unavailable();
            const player = steamHls = new Hls({ maxBufferLength: 10, maxMaxBufferLength: 20, enableWorker: false });
            player.on(Hls.Events.ERROR, (_, data) => { if (data.fatal) unavailable(); });
            player.loadSource(hls.url); player.attachMedia(video);
          } else unavailable();
        } catch { unavailable(); }
      }
      if (focus && doc) {
        const selected = doc.querySelector(`[data-steam-media="${gm.mediaIndex}"]`);
        selected?.focus(); selected?.scrollIntoView({ block: "nearest", inline: "nearest" });
      }
    }

    function steamMediaViewer(g) {
      const items = steamMedia(g);
      if (!items.length) return `${steamArt(g, "steam-detail-art", esc)}<p class="sub">无法从 Steam 获取媒体内容。</p>`;
      return `<div class="steam-media-stage" id="steamMediaStage"></div>
        <div class="steam-media-controls"><button type="button" data-steam-media-step="-1" aria-label="Previous media">←</button><span id="steamMediaLabel" aria-live="polite"></span><button type="button" data-steam-media-step="1" aria-label="Next media">→</button></div>
        <div class="steam-detail-gallery" aria-label="Select trailer or screenshot">${items.map((m, i) => `<button type="button" data-steam-media="${i}" aria-label="显示 ${m.kind === "movie" ? "trailer: " : ""}${esc(m.name)}" aria-pressed="false">${/^https:\/\//.test(m.thumbnail || "") ? `<img loading="lazy" src="${esc(m.thumbnail)}" alt="">` : ""}${m.kind === "movie" ? '<span class="steam-trailer-badge" aria-hidden="true">▶</span>' : ""}</button>`).join("")}</div><p class="sub" id="steamMediaError" role="status"></p><a href="https://store.steampowered.com/app/${g.id}/" target="_blank" rel="noopener">Steam 上的媒体 ↗</a>`;
    }

    function renderSteamDetail(g, note = "") {
      stopSteamMedia();
      const own = steamOwnership(g.id), base = g.base_game;
      const vr = (g.categories || []).filter(c => /VR|Controller/.test(c)).join(" · ");
      const vrRequirement = (g.requirements?.minimum || "").split("\n").find(line => /^VR Support:/i.test(line));
      const reviewText = (g.review_summaries || []).length
        ? g.review_summaries.map(r => `${r.label} ${r.rating} · ${r.description}`).join("\n")
        : g.review_summary || "无法从 Steam 获取用户评测。";
      if ($("steamDetailBody")) {
        $("steamDetailBody").innerHTML = `<h1 id="steamDetailTitle">${esc(g.name)}</h1>
          <div class="steam-detail-top"><div>${steamMediaViewer(g)}</div>
          <div><div class="steam-result-meta"><span>${steamType(g)}</span><span class="${FCLASS[g.frame] ?? FCLASS[0]}" title="${g.frame ? "Valve 的 Steam Frame 兼容性评级" : "Frame 兼容性尚未确认"}">${FLABEL[g.frame] ?? FLABEL[0]}</span><span>${own ? (own.installed ? "已安装在 Frame" : "已在你的库中") : (gm.owned ? "不在你的库中" : "拥有情况未检查")}</span></div>
          <p class="price">${steamPrice(g, esc)}</p>${vr || vrRequirement ? `<p>${esc([vr, vrRequirement].filter(Boolean).join(" · "))}</p>` : ""}<p class="steam-reviews">${esc(reviewText)}</p>
          <p>${esc(storeText(g.description || "Steam 上没有简介。打开它的 Steam 页面了解更多。"))}</p>
          ${base ? `<p>DLC requires the base game${base.name ? `: ${esc(base.name)}` : ""}. Check Steam for requirements.</p>` : g.type === "dlc" ? "<p>这是附加内容。请在 Steam 查看所需的基础游戏。</p>" : ""}
          <p class="sub">${g.frame === 0 || g.frame == null ? "Frame 兼容性尚未确认。未知不代表支持。" : "兼容性取自 Valve 的 Steam Frame 评级。"}</p>
          <div class="row" id="steamDetailActions">${gameButtons(g.id, g.name, g.free === true, true)}</div><p role="status">${esc(note)}</p></div></div>
          ${g.tags?.length ? `<p class="sub">Steam 上的热门用户标签</p><div class="steam-tags">${g.tags.map(t => `<span class="store-badge">${esc(t)}</span>`).join("")}</div>` : '<p class="sub">无法从 Steam 获取用户标签。</p>'}
          <details class="steam-about"><summary>关于这款游戏</summary><p>${esc(g.about || "无法从 Steam 获取完整简介。打开它的 Steam 页面了解更多。")}</p></details>
          <dl><dt>DLC</dt><dd>${Number.isInteger(g.dlc_count) ? `${g.dlc_count} 个可下载内容，由 Steam 列出` : "无法从 Steam 获取数量"}</dd><dt>VR / 特性</dt><dd>${esc(g.categories?.join(" · ") || "Steam 未提供")}</dd><dt>开发商</dt><dd>${esc(g.developers?.join(", ") || "不可用")}</dd><dt>发行商</dt><dd>${esc(g.publishers?.join(", ") || "不可用")}</dd><dt>发行日期</dt><dd>${esc(g.release || "不可用")}</dd><dt>类型</dt><dd>${esc(g.genres?.join(", ") || "不可用")}</dd>${g.metascore ? `<dt>Metacritic</dt><dd>${esc(g.metascore)}</dd>` : ""}</dl>
          <details><summary>来自 Steam 的 PC / VR 系统需求</summary><div class="steam-requirements">${esc(g.requirements?.minimum || "无法从 Steam 获取最低系统需求。")}</div>${g.requirements?.recommended ? `<div class="steam-requirements">${esc(g.requirements.recommended)}</div>` : ""}<p class="sub">PC 配置需求针对 Steam 版本；头显兼容性请看单独的 Frame 评级。</p></details>
          <p class="sub">购买在浏览器或头显中的 Steam 上完成。安装会用 Steam 的默认选项把已拥有的游戏下载到 Frame；授权提示请在头显里确认。购买后请使用刷新库。</p>`;
      }
      selectSteamMedia(gm.mediaIndex || 0);
    }

    async function openSteamDetail(id) {
      const installed = shared.state?.games?.find(g => String(g.appid) === String(id));
      const g = gm.store.find(item => String(item.id) === String(id)) || gm.byId.get(+id) || (installed && { ...installed, id: Number(id), type: "unknown" });
      if (!g) return;
      const seq = ++gm.detailSeq;
      gm.detail = g; gm.mediaIndex = 0;
      renderSteamDetail(g, typeof g.id === "number" ? "正在加载当前 Steam 详情…" : "打开 Steam 查看完整包详情。");
      if ($("steamDetail") && !$("steamDetail").open) $("steamDetail").showModal();
      if (typeof g.id !== "number") return;
      try {
        if (!gm.country) await loadOwned();
        if (seq !== gm.detailSeq || !$("steamDetail")?.open) return;
        if (!gm.country) throw Error("无法读取你的 Steam 商店区域");
        const r = await api(`/api/steam/details?appid=${id}&cc=${gm.country}`);
        if (seq !== gm.detailSeq || !$("steamDetail")?.open) return;
        gm.detail = { ...g, ...r.game };
        renderSteamDetail(gm.detail);
      } catch (e) {
        if (seq === gm.detailSeq && $("steamDetail")?.open) renderSteamDetail(g, `刷新详情失败： ${e.message}。你仍可打开 Steam。`);
      }
    }

    // ---- Discover apps (Android / SideQuest / GitHub / F-Droid store) ----
    const sourceState = { vr: null, installable: false, source: "", category: "", phone: false, apps: [], sources: [], request: 0, detail: null, detailRequest: 0, jobs: new Map(), retry: null };
    let storeSearchTimer = null;

    async function loadSources() {
      try {
        const { sources } = await api("/api/sources"); sourceState.sources = sources;
        if ($("sourceFilter")) {
          $("sourceFilter").innerHTML = `<option value="">全部来源</option>` + sources.filter(s => s.enabled && !s.page_only).map(s => `<option value="${esc(s.id)}">${esc(storeName(s.name))}</option>`).join("");
          $("sourceFilter").value = sourceState.source;
        }
        if ($("sourcesList")) {
          $("sourcesList").innerHTML = sources.map(s => `<div class="source-setting">${sourceMark(s.name, esc)}<div class="grow"><strong>${esc(storeName(s.name))}</strong><p>${esc(sourceDescription(s))}</p><small>${esc(({ official: "官方商店", community: "社区", user: "你添加的" })[s.trust] || "社区")}${s.login ? " · 需要登录" : ""}</small>${sourceToken(s, esc)}${s.builtin === false ? `<button class="small" data-remove="${esc(s.id)}" aria-label="移除 ${esc(s.name)}">移除</button>` : ""}</div>${s.page_only ? `<a class="source-web" href="${esc(sourcePage(s.url))}" target="_blank" rel="noopener" title="Its apps can't be searched from here">网站 ↗</a>` : `<input class="source-toggle" role="switch" type="checkbox" aria-label="Enable ${esc(storeName(s.name))}" data-enable="${esc(s.id)}" ${s.enabled ? "checked" : ""}>`}</div>`).join("") || `<p class="store-notice">你的来源可用后会显示在这里。</p>`;
        }
      } catch (e) { if ($("sourceError")) $("sourceError").textContent = e.message; }
    }

    function storeCard(app) {
      const i = sourceState.apps.indexOf(app), o = app.offers[0], c = app.category || o.category;
      return `<button class="store-card" data-app="${i}" aria-label="${esc(app.name)}: ${esc(o.verdict?.label || "尚未在 Frame 上检测")}">${storeArt(o, "", false, null, null, o.vr ? '<span class="store-vr">VR</span>' : "", esc)}<span class="store-card-content"><span class="store-card-title">${storeIcon(o, esc)}<strong>${esc(app.name)}</strong></span><span class="store-summary">${esc(storeText(app.summary) || "来自 " + storeName(o.source_name))}</span><span class="store-card-foot"><span class="store-cat">${esc(o.phone_only ? "手机应用" : c ? storeCat(c)[1] : storeKind(o))}</span>${storeRuns(o, esc)}</span></span></button>`;
    }

    function storeRow(title, subtitle, apps, category) {
      return apps.length ? `<section class="store-row"><div class="store-row-head"><h2>${esc(title)}</h2><p>${esc(subtitle)}</p>${category !== undefined ? `<button class="see-all" data-cat="${esc(category)}">查看全部 ›</button>` : ""}</div><div class="store-shelf">${apps.slice(0, 12).map(storeCard).join("")}</div></section>` : "";
    }

    function renderCats() {
      if ($("storeCats")) {
        if (!$("storeCats").children.length) {
          $("storeCats").innerHTML = STORE_CATS.map(([id, label]) => `<button data-cat="${id}" aria-pressed="false">${catIcon(id)}<span>${esc(label)}</span></button>`).join("");
        }
        $("storeCats").querySelectorAll("[data-cat]").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.cat === sourceState.category)));
      }
      const [, label, eyebrow, blurb] = storeCat(sourceState.category);
      if ($("storeHeading")) {
        $("storeHeading").hidden = !sourceState.category;
        $("storeHeading").innerHTML = `<div class="store-eyebrow">${esc(sourceState.category ? eyebrow : "适合你 Frame 的 Android 应用")}</div><h1>${esc(sourceState.category ? label : "应用 & VR")}</h1><p>${esc(blurb)}</p>${sourceState.category === "emulators" ? '<p><a href="https://github.com/saphid/frame-control/blob/main/docs/emulators.md" target="_blank" rel="noopener noreferrer">设置模拟器和自己的游戏 →</a></p>' : ""}`;
      }
    }

    function renderStore() {
      const apps = sourceState.apps, q = ($("sourceQ")?.value || "").trim();
      const browsing = !q && !sourceState.category && !sourceState.installable && !sourceState.source;
      renderCats();
      if ($("searchCount")) $("searchCount").textContent = browsing ? "" : `${apps.length} ${apps.length === 1 ? "app" : "apps"}${q ? ` for “${q}”` : ""}${sourceState.category ? ` in ${storeCat(sourceState.category)[1]}` : ""}`;
      if (!$("searchGrid")) return;
      if (!apps.length) { $("searchGrid").innerHTML = storeEmpty(null, esc); return; }
      if (!browsing) { $("searchGrid").innerHTML = `<div class="store-grid">${apps.map(storeCard).join("")}</div>`; return; }
      const ok = apps.filter(a => storePickEligible(a.offers[0])), shown = new Set();
      const day = Math.floor(Date.now() / 864e5), heroes = ok.filter(a => a.offers[0].vr && a.offers[0].artwork?.banner);
      const featured = heroes[day % (heroes.length || 1)] || ok.find(a => a.offers[0].artwork?.banner) || ok[0];
      if (!featured) { $("searchGrid").innerHTML = storeEmpty(null, esc); return; }
      const o = featured.offers[0];
      shown.add(featured);
      const take = list => { const out = list.filter(a => !shown.has(a)).slice(0, 12); out.forEach(a => shown.add(a)); return out; };
      const rows = STORE_CATS.slice(1).map(([id, label, eyebrow]) => storeRow(label, eyebrow, take(ok.filter(a => a.category === id)), id)).join("");
      const recent = take([...ok].filter(a => a.offers[0].updated && a.offers[0].artwork?.icon).sort((a, b) => String(b.offers[0].updated).localeCompare(String(a.offers[0].updated))));
      const canInstall = o.downloadable && o.verdict?.tone !== "blocked";
      $("searchGrid").innerHTML = `<div class="store-hero" data-app="${apps.indexOf(featured)}">${storeArt(o, "", true, null, null, "", esc)}<div class="hero-copy"><span class="hero-meta">${o.vr ? '<span class="store-vr">VR</span>' : ""}<span class="store-eyebrow">精选</span></span><strong>${esc(featured.name)}</strong><span class="hero-sum">${esc(storeText(featured.summary))}</span><span class="hero-runs">${storeRuns(o, esc)}</span><span class="hero-actions">${canInstall ? `<button class="action" data-hero-install="${apps.indexOf(featured)}">安装到 Frame</button>` : ""}<button class="hero-details" data-app="${apps.indexOf(featured)}">详情</button></span></div></div>` + rows + storeRow("最近更新", "创作者的最新作品", recent);
    }

    function storeChips() {
      renderCats();
      if ($("storeFits")) $("storeFits").checked = sourceState.installable;
      if ($("storePhone")) $("storePhone").checked = sourceState.phone;
    }

    function storeCategory(id) {
      sourceState.category = id || "";
      if ($("sourceQ")) $("sourceQ").value = "";
      storeChips();
      searchSources();
      $("android")?.scrollIntoView?.({ block: "start", behavior: "smooth" });
    }

    async function searchSources(quiet) {
      const request = ++sourceState.request;
      if ($("searchGrid")) {
        $("searchGrid").setAttribute("aria-busy", "true");
        if (!quiet) $("searchGrid").innerHTML = `<div class="store-grid" role="status" aria-label="Finding apps">${Array.from({ length: 8 }, () => '<div class="store-skeleton" aria-hidden="true"></div>').join("")}</div>`;
      }
      const params = new URLSearchParams({ q: $("sourceQ")?.value || "", source: sourceState.source, installable: String(sourceState.installable), category: sourceState.category, phone: String(sourceState.phone) });
      if (sourceState.vr !== null) params.set("vr", String(sourceState.vr));
      try {
        const result = await api("/api/search?" + params);
        if (request !== sourceState.request) return;
        sourceState.apps = result.apps;
        const unavailable = result.sources.filter(s => s.status === "error" || s.status === "timed out").map(s => storeName(s.name));
        const loading = result.sources.filter(s => s.status === "loading").map(s => storeName(s.name));
        const notes = [];
        if (loading.length) notes.push(`仍在获取 ${loading.join(" and ")}；稍后会出现更多结果。`);
        if (unavailable.length) notes.push(`${unavailable.join(" and ")} ${unavailable.length === 1 ? "isn't" : "aren't"} 目前无法响应。你仍可以浏览其他来源。`);
        result.sources.filter(s => s.status === "limited").forEach(s => notes.push(`${s.error}.`));
        const stale = result.sources.filter(s => s.stale).map(s => storeName(s.name));
        if (stale.length) notes.push(`正在显示已保存的列表，来源 ${stale.join(" and ")} while ${stale.length === 1 ? "它正在刷新" : "它们正在刷新"}.`);
        if ($("sourceStatus")) { $("sourceStatus").textContent = notes.join(" "); $("sourceStatus").hidden = !notes.length; }
        clearTimer(sourceState.retry);
        if (loading.length) sourceState.retry = setTimer(() => { if (request === sourceState.request) searchSources(true); }, 6000);
        renderStore(); await loadSources();
      } catch (e) {
        if (request === sourceState.request) {
          if ($("searchGrid")) $("searchGrid").innerHTML = '<div class="lib-empty"><h2>应用货架不可用</h2><p>已安装的应用仍在「应用」中。</p><button data-retry-sources>重试货架</button></div>';
          if ($("sourceStatus")) { $("sourceStatus").hidden = false; $("sourceStatus").textContent = e.message; }
        }
      } finally { if (request === sourceState.request) $("searchGrid")?.setAttribute("aria-busy", "false"); }
    }

    function currentOffer() {
      return sourceState.detail?.app.offers[sourceState.detail.choice];
    }

    function renderAppDetailBody() {
      const restoreOfferFocus = doc?.activeElement?.name === "storeOffer";
      const d = sourceState.detail; if (!d) return;
      const o = currentOffer(), images = o.artwork?.screenshots || [], pageUrl = sourcePage(o.page);
      if ($("detailBody")) {
        $("detailBody").innerHTML = storeArt(o, "detail-banner", true, null, null, "", esc) + `<div class="detail-content"><div class="detail-heading">${storeIcon(o, esc)}<div><h1 id="detailTitle">${esc(o.name)}</h1><p>${esc(o.developer || o.author || "来自 " + storeName(o.source_name))}</p></div></div><div class="store-badges">${detailBadges(o, esc)}</div><div class="detail-layout"><div><div class="detail-gallery" id="detailGallery" aria-label="App screenshots" tabindex="0">${images.map((p, i) => storeArt(o, "", false, p, `${o.name} screenshot ${i + 1}`, "", esc)).join("")}</div>${images.length ? `<div class="gallery-controls"><span>${images.length} screenshots · scroll to explore</span><div><button data-gallery="-1" aria-label="Previous screenshot">←</button> <button data-gallery="1" aria-label="Next screenshot">→</button></div></div>` : ""}<h2>关于此应用</h2><div class="detail-description">${esc(storeText(o.description || o.summary || "在开发者页面上了解此应用。"))}</div>${pageUrl ? `<p><a href="${esc(pageUrl)}" target="_blank" rel="noopener noreferrer">开发者页面 ↗</a></p>` : ""}<details class="detail-technical"><summary>技术详情</summary><dl><dt>包名</dt><dd>${esc(o.package || "Unknown")}</dd><dt>版本</dt><dd>${esc(o.version || "Unknown")} (${esc(o.version_code ?? "unknown")})</dd><dt>Android API</dt><dd>${esc(o.min_sdk ?? "Unknown")}</dd><dt>架构</dt><dd>${esc(o.abis?.join(", ") || "未知 / 无原生代码")}</dd><dt>更新时间</dt><dd>${esc(o.updated || "Unknown")}</dd><dt>兼容性</dt><dd>${(o.fit?.reasons || []).map(esc).join(" · ") || "无已知安装阻碍"}</dd></dl></details></div><aside class="detail-buy"><div class="detail-price">免费</div><p class="detail-small">无需购买。</p><p class="detail-verdict ${esc(o.verdict?.tone || "unknown")}">${esc(o.verdict?.label || "尚未在 Frame 上检测")}</p>${storeReportDetails(o, esc)}<button id="detailInstall" class="action store-primary">安装</button><progress id="detailProgress" max="100" hidden aria-label="Installation progress"></progress><p id="detailInstallNote" class="detail-small" role="status" aria-live="polite"></p><h2>获取来源</h2><div id="detailOffers">${d.app.offers.map((v, j) => `<label class="offer-choice"><input type="radio" name="storeOffer" value="${j}" ${j === d.choice ? "checked" : ""}><span>${sourceMark(v.source_name, esc)}</span><span><strong>${esc(storeName(v.source_name))}${j === 0 ? " · 推荐" : ""}</strong><small>${v.verified === true ? "✓ 已验证下载" : "未提供校验"}</small><small>${esc(v.version ? "v" + v.version : "最新版本")}${v.size != null ? " · " + (v.size / 1048576).toFixed(0) + " MB" : ""}</small></span></label>`).join("")}</div></aside></div></div>`;
      }
      updateInstall();
      if (restoreOfferFocus && doc) doc.querySelector("#detailOffers input:checked")?.focus();
    }

    function renderAppDetail() {
      try { renderAppDetailBody(); return true; }
      catch (e) {
        consoleObj.error("应用详情渲染失败", e);
        const name = sourceState.detail?.app?.name;
        if ($("detailBody")) {
          $("detailBody").innerHTML = `<div class="store-empty detail-error" role="alert"><h2 id="detailTitle">${name ? `无法显示 ${esc(name)}` : "无法显示此应用"}</h2><p>打开它的页面时出错。请关闭后重试，或换个应用。</p><button class="action" data-close="appDetail">关闭</button></div>`;
        }
        return false;
      }
    }

    function updateInstall() {
      const o = currentOffer();
      if (!o || !$("detailInstall")) return;
      const job = sourceState.jobs.get(`${o.source}:${o.id}`), blocked = o.verdict?.tone === "blocked", pageUrl = sourcePage(o.page), b = $("detailInstall");
      if (!job && o.package && androidApps.some(app => app.package === o.package)) {
        b.disabled = false; b.textContent = "查看已安装应用";
        if ($("detailProgress")) $("detailProgress").hidden = true;
        if ($("detailInstallNote")) $("detailInstallNote").textContent = "已在此 Frame 上。打开它的详情即可启动或管理设置。";
        $("detailOffers")?.querySelectorAll("input").forEach(input => input.disabled = false);
        return;
      }
      b.disabled = !!(job && !job.done) || !!job?.addingData || (blocked && !job?.result) || (!o.downloadable && !pageUrl);
      b.textContent = job?.result?.game_data ? (job.addingData ? "正在添加游戏数据…" : "添加游戏数据") : job?.result ? "在 Steam 中打开" : job && !job.done ? (job.stage || "正在下载") + (job.percent != null ? ` ${Math.round(job.percent)}%` : "…") : blocked ? "不兼容" : o.downloadable ? (job?.error ? "重试" : "安装到 Frame") : "从创作者处获取 ↗";
      if ($("detailProgress")) {
        $("detailProgress").hidden = !job || job.done;
        if (job?.percent != null) $("detailProgress").value = job.percent; else $("detailProgress").removeAttribute("value");
      }
      if ($("detailInstallNote")) {
        $("detailInstallNote").textContent = job?.result?.game_data ? (job.dataError || "已安装。它还需要游戏数据：先在 Frame 上打开一次，再选择添加游戏数据。") : job?.result ? "✓ 已安装。可在你的 Steam 库中找到。" : job?.error || (job && !job.done ? "正在安装。你可以关闭此窗口继续浏览。" : o.verdict?.tone === "works" ? "会加入你的 Steam 库。" : "兼容性可能有差异。会加入你的 Steam 库。");
      }
      $("detailOffers")?.querySelectorAll("input").forEach(input => input.disabled = !!job && !job.done);
    }

    async function openStoreApp(index, install = false) {
      const app = sourceState.apps[index]; if (!app) return;
      sourceState.detail = { app: { ...app, offers: app.offers.map(o => ({ ...o })) }, choice: 0 };
      const shown = renderAppDetail();
      if ($("appDetail")) {
        if (!$("appDetail").open) $("appDetail").showModal();
        $("appDetail").scrollTop = 0;
      }
      if (shown) {
        const o = currentOffer(), job = sourceState.jobs.get(`${o.source}:${o.id}`);
        if (install && (!job || job.done && !job.result)) installStoreApp();
        await loadOfferDetails();
      }
    }

    async function loadOfferDetails() {
      const d = sourceState.detail, o = currentOffer(), request = ++sourceState.detailRequest;
      try {
        const detail = await api("/api/sources/details?" + new URLSearchParams({ source: o.source, id: o.id }));
        if (request !== sourceState.detailRequest || d !== sourceState.detail) return;
        const artwork = { icon: detail.artwork?.icon || o.artwork?.icon, banner: detail.artwork?.banner || o.artwork?.banner, screenshots: detail.artwork?.screenshots?.length ? detail.artwork.screenshots : o.artwork?.screenshots || [] };
        d.app.offers[d.choice] = { ...o, ...detail, artwork }; renderAppDetail();
      } catch {
        const note = $("detailInstallNote");
        if (d === sourceState.detail && note) note.textContent = "部分应用详情无法刷新。你仍可查看此列表。";
      }
    }

    async function installStoreApp() {
      const gen = shared.devGen, o = currentOffer(); if (!o) return;
      const key = `${o.source}:${o.id}`, existing = sourceState.jobs.get(key);
      if (!existing && o.package && androidApps.some(app => app.package === o.package)) {
        $("appDetail")?.close(); openInstalledApp(o.package); return;
      }
      if (existing?.result?.game_data) {
        let error = ""; existing.addingData = true; existing.dataError = ""; updateInstall();
        const added = await runJob(`添加游戏数据： ${o.name}`, `${key}:data`, () => api("/api/sources", { action: "game-data", package: existing.result.package }), j => { if (gen === shared.devGen) error = j.error || ""; });
        if (gen !== shared.devGen) return;
        Object.assign(existing, { addingData: false, dataError: added ? "" : error || "无法添加游戏数据。请重试。" });
        if (added) existing.result = { ...existing.result, game_data: false };
        updateInstall(); return;
      }
      if (existing?.result) { await act(`Open ${o.name}`, () => api("/api/android", { action: "launch", package: existing.result.package }), $("detailInstall")); return; }
      if (!o.downloadable) { const url = sourcePage(o.page); if (url) win.open(url, "_blank", "noopener,noreferrer"); return; }
      if (existing && !existing.done) return;
      const jobState = { stage: "正在下载", percent: null, done: false }; sourceState.jobs.set(key, jobState); updateInstall();
      const result = await runJob(`安装 ${o.name}`, key, () => api("/api/sources/install", { source: o.source, id: o.id, version_code: o.version_code ?? null }), j => {
        if (gen !== shared.devGen) return;
        Object.assign(jobState, { stage: j.stage || "正在下载", percent: j.percent ?? null, error: j.error });
        updateInstall();
      });
      if (gen !== shared.devGen) return;
      if (result === null) { sourceState.jobs.delete(key); updateInstall(); return; }
      Object.assign(jobState, { done: true, result, error: result ? null : jobState.error || "无法完成安装。请重试。" });
      updateInstall();
      if (result) loadAndroid();
    }

    async function changeSource(body) {
      if ($("sourceError")) $("sourceError").textContent = "正在保存你的来源…";
      try { const result = await api("/api/sources", body); if ($("sourceError")) $("sourceError").textContent = result.message; await loadSources(); await searchSources(); }
      catch (e) { if ($("sourceError")) $("sourceError").textContent = e.message; await loadSources(); }
    }

    async function addSource(body) {
      if ($("sourceError")) $("sourceError").textContent = "正在检查仓库。大型仓库可能要等一分钟…";
      let error = "";
      const result = await runJob("添加仓库", `repo:${body.url}`, () => api("/api/sources", body).catch(e => { error = e.message; throw e; }), j => { error = j.error || ""; });
      if ($("sourceError")) $("sourceError").textContent = result ? result.message : error || "无法添加该仓库。";
      if (result) { $("addSource")?.reset(); sourceState.source = ""; await loadSources(); await searchSources(); }
    }

    function showAndroidTab(tab) {
      const target = tab === "browse" ? "#appStore" : "#androidLibrary";
      if (loc && loc.hash === target) showPage(); else if (loc) loc.hash = target;
    }

    // ---- Installed Android apps library ----
    let androidApps = [];
    let androidSeq = 0, installedPackage = null;
    const androidPending = new Set();
    const libState = { filter: "all", q: "" };

    function libCard(a) {
      const pkg = esc(a.package), name = a.label || a.package;
      const o = { name, artwork: a.store_art || {} };
      const pending = androidPending.has(a.package);
      return `<article class="lib-card${a.running ? " running" : ""}" data-pkg="${pkg}">
        ${storeIcon(o, esc)}<button class="lib-name" data-app-details="${pkg}"><strong>${esc(name)}</strong><small>${a.running ? "运行中" : "可打开"}${a.vr && !a.flatscreen ? " · VR" : " · 平面屏"}</small></button>
        <button class="${a.running ? "stop" : "play"}" data-and="${a.running ? "stop" : "launch"}" data-pkg="${pkg}" data-name="${esc(name)}" ${pending ? 'disabled aria-busy="true"' : ""}>${pending ? "请稍候…" : a.running ? "停止" : "Open"}</button>
        <button class="lib-overflow" data-app-details="${pkg}" aria-label="更多： ${esc(name)}">⋯</button></article>`;
    }

    function openInstalledApp(pkg) {
      const a = androidApps.find(app => app.package === pkg);
      if (!a) return;
      installedPackage = pkg;
      const name = a.label || a.package, data = `data-pkg="${esc(pkg)}" data-name="${esc(name)}"`, pending = androidPending.has(pkg);
      if ($("installedDetailBody")) {
        $("installedDetailBody").innerHTML = `<span class="eyebrow">已安装在此 Frame 上</span><h2 id="installedTitle">${esc(name)}</h2><p>${a.running ? "运行中" : "可打开"}${a.vr && !a.flatscreen ? " · VR" : " · 平面屏"}</p>
          <div class="row"><button class="${a.running ? "stop" : "play"}" data-and="${a.running ? "stop" : "launch"}" ${data} ${pending ? 'disabled aria-busy="true"' : ""}>${pending ? "请稍候…" : a.running ? "停止" : "Open"}</button><a href="#display" class="workspace-link" data-installed-display>显示设置</a></div>
          ${(a.vr_issues || []).length ? `<p class="hint">${esc(a.vr_issues.join(" "))}</p>` : ""}
          <h3>应用信息</h3><dl class="facts"><dt>包名</dt><dd>${esc(pkg)}</dd><dt>版本</dt><dd>${esc(a.version || "Unknown")}</dd><dt>来源</dt><dd>${esc(a.source || "侧载 APK")}</dd></dl>
          <h3>兼容性 &amp; 维护</h3><div class="detail-actions"><button data-and="artwork" ${data}>Custom artwork…${(a.custom_artwork || []).length ? ` (${a.custom_artwork.length})` : ""}</button><button data-and="probe" ${data}>在 Frame 上测试</button><button data-and="rate" ${data} data-ver="${esc(a.version)}" data-src="${esc(a.source || "")}">报告运行情况</button>${a.art_missing ? `<button data-and="refresh-art" ${data}>添加封面</button>` : ""}<button class="danger" data-and="remove" ${data}>移除应用 &amp; 数据…</button></div>`;
      }
      if ($("installedDetail") && !$("installedDetail").open) $("installedDetail").showModal();
    }

    function renderLibrary() {
      const q = libState.q.trim().toLowerCase(), f = libState.filter;
      const shown = androidApps.filter(a => (f === "all" || (f === "vr" ? a.vr && !a.flatscreen : f === "flat" ? !(a.vr && !a.flatscreen) : a.running))
        && (!q || `${a.label} ${a.package}`.toLowerCase().includes(q)));
      const vr = androidApps.filter(a => a.vr && !a.flatscreen).length, running = androidApps.filter(a => a.running).length;
      if ($("libSummary")) $("libSummary").textContent = `${androidApps.length} installed${running ? ` · ${running} running` : ""}${vr ? ` · ${vr} VR` : ""}`;
      if ($("libFilterLabel")) $("libFilterLabel").textContent = f === "all" ? "筛选" : ({ vr: "VR", flat: "平面屏", running: "运行中" })[f];
      $("libFilters")?.querySelectorAll("[data-lib]").forEach(b => b.setAttribute("aria-pressed", b.dataset.lib === f));
      if ($("andApps")) {
        $("andApps").innerHTML = shown.length ? shown.map(libCard).join("")
          : androidApps.length ? `<div class="lib-empty"><h2>没有匹配项</h2><p>换个筛选条件。</p></div>`
          : `<div class="lib-empty"><h2>还没有 Android 应用</h2><p>在商店里找 VR 游戏、模拟器和视频应用，或把 .apk 拖到「发送到 Frame」。</p><button class="action" data-store-go="browse">打开商店</button></div>`;
      }
    }

    async function loadAndroid() {
      const dirty = getTabDirty();
      if (dirty) dirty.android = false;
      const seq = ++androidSeq;
      $("andApps")?.setAttribute("aria-busy", "true");
      try {
        const result = await api("/api/android");
        if (seq !== androidSeq) return;
        androidApps = result.apps;
        if (metaLib.connected) renderMetaApps();
        if ($("andCount")) $("andCount").textContent = String(androidApps.length);
        if ($("androidLoadError")) $("androidLoadError").hidden = true;
        renderLibrary();
        renderHome();
        renderFirstDay();
        if ($("appDetail")?.open) updateInstall();
        if ($("installedDetail")?.open) {
          if (androidApps.some(a => a.package === installedPackage)) openInstalledApp(installedPackage);
          else $("installedDetail").close();
        }
      } catch (e) {
        if (seq !== androidSeq || e.stale) return;
        if (dirty) dirty.android = true;
        if ($("androidLoadError")) $("androidLoadError").hidden = false;
        if ($("androidLoadMessage")) $("androidLoadMessage").textContent = `无法刷新已安装的应用： ${e.message}`;
        if (!androidApps.length && $("andApps")) $("andApps").innerHTML = '<p class="sub">刷新成功后才会显示已安装的应用。</p>';
      } finally { if (seq === androidSeq) $("andApps")?.setAttribute("aria-busy", "false"); }
    }

    async function offerTest(m) {
      if (!m.package || !confirmFn(`${m.label || m.package} 已安装。现在测试吗？\n\n它会在头显中打开约 20 秒 `
        + "并记录它是否会保持运行。")) return;
      toast(`正在测试 ${m.label || m.package}：启动它并观察 20 秒…`);
      await act(`Test ${m.label || m.package}`, () => api("/api/android", { action: "probe", package: m.package }));
      loadReports();
    }

    // ---- Import from Quest ----
    const quest = { serial: null };
    async function loadQuest() {
      if ($("questScan")) $("questScan").disabled = true;
      if ($("questState")) $("questState").textContent = "正在查找你的 Quest…";
      if ($("questApps")) $("questApps").innerHTML = "";
      let d;
      try { d = await api("/api/quest"); }
      catch (e) { if ($("questState")) $("questState").textContent = e.message; return; }
      finally { if ($("questScan")) $("questScan").disabled = false; }
      quest.serial = d.quest ? d.quest.serial : null;
      if ($("questCount")) $("questCount").textContent = d.quest ? `${d.apps.length} app${d.apps.length === 1 ? "" : "s"}` : "";
      if (!d.quest) { if ($("questState")) $("questState").textContent = d.guidance || "未找到 Quest。"; return; }
      if ($("questState")) $("questState").textContent = `${d.quest.model || "Quest"} connected (${d.quest.serial}）。使用 Meta 授权校验的游戏安装时会带警告：它们可能在 Frame 上退出或卡住。`;
      const installed = new Set(androidApps.map(a => a.package));
      if ($("questApps")) {
        $("questApps").innerHTML = d.apps.length ? d.apps.map(a => {
          const bits = [a.split ? `拆分 APK (${a.apks.length} files)` : "单个 APK"];
          if (a.obb != null) bits.push(`OBB ${questSize(a.obb)}`);
          if (a.data != null) bits.push(`Android/data ${questSize(a.data)}`);
          if (a.meta) bits.push("Meta 应用：需要 Meta 的服务");
          return `<div class="item"><div class="grow"><div class="t">${esc(a.package)}</div><div class="s">${esc(bits.join(" · "))}</div></div>
            ${installed.has(a.package) ? `<span class="tag">Frame 上的文件</span>` : ""}
            <button class="small" data-quest-import="${esc(a.package)}"${installing.has("quest:" + a.package) ? " disabled" : ""}>${queued.has("quest:" + a.package) ? "排队中" : installed.has(a.package) ? "再次导入" : "导入"}</button></div>`;
        }).join("") : `<div class="sub">这个 Quest 上没有你安装的游戏或应用。</div>`;
      }
    }

    // ---- My Meta library ----
    const metaLib = { apps: [], results: new Map(), connected: false };
    let metaDisconnecting = false;
    function metaShareNote(s) {
      const box = $("metaShare");
      if (!box) return;
      if (!metaLib.connected || !s) { box.hidden = true; return; }
      box.hidden = false;
      box.innerHTML = s.shared ? "测试结果会共享到兼容性数据库（隐私设置）。"
        : s.blocked ? `测试结果只保存在这台电脑上（${esc(s.blocked)}).`
        : `Test results are saved on this computer only. <button class="small" id="metaShareOn">共享测试结果</button>`;
      const on = $("metaShareOn");
      if (on) {
        on.onclick = async () => {
          if (!confirmFn("共享兼容性结果？\n\n你的测试结果（包名、版本、是否运行、以及失败原因）会发送到 "
            + "Frame Control 的共享兼容性数据库，让大家看到更准确的评价。绝不会上传你的令牌、 "
            + "账号或游戏文件。你可以在隐私设置里关闭。")) return;
          await setTelemetry({ compat: true });
          loadMeta();
        };
      }
    }
    function renderMeta(d) {
      metaLib.connected = !!d.connected;
      if ($("metaConnectBox")) $("metaConnectBox").hidden = metaLib.connected;
      for (const id of ["metaDisconnect", "metaRefresh", "metaOlderBox"]) {
        if ($(id)) $(id).hidden = !metaLib.connected;
      }
      if ($("metaState")) {
        $("metaState").textContent = metaLib.connected
          ? `已连接${d.user && d.user.name ? ` as ${d.user.name}` : ""}.` : "已关闭。在你连接之前，不会向 Meta 发送任何内容。";
      }
      metaShareNote(d.sharing);
    }
    function renderMetaApps() {
      if ($("metaCount")) $("metaCount").textContent = metaLib.connected ? `${metaLib.apps.length} app${metaLib.apps.length === 1 ? "" : "s"}` : "";
      if (!metaLib.connected) { if ($("metaApps")) $("metaApps").innerHTML = ""; return; }
      const installed = new Set(androidApps.map(a => a.package));
      if ($("metaApps")) {
        $("metaApps").innerHTML = metaLib.apps.length ? metaLib.apps.map(a => {
          const bits = [a.size ? questSize(a.size) : "", a.data_files ? `OBB ${questSize(a.data_size)}` : "",
            a.version ? `v${a.version}${a.version_code != null ? ` (${a.version_code})` : ""}` : "",
            a.min_sdk != null ? `最低 API ${a.min_sdk}` : "", a.package || "包名未知"];
          const line = bits.filter(Boolean).join(" · ");
          const problem = a.problem ? `<div class="s v-no" title="${esc(a.problem)}">${esc(a.problem)}</div>` : "";
          const incompatible = a.incompatible ? `<div class="s v-no" title="${esc(a.incompatible)}">与 Frame 不兼容： ${esc(a.incompatible)}</div>` : "";
          const skipped = (a.skipped_files || []).length
            ? `<div class="s v-maybe" title="${esc(a.skipped_files.join("\n"))}">未安装： ${a.skipped_files.length} 个必需数据文件${a.skipped_files.length === 1 ? "" : "s"} (${esc(a.skipped_files.join(", "))}）；游戏可能无法运行，缺少 ${a.skipped_files.length === 1 ? "it" : "them"}.</div>` : "";
          const v = a.verdict && META_VERDICT[a.verdict.verdict];
          const verdict = v ? `<div class="s ${v[0]}" title="${esc((a.verdict.lines || []).join("\n"))}">社区： ${v[1]}</div>` : "";
          const r = metaLib.results.get(a.package);
          const result = r ? `<div class="s">${esc(r)}</div>` : "";
          const busy = installing.has("meta:" + a.id) ? " disabled" : "", waits = queued.has("meta:" + a.id);
          const on = installed.has(a.package);
          const can = a.package && !a.problem && !a.incompatible;
          return `<div class="item"><div class="grow"><div class="t">${esc(a.title)}</div><div class="s" title="${esc(line)}">${esc(line)}</div>${problem}${incompatible}${skipped}${verdict}${result}</div>
            ${on ? `<span class="tag">Frame 上的文件</span>` : ""}
            ${waits ? `<span class="tag">排队中</span>` : ""}
            ${can ? `<button class="small" data-meta-install="${esc(a.id)}"${busy}>${on ? "重新安装" : "安装"}</button>
            <button class="small" data-meta-install="${esc(a.id)}" data-test="1"${busy} title="Install, start it, watch it for about 30 s and record whether it ran">安装并测试</button>` : ""}
            ${on ? `<button class="small" data-meta-test="${esc(a.package)}"${busy} title="Start it again, watch it for about 30 s and record whether it ran">重新测试</button>` : ""}</div>`;
        }).join("") : `<div class="sub">这个 Meta 账号里没有 Quest 应用。</div>`;
      }
    }
    async function loadMeta(refreshFlag = false) {
      let d;
      try { d = await api("/api/meta"); } catch (e) { if ($("metaState")) $("metaState").textContent = e.message; return; }
      renderMeta(d);
      if (!d.connected) { metaLib.apps = []; renderMetaApps(); return; }
      if ($("metaState")) $("metaState").textContent += " 正在读取你的库…";
      try { d = await api(`/api/meta?library=1${refreshFlag ? "&refresh=1" : ""}`); }
      catch (e) { if ($("metaState")) $("metaState").textContent = e.message; return; }
      renderMeta(d);
      metaLib.apps = d.apps || [];
      renderMetaApps();
    }

    function clearOnSwitch() {
      sourceState.jobs.clear(); sourceState.detail = null; sourceState.detailRequest++;
      $("appDetail")?.close();
      gm.loading = false; gm.error = ""; gm.browseLoaded = false; gm.detail = null; gm.detailSeq++;
      $("steamDetail")?.close();
      gm.country = null; gm.dl = null; clearTimer(gm.poll);
      gm.start = 0; gm.total = null; gm.hasMore = false; gm.storeDraft = ""; gm.owned = null; gm.byId = new Map();
      gm.results = []; gm.store = []; gm.storeQ = null; gm.shown = 0; gm.shownBySource = { owned: 0, store: 0 }; gm.seq++;
      androidApps = []; androidSeq++; androidPending.clear();
      $("installedDetail")?.close();
    }

    function bindEvents() {
      if ($("queueList")) {
        $("queueList").addEventListener("click", async e => {
          const b = e.target.closest("[data-unqueue]");
          if (!b) return;
          b.disabled = true;
          try { const d = await api("/api/queue", { action: "remove", job: b.dataset.unqueue }); toast(d.message); }
          catch (err) { toast(err.message, true); }
          loadQueue();
        });
      }
      if ($("fpInstall")) $("fpInstall").onclick = () => { const id = $("fpId").value.trim(); if (id) { installFlatpak(id); $("fpId").value = ""; } };
      if ($("fpId")) $("fpId").addEventListener("keydown", e => { if (e.key === "Enter") $("fpInstall")?.click(); });
      if ($("firstDayDismiss")) $("firstDayDismiss").onclick = dismissFirstDay;
      if ($("firstDayList")) {
        $("firstDayList").onclick = e => {
          const nav = e.target.closest("[data-firstday-nav]");
          if (nav) {
            if (nav.dataset.firstdayNav === "browse") {
              if (hooks.selectDiscover) selectDiscover("android");
              else { if (loc) loc.hash = "appStore"; selectApps("browse"); }
            }
            return;
          }
          const actBtn = e.target.closest("[data-firstday-action]");
          if (actBtn && actBtn.dataset.firstdayAction === "install") openInstallChooser();
        };
      }
      if ($("installChooserClose")) $("installChooserClose").onclick = () => $("installChooser")?.close();
      if ($("installChooser")) {
        $("installChooser").onclick = e => {
          const link = e.target.closest("a[href]");
          if (!link) return;
          $("installChooser").close();
          if (loc && loc.hash === link.getAttribute("href")) { e.preventDefault(); showPage(); }
        };
      }
      if (doc?.querySelectorAll) doc.querySelectorAll("[data-open-install]").forEach(b => b.onclick = openInstallChooser);
      if ($("installChooseFile")) $("installChooseFile").onclick = () => $("installFileInput")?.click();
      if ($("installFileInput")) {
        $("installFileInput").onchange = () => {
          const files = [...$("installFileInput").files];
          if (!files.length) return;
          $("installChooser")?.close(); if (loc) loc.hash = "transfer";
          sendFiles(files); $("installFileInput").value = "";
        };
      }
      if ($("installLinkForm")) {
        $("installLinkForm").onsubmit = e => {
          e.preventDefault();
          try {
            const request = installLinkRequest($("installUrl").value);
            const wi = getWi();
            if (wi.queue.length >= 5) throw new Error("请先完成或关闭当前的安装链接，再添加新的。");
            wi.queue.push(request); $("installChooser")?.close(); wiNext();
          } catch (error) {
            if ($("installLinkError")) { $("installLinkError").hidden = false; $("installLinkError").textContent = error.message; }
          }
        };
      }

      // Steam bindings
      if ($("steamDetailBody")) {
        $("steamDetailBody").onclick = e => {
          const media = e.target.closest("[data-steam-media]"), step = e.target.closest("[data-steam-media-step]");
          if (media) selectSteamMedia(Number(media.dataset.steamMedia));
          if (step) selectSteamMedia((gm.mediaIndex || 0) + Number(step.dataset.steamMediaStep), true);
        };
      }
      if ($("steamDetail")) $("steamDetail").addEventListener("close", () => { stopSteamMedia(); gm.detailSeq++; gm.detail = null; });
      if ($("gmSrc")) $("gmSrc").onclick = e => { const b = e.target.closest("[data-src]"); if (b) setGameSource(b.dataset.src); };
      if ($("gmQ")) {
        $("gmQ").oninput = e => {
          if (gm.src !== "owned") { gm.storeDraft = e.target.value; return; }
          gm.q = e.target.value;
          clearTimer(gmTimer); gmTimer = setTimer(() => { if (gm.src === "owned") filterGames(); }, 150);
        };
      }
      if ($("gmSearch")) $("gmSearch").onsubmit = e => { e.preventDefault(); if (gm.src === "store") searchStore(); else filterGames(); };
      if ($("gmType")) $("gmType").onchange = e => { gm.type = e.target.value; searchStore(0, gm.storeQ || ""); };
      if ($("gmVR")) $("gmVR").onchange = e => { gm.vr = e.target.value; searchStore(0, gm.storeQ || ""); };
      if ($("gmSort")) $("gmSort").onchange = e => { gm.sort = e.target.value; searchStore(0, gm.storeQ || ""); };
      if ($("gmPrice")) $("gmPrice").onchange = e => { gm.price = e.target.value; searchStore(0, gm.storeQ || ""); };
      if ($("gmDiscount")) $("gmDiscount").onchange = e => { gm.discount = e.target.checked; searchStore(0, gm.storeQ || ""); };
      if ($("gmHideF2P")) $("gmHideF2P").onchange = e => { gm.hidef2p = e.target.checked; searchStore(0, gm.storeQ || ""); };
      if ($("gmTagQ")) $("gmTagQ").oninput = renderSteamTagOptions;
      if ($("gmTagOptions")) {
        $("gmTagOptions").onchange = e => {
          const id = e.target.dataset.steamTag;
          if (!Object.hasOwn(STEAM_TAGS, id)) return;
          if (e.target.checked) {
            if (!gm.tags.includes(id) && gm.tags.length < STEAM_TAG_LIMIT) gm.tags.push(id);
          } else gm.tags = gm.tags.filter(tag => tag !== id);
          searchStore(0, gm.storeQ || "");
        };
      }
      if ($("gmTags")) $("gmTags").onkeydown = e => { if (e.key === "Escape") { $("gmTags").open = false; $("gmTagSummary")?.focus(); e.stopPropagation(); } };
      if ($("gmClearFilters")) {
        $("gmClearFilters").onclick = () => {
          Object.assign(gm, { type: "all", vr: "all", price: "any", sort: "relevance", discount: false, hidef2p: false, tags: [] });
          if ($("gmTagQ")) $("gmTagQ").value = "";
          renderSteamTagOptions();
          searchStore(0, gm.storeQ || "");
        };
      }
      renderSteamTagOptions();
      if ($("gmGrid")) $("gmGrid").onclick = e => { if (e.target.closest("[data-steam-retry]")) searchStore(gm.start || 0, gm.storeQ || ""); };
      if ($("gmPrev")) $("gmPrev").onclick = () => searchStore(Math.max(0, gm.start - gm.pageSize), gm.storeQ);
      if ($("gmNext")) $("gmNext").onclick = () => searchStore(gm.start + gm.pageSize, gm.storeQ);
      if ($("libraryStoreSearch")) {
        $("libraryStoreSearch").onsubmit = e => {
          e.preventDefault();
          const q = $("libraryStoreQ").value.trim();
          if (!q) return;
          gm.storeQ = q; gm.storeDraft = q;
          selectLibrary(getWorkspace().source, "store");
          if ($("gmQ")) $("gmQ").value = q;
          searchStore();
        };
      }
      if ($("gmReload")) $("gmReload").onclick = loadOwned;
      if ($("gmMore")) $("gmMore").onclick = () => moreGames();
      if ($("gmChips")) {
        $("gmChips").onclick = e => {
          const b = e.target.closest("[data-f]"); if (!b) return;
          const f = gm.filters[gm.src];
          f.has(b.dataset.f) ? f.delete(b.dataset.f) : f.add(b.dataset.f);
          b.setAttribute("aria-pressed", f.has(b.dataset.f)); filterGames();
        };
      }

      // Store & Android bindings
      if (doc?.addEventListener) {
        doc.addEventListener("error", e => {
          if (!e.target?.matches?.(".store-art img, .store-icon img")) return;
          const img = e.target;
          if (!img.dataset.retried) {
            img.dataset.retried = "1"; setTimer(() => { img.src = img.getAttribute("src").split("?")[0] + "?retry=1"; }, 1500); return;
          }
          const art = img.closest(".store-art"); img.remove();
          if (art && !art.querySelector("img")) {
            art.classList.remove("icon-art", "shots");
            if (!art.querySelector(".art-glyph")) art.insertAdjacentHTML("afterbegin", `<span class="art-glyph">${GLYPH_APP}</span>`);
          }
        }, true);
        doc.addEventListener("click", e => {
          doc.querySelectorAll(".lib-more[open]").forEach(d => { if (!d.contains(e.target)) d.open = false; });
        });
      }
      if ($("sourceQ")) $("sourceQ").oninput = () => { clearTimer(storeSearchTimer); storeSearchTimer = setTimer(searchSources, 300); };
      if ($("sourceSearch")) $("sourceSearch").onsubmit = e => { e.preventDefault(); clearTimer(storeSearchTimer); searchSources(); };
      if ($("sourceFilter")) $("sourceFilter").onchange = e => { sourceState.source = e.target.value; searchSources(); };
      if ($("storeCats")) $("storeCats").onclick = e => { const b = e.target.closest("[data-cat]"); if (b) storeCategory(b.dataset.cat); };
      if ($("storeFits")) $("storeFits").onchange = e => { sourceState.installable = e.target.checked; searchSources(); };
      if ($("storePhone")) $("storePhone").onchange = e => { sourceState.phone = e.target.checked; searchSources(); };
      if ($("searchGrid")) {
        $("searchGrid").onclick = e => {
          if (e.target.closest("[data-retry-sources]")) return searchSources();
          const c = e.target.closest("[data-cat]"); if (c) return storeCategory(c.dataset.cat);
          const h = e.target.closest("[data-hero-install]"); if (h) { openStoreApp(+h.dataset.heroInstall, true); return; }
          const b = e.target.closest("[data-app]"); if (b) openStoreApp(+b.dataset.app);
          if (e.target.closest("#storeReset")) {
            if ($("sourceQ")) $("sourceQ").value = "";
            sourceState.vr = null; sourceState.installable = false; sourceState.phone = false; sourceState.category = ""; sourceState.source = "";
            if ($("sourceFilter")) $("sourceFilter").value = "";
            storeChips(); searchSources();
          }
        };
      }
      if ($("detailBody")) {
        $("detailBody").onclick = e => {
          if (e.target.closest("[data-close]")) return $("appDetail")?.close();
          if (e.target.closest("#detailInstall")) installStoreApp();
          const b = e.target.closest("[data-gallery]");
          if (b && $("detailGallery")) {
            $("detailGallery").scrollBy({ left: +b.dataset.gallery * $("detailGallery").clientWidth * 0.86, behavior: matchMediaFn("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth" });
          }
        };
        $("detailBody").onchange = e => {
          if (e.target.name === "storeOffer") { sourceState.detail.choice = +e.target.value; renderAppDetail(); loadOfferDetails(); }
        };
      }
      if ($("sourcesOpen")) $("sourcesOpen").onclick = () => { loadSources(); $("sourcesDialog")?.showModal(); };
      if ($("sourcesList")) {
        $("sourcesList").onchange = e => { if (e.target.matches("[data-enable]")) changeSource({ action: "enable", source: e.target.dataset.enable, enabled: e.target.checked }); };
        $("sourcesList").onclick = e => {
          const b = e.target.closest("[data-remove]"); if (b) changeSource({ action: "remove", source: b.dataset.remove });
          const c = e.target.closest("[data-clear-token]"); if (c) changeSource({ action: "clear-token", source: c.dataset.clearToken });
        };
        $("sourcesList").onsubmit = e => {
          const f = e.target.closest("[data-token]"); if (!f) return;
          e.preventDefault();
          const token = f.elements.token.value.trim(); f.reset();
          if (token) changeSource({ action: "set-token", source: f.dataset.token, token });
        };
      }
      if ($("addSource")) {
        $("addSource").onsubmit = e => {
          e.preventDefault();
          if (!moveLogin(e.target)) {
            if ($("sourceError")) $("sourceError").textContent = "该地址无效。请把用户名和密码填在下面的登录框里，不要写在地址中。";
            return;
          }
          const f = new FormData(e.target), url = f.get("url"), username = f.get("username"), password = f.get("password");
          addSource({ action: "add", url, fingerprint: f.get("fingerprint"), ...(username ? { username, password } : {}) });
        };
      }
      if (doc) {
        doc.querySelectorAll("[data-close]").forEach(b => b.onclick = () => $(b.dataset.close)?.close());
        doc.querySelectorAll("[data-store-tab]").forEach(button => button.onclick = () => {
          showAndroidTab(button.dataset.storeTab);
          if (button.dataset.storeTab === "library") loadAndroid();
        });
      }
      if ($("appDetail")) $("appDetail").addEventListener("close", () => { sourceState.detailRequest++; });
      if ($("libFilters")) $("libFilters").onclick = e => { const b = e.target.closest("[data-lib]"); if (b) { libState.filter = b.dataset.lib; if ($("libFilterMenu")) $("libFilterMenu").open = false; renderLibrary(); } };
      if ($("libQ")) $("libQ").oninput = e => { libState.q = e.target.value; renderLibrary(); };
      if ($("andApps")) $("andApps").addEventListener("click", e => { if (e.target.closest("[data-store-go]")) showAndroidTab("browse"); });
      if ($("androidRetry")) $("androidRetry").onclick = loadAndroid;

      if (doc?.body?.addEventListener) {
        doc.body.addEventListener("click", async e => {
          const details = e.target.closest?.("[data-steam-detail]");
          if (details) return openSteamDetail(details.dataset.steamDetail);
          const gmBtn = e.target.closest?.("[data-gm]");
          if (gmBtn) {
            const action = gmBtn.dataset.gm, appid = gmBtn.dataset.id, name = gmBtn.dataset.name;
            const res = await act(action === "install" ? `安装 ${name}` : `Open ${name} 的头显商店`,
              () => api("/api/steam", { action, appid }), gmBtn);
            if (action === "install" && res) loadOwned();
            return;
          }
          const appDet = e.target.closest?.("[data-app-details]");
          if (appDet) openInstalledApp(appDet.dataset.appDetails);
          if (e.target.closest?.("[data-installed-display]")) $("installedDetail")?.close();

          const b = e.target.closest?.("[data-and]");
          if (!b) return;
          const pkg = b.dataset.pkg, action = b.dataset.and;
          if (androidPending.has(pkg)) return;
          if (action === "rate") {
            $("installedDetail")?.close();
            openReport({ package: pkg, version: b.dataset.ver, label: b.dataset.name, source: b.dataset.src });
            return;
          }
          if (action === "artwork") {
            $("installedDetail")?.close();
            win.frameCustomArtwork?.open({ kind: "android", id: pkg, name: b.dataset.name || pkg });
            return;
          }
          const actionGeneration = shared.devGen;
          androidPending.add(pkg);
          b.disabled = true;
          const originalLabel = b.textContent;
          const primaryAction = action === "launch" || action === "stop";
          if (primaryAction) {
            for (const button of new Set([b, ...doc.querySelectorAll('[data-and="launch"], [data-and="stop"]')])) {
              if (button.dataset.pkg !== pkg) continue;
              button.disabled = true; button.textContent = "请稍候…"; button.ariaBusy = "true";
            }
          }
          try {
            if (action === "install") {
              if (installing.has(pkg)) return;
              toast(`正在安装 ${b.dataset.name}。第一次大约需要一分钟…`);
              const done = runJob(`安装 ${b.dataset.name}`, pkg, () => api("/api/android", { action, package: pkg }));
              b.outerHTML = `<span class="tag">正在安装…</span>`;
              const res = await done;
              if (res && res.app) await offerTest(res.app);
            } else if (action === "remove") {
              if (!confirmFn(`移除 ${b.dataset.name} 并从 Frame 中删除它的数据？`)) return;
              await act(`移除 ${b.dataset.name}`, () => api("/api/android", { action, package: pkg }), b);
            } else if (action === "refresh-art") {
              await runJob(`为以下应用添加 Steam 美术资源 ${b.dataset.name}`, "art-" + pkg, () => api("/api/android", { action, package: pkg }));
            } else {
              if (action === "probe") toast(`正在测试 ${pkg}：启动它并观察 20 秒…`);
              await act(`${action[0].toUpperCase() + action.slice(1)} ${pkg}`, () => api("/api/android", { action, package: pkg }), primaryAction ? null : b);
              if (action === "probe") loadReports();
            }
            await loadAndroid();
          } finally {
            b.disabled = false;
            if (primaryAction) { b.textContent = originalLabel; b.ariaBusy = "false"; }
            if (actionGeneration === shared.devGen) {
              androidPending.delete(pkg); renderLibrary();
              if ($("installedDetail")?.open && androidApps.some(a => a.package === installedPackage)) openInstalledApp(installedPackage);
            }
          }
        });
      }

      // Quest & Meta bindings
      if ($("questScan")) $("questScan").onclick = loadQuest;
      if ($("questApps")) {
        $("questApps").addEventListener("click", e => {
          const b = e.target.closest("[data-quest-import]");
          if (!b) return;
          const pkg = b.dataset.questImport, key = "quest:" + pkg;
          if (installing.has(key)) return;
          b.disabled = true; b.textContent = "排队中";
          const bar = $("questProgress");
          runJob(`导入 ${pkg} 从 Quest`, key,
            () => api("/api/quest", { action: "import", package: pkg, serial: quest.serial, data: $("questData").checked, allowDowngrade: $("questOlder").checked }),
            j => {
              if (j.queued || j.done) return;
              b.textContent = "正在导入…"; bar.hidden = false; bar.dataset.owner = key;
              if (j.stage) $("questState").textContent = `${pkg}: ${j.stage}`; bar.value = j.percent ?? 0;
            })
            .then(r => {
              if (bar.dataset.owner === key) bar.hidden = true;
              if (r && r.app) { b.textContent = "已导入"; $("questState").textContent = r.message || `已导入 ${pkg}`; loadAndroid(); }
              else {
                b.disabled = false; b.textContent = "导入";
                if (r !== null) $("questState").textContent = `${pkg} 未能导入，原因见下方消息日志。`;
              }
            });
        });
      }

      const metaSignInOk = !!(win.frameApp && win.frameApp.meta && win.frameApp.meta.signIn);
      if ($("metaSignInRow")) $("metaSignInRow").hidden = !metaSignInOk;
      if ($("metaAck")) {
        $("metaAck").onchange = e => {
          $("metaToken").disabled = $("metaConnect").disabled = !e.target.checked;
          $("metaSignIn").disabled = !e.target.checked || metaDisconnecting;
        };
      }
      if ($("metaSignIn")) {
        $("metaSignIn").onclick = async () => {
          if (!$("metaAck").checked || metaDisconnecting) return;
          $("metaSignIn").disabled = true;
          $("metaState").textContent = "请在打开的窗口中登录 Meta…";
          try {
            const r = await win.frameApp.meta.signIn(true);
            if (r && r.ok) { toast(r.message || "已连接"); loadMeta(); }
            else { await loadMeta(); $("metaState").textContent = (r && r.error) || "登录未完成。"; }
          } catch (e) { $("metaState").textContent = e.message; }
          finally { $("metaSignIn").disabled = !$("metaAck").checked || metaDisconnecting; }
        };
      }
      if ($("metaSignOut")) {
        $("metaSignOut").onclick = async () => {
          try { await win.frameApp.meta.signOut(); toast("已在 Frame Control 中退出 Meta"); }
          catch (e) { toast(e.message, true); }
        };
      }
      if ($("metaConnect")) {
        $("metaConnect").onclick = async () => {
          const token = $("metaToken").value;
          $("metaConnect").disabled = true;
          try {
            const d = await api("/api/meta", { action: "connect", token, acknowledged: $("metaAck").checked });
            $("metaToken").value = "";
            toast(d.message || "已连接");
            loadMeta();
          } catch (e) { $("metaState").textContent = e.message; }
          finally { $("metaConnect").disabled = !$("metaAck").checked; }
        };
      }
      if ($("metaDisconnect")) {
        $("metaDisconnect").onclick = async () => {
          if (metaDisconnecting) return;
          metaDisconnecting = true; $("metaDisconnect").disabled = $("metaSignIn").disabled = true;
          if (!confirmFn("断开 Meta 账号？令牌会从这台电脑上删除。已安装的游戏仍会保留。"
            + (metaSignInOk ? "\n\n这也会在 Frame Control 中退出 Meta（也就是它的 Sign in with Meta 窗口），下次登录会从头开始。" : ""))) {
            metaDisconnecting = false; $("metaDisconnect").disabled = false;
            $("metaSignIn").disabled = !$("metaAck").checked;
            return;
          }
          try {
            if (metaSignInOk) {
              try { await win.frameApp.meta.signOut(); } catch (e) { toast(`无法在 Frame Control 中退出 Meta： ${e.message}`, true); }
            }
            try { const d = await api("/api/meta", { action: "disconnect" }); toast(d.message || "已断开"); }
            catch (e) { toast(e.message, true); }
          } finally { metaDisconnecting = false; $("metaDisconnect").disabled = false; }
          $("metaAck").checked = false; $("metaToken").disabled = $("metaConnect").disabled = $("metaSignIn").disabled = true;
          metaLib.results.clear(); loadMeta();
        };
      }
      if ($("metaRefresh")) $("metaRefresh").onclick = () => loadMeta(true);
      if ($("metaApps")) {
        $("metaApps").addEventListener("click", async e => {
          const b = e.target.closest("[data-meta-install],[data-meta-test]");
          if (!b) return;
          const bar = $("metaProgress");
          if (b.dataset.metaTest) {
            const pkg = b.dataset.metaTest, key = "meta:" + (metaLib.apps.find(a => a.package === pkg) || {}).id;
            if (!confirmFn("现在测试？\n\n它会在头显里打开约 30 秒，并记录它是否保持运行。")) return;
            b.disabled = true;
            const r = await runJob(`Test ${pkg}`, key, () => api("/api/meta", { action: "test", package: pkg }));
            if (r && r.message) metaLib.results.set(pkg, r.message);
            renderMetaApps(); loadReports();
            return;
          }
          const app = metaLib.apps.find(a => a.id === b.dataset.metaInstall), test = !!b.dataset.test;
          if (!app || installing.has("meta:" + app.id)) return;
          if (test && !confirmFn(`安装并测试 ${app.title}？\n\nFrame Control 会在头显里启动它（如果有要添加的游戏数据，会启动两次）， `
            + "观察约 30 秒，并记录它是否成功运行。")) return;
          b.disabled = true;
          const r = await runJob(`${test ? "安装并测试" : "安装"} ${app.title} 从 Meta`, "meta:" + app.id,
            () => api("/api/meta", { action: "install", app: app.id, test, allowDowngrade: $("metaOlder").checked }),
            j => {
              renderMetaApps(); if (j.queued || j.done) return;
              bar.hidden = false; bar.dataset.owner = "meta:" + app.id;
              if (j.stage) $("metaState").textContent = `${app.title}: ${j.stage}`; bar.value = j.percent ?? 0;
            });
          if (bar.dataset.owner === "meta:" + app.id) bar.hidden = true;
          if (r && r.message) { $("metaState").textContent = r.message; metaLib.results.set(app.package, r.test ? r.test.message : r.message); }
          else if (r !== null) $("metaState").textContent = `${app.title} 未能安装，原因见下方消息日志。`;
          if (r == null) {
            try { metaLib.apps = (await api("/api/meta?library=1")).apps || []; } catch {}
          }
          loadAndroid(); renderMetaApps(); if (test) loadReports();
        });
      }
    }

    function destroy() {
      clearTimer(queueTimer); queueTimer = null;
      clearTimer(gm.poll); gm.poll = null;
      clearTimer(gmTimer); gmTimer = null;
      clearTimer(storeSearchTimer); storeSearchTimer = null;
      clearTimer(sourceState.retry); sourceState.retry = null;
      stopSteamMedia();
    }

    if (deps.bind !== false) bindEvents();

    return {
      QUICK, CDN, FLABEL, FCLASS, STEAM_TAGS, STEAM_TAG_LIMIT,
      FIRST_DAY_STORAGE_KEY, FIRST_DAY_ITEMS, STORE_CATS, RUNS, META_VERDICT,
      gm, sourceState, libState, androidPending, quest, metaLib,
      get androidApps() { return androidApps; },
      set androidApps(v) { androidApps = Array.isArray(v) ? v : []; },
      get installedPackage() { return installedPackage; },
      set installedPackage(v) { installedPackage = v; },
      loadQueue, installFlatpak,
      firstDayDismissed, dismissFirstDay, renderFirstDay,
      openInstallChooser, installLinkRequest,
      loadOwned, renderChips, renderSteamTagOptions, renderSteamFilters,
      price: p => price(p, esc), regionalPriceText, steamArt: (g, extra) => steamArt(g, extra, esc),
      steamType, steamPrice: g => steamPrice(g, esc), steamOwnership, gameButtons, moreGames, filterGames,
      searchStore, setGameSource, stopSteamMedia, steamMedia, loadSteamHls, selectSteamMedia, steamMediaViewer, renderSteamDetail, openSteamDetail,
      loadSources, storeCard, storeRow, storeEmpty: m => storeEmpty(m, esc), renderCats, renderStore, storeChips, storeCategory, searchSources,
      currentOffer, renderAppDetail, renderAppDetailBody, updateInstall, openStoreApp, loadOfferDetails, installStoreApp,
      changeSource, addSource, decodeLenient, moveLogin, showAndroidTab,
      libCard, openInstalledApp, renderLibrary, loadAndroid, offerTest,
      questSize, loadQuest, metaShareNote, renderMeta, renderMetaApps, loadMeta,
      clearOnSwitch,
      destroy,
    };
  }

  return {
    QUICK,
    CDN,
    FLABEL,
    FCLASS,
    STEAM_TAGS,
    STEAM_TAG_LIMIT,
    FIRST_DAY_STORAGE_KEY,
    FIRST_DAY_ITEMS,
    STORE_CATS,
    GLYPH_VR,
    GLYPH_APP,
    RUNS,
    META_VERDICT,
    regionalPriceText,
    price,
    steamArt,
    steamType,
    steamPrice,
    steamMedia,
    storeCat,
    catIcon,
    storeName,
    storeHue,
    storeInitial,
    storeText,
    storeOpenSource,
    storeKind,
    storePickEligible,
    sourcePage,
    storeImage,
    storeArt,
    storeIcon,
    sourceMark,
    sourceDescription,
    sourceToken,
    storeRuns,
    storeReportDetails,
    detailBadges,
    storeEmpty,
    questSize,
    decodeLenient,
    moveLogin,
    installLinkRequest,
    mount,
    create: mount,
  };
});
