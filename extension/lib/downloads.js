/**
 * chrome.downloads wrapper: start one download into the capture folder and wait until it is
 * complete or failed (chrome.downloads.onChanged), with a timeout that cancels it.
 */
import { basename } from './naming.js';
import { errorText } from './tab.js';

/**
 * @typedef {Object} SaveResult
 * @property {boolean} ok
 * @property {number|null} id      chrome.downloads id
 * @property {string} name         final file name (Chrome may add " (1)" on conflicts)
 * @property {number} bytes        size on disk (0 if unknown)
 * @property {string} mime         MIME type reported by Chrome ('' if unknown)
 * @property {string|null} error   chrome.downloads error code / message
 */

/**
 * Download `url` to `filename` (relative to Chrome's download folder) and wait for the result.
 * @param {typeof chrome} api
 * @param {{url: string, filename: string, timeoutMs: number}} args
 * @returns {Promise<SaveResult>}
 */
export function saveFile(api, { url, filename, timeoutMs }) {
  return new Promise((resolve) => {
    let id = null;
    let settled = false;
    let timedOut = false;
    const early = [];

    const finish = async (ok, error = null) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      api.downloads.onChanged.removeListener(onChanged);
      let item = null;
      if (id !== null) {
        try {
          [item] = await api.downloads.search({ id });
        } catch {
          item = null;
        }
      }
      const size = [item?.fileSize, item?.bytesReceived].find((n) => Number(n) > 0);
      resolve({
        ok,
        id,
        name: item?.filename ? basename(item.filename) : basename(filename),
        bytes: Number(size || 0),
        mime: String(item?.mime || ''),
        error,
      });
    };

    const handle = (delta) => {
      const state = delta.state?.current;
      if (state === 'complete') finish(true);
      else if (state === 'interrupted') finish(false, timedOut ? 'TIMEOUT' : delta.error?.current || 'INTERRUPTED');
    };

    function onChanged(delta) {
      if (id === null) early.push(delta); // events can arrive before download() resolves
      else if (delta.id === id) handle(delta);
    }

    /**
     * Cancel and WAIT for it before resolving: the caller writes meta.json next, and no file of
     * this download may appear after it. Chrome deletes the partial file of a cancelled download.
     */
    const cancelAndFinish = async () => {
      try {
        await api.downloads.cancel(id);
      } catch {
        // already finished: its onChanged event decides
      }
      finish(false, 'TIMEOUT');
    };

    const timer = setTimeout(() => {
      timedOut = true;
      if (id !== null) cancelAndFinish();
      else setTimeout(() => finish(false, 'TIMEOUT'), 5000); // download() has not answered: give it a moment
    }, timeoutMs);

    api.downloads.onChanged.addListener(onChanged);
    api.downloads
      .download({ url, filename, saveAs: false, conflictAction: 'uniquify' })
      .then(async (newId) => {
        if (typeof newId !== 'number') {
          finish(false, 'NO_DOWNLOAD_ID');
          return;
        }
        id = newId;
        for (const delta of early.splice(0)) if (delta.id === newId) handle(delta);
        if (settled) return;
        if (timedOut) {
          cancelAndFinish();
          return;
        }
        try {
          const [item] = await api.downloads.search({ id: newId });
          if (item?.state === 'complete') finish(true);
          else if (item?.state === 'interrupted') finish(false, item.error || 'INTERRUPTED');
        } catch {
          // keep waiting for onChanged
        }
      })
      .catch((err) => finish(false, errorText(err)));
  });
}

/**
 * Let `pick` choose the final file name of this extension's downloads once Chrome knows the
 * response MIME type (chrome.downloads.onDeterminingFilename). `pick(item)` returns a path
 * relative to the download folder, or null to leave the download alone; downloads of the user
 * or of other extensions are never touched (Chrome then names them as usual).
 * Register only around the downloads that need it and call the returned function afterwards.
 * @param {typeof chrome} api
 * @param {(item: chrome.downloads.DownloadItem) => (string|null)} pick
 * @returns {() => void}  removes the listener
 */
export function nameByMime(api, pick) {
  const event = api.downloads.onDeterminingFilename;
  if (!event || typeof event.addListener !== 'function') return () => {};
  const listener = (item, suggest) => {
    let filename = null;
    try {
      if (item.byExtensionId === api.runtime.id) filename = pick(item);
    } catch {
      filename = null;
    }
    // Not calling suggest (and not returning true) keeps Chrome's own name for the download.
    if (filename) suggest({ filename, conflictAction: 'uniquify' });
  };
  event.addListener(listener);
  return () => event.removeListener(listener);
}

/**
 * Whether a finished download really is a PDF (by Chrome's MIME type, or by name when the
 * server sent a generic type).
 * @param {SaveResult} result
 * @returns {boolean}
 */
export function looksLikePdf(result) {
  const mime = result.mime.toLowerCase();
  if (mime.includes('pdf')) return true;
  if (!mime || mime === 'application/octet-stream' || mime === 'binary/octet-stream') {
    return /\.pdf$/i.test(result.name);
  }
  return false;
}

/** Short Turkish meaning of chrome.downloads error codes (exact codes first, then prefixes). */
const ERROR_TEXTS = [
  [/^TIMEOUT$/, 'zaman aşımı'],
  [/^SERVER_(FORBIDDEN|UNAUTHORIZED)$/, 'site izin vermedi'],
  [/^SERVER_BAD_CONTENT$/, 'dosya bulunamadı'],
  [/^SERVER_/, 'site hatası'],
  [/^NETWORK_/, 'bağlantı hatası'],
  [/^FILE_NO_SPACE$/, 'disk dolu'],
  [/^FILE_TOO_LARGE$/, 'dosya çok büyük'], // 1.5: the app link takes at most 15 MB per file
  [/^INVALID_(URL|DATA)$/, 'geçersiz adres'],
  [/^FILE_/, 'diske yazılamadı'],
  [/^USER_CANCELED$/, 'iptal edildi'],
  [/invalid filename/i, 'geçersiz dosya adı'],
];

/**
 * Error text for messages and meta.json: "zaman aşımı (TIMEOUT)"; unknown codes stay as they are.
 * @param {string|null} code
 * @returns {string}
 */
export function downloadErrorText(code) {
  const raw = String(code || 'INTERRUPTED');
  const hit = ERROR_TEXTS.find(([re]) => re.test(raw));
  return hit ? `${hit[1]} (${raw})` : raw;
}
