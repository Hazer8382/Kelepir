/**
 * 1.5 (release 1.1, docs/release/CONTRACT-1.1.md section 4): the optional HTTP link to the Kelepir
 * Radar app. The popup's "Uygulama bağlantısı" stores the app address (an origin such as
 * http://127.0.0.1:8765 or http://192.168.1.20:8765) and the pairing code the app shows; the host
 * permission of exactly that origin is asked on the user's click. The link counts only while that
 * permission is granted (activeAppLink): otherwise, and without a stored link, everything works as
 * before (downloads folder, istek/istekler.json, the popup's active hours).
 *
 * 1.5.1: the user's model list comes from the app too (GET /api/gozcu/whitelist, cached in storage.local
 * per app address, fetched again when the ping's whitelist_rev changes); lib/gozcu.js falls back to the
 * built-in lib/models-whitelist.js without the link or a valid list.
 *
 * Every call carries the header X-Kelepir-Token. Nothing here talks to any other host: the app's
 * address is the only target (the photo and PDF files of a capture are read by lib/sink.js).
 */
import { APP_LINK } from './constants.js';
import { parseClock } from './gozcu-core.js';
import { normalizeWhitelist } from './gozcu-plan.js';

/**
 * @typedef {{url: string, token: string, savedAt?: number}} AppLink
 * @typedef {{ok: boolean, status: number, data: any, code: ''|'network'|'timeout'|'http'}} AppAnswer
 */

/**
 * The origin of a typed app address ("192.168.1.20:8765" -> "http://192.168.1.20:8765"); null when
 * it is not an http(s) address. A path, query or hash is dropped.
 * @param {unknown} text
 * @returns {string|null}
 */
export function normalizeAppUrl(text) {
  let s = String(text ?? '').trim();
  if (!s) return null;
  if (!/^[a-z][a-z0-9+.-]*:\/\//i.test(s)) s = `http://${s}`;
  let u;
  try {
    u = new URL(s);
  } catch {
    return null;
  }
  if ((u.protocol !== 'http:' && u.protocol !== 'https:') || !u.hostname || u.username || u.password) return null;
  return u.origin;
}

/**
 * The host-permission pattern of exactly that origin ("http://192.168.1.20:8765/*").
 * @param {string} origin
 * @returns {string}
 */
export function originPattern(origin) {
  return `${origin}/*`;
}

/**
 * A pasted pairing code without surrounding blanks; null when it is not 24-128 url-safe characters.
 * @param {unknown} text
 * @returns {string|null}
 */
export function normalizeToken(text) {
  const s = String(text ?? '').trim();
  return APP_LINK.tokenPattern.test(s) ? s : null;
}

/**
 * The stored link (address + code), whether or not its permission is granted; null when none.
 * @param {typeof chrome} api
 * @returns {Promise<AppLink|null>}
 */
export async function loadAppLink(api) {
  try {
    const data = await api.storage.local.get(APP_LINK.storageKey);
    const raw = data[APP_LINK.storageKey];
    const url = normalizeAppUrl(raw?.url);
    const token = normalizeToken(raw?.token);
    return url && token ? { url, token, savedAt: Number(raw.savedAt) || 0 } : null;
  } catch {
    return null;
  }
}

/**
 * Whether the host permission of the app's origin is granted.
 * @param {typeof chrome} api
 * @param {string} origin
 * @returns {Promise<boolean>}
 */
export async function hasAppPermission(api, origin) {
  try {
    return Boolean(await api.permissions.contains({ origins: [originPattern(origin)] }));
  } catch {
    return false;
  }
}

/**
 * The link the extension uses now: stored AND its origin permitted; null = today's behaviour
 * (downloads folder, request file of the extension folder, the popup's active hours).
 * @param {typeof chrome} api
 * @returns {Promise<AppLink|null>}
 */
export async function activeAppLink(api) {
  const link = await loadAppLink(api);
  return link && (await hasAppPermission(api, link.url)) ? link : null;
}

/**
 * Store a link; returns a Turkish problem instead when the address or the code is not usable.
 * @param {typeof chrome} api
 * @param {{url: unknown, token: unknown}} input
 * @returns {Promise<{ok: true, link: AppLink}|{ok: false, message: string}>}
 */
export async function saveAppLink(api, { url, token }) {
  const origin = normalizeAppUrl(url);
  if (!origin) return { ok: false, message: 'Uygulama adresi geçersiz. Örnek: http://127.0.0.1:8765' };
  const code = normalizeToken(token);
  if (!code) return { ok: false, message: 'Eşleşme kodu geçersiz: uygulamanın gösterdiği kodu (en az 24 karakter) olduğu gibi yapıştır.' };
  const link = { url: origin, token: code, savedAt: Date.now() };
  await api.storage.local.set({ [APP_LINK.storageKey]: link });
  return { ok: true, link };
}

/**
 * Forget the link (the extension goes back to the downloads folder). The host permission stays
 * (removing one origin could touch the optional <all_urls> of the screenshots).
 * @param {typeof chrome} api
 */
export async function clearAppLink(api) {
  await api.storage.local.remove([APP_LINK.storageKey, APP_LINK.statusKey, APP_LINK.whitelistKey]);
}

/**
 * Last results for the popup: {ping?: {ok, at, message}, send?: {ok, at, message}}.
 * @param {typeof chrome} api
 * @returns {Promise<{ping?: object, send?: object}>}
 */
export async function loadAppStatus(api) {
  try {
    const data = await api.storage.local.get(APP_LINK.statusKey);
    const raw = data[APP_LINK.statusKey];
    return raw && typeof raw === 'object' ? raw : {};
  } catch {
    return {};
  }
}

/**
 * @param {typeof chrome} api
 * @param {{ping?: object, send?: object}} patch
 */
export async function saveAppStatus(api, patch) {
  try {
    await api.storage.local.set({ [APP_LINK.statusKey]: { ...(await loadAppStatus(api)), ...patch } });
  } catch {
    // only informative
  }
}

/**
 * One call to the app (the header X-Kelepir-Token, a timeout, JSON answer when there is one).
 * @param {AppLink} link
 * @param {string} path
 * @param {{method?: string, body?: BodyInit, timeoutMs?: number, fetchImpl?: typeof fetch}} [opts]
 * @returns {Promise<AppAnswer>}
 */
export async function appRequest(link, path, { method = 'GET', body, timeoutMs = APP_LINK.pingTimeoutMs, fetchImpl } = {}) {
  const fetchFn = fetchImpl || globalThis.fetch.bind(globalThis);
  const controller = new AbortController();
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);
  try {
    const res = await fetchFn(`${link.url}${path}`, {
      method, body, headers: { [APP_LINK.tokenHeader]: link.token }, cache: 'no-store', credentials: 'omit', signal: controller.signal,
    });
    let data = null;
    try {
      data = await res.json();
    } catch {
      data = null;
    }
    return { ok: res.ok, status: res.status, data, code: res.ok ? '' : 'http' };
  } catch {
    return { ok: false, status: 0, data: null, code: timedOut ? 'timeout' : 'network' };
  } finally {
    clearTimeout(timer);
  }
}

/**
 * Turkish text for a failed call.
 * @param {AppLink} link
 * @param {AppAnswer} answer
 * @returns {string}
 */
export function answerProblem(link, answer) {
  if (answer.code === 'timeout') return 'uygulama zamanında yanıt vermedi';
  if (answer.code === 'network') return `uygulamaya ulaşılamadı (${link.url}; uygulama açık mı, adres doğru mu?)`;
  const detail = typeof answer.data?.detail === 'string' ? answer.data.detail.trim().replace(/[.\s]+$/, '') : '';
  if (answer.status === 401) return detail || 'eşleşme kodu yanlış';
  if (answer.status === 404 && !detail) return 'bu adreste Kelepir Radar yok ya da sürümü eski';
  return detail ? `${detail} (HTTP ${answer.status})` : `uygulama hatası (HTTP ${answer.status})`;
}

/**
 * The app's refresh window from a ping answer ({start: "07:00", end: "24:00"}), or null.
 * @param {any} data
 * @returns {{activeStart: string, activeEnd: string}|null}
 */
export function pingHours(data) {
  const start = data?.active_hours?.start;
  const end = data?.active_hours?.end;
  if (parseClock(start) === null || parseClock(end) === null || parseClock(start) === 1440) return null;
  return { activeStart: String(start).trim(), activeEnd: String(end).trim() };
}

/**
 * GET /api/gozcu/ping: is the link right, and what does the app say (version, mode, active hours)?
 * @param {AppLink} link
 * @param {{fetchImpl?: typeof fetch}} [opts]
 * @returns {Promise<{ok: boolean, message: string, data?: any, hours?: {activeStart: string, activeEnd: string}|null}>}
 */
export async function pingApp(link, { fetchImpl } = {}) {
  const answer = await appRequest(link, APP_LINK.pingPath, { timeoutMs: APP_LINK.pingTimeoutMs, fetchImpl });
  if (!answer.ok) return { ok: false, message: `Bağlantı kurulamadı: ${answerProblem(link, answer)}.` };
  const data = answer.data;
  if (!data || data.app !== 'kelepir-radar') return { ok: false, message: 'Bu adres Kelepir Radar uygulaması değil.' };
  const hours = pingHours(data);
  const mode = data.mode === 'server' ? 'sunucu' : 'yerel';
  const when = hours ? `, Gözcü saatleri ${hours.activeStart}–${hours.activeEnd}` : '';
  const version = typeof data.version === 'string' && data.version ? ` ${data.version}` : '';
  return { ok: true, message: `Bağlantı tamam: Kelepir Radar${version} (${mode})${when}.`, data, hours };
}

/**
 * GET /api/gozcu/istekler: the app's request file (format kelepir-istek/1); null when there is none
 * or the app cannot be reached (nothing is forgotten then, as with a missing file).
 * @param {AppLink} link
 * @param {{fetchImpl?: typeof fetch}} [opts]
 * @returns {Promise<any|null>}
 */
export async function fetchAppRequests(link, { fetchImpl } = {}) {
  const answer = await appRequest(link, APP_LINK.requestsPath, { timeoutMs: APP_LINK.requestsTimeoutMs, fetchImpl });
  return answer.ok && answer.data && typeof answer.data === 'object' ? answer.data : null;
}

/**
 * 1.5.1: the content hash of the app's model list from a ping answer ("whitelist_rev"); null when
 * the app does not say (an app before 1.5.1's API, or its list could not be built).
 * @param {any} data
 * @returns {string|null}
 */
export function pingWhitelistRev(data) {
  const rev = data?.whitelist_rev;
  return typeof rev === 'string' && /^[0-9a-f]{8,64}$/.test(rev) ? rev : null;
}

/**
 * 1.5.1: GET /api/gozcu/whitelist, the user's model list as the app builds it from its profile
 * (favourites, makes, price band, km and year limits); checked (gozcu-plan.js normalizeWhitelist).
 * @param {AppLink} link
 * @param {{fetchImpl?: typeof fetch}} [opts]
 * @returns {Promise<{rev: string, list: typeof import('./models-whitelist.js').MODEL_WHITELIST}|null>}  null: unreachable, refused or not a valid list
 */
export async function fetchAppWhitelist(link, { fetchImpl } = {}) {
  const answer = await appRequest(link, APP_LINK.whitelistPath, { timeoutMs: APP_LINK.whitelistTimeoutMs, fetchImpl });
  const data = answer.ok ? answer.data : null;
  if (!data || data.format !== APP_LINK.whitelistFormat || pingWhitelistRev({ whitelist_rev: data.rev }) === null) return null;
  const list = normalizeWhitelist(data.whitelist);
  return list ? { rev: data.rev, list } : null;
}

/**
 * The cached model list of this app (storage.local, checked again on reading); null when there is
 * none, it came from another app address, or it is not valid.
 * @param {typeof chrome} api
 * @param {AppLink} link
 * @returns {Promise<{rev: string, list: typeof import('./models-whitelist.js').MODEL_WHITELIST, at: number}|null>}
 */
export async function loadAppWhitelist(api, link) {
  try {
    const raw = (await api.storage.local.get(APP_LINK.whitelistKey))[APP_LINK.whitelistKey];
    if (!raw || raw.url !== link.url || typeof raw.rev !== 'string') return null;
    const list = normalizeWhitelist(raw.list);
    return list ? { rev: raw.rev, list, at: Number(raw.at) || 0 } : null;
  } catch {
    return null;
  }
}

/**
 * Bring the cached model list up to date: fetched when there is none for this app or `rev` (from the
 * ping) differs from the cached one; a failed or invalid answer keeps the old cache. Returns the list
 * to use, or null (no valid list from the app: the built-in MODEL_WHITELIST applies).
 * @param {typeof chrome} api
 * @param {AppLink} link
 * @param {string|null} rev  the app's whitelist_rev; null = fetch only when nothing is cached
 * @param {{fetchImpl?: typeof fetch, nowMs?: number}} [opts]
 * @returns {Promise<{rev: string, list: typeof import('./models-whitelist.js').MODEL_WHITELIST, fetched: boolean}|null>}
 */
export async function syncAppWhitelist(api, link, rev, { fetchImpl, nowMs = Date.now() } = {}) {
  const cached = await loadAppWhitelist(api, link);
  if (cached && (rev === null || cached.rev === rev)) return { rev: cached.rev, list: cached.list, fetched: false };
  const got = await fetchAppWhitelist(link, { fetchImpl });
  if (!got) return cached ? { rev: cached.rev, list: cached.list, fetched: false } : null;
  try {
    await api.storage.local.set({ [APP_LINK.whitelistKey]: { url: link.url, rev: got.rev, list: got.list, at: nowMs } });
  } catch {
    // the list is used anyway; the next ping fetches it again
  }
  return { rev: got.rev, list: got.list, fetched: true };
}

/**
 * POST /api/gozcu/capture: meta.json and the capture's files in one multipart request (the app
 * writes them as one folder). An answer 409 (the app already has this capture) counts as sent.
 * @param {AppLink} link
 * @param {{files: Array<{name: string, blob: Blob}>, meta: Blob}} capture
 * @param {{fetchImpl?: typeof fetch}} [opts]
 * @returns {Promise<{ok: boolean, duplicate?: boolean, message: string}>}
 */
export async function postCapture(link, { files, meta }, { fetchImpl } = {}) {
  const total = files.reduce((sum, f) => sum + f.blob.size, meta.size);
  if (files.length + 1 > APP_LINK.maxFiles) return { ok: false, message: `en çok ${APP_LINK.maxFiles} dosya gönderilebilir` };
  if (total > APP_LINK.maxTotalBytes) return { ok: false, message: `yakalama çok büyük (en çok ${APP_LINK.maxTotalBytes / 1048576} MB)` };
  const form = new FormData();
  for (const f of files) form.append('files', f.blob, f.name);
  form.append('files', meta, 'meta.json'); // last, as on disk
  const answer = await appRequest(link, APP_LINK.capturePath, { method: 'POST', body: form, timeoutMs: APP_LINK.postTimeoutMs, fetchImpl });
  if (answer.ok) return { ok: true, message: 'uygulamaya gönderildi' };
  if (answer.status === 409) return { ok: true, duplicate: true, message: 'uygulamada zaten vardı' };
  return { ok: false, message: answerProblem(link, answer) };
}
