/**
 * One capture, end to end (runs in the service worker so it survives the popup closing):
 *  1. read the page; restricted pages fail here and nothing is saved
 *  2. listing ("ilan") or search results ("liste"); listing photos to save (listings only)
 *  3. screenshots, kept in memory (always the full page on a results page)
 *  4. save sayfa.txt, ekran-NN.jpg, foto-NN.* and ekspertiz-N.pdf with chrome.downloads,
 *     waiting until every one has completed or failed
 *  5. save meta.json LAST: it is the completion marker for the app's folder watcher
 * 1.5: with the popup's app link (lib/app-link.js) steps 4-5 go to the app in one POST instead
 * (lib/sink.js), the downloads folder being the fallback; without it nothing changes.
 */
import { activeAppLink } from './app-link.js';
import { DEFAULT_SUBFOLDER, LIMITS, PAGE_KIND } from './constants.js';
import {
  buildMeta, buildPageText, damageOptions, extractOptions, metaDataUrl, pickDamage, planReportLinks,
} from './compose.js';
import { downloadErrorText, looksLikePdf, nameByMime } from './downloads.js';
import { fitTextDataUrl } from './encode.js';
import { decidePageKind, listOptions, needsRowScan } from './list-rows.js';
import {
  istanbulIso, joinPath, listingIdFromUrl, makeCaptureId, normalizeSubfolder, pickPageUrl, siteTag,
} from './naming.js';
import { extractListRows } from './page-list.js';
import { readDamage } from './page-damage.js';
import { extractPhotos } from './page-photos.js';
import { extractPage } from './page-scripts.js';
import { looksLikeImage, photoCountOf, photoExtFromMime, photoOptions, planPhotos } from './photos.js';
import { MESSAGES, restrictedReason, scriptErrorReason } from './restricted.js';
import { scrubPhones } from './scrub.js';
import { takeScreenshots } from './screenshots.js';
import { createSink } from './sink.js';
import { errorText, runInTab, sleep } from './tab.js';

/** An expected failure with a Turkish message for the popup. */
export class CaptureError extends Error {
  /**
   * @param {string} message  Turkish, shown to the user as is
   * @param {string} [code]   stable id for tests and logs
   */
  constructor(message, code = 'error') {
    super(message);
    this.name = 'CaptureError';
    this.code = code;
  }
}

/**
 * @typedef {Object} CaptureOptions
 * @property {boolean} fullPage   scroll and take up to 10 screenshots (else one visible shot)
 * @property {boolean} pdfs       download ekspertiz PDFs found on the page
 * @property {boolean} photos     download the listing's photos ("İlan fotoğraflarını al")
 * @property {number} photoCount  at most this many photos (0..15)
 * @property {string} note        the user's note ("Notum / satıcıdan duyduklarım")
 * @property {string} subfolder   folder inside Chrome's download directory
 */

/**
 * @typedef {Object} CaptureResult
 * @property {string} captureId
 * @property {string} folder       relative to the download directory, "/" separated
 * @property {string} site
 * @property {string|null} listingId
 * @property {string} title
 * @property {string} capturedAt
 * @property {'ilan'|'liste'} pageKind
 * @property {string} pageUrl      meta.url: the canonical listing link, or the results page URL
 * @property {number} rows         result rows written to sayfa.txt (results pages)
 * @property {import('./compose.js').CaptureFile[]} files
 * @property {string[]} reportLinks
 * @property {string[]} errors
 * @property {number|null} metaDownloadId
 * @property {'downloads'|'http'} via  1.5: where the capture went (the app link, or the downloads folder)
 * @property {string|null} appFallback  1.5: the app link failed, the files went to the downloads folder (why)
 */

/**
 * Validate options coming from the popup.
 * @param {unknown} raw
 * @returns {CaptureOptions}
 */
export function normalizeOptions(raw) {
  const o = raw && typeof raw === 'object' ? /** @type {Record<string, unknown>} */ (raw) : {};
  return {
    fullPage: o.fullPage !== false,
    pdfs: o.pdfs !== false,
    photos: o.photos !== false,
    photoCount: photoCountOf(o.photoCount),
    note: typeof o.note === 'string' ? o.note.slice(0, 5000) : '',
    subfolder: normalizeSubfolder(/** @type {string} */ (o.subfolder)) ?? DEFAULT_SUBFOLDER,
  };
}

/**
 * Read the page in the tab and reject pages that must not be captured.
 * @param {typeof chrome} api
 * @param {number} tabId
 * @param {typeof LIMITS} limits
 * @returns {Promise<{tab: chrome.tabs.Tab, page: import('./page-scripts.js').PageExtract}>}
 */
async function readPage(api, tabId, limits) {
  let tab;
  try {
    tab = await api.tabs.get(tabId);
  } catch {
    throw new CaptureError(MESSAGES.noTab, 'no-tab');
  }
  const before = restrictedReason(tab.url);
  if (before) throw new CaptureError(MESSAGES[before], before);
  let page;
  try {
    page = await runInTab(api, tab.id, extractPage, [extractOptions(limits)]);
  } catch (err) {
    const reason = scriptErrorReason(tab.url, errorText(err));
    throw new CaptureError(reason ? MESSAGES[reason] : MESSAGES.noAccess, reason || 'no-access');
  }
  if (!page || typeof page.href !== 'string') throw new CaptureError(MESSAGES.noAccess, 'no-access');
  if (/pdf/i.test(page.contentType)) throw new CaptureError(MESSAGES.pdf, 'pdf');
  const after = restrictedReason(page.href);
  if (after) throw new CaptureError(MESSAGES[after], after);
  return { tab, page };
}

/**
 * Run one more injected reader (rows, photos) on the page that was read. A failure or another
 * page in the tab is only a warning: the capture goes on without that part.
 * @template T
 * @param {typeof chrome} api
 * @param {number} tabId
 * @param {(...args: any[]) => T} func
 * @param {any[]} args
 * @param {import('./page-scripts.js').PageExtract} page
 * @param {string} label   Turkish name of the part for warnings
 * @param {string[]} errors  appended
 * @returns {Promise<T|null>}
 */
async function readMore(api, tabId, func, args, page, label, errors) {
  try {
    const result = await runInTab(api, tabId, func, args);
    if (!result || String(result.href).split('#')[0] !== page.href.split('#')[0]) {
      errors.push(`Sayfa okuma: ${label}: sayfa değişti`);
      return null;
    }
    for (const e of result.errors || []) errors.push(`Sayfa okuma: ${e}`);
    return result;
  } catch (err) {
    errors.push(`Sayfa okuma: ${label}: ${errorText(err)}`);
    return null;
  }
}

/**
 * Saver for one capture folder (lib/sink.js: downloads folder or the app) that also reports
 * "Kaydediliyor n/total…".
 * @param {ReturnType<typeof createSink>} sink
 * @param {number} total
 * @param {(p: {text: string}) => void} progress
 * @returns {(name: string, url: string, timeoutMs: number, opts?: object) => Promise<import('./downloads.js').SaveResult>}
 */
function createSaver(sink, total, progress) {
  let saved = 0;
  const tick = () => {
    saved += 1;
    progress({ text: `${sink.mode === 'http' ? 'Hazırlanıyor' : 'Kaydediliyor'} ${saved}/${total}…` });
  };
  const save = (name, url, timeoutMs, opts) => {
    tick();
    return sink.save(name, url, timeoutMs, opts);
  };
  save.tick = tick; // meta.json goes through sink.finish
  return save;
}

/**
 * Save the screenshots as ekran-01.jpg, ekran-02.jpg, ...
 * @param {ReturnType<typeof createSaver>} save
 * @param {string[]} shots  JPEG data URLs
 * @param {typeof LIMITS} limits
 * @param {import('./compose.js').CaptureFile[]} files  appended
 * @param {string[]} errors  appended
 */
async function saveScreenshots(save, shots, limits, files, errors) {
  for (const [i, shot] of shots.entries()) {
    const name = `ekran-${String(i + 1).padStart(2, '0')}.jpg`;
    const r = await save(name, shot, limits.dataDownloadTimeoutMs);
    if (r.ok) files.push({ name: r.name, kind: 'screenshot', bytes: r.bytes });
    else errors.push(`${name} kaydedilemedi: ${downloadErrorText(r.error)}`);
  }
}

/**
 * Download the listing photos as foto-01.jpg, foto-02.png, ... Downloads start
 * limits.photoStartGapMs apart and run side by side; this returns only when every one has
 * completed or failed. The extension comes from the response MIME type (onDeterminingFilename),
 * else from the URL. A response that is not a picture is deleted and reported. Also used by the
 * Gözcü for the listing pages it opens (lib/gozcu.js, up to 6 photos). 1.5: with the app link the
 * sink fetches each photo and names it from the response type itself (`rename`).
 * @param {typeof chrome} api
 * @param {ReturnType<typeof createSink>} sink  the capture folder (downloads folder or the app)
 * @param {(name: string, url: string, timeoutMs: number, opts?: object) => Promise<import('./downloads.js').SaveResult>} save
 *   saves one file into the sink (createSaver, or sink.save)
 * @param {Array<{url: string, ext: string}>} photos
 * @param {{photoStartGapMs: number, photoDownloadTimeoutMs: number}} limits
 * @param {{files: import('./compose.js').CaptureFile[], errors: string[]}} out  appended
 */
export async function savePhotos(api, sink, save, photos, limits, { files, errors }) {
  if (!photos.length) return;
  const slots = new Map(photos.map((p, i) => [p.url, { stem: `foto-${String(i + 1).padStart(2, '0')}`, ext: p.ext }]));
  const stopNaming = nameByMime(api, (item) => {
    const slot = slots.get(item.url);
    return slot ? joinPath(sink.folder, `${slot.stem}${photoExtFromMime(item.mime) || slot.ext}`) : null;
  });
  const jobs = [];
  try {
    for (const [i, photo] of photos.entries()) {
      if (i > 0) await sleep(limits.photoStartGapMs);
      const slot = slots.get(photo.url);
      const name = `${slot.stem}${slot.ext}`;
      const rename = (mime) => `${slot.stem}${photoExtFromMime(mime) || slot.ext}`;
      jobs.push(save(name, photo.url, limits.photoDownloadTimeoutMs, { rename }).then((r) => ({ r, name, url: photo.url })));
    }
    for (const { r, name, url } of await Promise.all(jobs)) {
      if (r.ok && looksLikeImage(r)) {
        files.push({ name: r.name, kind: 'photo', bytes: r.bytes, url });
      } else if (r.ok) {
        await sink.discard(r);
        errors.push(`${r.name}: resim değil (${r.mime || 'bilinmeyen tür'}), silindi`);
      } else {
        errors.push(`${name} indirilemedi: ${downloadErrorText(r.error)}`);
      }
    }
  } finally {
    await Promise.allSettled(jobs); // never leave a photo download running behind meta.json
    stopNaming();
  }
}

/**
 * Download report PDFs as ekspertiz-N.pdf. A response that is not a PDF (an HTML login or
 * challenge page, say) is deleted and its URL kept in report_links instead; nothing is retried.
 * @param {ReturnType<typeof createSink>} sink
 * @param {ReturnType<typeof createSaver>} save
 * @param {string[]} urls
 * @param {typeof LIMITS} limits
 * @param {{files: import('./compose.js').CaptureFile[], errors: string[], reportLinks: string[]}} out  appended
 */
export async function savePdfs(sink, save, urls, limits, { files, errors, reportLinks }) {
  for (const [i, url] of urls.entries()) {
    const name = `ekspertiz-${i + 1}.pdf`;
    const r = await save(name, url, limits.pdfDownloadTimeoutMs);
    if (r.ok && looksLikePdf(r)) {
      files.push({ name: r.name, kind: 'pdf', bytes: r.bytes, url });
      continue;
    }
    if (r.ok) {
      await sink.discard(r);
      errors.push(`${name}: PDF değil (${r.mime || 'bilinmeyen tür'}), bağlantı olarak eklendi`);
    } else {
      errors.push(`${name} indirilemedi: ${downloadErrorText(r.error)}`);
    }
    reportLinks.push(url);
  }
}

/**
 * Capture the page in `request.tabId` (a listing or a search-results page) into
 * <subfolder>/<capture-id>/.
 * @param {{tabId: number, windowId?: number, options?: Partial<CaptureOptions>}} request
 * @param {{api: typeof chrome, onProgress?: (p: {text: string}) => void, now?: () => Date,
 *   limits?: Partial<typeof LIMITS>, appLink?: import('./app-link.js').AppLink|null, fetch?: typeof fetch}} ctx
 *   appLink: the app link to use (default: the popup's, when its permission is granted; null = the
 *   downloads folder); fetch: tests replace the network
 * @returns {Promise<CaptureResult>}
 * @throws {CaptureError}
 */
export async function runCapture(request, ctx) {
  const { api } = ctx;
  const limits = { ...LIMITS, ...(ctx.limits || {}) };
  const now = ctx.now || (() => new Date());
  const progress = (p) => {
    try {
      ctx.onProgress?.(p);
    } catch {
      // the popup may be gone; the capture goes on
    }
  };
  const options = normalizeOptions(request.options);
  const errors = [];

  progress({ text: 'Sayfa okunuyor…' });
  const { tab, page } = await readPage(api, request.tabId, limits);
  for (const e of page.errors || []) errors.push(`Sayfa okuma: ${e}`);

  // Listing or search results? A results page keeps its own URL (filters, page number) and has
  // no listing id; a listing uses its canonical link.
  const site = siteTag(page.href);
  const list = needsRowScan(page.href, site)
    ? await readMore(api, tab.id, extractListRows, [listOptions(limits)], page, 'liste', errors)
    : null;
  const rows = list?.rows || [];
  const pageKind = decidePageKind({ href: page.href, site, rows, strong: Boolean(list?.strong), jsonLd: page.jsonLd, limits });
  const isList = pageKind === PAGE_KIND.list;
  const pageUrl = isList ? page.href : pickPageUrl(page);
  const listingId = isList ? null : listingIdFromUrl(pageUrl, site);

  const date = now();
  const capturedAt = istanbulIso(date);
  const captureId = makeCaptureId({ date, site, listingId, maxChars: limits.captureIdMaxChars });
  const folder = joinPath(options.subfolder, captureId);

  // Photos the page already shows (listings only; a results page shows other people's cars).
  const wantPhotos = !isList && options.photos && options.photoCount > 0;
  const found = wantPhotos
    ? await readMore(api, tab.id, extractPhotos, [photoOptions(limits)], page, 'fotoğraf', errors)
    : null;
  const photos = planPhotos(found?.candidates || [], { max: wantPhotos ? options.photoCount : 0 });
  // 1.6: per-part damage from the page itself when the diagram has no sahibinden classes (arabam).
  if (!isList && !(page.damage || []).length) {
    const reading = await readMore(api, tab.id, readDamage, [damageOptions()], page, 'hasar şeması', errors);
    page.damage = pickDamage(page.damage, reading);
  }

  const windowId = request.windowId ?? tab.windowId;
  const shots = await takeScreenshots(api, {
    tabId: tab.id, windowId, url: tab.url, fullPage: options.fullPage || isList, limits, onProgress: progress, errors,
  });

  // A results page: no PDFs are looked for, no report links.
  const plan = isList
    ? { download: [], links: [] }
    : planReportLinks(page.links, { pdfs: options.pdfs, maxPdf: limits.maxPdfDownloads });
  const reportLinks = [...plan.links];
  const files = [];
  const link = ctx.appLink !== undefined ? ctx.appLink : await activeAppLink(api);
  const sink = createSink(api, { root: options.subfolder, captureId, link, fetchImpl: ctx.fetch || null });
  const save = createSaver(sink, 2 + shots.length + photos.length + plan.download.length, progress);

  // sayfa.txt first: if even this fails, the download settings are wrong; stop without meta.json.
  const text = buildPageText({
    page,
    capturedAt,
    note: options.note,
    site,
    listingId,
    pageUrl,
    pageKind,
    rows,
    reportLinks: isList ? [] : (page.links || []).map((l) => l.url),
  });
  const textFile = fitTextDataUrl(text, 'text/plain', limits.maxDataUrlChars, '\n[... metin kısaltıldı]\n');
  if (textFile.truncated) errors.push('sayfa.txt çok büyüktü, kısaltıldı');
  const textResult = await save('sayfa.txt', textFile.url, limits.dataDownloadTimeoutMs);
  if (!textResult.ok) {
    throw new CaptureError(`${MESSAGES.saveFailed} Hata: ${downloadErrorText(textResult.error)}`, 'save-failed');
  }
  files.push({ name: textResult.name, kind: 'text', bytes: textResult.bytes });

  await saveScreenshots(save, shots, limits, files, errors);
  await savePhotos(api, sink, save, photos, limits, { files, errors });
  await savePdfs(sink, save, plan.download, limits, { files, errors, reportLinks });

  // meta.json LAST: every other download has finished or failed by now (with the app link: one
  // POST of everything; its fallback writes the same files to the downloads folder first).
  if (sink.mode === 'http') progress({ text: 'Uygulamaya gönderiliyor…' });
  else save.tick();
  const version = api.runtime.getManifest().version;
  const metaFor = ({ errors: extra, drop }) => metaDataUrl(buildMeta({
    captureId, page, site, listingId, capturedAt, note: options.note, files: files.filter((f) => !drop.has(f.name)), reportLinks,
    errors: [...errors, ...extra], version, url: pageUrl,
  }), limits.maxDataUrlChars);
  const metaResult = await sink.finish(metaFor, limits.dataDownloadTimeoutMs);
  errors.push(...metaResult.errors);
  if (!metaResult.ok) {
    throw new CaptureError(
      `meta.json kaydedilemedi: ${downloadErrorText(metaResult.error)}. Diğer dosyalar klasörde duruyor.`,
      'meta-failed',
    );
  }

  return {
    captureId,
    folder,
    site,
    listingId,
    title: scrubPhones(page.title).slice(0, 160),
    capturedAt,
    pageKind,
    pageUrl,
    rows: isList ? rows.length : 0,
    files,
    reportLinks,
    errors,
    metaDownloadId: metaResult.id,
    via: metaResult.via,
    appFallback: sink.mode === 'http' && metaResult.via !== 'http' ? metaResult.errors[0] || null : null,
  };
}
