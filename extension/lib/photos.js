/**
 * Listing photos on the worker side: options for the injected extractPhotos, the popup's count
 * setting, de-duplication, order and limit, and the file extension of a saved photo.
 * Pure functions (no chrome.* calls).
 */
import {
  LIMITS, PHOTO_JUNK_CONTEXT_SOURCE, PHOTO_JUNK_SOURCE, PHOTO_LARGE_ATTRS, PHOTO_LAZY_ATTRS,
} from './constants.js';

/**
 * Options object for the injected extractPhotos function.
 * @param {typeof LIMITS} [limits]
 * @returns {import('./page-photos.js').PhotoOptions}
 */
export function photoOptions(limits = LIMITS) {
  return {
    maxCandidates: limits.maxPhotoCandidates,
    minWidth: limits.minPhotoWidth,
    minHeight: limits.minPhotoHeight,
    minRatio: limits.minPhotoRatio,
    maxRatio: limits.maxPhotoRatio,
    minThumb: limits.minThumbSide,
    junkPattern: PHOTO_JUNK_SOURCE,
    junkContextPattern: PHOTO_JUNK_CONTEXT_SOURCE,
    largeAttrs: [...PHOTO_LARGE_ATTRS],
    lazyAttrs: [...PHOTO_LAZY_ATTRS],
  };
}

/**
 * The popup's "how many photos" setting as an integer 0..15 (default 8 for empty/invalid input).
 * @param {unknown} value
 * @returns {number}
 */
export function photoCountOf(value) {
  if (value === '' || value === null || value === undefined || typeof value === 'boolean') return LIMITS.defaultPhotoCount;
  const n = Number(value);
  if (!Number.isFinite(n)) return LIMITS.defaultPhotoCount;
  return Math.min(LIMITS.maxPhotos, Math.max(0, Math.round(n)));
}

/** Query parameters that only change size, quality or caching of the same picture. */
const SIZE_PARAMS = new Set([
  'w', 'h', 'width', 'height', 'size', 's', 'q', 'quality', 'fit', 'crop', 'format', 'fm', 'auto', 'dpr', 'resize',
  'rs', 'mode', 'scale', 'v', 'ver', 'version', 't', 'ts', 'cache', 'cb',
]);

/**
 * De-duplication key of a photo URL: host, query size/cache parameters, image extension and
 * obvious size markers ("/thumbs/", "x5_" / "x16_" prefixes, "-300x200", "_thumb", "@2x") are
 * dropped, so a thumbnail and the big version of the same picture get the same key.
 * @param {string} url
 * @returns {string}
 */
export function photoKey(url) {
  let u;
  try {
    u = new URL(url);
  } catch {
    return String(url || '');
  }
  let path = u.pathname.toLowerCase();
  path = path.replace(
    /\/(?:thumbs?|thumbnails?|small|medium|large|big|orig|original|full|xl|lg|md|sm|xs|\d{2,4}x\d{2,4}|[wh]_?\d{2,4}(?:,[a-z]_[a-z0-9]+)*)(?=\/)/g,
    '',
  );
  path = path.replace(/\/(?:x\d{1,2}|thmb|thumb|small|medium|large|big|orig)_(?=[^/]+$)/, '/');
  path = path.replace(/(?:[-_](?:\d{2,4}x\d{2,4}|thumb|thmb|small|medium|large|big|orig)|@\dx)(?=\.[a-z0-9]+$)/, '');
  path = path.replace(/\.(?:jpe?g|png|webp|gif|avif)$/, '');
  const params = [...u.searchParams.entries()]
    .filter(([k]) => !SIZE_PARAMS.has(k.toLowerCase()))
    .map(([k, v]) => `${k}=${v}`)
    .sort();
  return params.length ? `${path}?${params.join('&')}` : path;
}

/** Known area of a candidate (0 when its size is unknown). */
function area(c) {
  return c.width > 0 && c.height > 0 ? c.width * c.height : 0;
}

/**
 * Photos to download, in order: gallery images (document order), then JSON-LD images; og:image
 * moves its picture to the front when the gallery or JSON-LD has it (else it comes last, since
 * a social-share image is not always a listing photo). Duplicates by photoKey keep their first
 * position and switch to a variant whose known size is larger.
 * @param {import('./page-photos.js').PhotoCandidate[]} candidates
 * @param {{max: number}} options
 * @returns {Array<{url: string, ext: string}>}  ext from the URL (".jpg" when unknown)
 */
export function planPhotos(candidates, { max }) {
  const limit = Math.min(LIMITS.maxPhotos, Math.max(0, Math.floor(Number(max) || 0)));
  if (!limit || !Array.isArray(candidates)) return [];
  const entries = [];
  const byKey = new Map();
  const push = (c) => {
    const key = photoKey(c.url);
    const prev = byKey.get(key);
    if (prev) {
      if (area(c) > area(prev.c)) prev.c = c;
      return;
    }
    const entry = { key, c };
    byKey.set(key, entry);
    entries.push(entry);
  };
  const of = (source) => candidates.filter((c) => c && c.source === source && typeof c.url === 'string')
    .sort((a, b) => a.order - b.order);
  of('img').forEach(push);
  of('jsonld').forEach(push);
  for (const [i, c] of of('og').entries()) {
    const prev = byKey.get(photoKey(c.url));
    if (!prev) push(c);
    else if (i === 0) entries.unshift(...entries.splice(entries.indexOf(prev), 1));
  }
  return entries.slice(0, limit).map(({ c }) => ({ url: c.url, ext: photoExtFromUrl(c.url) || '.jpg' }));
}

const MIME_EXT = Object.freeze({
  'image/jpeg': '.jpg', 'image/jpg': '.jpg', 'image/pjpeg': '.jpg', 'image/png': '.png', 'image/webp': '.webp',
  'image/gif': '.gif', 'image/avif': '.avif', 'image/bmp': '.bmp', 'image/heic': '.heic', 'image/heif': '.heif',
});

/**
 * File extension for an image MIME type ('' when unknown or not an image).
 * @param {string} mime
 * @returns {string}
 */
export function photoExtFromMime(mime) {
  return MIME_EXT[String(mime || '').toLowerCase().split(';')[0].trim()] || '';
}

/**
 * File extension from the URL path (".jpeg" -> ".jpg"; '' when it has no image extension).
 * @param {string} url
 * @returns {string}
 */
export function photoExtFromUrl(url) {
  let path;
  try {
    path = new URL(url).pathname;
  } catch {
    return '';
  }
  const m = path.match(/\.(jpe?g|png|webp|gif|avif|bmp)$/i);
  if (!m) return '';
  const ext = m[1].toLowerCase();
  return ext === 'jpeg' ? '.jpg' : `.${ext}`;
}

/**
 * Whether a finished download really is a picture (Chrome's MIME type, or the name when the
 * server sent a generic type). SVG is not accepted.
 * @param {import('./downloads.js').SaveResult} result
 * @returns {boolean}
 */
export function looksLikeImage(result) {
  const mime = String(result?.mime || '').toLowerCase();
  if (mime.startsWith('image/')) return !mime.includes('svg');
  if (!mime || mime === 'application/octet-stream' || mime === 'binary/octet-stream') {
    return /\.(?:jpe?g|png|webp|gif|avif|bmp)$/i.test(String(result?.name || ''));
  }
  return false;
}
