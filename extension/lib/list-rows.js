/**
 * Search-result pages ("son 15 gün" lists) on the worker side: options for the injected
 * extractListRows, the ilan/liste decision and the "LİSTE SATIRLARI" lines of sayfa.txt.
 * Pure functions.
 */
import {
  CAR_COLORS, LIMITS, LISTING_PATH_SOURCES, PAGE_KIND, PHOTO_JUNK_SOURCE, PHOTO_LAZY_ATTRS, SELLER_TYPES, TR_PROVINCES,
} from './constants.js';
import { listingIdFromUrl } from './naming.js';
import { scrubPhones } from './scrub.js';

/** Marketplaces whose detail URLs are known exactly (naming.js listingIdFromUrl). */
const KNOWN_SITES = new Set(['sahibinden', 'arabam']);

/** JSON-LD types of a single listing (a detail page describes exactly one of them). */
const ITEM_TYPE_RE = /^(?:car|vehicle|motorcycle|product|individualproduct)$/i;

/**
 * Options object for the injected extractListRows function.
 * @param {typeof LIMITS} [limits]
 * @returns {import('./page-list.js').ListOptions}
 */
export function listOptions(limits = LIMITS) {
  return {
    maxRows: limits.maxListRows,
    maxRowChars: limits.maxRowChars,
    detailPatterns: [...LISTING_PATH_SOURCES],
    provinces: [...TR_PROVINCES],
    colors: [...CAR_COLORS],
    sellers: SELLER_TYPES.map(([phrase, label]) => [phrase, label]),
  };
}

/**
 * Options for the Gözcü's row reading: the manual capture's options plus each row's thumbnail URL
 * (the manual capture reads no thumbnails).
 * @param {typeof LIMITS} [limits]
 * @returns {import('./page-list.js').ListOptions}
 */
export function gozcuListOptions(limits = LIMITS) {
  return {
    ...listOptions(limits),
    thumbs: true,
    junkPattern: PHOTO_JUNK_SOURCE,
    lazyAttrs: [...PHOTO_LAZY_ATTRS],
  };
}

/**
 * The row URL as written to sayfa.txt and rows.json (spaces and "|" percent-encoded).
 * @param {{url?: string}} row
 * @returns {string}
 */
export function rowUrl(row) {
  return String(row?.url || '').replace(/\s/g, '%20').replace(/\|/g, '%7C');
}

/**
 * Whether the page must be scanned for result rows: a sahibinden/arabam detail URL is a
 * listing page whatever else it shows (similar listings, showcase), so it is not scanned.
 * @param {string} href
 * @param {string} site
 * @returns {boolean}
 */
export function needsRowScan(href, site) {
  return !(KNOWN_SITES.has(site) && listingIdFromUrl(href, site));
}

/**
 * Path shape of a URL: first segment kept, segments with an id -> "#", others -> "*".
 * "/ilan/renault-clio-365345" -> "ilan/#".
 * @param {string} url
 * @returns {string}
 */
export function urlShape(url) {
  let u;
  try {
    u = new URL(url);
  } catch {
    return '';
  }
  return u.pathname
    .split('/')
    .filter(Boolean)
    .map((seg, i) => (/\d{5,}|[0-9a-f]{8}-[0-9a-f]{4}-/i.test(seg) ? '#' : i === 0 ? seg.toLowerCase() : '*'))
    .join('/');
}

/**
 * True when the JSON-LD describes exactly one car/product (a detail page), not a list.
 * @param {unknown[]} jsonLd
 * @returns {boolean}
 */
export function describesOneItem(jsonLd) {
  const nodes = [];
  for (const block of Array.isArray(jsonLd) ? jsonLd : []) {
    const list = Array.isArray(block) ? block : [block];
    for (const node of list) {
      if (!node || typeof node !== 'object') continue;
      nodes.push(node, ...(Array.isArray(node['@graph']) ? node['@graph'] : []));
    }
  }
  const types = (node) => (Array.isArray(node?.['@type']) ? node['@type'] : [node?.['@type']]).map(String);
  if (nodes.some((n) => types(n).some((t) => /^(?:itemlist|offercatalog|searchresultspage)$/i.test(t)))) return false;
  return nodes.filter((n) => types(n).some((t) => ITEM_TYPE_RE.test(t))).length === 1;
}

/**
 * "ilan" (one listing) or "liste" (search results).
 * - sahibinden/arabam: a detail URL is "ilan"; any other page with listing-path rows is "liste".
 * - other sites: at least minListRowsGeneric rows, and the page itself does not look like one of
 *   its rows (a detail page showing "similar listings" has an id in the same URL shape) and its
 *   JSON-LD does not describe one car.
 * @param {{href: string, site: string, rows?: Array<{url: string}>, strong?: boolean, jsonLd?: unknown[],
 *   limits?: typeof LIMITS}} args
 * @returns {'ilan'|'liste'}
 */
export function decidePageKind({ href, site, rows = [], strong = false, jsonLd = [], limits = LIMITS }) {
  if (!rows.length) return PAGE_KIND.listing;
  const own = listingIdFromUrl(href, site);
  if (KNOWN_SITES.has(site)) return !own && strong ? PAGE_KIND.list : PAGE_KIND.listing;
  if (rows.length < limits.minListRowsGeneric) return PAGE_KIND.listing;
  if (own) {
    const shape = urlShape(href);
    if (rows.some((r) => urlShape(r.url) === shape)) return PAGE_KIND.listing;
    if (describesOneItem(jsonLd)) return PAGE_KIND.listing;
  }
  return PAGE_KIND.list;
}

/**
 * One value of a row line: phones scrubbed, one line, no "|", "-" when empty.
 * @param {unknown} value
 * @param {number} max
 * @returns {string}
 */
function cell(value, max) {
  const text = scrubPhones(String(value ?? ''))
    .replace(/\|/g, '/')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, max)
    .trim();
  return text || '-';
}

/**
 * "url | başlık | fiyat | yıl | km | renk | il / ilçe | ilan tarihi | kimden" (LIST_COLUMNS_LINE).
 * The URL is kept as is (like meta.url); every other value is phone-scrubbed.
 * @param {import('./page-list.js').ListRow} row
 * @returns {string}
 */
export function formatRow(row) {
  const url = rowUrl(row) || '-';
  return [
    url,
    cell(row?.title, 200),
    cell(row?.price, 40),
    cell(row?.year, 10),
    cell(row?.km, 20),
    cell(row?.color, 40),
    cell(row?.location, 80),
    cell(row?.date, 40),
    cell(row?.seller, 40),
  ].join(' | ');
}
