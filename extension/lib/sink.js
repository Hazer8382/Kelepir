/**
 * Where one capture folder goes (1.5): the downloads folder (chrome.downloads, as always) or, with
 * the app link of the popup ("Uygulama bağlantısı", lib/app-link.js), the app itself: the files are
 * collected in memory and POSTed with meta.json in one request (POST /api/gozcu/capture); the app
 * writes them as <watch folder>/<capture-id>/ at once. When that request fails (app closed, wrong
 * code, network), the same files go to the downloads folder after all, meta.json last, with a
 * warning in meta.json `errors`: nothing is lost.
 *
 * Both sinks offer the same calls, so the capture code does not care:
 *  - save(name, url, timeoutMs, {rename}) -> SaveResult (url: a data URL, or the photo / PDF link the
 *    page shows; `rename(mime)` gives the final name once the response type is known)
 *  - discard(result)    drop a saved file again (a "photo" that is not a picture, a "PDF" that is not one)
 *  - finish(metaFor, timeoutMs) -> SaveResult & {via, errors}: meta.json LAST; metaFor({errors, drop})
 *    builds it with extra warnings and without the dropped file names (the fallback)
 *  - ids: chrome.downloads ids of this folder (the Gözcü erases them from Chrome's download list)
 *
 * The HTTP sink reads a photo / PDF link with fetch() in the browser, as Chrome's download of that
 * link would (no headers added, cookies only where the extension has that site's host permission).
 */
import { saveAppStatus, postCapture } from './app-link.js';
import { APP_LINK } from './constants.js';
import { downloadErrorText, saveFile } from './downloads.js';
import { base64ToBytes } from './encode.js';
import { istanbulIso, joinPath } from './naming.js';

/**
 * Bytes and MIME type of a data URL.
 * @param {string} url
 * @returns {{blob: Blob, mime: string}|null}
 */
export function dataUrlBlob(url) {
  const comma = url.indexOf(',');
  if (!url.startsWith('data:') || comma < 0) return null;
  const header = url.slice(5, comma);
  const parts = header.split(';');
  const mime = (parts[0] || 'text/plain').trim().toLowerCase();
  const payload = url.slice(comma + 1);
  let bytes;
  try {
    bytes = parts.includes('base64') ? base64ToBytes(payload) : new TextEncoder().encode(decodeURIComponent(payload));
  } catch {
    return null;
  }
  return { blob: new Blob([bytes], { type: mime }), mime };
}

/** chrome.downloads-like error code of an HTTP status. */
function statusCode(status) {
  if (status === 401 || status === 403) return 'SERVER_FORBIDDEN';
  if (status === 404 || status === 410) return 'SERVER_BAD_CONTENT';
  return 'SERVER_FAILED';
}

/**
 * Read one file of the capture: a data URL is decoded, a link is fetched (timeout, size limit).
 * @param {typeof chrome} api
 * @param {typeof fetch} fetchFn
 * @param {string} url
 * @param {number} timeoutMs
 * @returns {Promise<{ok: true, blob: Blob, mime: string}|{ok: false, error: string}>}
 */
async function readSource(api, fetchFn, url, timeoutMs) {
  if (url.startsWith('data:')) {
    const got = dataUrlBlob(url);
    return got ? { ok: true, ...got } : { ok: false, error: 'INVALID_DATA' };
  }
  if (!/^https?:\/\//i.test(url)) return { ok: false, error: 'INVALID_URL' };
  let credentials = 'omit';
  try {
    if (await api.permissions.contains({ origins: [`${new URL(url).origin}/*`] })) credentials = 'include';
  } catch {
    credentials = 'omit';
  }
  const controller = new AbortController();
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);
  try {
    const res = await fetchFn(url, { credentials, signal: controller.signal });
    if (!res.ok) return { ok: false, error: statusCode(res.status) };
    const declared = Number(res.headers.get('content-length') || 0);
    if (declared > APP_LINK.maxFileBytes) {
      controller.abort();
      return { ok: false, error: 'FILE_TOO_LARGE' };
    }
    const blob = await res.blob();
    if (blob.size > APP_LINK.maxFileBytes) return { ok: false, error: 'FILE_TOO_LARGE' };
    const mime = String(res.headers.get('content-type') || blob.type || '').split(';')[0].trim().toLowerCase();
    return { ok: true, blob, mime };
  } catch {
    return { ok: false, error: timedOut ? 'TIMEOUT' : 'NETWORK_FAILED' };
  } finally {
    clearTimeout(timer);
  }
}

/**
 * The sink of one capture folder <root>/<captureId>.
 * @param {typeof chrome} api
 * @param {{root: string, captureId: string, link?: import('./app-link.js').AppLink|null, fetchImpl?: typeof fetch|null}} args
 */
export function createSink(api, { root, captureId, link = null, fetchImpl = null }) {
  const folder = joinPath(root, captureId);
  /** @type {number[]} */
  const ids = [];
  const toDisk = (name, url, timeoutMs) => saveFile(api, { url, filename: joinPath(folder, name), timeoutMs }).then((r) => {
    if (Number.isInteger(r.id)) ids.push(r.id);
    return r;
  });
  const discardDownload = async (r) => {
    if (Number.isInteger(r?.id)) await api.downloads.removeFile(r.id).catch(() => {});
  };
  if (!link) {
    return {
      mode: 'downloads',
      folder,
      ids,
      /** @param {string} name @param {string} url @param {number} timeoutMs */
      save: (name, url, timeoutMs) => toDisk(name, url, timeoutMs),
      discard: discardDownload,
      async finish(metaFor, timeoutMs) {
        const r = await toDisk('meta.json', metaFor({ errors: [], drop: new Set() }), timeoutMs);
        return { ...r, via: 'downloads', errors: [] };
      },
    };
  }

  const fetchFn = fetchImpl || globalThis.fetch.bind(globalThis);
  /** @type {Array<{name: string, blob: Blob|null, url: string, timeoutMs: number}>} in the order the saves started */
  let slots = [];
  return {
    mode: 'http',
    folder,
    ids,
    /**
     * @param {string} name
     * @param {string} url
     * @param {number} timeoutMs
     * @param {{rename?: (mime: string) => string|null}} [opts]
     */
    async save(name, url, timeoutMs, opts = {}) {
      // The slot keeps the start order (parallel photo reads finish in any order; the disk order is the plan's).
      const slot = { name, blob: null, url: String(url || ''), timeoutMs };
      slots.push(slot);
      const got = await readSource(api, fetchFn, slot.url, timeoutMs);
      if (!got.ok) {
        slots = slots.filter((s) => s !== slot);
        return { ok: false, id: null, name, bytes: 0, mime: '', error: got.error };
      }
      let finalName = name;
      try {
        finalName = (opts.rename && opts.rename(got.mime)) || name;
      } catch {
        finalName = name;
      }
      slots = slots.filter((s) => s === slot || s.name !== finalName); // the same name twice: the last one counts
      slot.name = finalName;
      slot.blob = got.blob;
      return { ok: true, id: null, name: finalName, bytes: got.blob.size, mime: got.mime, error: null };
    },
    async discard(r) {
      if (r?.name) slots = slots.filter((s) => s.name !== r.name);
    },
    async finish(metaFor, timeoutMs) {
      const meta = dataUrlBlob(metaFor({ errors: [], drop: new Set() }));
      const files = slots.filter((s) => s.blob);
      const sent = meta
        ? await postCapture(link, { files, meta: meta.blob }, { fetchImpl: fetchFn })
        : { ok: false, message: 'meta.json oluşturulamadı' };
      await saveAppStatus(api, { send: { ok: sent.ok, at: istanbulIso(new Date()), message: sent.message, captureId: folder.split('/').pop() } });
      if (sent.ok) {
        return { ok: true, id: null, name: 'meta.json', bytes: meta.blob.size, mime: 'application/json', error: null, via: 'http', errors: [] };
      }
      // Fallback: the same files into the downloads folder, meta.json last (as without the link).
      const errors = [`Uygulamaya gönderilemedi: ${sent.message}; İndirilenler klasörüne kaydedildi`];
      const drop = new Set();
      for (const e of files) {
        const r = await toDisk(e.name, e.url, e.timeoutMs);
        if (!r.ok) {
          drop.add(e.name);
          errors.push(`${e.name} kaydedilemedi: ${downloadErrorText(r.error)}`);
        }
      }
      const r = await toDisk('meta.json', metaFor({ errors, drop }), timeoutMs);
      return { ...r, via: 'downloads', errors };
    },
  };
}
