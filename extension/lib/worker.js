/**
 * Service-worker side: receives {type:'capture'} from the popup over a Port, runs the capture,
 * streams progress back, keeps the worker alive while it works, updates the badge and history.
 * A capture starts only from the user's click in the popup.
 *
 * Since 1.2 it also hosts the Gözcü (lib/gozcu.js): {type:'gozcu-*'} messages from the popup and
 * the alarms of the tabs the user chose to watch. Captures and Gözcü jobs share one queue.
 */
import { runCapture, CaptureError } from './capture.js';
import { LIMITS, PORT_NAME } from './constants.js';
import { createGozcu, GOZCU_SCAN_JOB, listenGozcu } from './gozcu.js';
import { createLock } from './lock.js';
import { MESSAGES } from './restricted.js';
import { addHistory, clearDraftIfSent, DEFAULT_SETTINGS, loadSettings, setRunState } from './storage.js';
import { errorText } from './tab.js';

const BADGE_CLEAR_MS = 20_000;

/** Timer that clears the last result badge; reset when a new capture starts. */
let badgeTimer = 0;

/**
 * Set the action badge for one tab; ignores closed tabs.
 * @param {typeof chrome} api
 * @param {number} tabId
 * @param {string} text
 * @param {string} [color]
 */
function setBadge(api, tabId, text, color = '#0f766e') {
  if (!api.action) return;
  Promise.resolve()
    .then(() => api.action.setBadgeBackgroundColor({ tabId, color }))
    .then(() => api.action.setBadgeText({ tabId, text }))
    .catch(() => {});
}

/**
 * Final Turkish message for a successful capture.
 * @param {import('./capture.js').CaptureResult} result
 * @returns {string}
 */
export function doneMessage(result) {
  const what = result.pageKind === 'liste'
    ? `liste sayfası, ${result.rows} ilan satırı, ${result.files.length} dosya`
    : `${result.files.length} dosya`;
  // 1.5: sent over the app link, or its fallback (the downloads folder) with the reason first.
  if (result.appFallback) return `İndirilenler klasörüne kaydedildi: ${what}. ${result.appFallback}.`;
  const base = result.via === 'http'
    ? `Uygulamaya gönderildi: ${what}.`
    : `Gönderildi: ${what}. Uygulama birkaç saniyede alır.`;
  if (!result.errors.length) return base;
  return `${base} ${result.errors.length} uyarı: ${result.errors[0]}`;
}

/**
 * Run one capture request and report through `post`.
 * @param {typeof chrome} api
 * @param {{tabId: unknown, windowId?: unknown, options?: object}} msg
 * @param {(m: object) => void} post
 * @param {{now?: () => Date, limits?: object}} [testHooks]
 * @param {import('./lock.js').Lock} [lock]  shared with the Gözcü
 * @returns {Promise<void>}
 */
async function handleCapture(api, msg, post, testHooks = {}, lock = createLock()) {
  const tabId = Number(msg.tabId);
  const windowId = Number.isInteger(msg.windowId) ? msg.windowId : undefined; // else the tab's own window
  const keepAlive = setInterval(() => {
    Promise.resolve(api.runtime.getPlatformInfo?.()).catch(() => {});
  }, LIMITS.keepAliveMs);
  const report = (p) => {
    post({ type: 'progress', text: p.text });
    setRunState(api, { running: true, text: p.text, tabId, at: Date.now() }).catch(() => {});
  };
  clearTimeout(badgeTimer);
  setBadge(api, tabId, '…');
  try {
    if (!Number.isInteger(tabId)) throw new CaptureError(MESSAGES.noTab, 'no-tab');
    const settings = await loadSettings(api).catch(() => ({ ...DEFAULT_SETTINGS }));
    const options = { ...settings, ...(msg.options && typeof msg.options === 'object' ? msg.options : {}) };
    if (lock.holder === GOZCU_SCAN_JOB) report({ text: 'Gözcü bir sekmeyi yeniliyor; bitince başlıyor…' });
    const result = await lock.run('capture', () => runCapture({ tabId, windowId, options }, { api, onProgress: report, ...testHooks }));
    await addHistory(api, {
      id: result.captureId,
      time: result.capturedAt,
      site: result.site,
      listingId: result.listingId,
      title: result.title,
      files: result.files.length,
      errors: result.errors.length,
      folder: result.folder,
      metaDownloadId: result.metaDownloadId,
      kind: result.pageKind,
      rows: result.rows,
      via: result.via,
    }).catch(() => {});
    await clearDraftIfSent(api, options.note).catch(() => {});
    const message = doneMessage(result);
    const warn = result.errors.length > 0;
    await setRunState(api, { running: false, ok: true, warn, text: message, tabId, at: Date.now() }).catch(() => {});
    post({
      type: 'done',
      message,
      captureId: result.captureId,
      folder: result.folder,
      files: result.files.map((f) => f.name),
      errors: result.errors,
    });
    setBadge(api, tabId, '✓', '#15803d');
  } catch (err) {
    const message = err instanceof CaptureError ? err.message : `Beklenmeyen hata: ${errorText(err)}`;
    if (!(err instanceof CaptureError)) console.error('Kelepir capture failed', err);
    await setRunState(api, { running: false, ok: false, text: message, tabId, at: Date.now() }).catch(() => {});
    post({ type: 'error', message });
    setBadge(api, tabId, '!', '#b91c1c');
  } finally {
    clearInterval(keepAlive);
    badgeTimer = setTimeout(() => setBadge(api, tabId, ''), BADGE_CLEAR_MS);
  }
}

/**
 * Register the worker's listeners. Must be called synchronously at the top level of the
 * service worker script (MV3 requirement).
 * @param {typeof chrome} api
 * @param {{now?: () => Date, limits?: object, gozcu?: object}} [testHooks]  only used by the tests
 *   (`gozcu`: hooks for createGozcu, e.g. a clock and shorter waits)
 * @returns {{gozcu: ReturnType<typeof createGozcu>, lock: import('./lock.js').Lock}}
 */
export function startWorker(api, testHooks = {}) {
  /** Only one capture at a time (screenshots share the tab's scroll position). */
  let running = false;
  const { gozcu: gozcuHooks, ...captureHooks } = testHooks;
  /** Captures and Gözcü jobs run one after the other. */
  const lock = createLock();
  // busy: a capture request is being handled (the Gözcü's self-update never reloads under it).
  const gozcu = createGozcu(api, { ...(gozcuHooks || {}), lock, busy: () => running });

  api.runtime.onInstalled.addListener((details) => {
    api.storage.local
      .get('settings')
      .then(({ settings }) => (settings ? undefined : api.storage.local.set({ settings: { ...DEFAULT_SETTINGS } })))
      .catch(() => {});
    // An update or reload clears the alarms: set the Gözcü's again for the tabs it watches. After an
    // update to another version (also the Gözcü's self-update) its status capture says updated_from.
    gozcu.reconcile('installed', { fresh: true, previousVersion: details?.previousVersion })
      .catch((err) => console.error('Kelepir Gözcü reconcile failed', err));
  });

  listenGozcu(api, gozcu);

  api.runtime.onMessage?.addListener((msg, sender, sendResponse) => {
    if (!msg || typeof msg.type !== 'string' || !msg.type.startsWith('gozcu-')) return false;
    if (sender?.id && sender.id !== api.runtime.id) return false;
    gozcu
      .handleMessage(msg)
      .then((res) => sendResponse(res), (err) => sendResponse({ ok: false, level: 'error', message: `Beklenmeyen hata: ${errorText(err)}` }));
    return true; // the answer comes asynchronously
  });

  api.runtime.onConnect.addListener((port) => {
    if (port.name !== PORT_NAME) return;
    if (port.sender?.id && port.sender.id !== api.runtime.id) {
      port.disconnect();
      return;
    }
    let connected = true;
    port.onDisconnect.addListener(() => {
      connected = false; // popup closed: keep working, stop posting
    });
    const post = (m) => {
      if (!connected) return;
      try {
        port.postMessage(m);
      } catch {
        connected = false;
      }
    };
    port.onMessage.addListener((msg) => {
      if (!msg || msg.type !== 'capture') return;
      if (running) {
        post({ type: 'error', message: MESSAGES.busy });
        return;
      }
      running = true;
      handleCapture(api, msg, post, captureHooks, lock).finally(() => {
        running = false;
      });
    });
  });

  return { gozcu, lock };
}
