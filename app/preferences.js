// Client choices and desktop window bounds live outside the local server's changing URL/origin.
const fs = require("node:fs");
const path = require("node:path");

const binary = value => value === "0" || value === "1";
// The app version the community card (ui/community-card.js) last showed for.
const version = value => typeof value === "string" && /^\d{1,4}\.\d{1,4}\.\d{1,4}(?:-[0-9A-Za-z.-]{1,32})?$/.test(value);
// The thank-you card (ui/thanks-card.js): distinct local days the app was used, the last
// one counted, and whether it has shown.
const count = value => typeof value === "string" && /^\d{1,5}$/.test(value);
const day = value => typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value);
// The what-next card (ui/what-next-card.js): still waiting for the first connection, or done.
const whatNext = value => value === "pending" || value === "done";
const VALIDATORS = { mvSeparate: binary, padUsed: binary, pcView: binary, communityCardSeen: version,
                     activeDays: count, lastActiveDay: day, thanksCardShown: binary, whatNextCard: whatNext };
const KEYS = Object.keys(VALIDATORS);
const valid = (key, value) => Object.hasOwn(VALIDATORS, key) && VALIDATORS[key](value);

const DEFAULT_WINDOW_BOUNDS = Object.freeze({ width: 1400, height: 950 });
const MIN_WINDOW_BOUNDS = Object.freeze({ width: 760, height: 560 });
const MAX_DIMENSION = 16384;
const MAX_COORD = 32768;

function finiteInt(value) {
  return typeof value === "number" && Number.isFinite(value) ? Math.round(value) : null;
}

function parseWindowBounds(raw) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const width = finiteInt(raw.width);
  const height = finiteInt(raw.height);
  if (width === null || height === null) return null;
  if (width < 200 || height < 200 || width > MAX_DIMENSION || height > MAX_DIMENSION) return null;
  const bounds = { width, height };
  const hasX = raw.x !== undefined;
  const hasY = raw.y !== undefined;
  if (hasX && hasY) {
    const x = finiteInt(raw.x);
    const y = finiteInt(raw.y);
    if (x === null || y === null || Math.abs(x) > MAX_COORD || Math.abs(y) > MAX_COORD) return null;
    bounds.x = x;
    bounds.y = y;
  } else if (hasX || hasY) {
    return null;
  }
  return bounds;
}

function validWorkArea(area) {
  if (!area || typeof area !== "object") return null;
  const x = finiteInt(area.x);
  const y = finiteInt(area.y);
  const width = finiteInt(area.width);
  const height = finiteInt(area.height);
  if (x === null || y === null || width === null || height === null || width <= 0 || height <= 0) return null;
  return { x, y, width, height };
}

function intersectionArea(a, b) {
  const left = Math.max(a.x, b.x);
  const top = Math.max(a.y, b.y);
  const right = Math.min(a.x + a.width, b.x + b.width);
  const bottom = Math.min(a.y + a.height, b.y + b.height);
  if (right <= left || bottom <= top) return 0;
  return (right - left) * (bottom - top);
}

function clampSize(width, height, workArea, min) {
  const minW = Math.min(min.width, workArea.width);
  const minH = Math.min(min.height, workArea.height);
  return {
    width: Math.max(minW, Math.min(width, workArea.width)),
    height: Math.max(minH, Math.min(height, workArea.height)),
  };
}

function clampWindowBounds(
  saved,
  displays = [],
  primaryDisplay = null,
  defaults = DEFAULT_WINDOW_BOUNDS,
  min = MIN_WINDOW_BOUNDS,
) {
  const parsed = parseWindowBounds(saved);
  const areas = (Array.isArray(displays) ? displays : [])
    .map(d => validWorkArea(d && d.workArea))
    .filter(Boolean);
  const primaryArea = validWorkArea(primaryDisplay && primaryDisplay.workArea) || areas[0] || null;
  if (!primaryArea) {
    const base = parsed || defaults;
    return {
      width: Math.max(min.width, Math.min(base.width, MAX_DIMENSION)),
      height: Math.max(min.height, Math.min(base.height, MAX_DIMENSION)),
    };
  }
  if (!parsed || parsed.x === undefined || parsed.y === undefined) {
    const base = parsed || defaults;
    return clampSize(base.width, base.height, primaryArea, min);
  }
  let targetArea = null;
  let bestOverlap = 0;
  const candidates = areas.length ? areas : [primaryArea];
  for (const area of candidates) {
    const overlap = intersectionArea(parsed, area);
    if (overlap > bestOverlap) {
      bestOverlap = overlap;
      targetArea = area;
    }
  }
  if (targetArea) {
    const { width, height } = clampSize(parsed.width, parsed.height, targetArea, min);
    const x = Math.max(targetArea.x, Math.min(parsed.x, targetArea.x + targetArea.width - width));
    const y = Math.max(targetArea.y, Math.min(parsed.y, targetArea.y + targetArea.height - height));
    return { x, y, width, height };
  }
  const { width, height } = clampSize(parsed.width, parsed.height, primaryArea, min);
  return {
    x: primaryArea.x + Math.floor((primaryArea.width - width) / 2),
    y: primaryArea.y + Math.floor((primaryArea.height - height) / 2),
    width,
    height,
  };
}

function preferenceStore(file) {
  function readRaw() {
    try {
      const saved = JSON.parse(fs.readFileSync(file, "utf8"));
      if (!saved || typeof saved !== "object" || Array.isArray(saved)) return {};
      return saved;
    } catch { return {}; }
  }
  function sanitize(raw) {
    const out = Object.fromEntries(KEYS.filter(key => valid(key, raw[key])).map(key => [key, raw[key]]));
    const bounds = parseWindowBounds(raw.windowBounds);
    if (bounds) out.windowBounds = bounds;
    return out;
  }
  function writeAtomically(data) {
    fs.mkdirSync(path.dirname(file), { recursive: true });
    const tmp = `${file}.${process.pid}.tmp`;
    try {
      fs.writeFileSync(tmp, JSON.stringify(data), { mode: 0o600 });
      fs.renameSync(tmp, file);
    } finally {
      try { fs.unlinkSync(tmp); } catch (err) { if (err.code !== "ENOENT") throw err; }
    }
  }
  function read() {
    const raw = readRaw();
    return Object.fromEntries(KEYS.filter(key => valid(key, raw[key])).map(key => [key, raw[key]]));
  }
  function write(key, value) {
    if (!valid(key, value)) throw new Error("无效的首选项");
    const saved = { ...sanitize(readRaw()), [key]: value };
    writeAtomically(saved);
    return true;
  }
  function readWindowBounds() {
    return parseWindowBounds(readRaw().windowBounds);
  }
  function writeWindowBounds(bounds) {
    const parsed = parseWindowBounds(bounds);
    if (!parsed) throw new Error("窗口位置大小无效");
    const saved = { ...sanitize(readRaw()), windowBounds: parsed };
    writeAtomically(saved);
    return true;
  }
  return { read, write, readWindowBounds, writeWindowBounds };
}

module.exports = {
  DEFAULT_WINDOW_BOUNDS,
  MIN_WINDOW_BOUNDS,
  parseWindowBounds,
  clampWindowBounds,
  preferenceStore,
};
