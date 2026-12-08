/**
 * Gözcü 1.3, pure part of the listing-page reading and the paging (docs/decisions.md U20): which new
 * result rows are worth opening (the user's model list, lib/models-whitelist.js), the per-site queue
 * of listings still to read, the caps, the address of result pages 2-3 and the wall verdict of a
 * listing page; 1.3.2: the names of its two screenshots and the options of the damage-section
 * finder. No chrome.* calls, so the worker, the popup and the tests share it.
 */
import {
  DAMAGE_PARTS, DAMAGE_SECTION_SOURCE, DAMAGE_STATUSES, DETAIL_TAB_DAMAGE_SOURCE, DETAIL_TAB_DENY_SOURCE, DETAIL_TAB_SOURCE, GOZCU,
  GOZCU_SITES, REPORT_IMAGE_DENY_SOURCE, REPORT_IMAGE_SOURCE, REPORT_IMAGE_TEXT_SOURCE, REPORT_LINK_SOURCE,
} from './constants.js';
import { classifyWall, gozcuSiteOf, siteByTag } from './gozcu-core.js';
import { MODEL_WHITELIST } from './models-whitelist.js';

/** sayfa.txt header line of a listing page the Gözcü opened by itself (FORMAT.md "Gözcü detay"). */
export const DETAIL_HEADER = 'Gözcü detay: evet';

/**
 * The screenshots of a listing page the Gözcü opened (1.3.2 top / damage, 1.6 the ekspertiz part when
 * it is not on the damage screenshot already), named in the app's photo range
 * (`foto-<1-3 digits>.<ext>`, src/kelepir/ingest/capture.py _PHOTO_RE) so the app takes them as photos
 * without a change; 91-99 are reserved for page screenshots (gallery photos are foto-01 ... foto-15).
 */
export const SHOT_FILES = Object.freeze({ top: 'foto-91.jpg', damage: 'foto-92.jpg', ekspertiz: 'foto-93.jpg' });

/**
 * 1.6: pictures of the listing's own ekspertiz report the page shows or links (PageExtract.reportImages),
 * downloaded like the photos into the reserved range after the screenshots (the extension follows the
 * response's MIME type). The app gives foto-92 ... foto-96 to the AI first.
 */
export const REPORT_IMAGE_STEMS = Object.freeze(['foto-94', 'foto-95', 'foto-96']);

/**
 * 1.6: options of the injected openSections 'list' (page-sections.js): which of the listing page's
 * tabs are opened.
 * @param {number} maxControls
 * @returns {import('./page-sections.js').SectionTabOptions}
 */
export function tabListOptions(maxControls) {
  return {
    action: 'list', tabPattern: DETAIL_TAB_SOURCE, damagePattern: DETAIL_TAB_DAMAGE_SOURCE, denyPattern: DETAIL_TAB_DENY_SOURCE,
    maxControls,
  };
}

/**
 * 1.6: the opened tabs' texts worth keeping in sayfa.txt ("AÇILAN SEKMELER"): not empty, not already
 * in the page text or a hidden section the readers kept, within the per-tab and total caps.
 * @param {Array<{label: string, text: string}>} opened
 * @param {{text?: string, hidden?: string[]}} page
 * @param {{perTab: number, total: number}} caps
 * @returns {Array<{label: string, text: string}>}
 */
export function keptTabTexts(opened, page, { perTab, total }) {
  const norm = (s) => String(s || '').replace(/\s+/g, ' ').trim().toLocaleLowerCase('tr');
  const known = [norm(page.text), ...(page.hidden || []).map(norm)];
  const out = [];
  let budget = total;
  for (const { label, text } of opened || []) {
    const t = String(text || '').trim().slice(0, perTab);
    const key = norm(t);
    if (!key || budget <= 0 || known.some((k) => k.includes(key))) continue;
    out.push({ label: String(label || ''), text: t.slice(0, budget) });
    budget -= Math.min(t.length, budget);
    known.push(key);
  }
  return out;
}

/**
 * Options of the injected focusSection for the damage section (page-scripts.js): the readers' own
 * diagram classes, damage titles and report-link pattern.
 * @returns {import('./page-scripts.js').SectionOptions}
 */
export function sectionOptions() {
  return {
    action: 'damage',
    damageParts: { ...DAMAGE_PARTS },
    damageStatuses: DAMAGE_STATUSES.map(([source, label]) => [source, label]),
    titlePattern: DAMAGE_SECTION_SOURCE,
    reportPattern: REPORT_LINK_SOURCE,
    maxTitleChars: 80,
    maxBoxRatio: 0.9,
    topMarginRatio: 0.12,
  };
}

/**
 * 1.6: options of the injected focusSection for the listing's ekspertiz part (a report picture, an
 * embedded report viewer, an "Ekspertiz Raporu" title), photographed as foto-93 when the damage
 * screenshot does not show it already.
 * @returns {import('./page-scripts.js').SectionOptions}
 */
export function reportSectionOptions() {
  return {
    ...sectionOptions(),
    action: 'report',
    reportTitlePattern: '(?:^|[^a-zçğıöşü])e[kx]s?pertiz(?:\\W*(?:rapor|bilgi|sonu[cç]|detay|belge)|\\s*$)',
    reportImagePattern: REPORT_IMAGE_SOURCE,
    reportImageText: REPORT_IMAGE_TEXT_SOURCE,
    reportImageDeny: REPORT_IMAGE_DENY_SOURCE,
  };
}

const TIER_RANK = Object.freeze({ P1: 1, P2: 2, P3: 3, P4: 4 });

/** Combining marks U+0300-U+036F (the accents NFD splits off: ş -> s, ğ -> g, é -> e). */
const COMBINING_RE = new RegExp(`[${String.fromCharCode(0x300)}-${String.fromCharCode(0x36f)}]`, 'g');

/**
 * Comparison form: Turkish lower case, ASCII letters and digits, one space between tokens
 * ("Mégane 1.3 TCe" -> "megane 1 3 tce"). tools/make_whitelist.py folds the list the same way.
 * @param {unknown} text
 * @returns {string}
 */
export function foldWords(text) {
  return String(text ?? '').toLocaleLowerCase('tr').replace(/ı/g, 'i').normalize('NFD').replace(COMBINING_RE, '')
    .replace(/[^a-z0-9]+/g, ' ')
    .trim();
}

/**
 * True when the folded `phrase` occurs in the folded `text` on token boundaries (never a raw substring).
 * @param {string} text
 * @param {string} phrase
 * @returns {boolean}
 */
export function hasWords(text, phrase) {
  return Boolean(phrase) && ` ${text} `.includes(` ${phrase} `);
}

/**
 * Words of a URL path (its slug names make and model on the marketplaces:
 * "/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-...-1310352801/detay").
 * @param {string} url
 * @returns {string} folded
 */
export function slugWords(url) {
  let path = '';
  try {
    path = new URL(String(url || '')).pathname;
  } catch {
    return '';
  }
  try {
    path = decodeURIComponent(path);
  } catch {
    // keep the encoded path
  }
  return foldWords(path);
}

/**
 * Folded text a result row is matched on: its title and the words of its link.
 * @param {{title?: string, url?: string}} row
 * @returns {string}
 */
export function rowText(row) {
  return foldWords(`${row?.title || ''} ${slugWords(row?.url)}`);
}

/** @param {{year?: string}} row @returns {number|null} */
export function rowYear(row) {
  const m = String(row?.year || '').match(/(?<!\d)(19[5-9]\d|20[0-4]\d)(?!\d)/);
  return m ? Number(m[1]) : null;
}

/** @param {{price?: string}} row @returns {number|null} TL ("1.150.000 TL" -> 1150000) */
export function rowPrice(row) {
  const digits = String(row?.price || '').replace(/\D+/g, '');
  return digits && digits.length <= 10 ? Number(digits) : null;
}

/** A row km above this is a misread (a price or a phone number in the km column): ignored. */
export const MAX_ROW_KM = 2_000_000;

/**
 * The row's own km column ("85.000 km" -> 85000; page-list.js reads it only from the row's km
 * column or km-labelled text, never from the title).
 * @param {{km?: string, kilometre?: string}} row
 * @returns {number|null} null when missing or implausible (> MAX_ROW_KM)
 */
export function rowKm(row) {
  const digits = String(row?.km || row?.kilometre || '').replace(/\D+/g, '');
  if (!digits || digits.length > 7) return null;
  const km = Number(digits);
  return km <= MAX_ROW_KM ? km : null;
}

const tierRank = (tier) => TIER_RANK[tier] || 9;

/**
 * The user's model-list entry a result row belongs to, or null. A row matches a family when one of
 * its model words is in the row's title or link (a make the row names must be that family's make),
 * its model year (when shown) is inside the family's years, and no X model name of the list matches
 * ("Corolla Cross") and no excluded engine word ("1.0", "999 cc"; U23) is in the row. Engine words
 * decide between families of one model (a "1.5" Corolla row is the P2 family, a "1.8 Hybrid" one the
 * favourite P1 family); without one the best tier counts and the row is a favourite only when every
 * matching family is one. `kmMax` (U26) is the highest km limit of the families the row may belong
 * to (null = no limit), so a row whose engine the title does not name is never skipped too early.
 * @param {{title?: string, url?: string, year?: string}} row
 * @param {typeof MODEL_WHITELIST} [list]
 * @returns {{family: string, model: string, tier: string, favourite: boolean, kmMax: number|null}|null}
 */
export function matchModel(row, list = MODEL_WHITELIST) {
  const text = rowText(row);
  const entries = Array.isArray(list?.entries) ? list.entries : [];
  if (!text || !entries.length) return null;
  if ((list.exclude || []).some((x) => (x.words || []).some((w) => hasWords(text, w)))) return null;
  const year = rowYear(row);
  const named = new Set(entries.flatMap((e) => e.makes || []).filter((m) => hasWords(text, m)));
  const candidates = entries.filter((e) => {
    if (!(e.words || []).some((w) => hasWords(text, w))) return false;
    if (named.size && !(e.makes || []).some((m) => named.has(m))) return false;
    const [low, high] = Array.isArray(e.years) ? e.years : [null, null];
    return year === null || ((low == null || year >= low) && (high == null || year <= high));
  });
  if (!candidates.length) return null;
  const specific = candidates.filter((e) => (e.engines || []).some((w) => hasWords(text, w)));
  const pool = specific.length ? specific : candidates;
  const tier = pool.reduce((best, e) => (tierRank(e.tier) < tierRank(best) ? e.tier : best), pool[0].tier);
  const favourite = specific.length ? specific.some((e) => e.fav) : candidates.every((e) => e.fav);
  const top = pool.find((e) => e.tier === tier && Boolean(e.fav) === favourite) || pool.find((e) => e.tier === tier) || pool[0];
  const limits = pool.map((e) => (e.kmMax == null ? null : Number(e.kmMax)));
  const kmMax = limits.some((k) => k === null || !Number.isFinite(k)) ? null : Math.max(...limits);
  return { family: top.family, model: top.model, tier, favourite, kmMax };
}

/**
 * Whether the Gözcü opens this row's listing page: a link with a listing id, a model of the user's
 * list, a price (when shown) inside the F2 cash band (a row outside it is rejected at row level) and
 * a km (when shown) not above the model's limit (U26: such a car is hidden or a visible ❌ anyway).
 * @param {{key?: string, url?: string, title?: string, price?: string, year?: string, km?: string}} row
 * @param {typeof MODEL_WHITELIST} [list]
 * @returns {{ok: boolean, why: ''|'link'|'model'|'price'|'km', match: ReturnType<typeof matchModel>}}
 */
export function detailCheck(row, list = MODEL_WHITELIST) {
  if (!row || !row.key || !/^https?:\/\//i.test(String(row.url || ''))) return { ok: false, why: 'link', match: null };
  const match = matchModel(row, list);
  if (!match) return { ok: false, why: 'model', match: null };
  const price = rowPrice(row);
  const band = list?.priceBand;
  if (band && price !== null && (price < band.min || price > band.max)) return { ok: false, why: 'price', match };
  const km = rowKm(row);
  if (match.kmMax != null && km !== null && km > match.kmMax) return { ok: false, why: 'km', match };
  return { ok: true, why: '', match };
}

/** A folded keyword as tools/make_whitelist.py / kelepir.config.gozcu_whitelist write them. */
const FOLDED_RE = /^[a-z0-9]+(?: [a-z0-9]+)*$/;

/** @param {unknown} v @param {number} max @param {number} [min] @returns {string[]|null} */
function foldedList(v, max, min = 0) {
  if (!Array.isArray(v) || v.length < min || v.length > max) return null;
  return v.every((w) => typeof w === 'string' && w.length <= 80 && FOLDED_RE.test(w)) ? [...v] : null;
}

/** @param {unknown} v @returns {boolean} a whole number or null (a year, an open end) */
const yearOrNull = (v) => v === null || (Number.isInteger(v) && v >= 1900 && v <= 2200);

/** @param {unknown} value */
function deepFreeze(value) {
  if (value && typeof value === 'object') {
    for (const v of Object.values(value)) deepFreeze(v);
    Object.freeze(value);
  }
  return value;
}

/**
 * 1.5.1: a model list the app sent (GET /api/gozcu/whitelist, the `whitelist` of its answer) checked
 * against the shape of lib/models-whitelist.js and copied (frozen); null when anything is off, so a
 * broken answer never replaces a working list. An empty `entries` is a valid list (the user's filters
 * leave no model: the Gözcü opens no listing page).
 * @param {unknown} data
 * @returns {typeof MODEL_WHITELIST|null}
 */
export function normalizeWhitelist(data) {
  if (!data || typeof data !== 'object' || Array.isArray(data)) return null;
  const d = /** @type {any} */ (data);
  if (!Array.isArray(d.entries) || d.entries.length > 1000 || !Array.isArray(d.exclude) || d.exclude.length > 500) return null;
  let priceBand = null;
  if (d.priceBand != null) {
    const { min, max } = d.priceBand;
    if (!Number.isFinite(min) || !Number.isFinite(max) || min < 0 || min > max) return null;
    priceBand = { min, max };
  }
  const entries = [];
  for (const e of d.entries) {
    if (!e || typeof e !== 'object') return null;
    const makes = foldedList(e.makes, 10);
    const words = foldedList(e.words, 50, 1);
    const engines = foldedList(e.engines ?? [], 100);
    const years = Array.isArray(e.years) && e.years.length === 2 && e.years.every(yearOrNull) ? [...e.years] : null;
    const kmMax = e.kmMax ?? null;
    if (typeof e.family !== 'string' || !e.family || e.family.length > 80 || typeof (e.model ?? '') !== 'string'
      || !makes || !words || !engines || !years || typeof e.tier !== 'string' || !Object.hasOwn(TIER_RANK, e.tier) || typeof e.fav !== 'boolean'
      || !(kmMax === null || (Number.isFinite(kmMax) && kmMax > 0))) {
      return null;
    }
    entries.push({ family: e.family, model: String(e.model ?? ''), makes, words, years, tier: e.tier, fav: e.fav, engines, kmMax });
  }
  const exclude = [];
  for (const x of d.exclude) {
    const makes = foldedList(x?.makes ?? [], 20);
    const words = foldedList(x?.words, 200, 1);
    if (!x || typeof x.id !== 'string' || x.id.length > 80 || !makes || !words) return null;
    exclude.push({ id: x.id, makes, words });
  }
  const text = (v, fallback) => (typeof v === 'string' && v.length <= 120 ? v : fallback);
  return deepFreeze({
    source: text(d.source, 'app'),
    tiers: Array.isArray(d.tiers) ? d.tiers.filter((t) => typeof t === 'string').slice(0, 10) : ['P1', 'P2'],
    favourites: text(d.favourites, ''),
    priceBand,
    entries,
    exclude,
  });
}

/**
 * @typedef {Object} QueueItem  (no title: a row title can carry a seller's phone or name)
 * @property {string} key       listing id (from the row link)
 * @property {string} url       the row link (opened as is)
 * @property {string} price
 * @property {string} year
 * @property {string} tier      P1 | P2 | P3
 * @property {boolean} fav      a favourite model (U19)
 * @property {boolean} baseline from the first scan of a watch (read after the news)
 * @property {number} added     epoch ms of the refresh that found it
 * @property {number} seq       page order within that refresh
 * @property {number} tries     failed loads so far
 */

/**
 * Queue entries for the rows the Gözcü should open, in page order.
 * @param {Array<{key: string, url: string, title?: string, price?: string, year?: string}>} rows  new rows
 * @param {{list?: typeof MODEL_WHITELIST, baseline?: boolean, nowMs?: number, seq?: number}} [opts]
 * @returns {QueueItem[]}
 */
export function queueItems(rows, { list = MODEL_WHITELIST, baseline = false, nowMs = Date.now(), seq = 0 } = {}) {
  const out = [];
  for (const [i, row] of (rows || []).entries()) {
    const check = detailCheck(row, list);
    if (!check.ok) continue;
    out.push({
      key: String(row.key),
      url: String(row.url),
      price: String(row.price || ''),
      year: String(row.year || ''),
      tier: check.match.tier,
      fav: check.match.favourite,
      baseline: Boolean(baseline),
      added: nowMs,
      seq: seq + i,
      tries: 0,
    });
  }
  return out;
}

/** 1.4: a user's request first (`ilk` before `takip`), then the rows the Gözcü found itself. */
const requestRank = (it) => (it && it.request ? (it.kind === 'ilk' ? 0 : 1) : 2);

/**
 * Reading order: the user's requests (1.4) first, news before the first scan's rows, favourites
 * first, then P1, P2, P3, the latest refresh first, page order (newest listing first on a
 * date-sorted search).
 * @param {QueueItem} a
 * @param {QueueItem} b
 */
export function queueOrder(a, b) {
  return requestRank(a) - requestRank(b)
    || (a.request && b.request ? Number(a.added) - Number(b.added) : 0)
    || (a.baseline ? 1 : 0) - (b.baseline ? 1 : 0)
    || (b.fav ? 1 : 0) - (a.fav ? 1 : 0)
    || tierRank(a.tier) - tierRank(b.tier)
    || Number(b.added) - Number(a.added)
    || Number(a.seq) - Number(b.seq);
}

/**
 * The queue after adding `items`: one entry per listing id (the older entry wins, except that a
 * user's request (1.4) replaces a row entry or an older request of the same listing), entries older
 * than `ttlMs` dropped, best first (requests at the front), at most `max`.
 * @param {QueueItem[]} queue
 * @param {QueueItem[]} items
 * @param {{nowMs?: number, max?: number, ttlMs?: number}} [opts]
 * @returns {QueueItem[]}
 */
export function mergeQueue(queue, items, { nowMs = Date.now(), max = GOZCU.detailQueueMax, ttlMs = GOZCU.detailQueueTtlMs } = {}) {
  const byKey = new Map();
  for (const it of [...(Array.isArray(queue) ? queue : []), ...(Array.isArray(items) ? items : [])]) {
    if (!it || typeof it !== 'object' || !it.key || !/^https?:\/\//i.test(String(it.url || ''))) continue;
    if (!(Number(it.added) > nowMs - ttlMs)) continue;
    const old = byKey.get(String(it.key));
    if (!old || (it.request && old.request !== it.request)) byKey.set(String(it.key), it);
  }
  return [...byKey.values()].sort(queueOrder).slice(0, Math.max(0, max));
}

/**
 * Listing-page visits of the last `windowMs` (epoch ms, oldest first).
 * @param {unknown} visits
 * @param {number} nowMs
 * @param {number} [windowMs]
 * @returns {number[]}
 */
export function pruneVisits(visits, nowMs, windowMs = GOZCU.detailsWindowMs) {
  return (Array.isArray(visits) ? visits : [])
    .map(Number)
    .filter((t) => Number.isFinite(t) && t > nowMs - windowMs && t <= nowMs + 60_000)
    .sort((a, b) => a - b);
}

/**
 * Listing pages this refresh may open: the per-refresh number of the site, never past the hourly cap.
 * @param {{perRefresh: number, perHour: number, used: number}} args
 * @returns {number}
 */
export function detailBudget({ perRefresh, perHour, used }) {
  return Math.max(0, Math.min(Math.floor(Number(perRefresh) || 0), Math.floor(Number(perHour) || 0) - (Number(used) || 0)));
}

/**
 * Listing ids of a site's seen list (entries are "<id>|<price digits>" or a bare id).
 * @param {Iterable<string>} seen
 * @returns {Set<string>}
 */
export function seenIds(seen) {
  const out = new Set();
  for (const s of seen || []) {
    const id = String(s || '').split('|')[0];
    if (id) out.add(id);
  }
  return out;
}

/**
 * Rows with a listing id, one per id, page order.
 * @template {{key?: string}} R
 * @param {R[]} rows
 * @returns {R[]}
 */
export function uniqueRows(rows) {
  const keys = new Set();
  return (rows || []).filter((r) => {
    const key = String(r?.key || '');
    if (!key || keys.has(key)) return false;
    keys.add(key);
    return true;
  });
}

const nonNegativeInt = (v) => (/^\d{1,9}$/.test(String(v ?? '').trim()) ? Number(String(v).trim()) : null);
const positiveInt = (v) => {
  const n = nonNegativeInt(v);
  return n && n > 0 ? n : null;
};

/**
 * The query with parameter `name` set to `value`, every other parameter left exactly as it was
 * written (no re-encoding: the user's filters stay byte for byte).
 */
function setParam(search, name, value) {
  const parts = String(search || '').replace(/^\?/, '').split('&').filter(Boolean);
  let done = false;
  const out = parts.map((part) => {
    const eq = part.indexOf('=');
    const rawKey = eq < 0 ? part : part.slice(0, eq);
    let key = rawKey;
    try {
      key = decodeURIComponent(rawKey.replace(/\+/g, ' '));
    } catch {
      // keep the raw name
    }
    if (done || key !== name) return part;
    done = true;
    return `${rawKey}=${value}`;
  });
  if (!done) out.push(`${encodeURIComponent(name)}=${value}`);
  return `?${out.join('&')}`;
}

/**
 * Address of result page `pageNo` (2 or 3) of the saved search, or null when it cannot be derived.
 * Only the page parameter changes; every filter of the saved URL stays as it is.
 * - sahibinden: pagingOffset = start + (page - 1) * pagingSize (20 when the URL has none);
 * - arabam: page = first + page - 1 (first = 1 when the URL has none).
 * @param {string} savedUrl
 * @param {{param?: string, step?: 'page'|'offset', sizeParam?: string, size?: number}|undefined} paging
 * @param {number} pageNo
 * @param {{rows?: number}} [opts]  rows: the rows page 1 showed (the page size when nothing else gives it)
 * @returns {string|null}
 */
export function pageUrl(savedUrl, paging, pageNo, { rows = 0 } = {}) {
  if (!paging || !paging.param || !Number.isInteger(pageNo) || pageNo < 2) return null;
  let u;
  try {
    u = new URL(String(savedUrl || ''));
  } catch {
    return null;
  }
  u.hash = '';
  const params = u.searchParams;
  const name = paging.param;
  let value;
  if (paging.step === 'offset') {
    const size = positiveInt(paging.sizeParam ? params.get(paging.sizeParam) : null) || positiveInt(paging.size)
      || positiveInt(rows);
    if (!size) return null;
    value = (nonNegativeInt(params.get(name)) ?? 0) + (pageNo - 1) * size;
  } else {
    value = (nonNegativeInt(params.get(name)) ?? 1) + pageNo - 1;
  }
  return `${u.origin}${u.pathname}${setParam(u.search, name, String(value))}`;
}

/**
 * Whether a page 2 can exist: false when page 1 shows fewer rows than a known page size.
 * @param {string} savedUrl
 * @param {{step?: string, sizeParam?: string, size?: number}|undefined} paging
 * @param {number} rowCount  rows read on page 1
 * @returns {boolean}
 */
export function morePagesPossible(savedUrl, paging, rowCount) {
  if (!paging || !(rowCount > 0)) return false;
  let params;
  try {
    params = new URL(String(savedUrl || '')).searchParams;
  } catch {
    return false;
  }
  const size = positiveInt(paging.sizeParam ? params.get(paging.sizeParam) : null)
    || (paging.step === 'offset' ? positiveInt(paging.size) : null);
  return !size || rowCount >= size;
}

/**
 * Whether `url` is the listing with id `key` (the id stands alone in the URL: a path segment end
 * or a query value), e.g. after a redirect to the canonical address.
 * @param {string} url
 * @param {string} key
 * @returns {boolean}
 */
export function sameListing(url, key) {
  const k = String(key || '').toLowerCase();
  if (!k || !/^[0-9a-z-]+$/.test(k)) return false;
  let text = String(url || '');
  try {
    text = decodeURIComponent(text);
  } catch {
    // keep the encoded URL
  }
  return new RegExp(`(?<![0-9a-z])${k}(?![0-9a-z])`, 'i').test(text);
}

/**
 * Verdict on a page the Gözcü opened itself (a listing page, result page 2-3): a wall when a
 * strong signal says so (weak ones are normal on listing pages: a hidden login box, an invisible
 * CAPTCHA), 'gone' when the only strong signal is HTTP 404 / 410 (a removed listing: skipped,
 * never a reason to stop the tab), else null.
 * @param {Array<{kind: string, strong: boolean, detail?: string}>} signals
 * @returns {{kind: string, message: string}|'gone'|null}
 */
export function pageVerdict(signals) {
  const strong = (signals || []).filter((s) => s && s.strong);
  if (!strong.length) return null;
  const real = strong.filter((s) => !(s.kind === 'http' && /\b(?:404|410)\b/.test(String(s.detail || ''))));
  if (!real.length) return 'gone';
  return classifyWall({ signals: real });
}

// ---------------------------------------------------------------- 1.4 (U29): the user's link requests

/** sayfa.txt header label of a listing page opened for a user's request (`Kelepir isteği: <token>`). */
export const REQUEST_HEADER = 'Kelepir isteği';

/** A request token: `r<request id>-<rev>` from the app; anything header- and JSON-safe of this shape. */
const TOKEN_RE = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/;

/** Request entries read from one file (a bigger list is cut). */
const MAX_REQUESTS = 200;

/**
 * @typedef {Object} LinkRequest
 * @property {string} token
 * @property {string} site        site tag
 * @property {string|null} listingId  null: a short / share link (any listing page it lands on is taken)
 * @property {string} url
 * @property {'ilk'|'takip'} kind
 */

/**
 * The request file (`istek/istekler.json`, format `kelepir-istek/1`, FORMAT.md "Kelepir istekleri").
 * An entry is taken when its token is well formed and new in the file, its site is a Gözcü site, its
 * URL an https link on that site (`anyHost`: any http(s) link, for the tests' local pages), its
 * listing id digits or null and its kind `ilk` or `takip`. An entry with a good token but another bad
 * field is listed in `invalid` (reported `failed`).
 * @param {unknown} data  the parsed JSON
 * @param {{sites?: typeof GOZCU_SITES, anyHost?: boolean}} [opts]
 * @returns {{requests: LinkRequest[], invalid: string[]}|null}  null: not a request file
 */
export function parseRequests(data, { sites = GOZCU_SITES, anyHost = false } = {}) {
  if (!data || typeof data !== 'object' || data.format !== GOZCU.requestFormat || !Array.isArray(data.requests)) return null;
  const requests = [];
  const invalid = [];
  const tokens = new Set();
  for (const r of data.requests.slice(0, MAX_REQUESTS)) {
    if (!r || typeof r !== 'object') continue;
    const token = typeof r.token === 'string' ? r.token.trim() : '';
    if (!TOKEN_RE.test(token) || tokens.has(token)) continue;
    tokens.add(token);
    const site = typeof r.site === 'string' ? siteByTag(r.site, sites) : null;
    const url = typeof r.url === 'string' ? r.url.trim() : '';
    let urlOk = false;
    try {
      const u = new URL(url);
      urlOk = anyHost ? /^https?:$/.test(u.protocol) : Boolean(site) && gozcuSiteOf(url, sites)?.tag === site.tag;
    } catch {
      urlOk = false;
    }
    const rawId = r.listing_id;
    const listingId = rawId === null || rawId === undefined || rawId === '' ? null : String(rawId).trim();
    const idOk = listingId === null || /^\d{5,15}$/.test(listingId);
    if (!urlOk && site && listingId === null && Array.isArray(site.shortHosts)) {
      // 1.4.1: a share link of the site (sahibinden's https://shbd.io/...): opened, the landing page is read.
      try {
        const u = new URL(url);
        const host = u.hostname.toLowerCase().replace(/\.$/, '');
        urlOk = u.protocol === 'https:' && site.shortHosts.some((h) => host === h || host.endsWith(`.${h}`));
      } catch {
        urlOk = false;
      }
    }
    const kind = r.kind === 'ilk' || r.kind === 'takip' ? r.kind : null;
    if (!site || !urlOk || !idOk || !kind) {
      invalid.push(token);
      continue;
    }
    requests.push({ token, site: site.tag, listingId, url, kind });
  }
  return { requests, invalid };
}

/**
 * Handled tokens still in the file (a token the file no longer lists is forgotten), one each.
 * @param {Iterable<string>} handled
 * @param {Iterable<string>} live  every token of the file (valid or not)
 * @returns {string[]}
 */
export function pruneHandled(handled, live) {
  const inFile = new Set(live);
  return [...new Set(handled || [])].filter((t) => inFile.has(t));
}

/**
 * Requests whose token was not handled yet (each token is opened once).
 * @param {LinkRequest[]} requests
 * @param {Iterable<string>} handled
 * @returns {LinkRequest[]}
 */
export function freshRequests(requests, handled) {
  const done = new Set(handled || []);
  return (requests || []).filter((r) => !done.has(r.token));
}

/**
 * Queue entry of a request: at the front of its site's queue (queueOrder), keyed by its listing id
 * (or `istek-<token>` for a short link: any listing page it lands on is read).
 * @param {LinkRequest} req
 * @param {number} nowMs
 * @returns {QueueItem & {request: string, kind: string, any: boolean}}
 */
export function requestItem(req, nowMs) {
  return {
    key: req.listingId || `istek-${req.token}`,
    url: req.url,
    price: '',
    year: '',
    tier: 'P1',
    fav: true,
    baseline: false,
    added: nowMs,
    seq: 0,
    tries: 0,
    request: req.token,
    kind: req.kind,
    any: !req.listingId,
  };
}

/** @param {{request?: string, kind?: string}} item @returns {boolean} an `ilk` request */
export const isFirstRequest = (item) => Boolean(item && item.request && item.kind === 'ilk');

/**
 * `ilk` requests the request alarm may still open (at most `perHour` in any 60 minutes).
 * @param {{perHour: number, used: number}} args
 * @returns {number}
 */
export function requestBudget({ perHour, used }) {
  return Math.max(0, Math.floor(Number(perHour) || 0) - (Number(used) || 0));
}

/**
 * One entry of the status field `request_results`.
 * @param {string} token
 * @param {'ok'|'gone'|'failed'|'no_tab'} result
 * @param {string} at  ISO time
 * @param {string|null} [landed]  listing id of the page that was read (ok only)
 */
export function requestResult(token, result, at, landed = null) {
  return { token, result, at, landed_listing_id: result === 'ok' && landed ? String(landed) : null };
}
