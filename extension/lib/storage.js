/**
 * chrome.storage helpers. storage.local keeps settings and the capture history (never page
 * content), and for the Gözcü its settings, the watched tabs, the seen listing ids per site and
 * (1.3) per site the listings still to open and the times of the listing pages opened in the last
 * hour; storage.session keeps the running state and the unsent note draft.
 */
import { DEFAULT_SUBFOLDER, GOZCU, LIMITS } from './constants.js';
import { mergeSeen, normalizeGozcuSettings } from './gozcu-core.js';

/** @typedef {{subfolder: string, fullPage: boolean, pdfs: boolean, photos: boolean, photoCount: number}} Settings */

/** @type {Readonly<Settings>} */
export const DEFAULT_SETTINGS = Object.freeze({
  subfolder: DEFAULT_SUBFOLDER,
  fullPage: true,
  pdfs: true,
  photos: true,
  photoCount: LIMITS.defaultPhotoCount,
});

/**
 * @typedef {Object} HistoryEntry
 * @property {string} id            capture id (= folder name)
 * @property {string} time          ISO-8601 +03:00
 * @property {string} site
 * @property {string|null} listingId
 * @property {string} title
 * @property {number} files
 * @property {number} errors
 * @property {string} folder
 * @property {number|null} metaDownloadId
 * @property {'ilan'|'liste'} [kind]   page kind (missing in entries of version 1.0)
 * @property {number} [rows]           result rows of a "liste" capture
 */

/**
 * @param {typeof chrome} api
 * @returns {Promise<Settings>}
 */
export async function loadSettings(api) {
  const { settings } = await api.storage.local.get('settings');
  return { ...DEFAULT_SETTINGS, ...(settings && typeof settings === 'object' ? settings : {}) };
}

/**
 * @param {typeof chrome} api
 * @param {Partial<Settings>} patch
 * @returns {Promise<Settings>}
 */
export async function saveSettings(api, patch) {
  const next = { ...(await loadSettings(api)), ...patch };
  await api.storage.local.set({ settings: next });
  return next;
}

/**
 * @param {typeof chrome} api
 * @returns {Promise<HistoryEntry[]>} newest first
 */
export async function loadHistory(api) {
  const { history } = await api.storage.local.get('history');
  return Array.isArray(history) ? history : [];
}

/**
 * @param {typeof chrome} api
 * @param {HistoryEntry} entry
 * @returns {Promise<void>}
 */
export async function addHistory(api, entry) {
  const history = [entry, ...(await loadHistory(api))].slice(0, LIMITS.historySize);
  await api.storage.local.set({ history });
}

/**
 * Forget the popup's unsent-note draft once that note has been sent. The worker does this
 * because the popup may have been closed before the capture finished.
 * @param {typeof chrome} api
 * @param {string} note  the note that was sent
 * @returns {Promise<void>}
 */
export async function clearDraftIfSent(api, note) {
  const { draft } = await api.storage.session.get('draft');
  if (draft && typeof draft.text === 'string' && draft.text.trim() === String(note || '').trim()) {
    await api.storage.session.remove('draft');
  }
}

/**
 * Running/last capture, for popups opened later. `warn` = finished with warnings; `tabId` = the
 * captured tab (a popup shows a failure only on that tab).
 * @typedef {{running: boolean, text: string, ok?: boolean, warn?: boolean, tabId?: number, at: number}} RunState
 */

/**
 * @param {typeof chrome} api
 * @param {RunState} state
 * @returns {Promise<void>}
 */
export async function setRunState(api, state) {
  await api.storage.session.set({ run: state });
}

/**
 * @param {typeof chrome} api
 * @returns {Promise<RunState|null>}
 */
export async function loadRunState(api) {
  const { run } = await api.storage.session.get('run');
  return run && typeof run === 'object' ? run : null;
}

// ------------------------------------------------------------------ Gözcü

/**
 * storage keys of the Gözcü (local: settings, tabs, last status, 1.3.2 a new version seen in the
 * extension folder (gozcu-core.js updateDecision); session: a start that waits for the host
 * permission the user is being asked for).
 */
export const GOZCU_KEYS = Object.freeze({
  settings: 'gozcuSettings', tabs: 'gozcuTabs', lastStatus: 'gozcuLastStatus', pending: 'gozcuPending', update: 'gozcuUpdate',
  // 1.4 (U29): request tokens already taken from the request file, request results not yet in a
  // status capture, epoch ms of the `ilk` requests opened by the request alarm (the hourly cap)
  requestsHandled: 'gozcuRequestsHandled', requestResults: 'gozcuRequestResults', requestRuns: 'gozcuRequestRuns',
});

/**
 * @param {typeof chrome} api
 * @param {string} key
 * @returns {Promise<unknown[]>}
 */
async function loadList(api, key) {
  const data = await api.storage.local.get(key);
  return Array.isArray(data[key]) ? data[key] : [];
}

/**
 * Request tokens the Gözcü already took from the request file (each is opened once).
 * @param {typeof chrome} api
 * @returns {Promise<string[]>}
 */
export async function loadHandledRequests(api) {
  return (await loadList(api, GOZCU_KEYS.requestsHandled)).filter((t) => typeof t === 'string');
}

/** @param {typeof chrome} api @param {string[]} tokens */
export async function saveHandledRequests(api, tokens) {
  await api.storage.local.set({ [GOZCU_KEYS.requestsHandled]: tokens });
}

/**
 * Request results waiting for the next status capture (oldest first).
 * @param {typeof chrome} api
 * @returns {Promise<Array<{token: string, result: string, at: string, landed_listing_id: string|null}>>}
 */
export async function loadRequestResults(api) {
  return (await loadList(api, GOZCU_KEYS.requestResults)).filter((r) => r && typeof r === 'object' && typeof r.token === 'string');
}

/**
 * Append request results (at most GOZCU.requestResultsMax kept, the oldest dropped).
 * @param {typeof chrome} api
 * @param {Array<{token: string, result: string, at: string, landed_listing_id: string|null}>} results
 */
export async function addRequestResults(api, results) {
  if (!results.length) return;
  const next = [...(await loadRequestResults(api)), ...results].slice(-GOZCU.requestResultsMax);
  await api.storage.local.set({ [GOZCU_KEYS.requestResults]: next });
}

/**
 * Drop the first `count` results (a status capture carried them).
 * @param {typeof chrome} api
 * @param {number} count
 */
export async function dropRequestResults(api, count) {
  const rest = (await loadRequestResults(api)).slice(count);
  if (rest.length) await api.storage.local.set({ [GOZCU_KEYS.requestResults]: rest });
  else await api.storage.local.remove(GOZCU_KEYS.requestResults);
}

/** @param {typeof chrome} api @returns {Promise<number[]>} */
export async function loadRequestRuns(api) {
  return (await loadList(api, GOZCU_KEYS.requestRuns)).map(Number).filter(Number.isFinite);
}

/** @param {typeof chrome} api @param {number[]} runs */
export async function saveRequestRuns(api, runs) {
  await api.storage.local.set({ [GOZCU_KEYS.requestRuns]: runs });
}

/**
 * Seen-ids key of one site.
 * @param {string} site
 * @returns {string}
 */
export function seenKey(site) {
  return `gozcuSeen_${site}`;
}

/**
 * @param {typeof chrome} api
 * @returns {Promise<import('./gozcu-core.js').GozcuSettings>}
 */
export async function loadGozcuSettings(api) {
  const data = await api.storage.local.get(GOZCU_KEYS.settings);
  return normalizeGozcuSettings(data[GOZCU_KEYS.settings]);
}

/**
 * @param {typeof chrome} api
 * @param {Partial<import('./gozcu-core.js').GozcuSettings>} patch
 * @returns {Promise<import('./gozcu-core.js').GozcuSettings>}
 */
export async function saveGozcuSettings(api, patch) {
  const next = normalizeGozcuSettings({ ...(await loadGozcuSettings(api)), ...patch });
  await api.storage.local.set({ [GOZCU_KEYS.settings]: next });
  return next;
}

/**
 * The watched tabs (stagger order).
 * @param {typeof chrome} api
 * @returns {Promise<import('./gozcu-core.js').Watch[]>}
 */
export async function loadWatches(api) {
  const data = await api.storage.local.get(GOZCU_KEYS.tabs);
  const list = data[GOZCU_KEYS.tabs];
  return (Array.isArray(list) ? list : [])
    .filter((w) => w && typeof w === 'object' && Number.isInteger(w.tabId) && typeof w.site === 'string')
    .sort((a, b) => (a.order || 0) - (b.order || 0));
}

/**
 * @param {typeof chrome} api
 * @param {import('./gozcu-core.js').Watch[]} watches
 * @returns {Promise<void>}
 */
export async function saveWatches(api, watches) {
  await api.storage.local.set({ [GOZCU_KEYS.tabs]: watches });
}

/**
 * Seen listing ids of one site, oldest first.
 * @param {typeof chrome} api
 * @param {string} site
 * @returns {Promise<string[]>}
 */
export async function loadSeen(api, site) {
  const data = await api.storage.local.get(seenKey(site));
  const list = data[seenKey(site)];
  return Array.isArray(list) ? list.filter((s) => typeof s === 'string') : [];
}

/**
 * Add ids to a site's seen list (at most GOZCU.seenCap, the oldest dropped).
 * @param {typeof chrome} api
 * @param {string} site
 * @param {string[]} ids
 * @returns {Promise<string[]>}
 */
export async function addSeen(api, site, ids) {
  const next = mergeSeen(await loadSeen(api, site), ids, GOZCU.seenCap);
  await api.storage.local.set({ [seenKey(site)]: next });
  return next;
}

/**
 * Queue key of one site: the listings the Gözcü still has to open (gozcu-plan.js QueueItem, best first).
 * @param {string} site
 * @returns {string}
 */
export function queueKey(site) {
  return `gozcuQueue_${site}`;
}

/**
 * Visits key of one site: epoch ms of the listing pages opened (the hourly cap).
 * @param {string} site
 * @returns {string}
 */
export function visitsKey(site) {
  return `gozcuVisits_${site}`;
}

/**
 * @param {typeof chrome} api
 * @param {string} site
 * @returns {Promise<import('./gozcu-plan.js').QueueItem[]>}
 */
export async function loadQueue(api, site) {
  const data = await api.storage.local.get(queueKey(site));
  const list = data[queueKey(site)];
  return Array.isArray(list) ? list.filter((it) => it && typeof it === 'object' && typeof it.key === 'string') : [];
}

/**
 * @param {typeof chrome} api
 * @param {string} site
 * @param {import('./gozcu-plan.js').QueueItem[]} queue
 * @returns {Promise<void>}
 */
export async function saveQueue(api, site, queue) {
  await api.storage.local.set({ [queueKey(site)]: queue });
}

/**
 * @param {typeof chrome} api
 * @param {string} site
 * @returns {Promise<number[]>}
 */
export async function loadVisits(api, site) {
  const data = await api.storage.local.get(visitsKey(site));
  const list = data[visitsKey(site)];
  return Array.isArray(list) ? list.map(Number).filter(Number.isFinite) : [];
}

/**
 * @param {typeof chrome} api
 * @param {string} site
 * @param {number[]} visits
 * @returns {Promise<void>}
 */
export async function saveVisits(api, site, visits) {
  await api.storage.local.set({ [visitsKey(site)]: visits });
}
