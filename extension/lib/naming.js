/**
 * Naming helpers: site tag, listing id, capture id, Windows-safe path segments and
 * Istanbul timestamps. Pure functions (no chrome.* calls).
 */
import { DEFAULT_SUBFOLDER, LIMITS } from './constants.js';

/** Turkey has used permanent UTC+3 (no DST) since September 2016. */
const ISTANBUL_OFFSET_MS = 3 * 60 * 60 * 1000;

/** Host suffix -> site tag. Tags match the app's ListingSource values where one exists. */
const KNOWN_SITES = Object.freeze([
  ['sahibinden.com', 'sahibinden'],
  ['arabam.com', 'arabam'],
  ['letgo.com', 'letgo'],
  ['renewturkiye.com', 'renew'],
  ['toyota.com.tr', 'toyota'],
  ['otokocikinciel.com', 'otokoc'],
  ['otokoc.com.tr', 'otokoc'],
]);

/** Trailing host labels that are public suffixes rather than a site name. */
const SUFFIX_LABELS = new Set([
  'com', 'net', 'org', 'gov', 'edu', 'mil', 'int', 'info', 'biz', 'name', 'tv', 'io', 'co', 'app',
  'tr', 'gen', 'web', 'bel', 'av', 'k12', 'pol', 'tsk', 'dr', 'bbs', 'tel',
  'uk', 'de', 'eu', 'us',
]);

const UUID_RE = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/gi;

/**
 * Characters Windows forbids in file names, control characters, and what Chrome's downloads API
 * additionally refuses in a path component: "~" and Unicode format characters (zero-width space,
 * BOM, bidi marks...). A refused name would fail every download of the capture.
 */
// eslint-disable-next-line no-control-regex
const ILLEGAL_CHARS_RE = /[<>:"/\\|?*~\u0000-\u001f\u007f\p{Cf}]/gu;
/** Device and shell names Windows/Chrome reserve, alone or before an extension ("con", "con.txt"). */
const RESERVED_NAME_RE = /^(con|prn|aux|nul|clock\$|com[0-9¹²³]|lpt[0-9¹²³])(\..*)?$|^(desktop\.ini|thumbs\.db)$/i;
/** Endings chrome.downloads refuses in any path component (shell-integrated extensions). */
const RESERVED_END_RE = /\.(lnk|local)$/i;

/**
 * Split a date into Istanbul wall-clock parts.
 * @param {Date} date
 * @returns {{y: string, mo: string, d: string, h: string, mi: string, s: string}}
 */
function istanbulParts(date) {
  const t = new Date(date.getTime() + ISTANBUL_OFFSET_MS);
  const pad = (n) => String(n).padStart(2, '0');
  return {
    y: String(t.getUTCFullYear()),
    mo: pad(t.getUTCMonth() + 1),
    d: pad(t.getUTCDate()),
    h: pad(t.getUTCHours()),
    mi: pad(t.getUTCMinutes()),
    s: pad(t.getUTCSeconds()),
  };
}

/**
 * ISO-8601 timestamp in Istanbul time with a fixed "+03:00" offset (same shape as the app's
 * `kelepir.core.timeutil.to_db`).
 * @param {Date} [date]
 * @returns {string} e.g. "2026-11-29T21:30:05+03:00"
 */
export function istanbulIso(date = new Date()) {
  const p = istanbulParts(date);
  return `${p.y}-${p.mo}-${p.d}T${p.h}:${p.mi}:${p.s}+03:00`;
}

/**
 * Compact Istanbul timestamp used at the start of a capture id.
 * @param {Date} [date]
 * @returns {string} e.g. "20261129-213005"
 */
export function captureStamp(date = new Date()) {
  const p = istanbulParts(date);
  return `${p.y}${p.mo}${p.d}-${p.h}${p.mi}${p.s}`;
}

/**
 * Short site tag for a page URL ("sahibinden", "arabam", "renew", ... or the domain label).
 * @param {string} url
 * @returns {string}
 */
export function siteTag(url) {
  let host;
  try {
    host = new URL(url).hostname.toLowerCase().replace(/\.$/, '');
  } catch {
    return 'site';
  }
  for (const [domain, tag] of KNOWN_SITES) {
    if (host === domain || host.endsWith(`.${domain}`)) return tag;
  }
  if (!host || host === 'localhost' || /^[\d.]+$/.test(host) || host.includes(':') || host.startsWith('[')) {
    return 'yerel';
  }
  const labels = host.split('.').filter(Boolean);
  while (labels.length > 1 && SUFFIX_LABELS.has(labels[labels.length - 1])) labels.pop();
  const label = (labels[labels.length - 1] || '').replace(/[^a-z0-9-]/g, '').slice(0, 24);
  return label || 'site';
}

/**
 * Decode a URL path without throwing on malformed escapes.
 * @param {URL} u
 * @returns {string}
 */
function safePath(u) {
  try {
    return decodeURIComponent(u.pathname);
  } catch {
    return u.pathname;
  }
}

/**
 * Listing number parsed from the URL string only (the URL is never fetched).
 * - sahibinden: digits before "/detay" (or the short form /ilan/<digits>)
 * - arabam: trailing id of 8+ digits
 * - others: a UUID in the path (Toyota), else the last run of 5+ digits (Renew, Otokoç, ...)
 * @param {string} url
 * @param {string} [site]
 * @returns {string|null}
 */
export function listingIdFromUrl(url, site = siteTag(url)) {
  let u;
  try {
    u = new URL(url);
  } catch {
    return null;
  }
  const path = safePath(u);
  if (site === 'sahibinden') {
    const m = path.match(/(\d{6,})\/detay(?:\/|$)/) || path.match(/^\/ilan\/(\d{6,})\/?$/);
    return m ? m[1] : null;
  }
  if (site === 'arabam') {
    const m = path.match(/\/(\d{8,})\/?$/);
    return m ? m[1] : null;
  }
  const uuids = path.match(UUID_RE);
  if (uuids) return uuids[uuids.length - 1].toLowerCase();
  const runs = path.match(/\d{5,}/g);
  return runs ? runs[runs.length - 1] : null;
}

/**
 * The listing's own link: link[rel=canonical], then og:url, else location.href. A candidate is
 * used only when it is http(s), on the same site, not the bare home page, and keeps the
 * listing id of location.href when that has one (a canonical pointing at a category page or at
 * another site is ignored).
 * @param {{href: string, canonical?: string|null, og?: Object<string, string>}} page
 * @returns {string}
 */
export function pickPageUrl(page) {
  const href = String(page?.href || '');
  const site = siteTag(href);
  const own = listingIdFromUrl(href, site);
  let ownPath = '/';
  try {
    ownPath = new URL(href).pathname;
  } catch {
    return href;
  }
  for (const raw of [page?.canonical, page?.og?.['og:url']]) {
    if (typeof raw !== 'string' || !raw.trim()) continue;
    let u;
    try {
      u = new URL(raw.trim(), href);
    } catch {
      continue;
    }
    if (u.protocol !== 'http:' && u.protocol !== 'https:') continue;
    u.hash = '';
    const url = u.href;
    if (url.length > 2000 || siteTag(url) !== site) continue;
    if (u.pathname === '/' && ownPath !== '/') continue;
    if (own && listingIdFromUrl(url, site) !== own) continue;
    return url;
  }
  return href;
}

/**
 * Make one path segment safe for Windows and chrome.downloads: strips < > : " / \ | ? * ~,
 * control and format characters, trims, cuts to `maxLen`, removes leading/trailing dots and
 * spaces and avoids reserved names ("con" -> "con_", "con.txt" -> "con_.txt", "a.lnk" -> "a.lnk_").
 * @param {string} name
 * @param {number} [maxLen]
 * @returns {string} possibly empty
 */
export function sanitizeSegment(name, maxLen = LIMITS.captureIdMaxChars) {
  let s = String(name ?? '')
    .replace(ILLEGAL_CHARS_RE, '')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, maxLen)
    .replace(/[. ]+$/, '')
    .replace(/^[. ]+/, '');
  if (RESERVED_NAME_RE.test(s)) s = s.replace(/^[^.]*/, (stem) => `${stem}_`);
  if (RESERVED_END_RE.test(s)) s = `${s}_`;
  return s;
}

/**
 * Capture folder name: yyyyMMdd-HHmmss_<site>[_<listing id>], Windows-safe, <= 80 chars.
 * @param {{date: Date, site: string, listingId?: string|null, maxChars?: number}} args
 * @returns {string}
 */
export function makeCaptureId({ date, site, listingId = null, maxChars = LIMITS.captureIdMaxChars }) {
  const parts = [captureStamp(date), site || 'site'];
  if (listingId) parts.push(listingId);
  return sanitizeSegment(parts.join('_'), maxChars);
}

/**
 * Normalise the user's subfolder setting to a relative "a/b" path inside Chrome's download
 * folder. A pasted absolute path is accepted when it contains a Downloads/İndirilenler segment
 * (the part after it is kept).
 * @param {string} input
 * @returns {string|null} normalised path, DEFAULT_SUBFOLDER for empty input, null if invalid
 */
export function normalizeSubfolder(input) {
  let raw = String(input ?? '').trim();
  if (!raw) return DEFAULT_SUBFOLDER;
  // "C:\...", "\\server\...", "~/..." and "%USERPROFILE%\..." (the form spec 0.5 uses for the
  // watch folder) are absolute; a single leading "/" is read as relative.
  const isAbsolute = /^[a-z]:/i.test(raw) || raw.startsWith('\\\\') || raw.startsWith('~') || /^%[^%\\/]+%/.test(raw);
  if (isAbsolute) {
    const m = raw.match(/[\\/](?:downloads|indirilenler|İndirilenler)[\\/]+(.*)$/i);
    if (!m) return null;
    raw = m[1];
  }
  const segments = raw
    .split(/[\\/]+/)
    .map((s) => sanitizeSegment(s, 60))
    .filter((s) => s.length > 0);
  // "Downloads/Kelepir/gelen" typed as a relative path: the download folder is already the root.
  if (segments.length > 1 && /^(downloads|indirilenler|İndirilenler)$/i.test(segments[0])) segments.shift();
  if (!segments.length) return isAbsolute ? null : DEFAULT_SUBFOLDER;
  return segments.slice(0, 5).join('/');
}

/**
 * Join relative path parts with "/" (chrome.downloads accepts "/" on every platform).
 * @param {...string} parts
 * @returns {string}
 */
export function joinPath(...parts) {
  return parts.filter((p) => p).join('/');
}

/**
 * Last component of a Windows or POSIX path.
 * @param {string} path
 * @returns {string}
 */
export function basename(path) {
  return String(path ?? '').split(/[\\/]/).pop() || '';
}
