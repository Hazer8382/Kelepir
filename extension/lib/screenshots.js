/**
 * Screenshots with chrome.tabs.captureVisibleTab (JPEG). Full-page mode scrolls the page in
 * steps of ~85 % of the viewport, at most `maxScreenshots` shots, at least `minCaptureGapMs`
 * apart (Chrome rate-limits captureVisibleTab), and restores the original scroll position.
 */
import { base64ToBytes, bytesToBase64 } from './encode.js';
import { pageScroll } from './page-scripts.js';
import { errorText, runInTab, sleep } from './tab.js';

const QUOTA_RE = /MAX_CAPTURE_VISIBLE_TAB_CALLS_PER_SECOND/i;

/**
 * Re-encode a JPEG data URL smaller (OffscreenCanvas in the worker) until it fits `maxChars`.
 * @param {string} dataUrl
 * @param {number} maxChars
 * @returns {Promise<string>}
 */
export async function fitJpegDataUrl(dataUrl, maxChars) {
  if (typeof dataUrl !== 'string' || !dataUrl.startsWith('data:image/')) throw new Error('geçersiz görüntü verisi');
  if (dataUrl.length <= maxChars) return dataUrl;
  const bytes = base64ToBytes(dataUrl.slice(dataUrl.indexOf(',') + 1));
  const bitmap = await createImageBitmap(new Blob([bytes], { type: 'image/jpeg' }));
  try {
    let scale = 1;
    let quality = 0.7;
    for (let attempt = 0; attempt < 6; attempt += 1) {
      const width = Math.max(1, Math.round(bitmap.width * scale));
      const height = Math.max(1, Math.round(bitmap.height * scale));
      const canvas = new OffscreenCanvas(width, height);
      canvas.getContext('2d').drawImage(bitmap, 0, 0, width, height);
      const blob = await canvas.convertToBlob({ type: 'image/jpeg', quality });
      const url = `data:image/jpeg;base64,${bytesToBase64(new Uint8Array(await blob.arrayBuffer()))}`;
      if (url.length <= maxChars) return url;
      scale *= Math.min(0.9, Math.sqrt(maxChars / url.length) * 0.95);
      quality = Math.max(0.5, quality - 0.05);
    }
  } finally {
    bitmap.close();
  }
  throw new Error('görüntü küçültülemedi');
}

/**
 * Whether a screenshot is essentially one colour: a minimized window, a locked screen or a page that
 * has not painted gives a black or white picture. The picture is scaled down to `size` pixels wide;
 * it is blank when at least `share` of those pixels lie within `spread` levels (each channel) of
 * their mean colour. JPEG noise stays far below that; text, photos and page parts far above.
 * @param {string} dataUrl  data:image/... URL
 * @param {{size?: number, share?: number, spread?: number}} [opts]
 * @returns {Promise<boolean>}
 */
export async function isBlankShot(dataUrl, { size = 96, share = 0.995, spread = 16 } = {}) {
  if (typeof dataUrl !== 'string' || !dataUrl.startsWith('data:image/')) return true;
  const type = dataUrl.slice(5, dataUrl.search(/[;,]/));
  const bitmap = await createImageBitmap(new Blob([base64ToBytes(dataUrl.slice(dataUrl.indexOf(',') + 1))], { type }));
  try {
    const width = Math.max(1, Math.min(size, bitmap.width));
    const height = Math.max(1, Math.round((bitmap.height * width) / Math.max(1, bitmap.width)));
    const canvas = new OffscreenCanvas(width, height);
    const ctx = canvas.getContext('2d', { willReadFrequently: true });
    ctx.drawImage(bitmap, 0, 0, width, height);
    const { data } = ctx.getImageData(0, 0, width, height);
    const n = data.length / 4;
    const mean = [0, 0, 0];
    for (let i = 0; i < data.length; i += 4) for (let c = 0; c < 3; c += 1) mean[c] += data[i + c] / n;
    let near = 0;
    for (let i = 0; i < data.length; i += 4) {
      if (Math.abs(data[i] - mean[0]) <= spread && Math.abs(data[i + 1] - mean[1]) <= spread
        && Math.abs(data[i + 2] - mean[2]) <= spread) near += 1;
    }
    return near >= share * n;
  } finally {
    bitmap.close();
  }
}

/**
 * 1.6: wait (at most `maxMs`, checking every 200 ms) until no picture in view is still loading, so the
 * Gözcü's first screenshot does not show an empty gallery. A page script that fails only ends the wait.
 * @param {typeof chrome} api
 * @param {number} tabId
 * @param {number} maxMs
 * @returns {Promise<number>} pictures still loading when the wait ended
 */
export async function waitForPictures(api, tabId, maxMs) {
  const until = Date.now() + Math.max(0, maxMs);
  let pending = 0;
  for (;;) {
    try {
      pending = Number((await runInTab(api, tabId, pageScroll, [{ action: 'pending' }]))?.pending) || 0;
    } catch {
      return 0;
    }
    if (!pending || Date.now() >= until) return pending;
    await sleep(Math.min(200, until - Date.now()));
  }
}

/**
 * Page identity for "is it still the same page": the URL without its #fragment (galleries and
 * section links change only the fragment).
 * @param {string|undefined} url
 * @returns {string}
 */
function pageKey(url) {
  return String(url || '').split('#')[0];
}

/**
 * Take the screenshots of one capture. Problems are appended to `errors`; whatever was taken
 * before a problem is still returned.
 * @param {typeof chrome} api
 * @param {{tabId: number, windowId: number, url?: string, fullPage: boolean, limits: Object,
 *   onProgress?: (p: {text: string}) => void, errors: string[]}} args  `url` = tab URL when the
 *   page was read; screenshots stop if the tab shows another page
 * @returns {Promise<string[]>} JPEG data URLs, each within limits.maxDataUrlChars
 */
export async function takeScreenshots(api, { tabId, windowId, url = '', fullPage, limits, onProgress = () => {}, errors }) {
  const shots = [];
  let lastShotAt = 0;
  let pageChanged = false;

  /**
   * Checked right before every captureVisibleTab call (after the pacing wait): the listing must
   * still be the active tab of its window and show the same page. A same-site navigation keeps
   * the activeTab grant, so without the URL check another listing could end up in this capture.
   */
  const checkTab = async () => {
    const tab = await api.tabs.get(tabId);
    if (!tab.active || tab.windowId !== windowId) throw new Error('sekme değişti');
    if (url && tab.url && pageKey(tab.url) !== pageKey(url)) {
      pageChanged = true;
      throw new Error('sayfa değişti');
    }
  };

  /** One captureVisibleTab call, at least minCaptureGapMs after the previous one ended. */
  const shoot = async () => {
    await sleep(lastShotAt + limits.minCaptureGapMs - Date.now());
    await checkTab();
    const options = { format: 'jpeg', quality: limits.jpegQuality };
    let dataUrl;
    try {
      dataUrl = await api.tabs.captureVisibleTab(windowId, options);
    } catch (err) {
      if (!QUOTA_RE.test(errorText(err))) throw err;
      lastShotAt = Date.now();
      await sleep(1000);
      await checkTab();
      dataUrl = await api.tabs.captureVisibleTab(windowId, options);
    } finally {
      lastShotAt = Date.now();
    }
    return fitJpegDataUrl(dataUrl, limits.maxDataUrlChars);
  };

  if (!fullPage) {
    onProgress({ text: 'Ekran görüntüsü alınıyor…' });
    try {
      shots.push(await shoot());
    } catch (err) {
      errors.push(`Ekran görüntüsü alınamadı: ${errorText(err)}`);
    }
    return shots;
  }

  let start = null;
  try {
    start = await runInTab(api, tabId, pageScroll, [{ action: 'measure' }]);
    const step = Math.max(1, Math.floor(start.viewport * limits.scrollStepRatio));
    const expected = Math.min(limits.maxScreenshots, 1 + Math.ceil(Math.max(0, start.height - start.viewport) / step));
    let target = 0;
    let previousY = null;
    for (let i = 0; i < limits.maxScreenshots; i += 1) {
      const pos = await runInTab(api, tabId, pageScroll, [{ action: 'scroll', y: target }]);
      if (previousY !== null && pos.y <= previousY + 0.5) break; // could not scroll further
      await sleep(limits.scrollSettleMs);
      onProgress({ text: `Ekran görüntüsü ${i + 1}/${Math.max(expected, i + 1)}…` });
      shots.push(await shoot());
      previousY = pos.y;
      if (pos.y + pos.viewport >= pos.height - 2) break; // bottom reached
      target = pos.y + Math.max(1, Math.floor(pos.viewport * limits.scrollStepRatio));
    }
  } catch (err) {
    errors.push(`Ekran görüntüsü ${shots.length + 1} alınamadı: ${errorText(err)}`);
  } finally {
    // Never scroll a page the user has navigated to in the meantime.
    if (start && !pageChanged) {
      try {
        await runInTab(api, tabId, pageScroll, [{ action: 'restore', x: start.x, y: start.y }]);
      } catch (err) {
        errors.push(`Kaydırma konumu geri alınamadı: ${errorText(err)}`);
      }
    }
  }
  return shots;
}
