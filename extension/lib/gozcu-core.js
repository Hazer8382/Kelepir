/**
 * Gözcü (watcher) mode, pure part: which sites may be watched, settings, per-tab intervals, active
 * hours, alarm spacing, new-row bookkeeping, wall classification and the status file. No chrome.*
 * calls, so the popup, the service worker and the tests share it.
 */
import { GOZCU, GOZCU_SITES, GOZCU_STATE_LABELS, GOZCU_STATES, WALL_MESSAGES, WALL_PATTERNS } from './constants.js';
import { photoExtFromUrl } from './photos.js';
import { istanbulIso, sanitizeSegment } from './naming.js';

/** Turkish user messages of the Gözcü (popup and worker). */
export const GOZCU_MESSAGES = Object.freeze({
  notSite: 'Gözcü yalnız sahibinden ve arabam arama sayfalarında çalışır.',
  noPermission: 'Bu site için izin yok. Gözcü bölümünde "Bu sekmeyi izle"ye tıklayıp izin ver.',
  permissionDenied: 'Site izni verilmedi; Gözcü bu sekmeyi izleyemez.',
  noTab: 'Sekme bulunamadı.',
  tabClosed: 'Sekme kapatıldı. Arama sayfasını yeniden açıp "Bu sekmeyi izle"ye tıkla ya da izlemeyi durdur.',
  tabMissing: 'Sekme bulunamadı (tarayıcı yeniden mi başladı?). Arama sayfasını açıp "Bu sekmeyi izle"ye tıkla.',
  moved: 'Sekmede başka bir sayfa açık. Arama sayfasına dönüp "Yeniden başlat"a tıkla.',
  notList: 'Bu sayfa bir arama sonuç listesi değil. Filtreli aramayı (en yeni ilanlar önce) açıp tekrar dene.',
  noRows: 'Sayfada ilan satırı bulunamadı (arama boş olabilir ya da sayfa okunamadı); Gözcü denemeye devam ediyor.',
  network: 'Sayfa açılmadı (bağlantı ya da tarayıcı hata sayfası); Gözcü bir sonraki turda yeniden dener.',
  stopped: 'İzleme durduruldu.',
  notWatched: 'Bu sekme izlenmiyor.',
  tooSoon: 'Bu sekme az önce yenilendi; bir dakika sonra tekrar dene.',
  verifyFirst: 'Bu sekmede doğrulama bekleniyor: önce sayfada çöz, sonra "Yeniden başlat".',
  badSettings: 'Saatleri SS:DD biçiminde yaz (örn. 07:00 ve 24:00).',
  badInterval: 'Aralığı dakika olarak yaz (5–60).',
});

/** Error codes after which the tab keeps its alarm (retried next round); others need the user. */
const RETRY_CODES = new Set(['network', 'no-rows', 'save', 'load', 'script']);

/** Order in which strong wall signals are named (the most specific first). */
const WALL_ORDER = ['cloudflare', 'turnstile', 'captcha', 'access-denied', 'login', 'verify-text', 'http'];

/** Turkey has used permanent UTC+3 since September 2016 (same as naming.js). */
const ISTANBUL_OFFSET_MS = 3 * 60 * 60 * 1000;

/**
 * The Gözcü site of a URL (https and the site's domain or a subdomain), or null.
 * @param {string|undefined|null} url
 * @param {ReadonlyArray<{tag: string, label: string, domain: string, origin: string}>} [sites]
 * @returns {{tag: string, label: string, domain: string, origin: string}|null}
 */
export function gozcuSiteOf(url, sites = GOZCU_SITES) {
  let u;
  try {
    u = new URL(String(url || ''));
  } catch {
    return null;
  }
  const host = u.hostname.toLowerCase().replace(/\.$/, '');
  for (const site of sites) {
    const scheme = `${site.origin.split('://')[0]}:`;
    if (u.protocol !== scheme) continue;
    if (host === site.domain || host.endsWith(`.${site.domain}`)) return site;
  }
  return null;
}

/**
 * The Gözcü site with this tag, or null.
 * @param {string} tag
 * @param {ReadonlyArray<{tag: string}>} [sites]
 */
export function siteByTag(tag, sites = GOZCU_SITES) {
  return sites.find((s) => s.tag === tag) || null;
}

/**
 * "07:30" -> 450 (minutes after midnight); "24:00" -> 1440; null for anything else.
 * @param {unknown} text
 * @returns {number|null}
 */
export function parseClock(text) {
  const m = String(text ?? '').trim().match(/^(\d{1,2})[:.](\d{2})$/);
  if (!m) return null;
  const h = Number(m[1]);
  const min = Number(m[2]);
  if (min > 59 || h > 24 || (h === 24 && min !== 0)) return null;
  return h * 60 + min;
}

/** 450 -> "07:30". */
function clockText(minutes) {
  return `${String(Math.floor(minutes / 60)).padStart(2, '0')}:${String(minutes % 60).padStart(2, '0')}`;
}

/**
 * @typedef {{activeStart: string, activeEnd: string}} GozcuSettings
 */

/**
 * Settings with defaults: active hours "HH:MM" (default 07:00-24:00); invalid clock values fall
 * back to the defaults. The refresh interval is no longer a global setting (1.3, U20): every
 * watched tab has its own (intervalOf); an `intervalMin` left over from 1.2 is dropped.
 * @param {unknown} raw
 * @returns {GozcuSettings}
 */
export function normalizeGozcuSettings(raw) {
  const o = raw && typeof raw === 'object' ? /** @type {Record<string, unknown>} */ (raw) : {};
  const start = parseClock(o.activeStart);
  const end = parseClock(o.activeEnd);
  return {
    activeStart: start === null || start === 1440 ? GOZCU.defaultActiveStart : clockText(start),
    activeEnd: end === null ? GOZCU.defaultActiveEnd : clockText(end),
  };
}

/**
 * A refresh interval in whole minutes within 5..60; `fallback` for an empty or invalid value.
 * @param {unknown} value
 * @param {number} [fallback]
 * @returns {number}
 */
export function normalizeInterval(value, fallback = GOZCU.defaultIntervalMin) {
  if (value === '' || value === null || value === undefined || typeof value === 'boolean') return fallback;
  const n = Number(value);
  if (!Number.isFinite(n)) return fallback;
  return Math.min(GOZCU.maxIntervalMin, Math.max(GOZCU.minIntervalMin, Math.round(n)));
}

/**
 * Default interval of a site (U20: sahibinden and arabam 20 minutes).
 * @param {string} tag
 * @param {ReadonlyArray<{tag: string, intervalMin?: number}>} [sites]
 * @returns {number}
 */
export function siteInterval(tag, sites = GOZCU_SITES) {
  return normalizeInterval(siteByTag(tag, sites)?.intervalMin, GOZCU.defaultIntervalMin);
}

/**
 * The refresh interval of a watched tab: its own setting, else its site's default.
 * @param {{site?: string, intervalMin?: number}} watch
 * @param {ReadonlyArray<{tag: string, intervalMin?: number}>} [sites]
 * @returns {number}
 */
export function intervalOf(watch, sites = GOZCU_SITES) {
  return normalizeInterval(watch?.intervalMin, siteInterval(String(watch?.site || ''), sites));
}

/**
 * Minutes after midnight, Istanbul time.
 * @param {Date} date
 * @returns {number}
 */
export function istanbulMinutes(date) {
  const t = new Date(date.getTime() + ISTANBUL_OFFSET_MS);
  return t.getUTCHours() * 60 + t.getUTCMinutes();
}

/**
 * Inside the active hours (Istanbul time)? start < end: start <= t < end; start > end runs over
 * midnight (22:00-06:00); start == end (or 00:00-24:00) means all day.
 * @param {Date} date
 * @param {GozcuSettings} settings
 * @returns {boolean}
 */
export function inActiveHours(date, settings) {
  const s = normalizeGozcuSettings(settings);
  const start = parseClock(s.activeStart);
  const end = parseClock(s.activeEnd);
  const t = istanbulMinutes(date);
  if (start === end || (start === 0 && end === 1440)) return true;
  return start < end ? t >= start && t < end : t >= start || t < end;
}

/**
 * Fixed, spaced first alarms for the watched tabs, each with its own interval: tab k of n refreshes
 * first at now + (k + 1) * interval_k / n, then every interval_k minutes (no randomness). With one
 * interval for all tabs they are spaced evenly over it.
 * @param {number[]} intervals  minutes per tab, stagger order
 * @param {number} nowMs
 * @returns {number[]} epoch milliseconds
 */
export function staggerPlan(intervals, nowMs) {
  const list = (Array.isArray(intervals) ? intervals : []).map((m) => normalizeInterval(m));
  const n = list.length;
  return list.map((minutes, k) => Math.round(nowMs + (minutes * 60_000 * (k + 1)) / n));
}

/** @param {number} tabId */
export function alarmName(tabId) {
  return `${GOZCU.tabAlarmPrefix}${tabId}`;
}

/**
 * Tab id of a Gözcü tab alarm, or null for other alarms.
 * @param {string} name
 * @returns {number|null}
 */
export function tabIdFromAlarm(name) {
  const s = String(name || '');
  if (!s.startsWith(GOZCU.tabAlarmPrefix)) return null;
  const id = Number(s.slice(GOZCU.tabAlarmPrefix.length));
  return Number.isInteger(id) ? id : null;
}

/**
 * Same search: origin + path + query (the #hash ignored).
 * @param {string|undefined} url
 * @returns {string}
 */
export function searchKey(url) {
  try {
    const u = new URL(String(url || ''));
    return `${u.origin}${u.pathname}${u.search}`;
  } catch {
    return '';
  }
}

/**
 * Same page: origin + path (filters and paging in the query may change).
 * @param {string|undefined} url
 * @returns {string}
 */
export function pathKey(url) {
  try {
    const u = new URL(String(url || ''));
    return `${u.origin}${u.pathname.replace(/\/+$/, '')}`;
  } catch {
    return '';
  }
}

/**
 * Whether the watch keeps its alarm in this state (watching, paused, or a transient error).
 * @param {{state: string, errorCode?: string|null}} watch
 * @returns {boolean}
 */
export function keepsAlarm(watch) {
  if (watch.state === GOZCU_STATES.watching || watch.state === GOZCU_STATES.paused) return true;
  return watch.state === GOZCU_STATES.error && RETRY_CODES.has(String(watch.errorCode || ''));
}

/**
 * Whether the user has to restart the watch (verification wall, or an error that stopped it).
 * @param {{state: string, errorCode?: string|null}} watch
 * @returns {boolean}
 */
export function needsRestart(watch) {
  return watch.state === GOZCU_STATES.verify || (watch.state === GOZCU_STATES.error && !keepsAlarm(watch));
}

/** Popup label of a state id. */
export function stateLabel(state) {
  return GOZCU_STATE_LABELS[state] || String(state || '');
}

/**
 * Hits (new rows) of the last 24 hours: [[epoch ms, count], ...] newest last.
 * @param {Array<[number, number]>|undefined} hits
 * @param {number} nowMs
 * @returns {Array<[number, number]>}
 */
export function pruneHits(hits, nowMs) {
  return (Array.isArray(hits) ? hits : [])
    .filter((h) => Array.isArray(h) && Number(h[0]) > nowMs - GOZCU.hitsWindowMs && Number(h[0]) <= nowMs + 60_000)
    .map((h) => [Number(h[0]), Math.max(0, Math.floor(Number(h[1]) || 0))]);
}

/** Sum of the counts in `hits` within the last 24 hours. */
export function hitsTotal(hits, nowMs) {
  return pruneHits(hits, nowMs).reduce((sum, h) => sum + h[1], 0);
}

/**
 * Seen ids after adding `ids` (oldest first; capped, the oldest dropped).
 * @param {string[]} seen
 * @param {string[]} ids
 * @param {number} [cap]
 * @returns {string[]}
 */
export function mergeSeen(seen, ids, cap = GOZCU.seenCap) {
  const out = (Array.isArray(seen) ? seen : []).filter((s) => typeof s === 'string');
  const known = new Set(out);
  for (const id of ids || []) {
    const s = String(id || '');
    if (!s || known.has(s)) continue;
    known.add(s);
    out.push(s);
  }
  return out.length > cap ? out.slice(out.length - cap) : out;
}

/**
 * Seen-list entry of a row: the listing id plus the digits of its price ("1310352801|1150000"),
 * so a row whose price changed is sent again (the app re-evaluates it; a price drop is news).
 * A row without a readable price keeps the bare id.
 * @param {{key?: string, price?: string}} row
 * @returns {string}
 */
export function seenToken(row) {
  const key = String(row?.key || '');
  const digits = String(row?.price || '').replace(/\D+/g, '');
  return key && digits ? `${key}|${digits}` : key;
}

/**
 * Rows not in `seen` (page order; one row per id): listings never seen on this site, and seen
 * listings whose price changed since they were sent (see seenToken). A bare id in `seen` (a row
 * that had no price) counts as seen at any price.
 * @template {{key: string, price?: string}} R
 * @param {R[]} rows
 * @param {Iterable<string>} seen
 * @returns {R[]}
 */
export function newRows(rows, seen) {
  const known = new Set(seen);
  const keys = new Set();
  const out = [];
  for (const row of rows || []) {
    const key = String(row?.key || '');
    if (!key || keys.has(key)) continue;
    keys.add(key);
    if (known.has(key) || known.has(seenToken(row))) continue;
    out.push(row);
  }
  return out;
}

/**
 * Thumbnails to download: the first `max` new rows that show a picture, one per picture URL
 * (a shared placeholder is skipped), named foto-<listing id>.<ext>.
 * @param {Array<{key: string, thumb?: string}>} rows
 * @param {number} [max]
 * @returns {Array<{key: string, url: string, stem: string, ext: string}>}
 */
export function planThumbs(rows, max = GOZCU.maxThumbs) {
  const out = [];
  const urls = new Set();
  for (const row of rows || []) {
    if (out.length >= max) break;
    const url = String(row?.thumb || '');
    const id = sanitizeSegment(String(row?.key || ''), 60);
    if (!/^https?:\/\//i.test(url) || !id || urls.has(url)) continue;
    urls.add(url);
    out.push({ key: row.key, url, stem: `foto-${id}`, ext: photoExtFromUrl(url) || '.jpg' });
  }
  return out;
}

/**
 * Extra sayfa.txt header lines of a Gözcü capture.
 * @param {boolean} baseline  first scan of this watch (the app evaluates the rows quietly)
 * @returns {string[]}
 */
export function gozcuHeader(baseline) {
  return baseline ? ['Gözcü: evet', 'Gözcü ilk tarama: evet'] : ['Gözcü: evet'];
}

/**
 * Wall signal for a login / verification URL (the tab URL, which may differ from the page's own
 * location when a redirect is still running).
 * @param {string|undefined} url
 * @returns {Array<{kind: string, strong: boolean, detail: string}>}
 */
export function urlSignals(url) {
  let u;
  try {
    u = new URL(String(url || ''));
  } catch {
    return [];
  }
  let path = u.pathname;
  try {
    path = decodeURIComponent(path);
  } catch {
    // keep the encoded path
  }
  const folded = path.toLocaleLowerCase('tr').replace(/ı/g, 'i').normalize('NFD').replace(/[̀-ͯ]/g, '');
  const out = [];
  if (new RegExp(WALL_PATTERNS.loginPath).test(folded)) out.push({ kind: 'login', strong: true, detail: u.pathname });
  if (/[?&](?:__cf_chl_[a-z_]+|cf_chl_[a-z_]+)=/i.test(u.search)) out.push({ kind: 'cloudflare', strong: true, detail: '__cf_chl' });
  return out;
}

/**
 * Is the page a wall? A strong signal is one by itself; with `rows` given, a weak signal counts
 * when the page has no rows, and so does an empty page after a refresh that had rows. Without
 * `rows` (before parsing) only strong signals are checked.
 * @param {{signals?: Array<{kind: string, strong: boolean, detail?: string}>, rows?: number|null,
 *   hadRows?: boolean}} args
 * @returns {{kind: string, message: string}|null}
 */
export function classifyWall({ signals = [], rows = null, hadRows = false }) {
  const rank = (s) => {
    const i = WALL_ORDER.indexOf(s.kind);
    return i < 0 ? WALL_ORDER.length : i;
  };
  const describe = (s) => {
    const base = WALL_MESSAGES[s.kind] || WALL_MESSAGES['verify-text'];
    return s.kind === 'http' && s.detail ? `${base} (${s.detail})` : base;
  };
  const strong = signals.filter((s) => s && s.strong).sort((a, b) => rank(a) - rank(b));
  if (strong.length) return { kind: strong[0].kind, message: describe(strong[0]) };
  if (rows === null || rows === undefined || rows > 0) return null;
  const weak = signals.filter((s) => s && !s.strong).sort((a, b) => rank(a) - rank(b));
  if (weak.length) return { kind: weak[0].kind, message: describe(weak[0]) };
  if (hadRows) return { kind: 'no-rows', message: WALL_MESSAGES['no-rows'] };
  return null;
}

/**
 * @typedef {Object} Watch
 * @property {number} tabId
 * @property {number} windowId
 * @property {string} site          Gözcü site tag
 * @property {string} url           the watched search (last page URL that had rows)
 * @property {string} state         GOZCU_STATES value
 * @property {string} stateSince    ISO-8601 +03:00
 * @property {string|null} errorCode
 * @property {string|null} error    Turkish
 * @property {boolean} baselineDone the first scan was sent (quietly)
 * @property {string|null} lastRefresh
 * @property {number} lastRows      rows read on the last refresh
 * @property {Array<[number, number]>} hits  new rows of the last 24 h
 * @property {string} startedAt
 * @property {number} order         stagger order
 * @property {number} [intervalMin] refresh interval of this tab (1.3; missing = the site default)
 * @property {string|null} [away]   1.3: the page the Gözcü itself opened in this tab (a listing or
 *   result page 2-3) and has not come back from yet; null on the saved search
 * @property {boolean} [pageNext]   1.3: read pages 2-3 at the next refresh (a restart found page 1 all new)
 */

/**
 * A new watch record (refresh interval: the site default).
 * @param {{tabId: number, windowId: number, site: string, url: string, nowIso: string, order: number,
 *   intervalMin?: number}} args
 * @returns {Watch}
 */
export function newWatch({ tabId, windowId, site, url, nowIso, order, intervalMin = siteInterval(site) }) {
  return {
    tabId,
    windowId,
    site,
    url: String(url || '').split('#')[0],
    state: GOZCU_STATES.watching,
    stateSince: nowIso,
    errorCode: null,
    error: null,
    baselineDone: false,
    lastRefresh: null,
    lastRows: 0,
    hits: [],
    startedAt: nowIso,
    order,
    intervalMin: normalizeInterval(intervalMin),
    away: null,
    pageNext: false,
  };
}

/** A Chrome manifest version: one to four dot-separated integers ("1.3.2"). */
const VERSION_RE = /^\d{1,5}(?:\.\d{1,5}){0,3}$/;

/**
 * @typedef {{version: string, seenAt: number, reloadedAt?: number}} PendingUpdate  (storage.local gozcuUpdate)
 */

/**
 * Self-update of an unpacked copy (1.3.2): what to do after reading the version of manifest.json in
 * the extension folder. A version different from the running one (newer or older) is reloaded only
 * when an earlier check already saw it at least `settleMs` before (a folder still being copied is
 * never loaded half-way) and no other job waits (`busy`); the same version is not reloaded again
 * within `retryMs` (never a reload loop). An unreadable manifest changes nothing; the running
 * version on disk clears the record.
 * @param {{running: string, disk: unknown, pending: PendingUpdate|null|undefined, nowMs: number,
 *   settleMs: number, retryMs: number, busy: boolean}} args
 * @returns {{action: 'none'|'wait'|'reload', pending: PendingUpdate|null}}
 */
export function updateDecision({ running, disk, pending, nowMs, settleMs, retryMs, busy }) {
  const known = pending && typeof pending === 'object' && typeof pending.version === 'string' ? pending : null;
  const version = typeof disk === 'string' && VERSION_RE.test(disk.trim()) ? disk.trim() : null;
  if (!version) return { action: 'none', pending: known };
  if (version === running) return { action: 'none', pending: null };
  if (!known || known.version !== version || !Number.isFinite(Number(known.seenAt))) {
    return { action: 'wait', pending: { version, seenAt: nowMs } };
  }
  if (Number.isFinite(Number(known.reloadedAt)) && nowMs - Number(known.reloadedAt) < retryMs) return { action: 'none', pending: known };
  if (busy || nowMs - Number(known.seenAt) < settleMs) return { action: 'wait', pending: known };
  return { action: 'reload', pending: { version, seenAt: Number(known.seenAt), reloadedAt: nowMs } };
}

/**
 * gozcu-durum.json (schema kelepir-gozcu/1, FORMAT.md "Gözcü status"). 1.3 adds per tab its
 * `interval_min`, `next_refresh` (the alarm's time) and the listing-page reading of its site:
 * `details_1h` (pages read in the last hour) and `details_waiting` (listings still queued); the
 * top-level `interval_min` is the shortest tab interval (null without tabs). 1.3.2: `updated_from`,
 * the version the extension ran before an update (also its own self-update), in the first status
 * after it; null otherwise. 1.3.3: `screenshot_permission`, whether the optional <all_urls>
 * permission for the page screenshots is granted. 1.4: `request_results`, the outcomes of the user's link
 * requests since the previous status capture (gozcu-plan.js requestResult; `[]` when none).
 * @param {{watches: Watch[], settings: GozcuSettings, capturedAt: string, reason: string,
 *   inHours: boolean, version: string, nowMs: number, sites?: typeof GOZCU_SITES,
 *   alarms?: Map<number, number>, visits?: Record<string, number>, waiting?: Record<string, number>,
 *   updatedFrom?: string|null, screenshotPermission?: boolean, requestResults?: object[]}} args
 *   alarms: tab id -> scheduled epoch ms; visits / waiting: per site tag
 * @returns {Object}
 */
export function buildStatus({
  watches, settings, capturedAt, reason, inHours, version, nowMs, sites = GOZCU_SITES, alarms = new Map(), visits = {},
  waiting = {}, updatedFrom = null, screenshotPermission = false, requestResults = [],
}) {
  const s = normalizeGozcuSettings(settings);
  const ordered = [...watches].sort((a, b) => a.order - b.order);
  const intervals = ordered.map((w) => intervalOf(w, sites));
  return {
    schema: GOZCU.statusSchema,
    captured_at: capturedAt,
    reason,
    active: watches.length > 0,
    in_active_hours: Boolean(inHours),
    interval_min: intervals.length ? Math.min(...intervals) : null,
    active_hours: { start: s.activeStart, end: s.activeEnd },
    heartbeat_min: GOZCU.heartbeatMin,
    tabs: ordered.map((w, i) => {
      const next = alarms instanceof Map ? Number(alarms.get(w.tabId)) : NaN;
      return {
        site: w.site,
        url: w.url,
        state: w.state,
        last_refresh: w.lastRefresh || null,
        new_rows_24h: hitsTotal(w.hits, nowMs),
        error: w.error || null,
        rows: Number(w.lastRows) || 0,
        state_since: w.stateSince || null,
        interval_min: intervals[i],
        next_refresh: Number.isFinite(next) ? istanbulIso(new Date(next)) : null,
        details_1h: Number(visits[w.site]) || 0,
        details_waiting: Number(waiting[w.site]) || 0,
      };
    }),
    extension_version: version,
    updated_from: typeof updatedFrom === 'string' && updatedFrom ? updatedFrom : null,
    screenshot_permission: screenshotPermission === true,
    request_results: Array.isArray(requestResults) ? requestResults : [],
  };
}
