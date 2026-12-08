/**
 * Gözcü (watcher) mode, service-worker side (extension 1.2/1.3, docs/decisions.md U12, U20, U22).
 *
 * The user marks open search-result tabs of the two Gözcü sites, sahibinden and arabam ("Bu sekmeyi
 * izle", the host permission of that one site is asked on that click). Each watched tab has its own
 * chrome.alarms entry and its own interval (site default 20 minutes, adjustable per tab); first
 * refreshes are staggered. Inside the active hours an alarm reloads the
 * tab (chrome.tabs.reload: the URL the user saved), waits until it has loaded, checks the page for a
 * challenge / block / CAPTCHA / login / error wall FIRST, and only then reads the result rows with
 * the reader the manual capture uses. Rows whose listing id was not seen before (or whose price
 * changed) are written as a "liste" capture into the same watch folder (meta.json last). The first
 * scan of a watch is the baseline: sent once, marked "Gözcü ilk tarama", evaluated quietly.
 *
 * 1.3 (U20): when every row of page 1 is new, result pages 2 and 3 are read as well, each up to its
 * first row seen before. New rows of the user's model list (lib/models-whitelist.js, gozcu-plan.js)
 * wait in a per-site queue and are opened in the watched tab one by one, like a person following
 * the link: wall check, then page text, hidden damage sections, damage diagram, fields, up to 6
 * photos and report links with the manual capture's readers (1.6: its own report PDFs downloaded), a "Gözcü detay: evet"
 * capture, and back to the saved search at the end. At most 3 listing pages per refresh, 8 per site
 * per hour, 20 s between two pages. 1.3.2: two screenshots of each listing page in that capture
 * (the top of the page; the damage section, scrolled into view) as foto-91 / foto-92, and a
 * self-update: a new version in the (unpacked) extension folder is loaded between two refreshes.
 * 1.3.3: the screenshots need the optional <all_urls> permission the user grants once in the popup
 * (else the activeTab grant of a click on the icon in that tab); the status file says which.
 * 1.4 (U29): listing links the user sent to the app arrive as a request file in the extension folder
 * (istek/istekler.json); a 2-minute alarm reads it, `ilk` requests are opened at once (also outside
 * the active hours, at most 6 an hour), `takip` ones at the next refresh; every outcome goes into
 * the next status capture (`request_results`).
 * 1.5 (release 1.1): with the popup's app link (lib/app-link.js) every capture of the Gözcü (rows,
 * listing pages, status) is POSTed to the app (lib/sink.js; the downloads folder is the fallback),
 * the requests come from the app (GET /api/gozcu/istekler) and the active hours from its ping at
 * every request alarm; without the link nothing changes.
 * 1.5.1: with the link the model list comes from the app too (GET /api/gozcu/whitelist: the user's
 * profile - favourites, makes, price band, km and year limits - instead of the owner's list baked into
 * lib/models-whitelist.js), fetched when the ping's whitelist_rev changes and cached in
 * storage.local; without the link, or while the app never sent a valid list, the built-in list applies.
 *
 * A wall on any page stops that tab (its alarm is cleared) and is reported in a status capture
 * (`<stamp>_gozcu-durum`); the user solves it by hand and restarts the watch with one click.
 *
 * 1.6 (user request 2026-12-03, after a replaced hood on an arabam listing was shown only as a colour
 * in its damage diagram): a listing page's own section tabs are opened with a click before it is read
 * (description, "Boya, Değişen ve Tramer", ekspertiz; page-sections.js), the per-part damage is read
 * from the page itself when the diagram has no sahibinden classes (page-damage.js: the part rows, the
 * colour legend), the description is kept as text, the damage / ekspertiz part is photographed
 * (foto-92, foto-93) and the listing's own ekspertiz report is saved when the page links or shows one
 * (ekspertiz-N.pdf, report pictures foto-94 ... foto-96). The photos stay as before (foto-01 ... 06).
 *
 * Fixed timing, no randomness; nothing in a page is typed and nothing but the listing's own section
 * tabs is clicked (never "telefonu göster", a message, an offer or a link to another page); a page is
 * scrolled for its screenshots; no hidden or headless operation and no work-around of any check.
 */
import {
  APP_LINK, DEFAULT_SUBFOLDER, GOZCU, GOZCU_SITES, GOZCU_STATES, LIMITS, PAGE_KIND, SCREENSHOT_ORIGINS, WALL_PATTERNS,
} from './constants.js';
import {
  activeAppLink, fetchAppRequests, loadAppWhitelist, pingApp, pingWhitelistRev, saveAppStatus, syncAppWhitelist,
} from './app-link.js';
import { savePdfs, savePhotos } from './capture.js';
import { buildMeta, buildPageText, damageOptions, extractOptions, metaDataUrl, pickDamage, planReportLinks } from './compose.js';
import { downloadErrorText, nameByMime } from './downloads.js';
import { fitTextDataUrl, textDataUrl } from './encode.js';
import {
  GOZCU_MESSAGES as MSG, alarmName, buildStatus, classifyWall, gozcuHeader, gozcuSiteOf, inActiveHours, intervalOf,
  keepsAlarm, needsRestart, newRows, newWatch, normalizeGozcuSettings, normalizeInterval, parseClock, pathKey, planThumbs,
  pruneHits, searchKey, seenToken, siteByTag, siteInterval, staggerPlan, stateLabel, tabIdFromAlarm, updateDecision, urlSignals,
} from './gozcu-core.js';
import {
  DETAIL_HEADER, REPORT_IMAGE_STEMS, REQUEST_HEADER, SHOT_FILES, detailBudget, freshRequests, isFirstRequest, keptTabTexts, mergeQueue,
  morePagesPossible, pageUrl, pageVerdict, parseRequests, pruneHandled, pruneVisits, queueItems, reportSectionOptions, requestBudget,
  requestItem, requestResult, sameListing, sectionOptions, seenIds, tabListOptions, uniqueRows,
} from './gozcu-plan.js';
import { decidePageKind, gozcuListOptions, rowUrl } from './list-rows.js';
import { createLock, withKeepAlive } from './lock.js';
import { MODEL_WHITELIST } from './models-whitelist.js';
import { istanbulIso, joinPath, listingIdFromUrl, makeCaptureId, normalizeSubfolder, pickPageUrl } from './naming.js';
import { extractListRows } from './page-list.js';
import { extractPhotos } from './page-photos.js';
import { readDamage } from './page-damage.js';
import { extractPage, focusSection } from './page-scripts.js';
import { openSections } from './page-sections.js';
import { detectWall } from './page-wall.js';
import { looksLikeImage, photoExtFromMime, photoOptions, planPhotos } from './photos.js';
import { MESSAGES } from './restricted.js';
import { isBlankShot, takeScreenshots, waitForPictures } from './screenshots.js';
import { scrubPhones } from './scrub.js';
import { createSink } from './sink.js';
import {
  GOZCU_KEYS, addRequestResults, addSeen, dropRequestResults, loadGozcuSettings, loadHandledRequests, loadQueue,
  loadRequestResults, loadRequestRuns, loadSeen, loadSettings, loadVisits, loadWatches, saveGozcuSettings, saveHandledRequests,
  saveQueue, saveRequestRuns, saveVisits, saveWatches,
} from './storage.js';
import { errorText, runInTab, sleep } from './tab.js';

const { watching: WATCHING, verify: VERIFY, error: ERROR, paused: PAUSED } = GOZCU_STATES;

/** Queue label of Gözcü jobs that reload or read a tab (lib/worker.js shows a wait message for them). */
export const GOZCU_SCAN_JOB = 'gozcu-tarama';

/** A start recorded by the popup before Chrome's permission dialog is honoured this long. */
const PENDING_MAX_MS = 3 * 60_000;

/** Outcomes of a first scan after which a new watch is not kept. */
const REFUSED_AT_START = new Set(['wall', 'not-list', 'moved', 'tab-closed', 'no-permission', 'error']);

/** 1.3.2: warnings (meta.json errors) when a listing page could not be photographed. */
const SHOT_NOT_FRONT = 'Ekran görüntüsü alınamadı: izlenen sekme penceresinin önünde değil (Chrome yalnız öndeki sekmeyi görüntüler)';
const SHOT_BLANK = 'Ekran görüntüsü alınamadı: görüntü boş (tek renk; pencere küçültülmüş ya da ekran kilitli olabilir)';
const SHOT_NO_GRANT = 'Ekran görüntüsü alınamadı: Chrome izni yok (Kelepir → Gözcü → "Ekran görüntüsü iznini ver"; '
  + 'ya da izlenen sekmede Kelepir simgesine bir kez tıkla)';

/**
 * Turkish wording of a screenshot problem reported by lib/screenshots.js. captureVisibleTab needs
 * <all_urls> (1.3.3: the optional permission of the popup's "Ekran görüntüsü iznini ver") or
 * Chrome's activeTab grant (the user's click on the Kelepir icon in that tab); the sites' own host
 * permission is not enough.
 * @param {string} text
 * @returns {string}
 */
function shotProblem(text) {
  if (/all_urls|activeTab/i.test(text)) return SHOT_NO_GRANT;
  if (/sekme değişti/.test(text)) return SHOT_NOT_FRONT;
  return text;
}

/**
 * @typedef {Object} ScanResult
 * @property {'ok'|'no-rows'|'wall'|'not-list'|'moved'|'tab-closed'|'no-permission'|'error'} outcome
 * @property {string} [message]
 * @property {number} [rows]       rows on the page
 * @property {number} [sent]       new rows written (pages 2-3 included after a refresh)
 * @property {boolean} [baseline]
 * @property {string|null} [captureId]
 * @property {boolean} [allNew]    every row of page 1 has a listing id never seen before
 * @property {number} [batch]      epoch ms the refresh's queued rows carry (pages 2-3 reuse it)
 * @property {number} [pages]      result pages read after page 1
 * @property {number} [details]    listing pages read and captured
 */

/**
 * The Gözcü engine. Every public method runs through `lock` (one job at a time, shared with the
 * manual capture) and returns a promise that never rejects for expected problems.
 * @param {typeof chrome} api
 * @param {{lock?: import('./lock.js').Lock, now?: () => Date, limits?: Partial<typeof GOZCU>,
 *   sites?: typeof GOZCU_SITES, whitelist?: typeof MODEL_WHITELIST, busy?: () => boolean, anyRequestHost?: boolean,
 *   appLink?: import('./app-link.js').AppLink|null, fetch?: typeof fetch}} [hooks]
 *   tests pass a clock, shorter waits, test sites and their own model list (it then wins over the
 *   app's, 1.5.1); `busy`: the worker's
 *   manual capture is starting or running (no self-update then); `anyRequestHost`: request links
 *   on any http(s) host (the tests' local pages; else only on the request's site); `appLink`: 1.5
 *   the app link to use (default: the popup's while its permission is granted); `fetch`: tests
 *   replace the network (the app, photo links)
 */
export function createGozcu(api, hooks = {}) {
  const L = { ...GOZCU, ...(hooks.limits || {}) };
  const sites = hooks.sites || GOZCU_SITES;
  const now = hooks.now || (() => new Date());
  /** 1.5.1: when a fetch of the app's model list without a cached one last failed (epoch ms). */
  let listFailedAt = -Infinity;
  const lock = hooks.lock || createLock();
  /** Last capture date per folder tag: two captures never share a folder name (same second). */
  const lastDates = new Map();
  /** Reason of the pending status capture ('' = none); written once at the end of a job. */
  let dirty = '';
  let startupAttempt = 0;
  /** Date.now() when the last page the Gözcü loaded had finished loading (visitGapMs is counted from it). */
  let lastLoad = 0;
  /** 1.3.2: the version this extension ran before an update; goes into the next status capture once. */
  let updatedFrom = null;

  /**
   * Run a job in the shared queue. Jobs that may reload or read a tab are labelled
   * GOZCU_SCAN_JOB (a manual capture then tells the user it waits for it).
   */
  const exclusive = (fn, label = 'gozcu', opts = {}) => lock.run(label, () => withKeepAlive(api, L.keepAliveMs, fn), opts);
  const nowIso = () => istanbulIso(now());

  /** @param {string} tag */
  function uniqueDate(tag) {
    let date = now();
    const prev = lastDates.get(tag);
    if (prev && Math.floor(date.getTime() / 1000) <= Math.floor(prev.getTime() / 1000)) {
      date = new Date((Math.floor(prev.getTime() / 1000) + 1) * 1000);
    }
    lastDates.set(tag, date);
    return date;
  }

  /**
   * @param {import('./gozcu-core.js').Watch} w
   * @param {string} state
   * @param {string|null} [code]
   * @param {string|null} [error]
   */
  function setState(w, state, code = null, error = null) {
    const changed = w.state !== state || (w.errorCode || null) !== (code || null);
    w.state = state;
    w.errorCode = code || null;
    w.error = error || null;
    if (changed) {
      w.stateSince = nowIso();
      if (!dirty) dirty = 'state_change';
    }
    return changed;
  }

  /** Paused outside the active hours, watching again inside them. */
  function applyHours(w, inside) {
    if (!inside && w.state === WATCHING) setState(w, PAUSED);
    else if (inside && w.state === PAUSED) setState(w, WATCHING);
  }

  async function getTab(tabId) {
    try {
      return await api.tabs.get(tabId);
    } catch {
      return null;
    }
  }

  async function hasPermission(site) {
    try {
      return Boolean(await api.permissions.contains({ origins: [site.origin] }));
    } catch {
      return false;
    }
  }

  /** 1.3.3: whether the optional <all_urls> permission for the page screenshots is granted (popup button). */
  async function shotPermission() {
    try {
      return Boolean(await api.permissions.contains({ origins: [...SCREENSHOT_ORIGINS] }));
    } catch {
      return false;
    }
  }

  /** @param {unknown} origins  of a permissions event @returns {boolean} it is the screenshot permission */
  const touchesShots = (origins) => (Array.isArray(origins) ? origins : []).some((o) => SCREENSHOT_ORIGINS.includes(o));

  async function captureRoot() {
    const settings = await loadSettings(api).catch(() => ({ subfolder: DEFAULT_SUBFOLDER }));
    return normalizeSubfolder(settings.subfolder) ?? DEFAULT_SUBFOLDER;
  }

  /** 1.5: the app link in use (null = the downloads folder and the request file, as before). */
  const appLink = () => (hooks.appLink !== undefined ? Promise.resolve(hooks.appLink) : activeAppLink(api));

  /**
   * 1.5.1: the model list in use. The tests' own list wins; with the app link the app's list (the
   * cache the ping keeps up to date; fetched here only when nothing is cached yet, at most every
   * whitelistRetryMs after a failure); otherwise, and while the app never sent a valid list, the
   * built-in MODEL_WHITELIST (today's behaviour).
   * @returns {Promise<typeof MODEL_WHITELIST>}
   */
  async function modelList() {
    if (hooks.whitelist) return hooks.whitelist;
    const link = await appLink();
    if (!link) return MODEL_WHITELIST;
    const cached = await loadAppWhitelist(api, link);
    if (cached) return cached.list;
    const nowMs = now().getTime();
    if (nowMs - listFailedAt < APP_LINK.whitelistRetryMs) return MODEL_WHITELIST;
    const synced = await syncAppWhitelist(api, link, null, { fetchImpl: hooks.fetch || undefined, nowMs });
    if (synced) return synced.list;
    listFailedAt = nowMs;
    return MODEL_WHITELIST;
  }

  /** Where one capture folder goes: the downloads folder, or the app (lib/sink.js). */
  async function sinkFor(captureId) {
    const [root, link] = await Promise.all([captureRoot(), appLink()]);
    return createSink(api, { root, captureId, link, fetchImpl: hooks.fetch || null });
  }

  /** Keep Chrome's download list short: the files stay on disk, only the history entries go. */
  function eraseHistory(ids) {
    for (const id of ids) {
      if (Number.isInteger(id) && typeof api.downloads.erase === 'function') {
        Promise.resolve(api.downloads.erase({ id })).catch(() => {});
      }
    }
  }

  // ---------------------------------------------------------------- page loading

  /**
   * Start a page load in the tab with `begin` and wait for "loading" then "complete" (false on
   * timeout or error).
   * @param {number} tabId
   * @param {() => Promise<unknown>} begin
   */
  async function loadTab(tabId, begin) {
    let finish = () => {};
    const done = new Promise((resolve) => {
      finish = resolve;
    });
    let sawLoading = false;
    const listener = (id, info) => {
      if (id !== tabId || !info) return;
      if (info.status === 'loading') sawLoading = true;
      else if (info.status === 'complete' && sawLoading) finish(true);
    };
    const timer = setTimeout(() => finish(false), L.loadTimeoutMs);
    api.tabs.onUpdated.addListener(listener);
    try {
      await begin();
      return await done;
    } catch {
      return false;
    } finally {
      clearTimeout(timer);
      api.tabs.onUpdated.removeListener(listener);
      lastLoad = Date.now();
    }
  }

  /** chrome.tabs.reload (the saved search, page 1) and wait until it has loaded. */
  const reloadTab = (tabId) => loadTab(tabId, () => api.tabs.reload(tabId));

  /** Open `url` in the watched tab itself, as following its link would, and wait until it has loaded. */
  const openInTab = (tabId, url) => loadTab(tabId, () => api.tabs.update(tabId, { url }));

  /** Fixed wait until visitGapMs has passed since the last page the Gözcü loaded. */
  async function pace() {
    const wait = lastLoad + L.visitGapMs - Date.now();
    if (wait > 0) await sleep(wait);
  }

  /**
   * Wall signals of the page in the tab: the injected detector plus the tab URL (login and challenge
   * paths). `failure` = the page could not be read at all (a browser error page, say).
   * @param {number} tabId
   */
  async function probeTab(tabId) {
    const tab = await getTab(tabId);
    if (!tab) return { tab: null, signals: [], failure: null };
    try {
      const probe = await runInTab(api, tabId, detectWall, [WALL_PATTERNS]);
      return { tab, signals: [...(Array.isArray(probe?.signals) ? probe.signals : []), ...urlSignals(tab.url)], failure: null };
    } catch (err) {
      return { tab, signals: urlSignals(tab.url), failure: err };
    }
  }

  /**
   * Remember (and store at once) that the Gözcü itself leaves the saved search for `url`: a worker
   * that stops midway, or a wall there, leaves the tab on that page, and the next refresh or the
   * user's restart then knows it may bring the tab back.
   * @param {import('./gozcu-core.js').Watch[]} watches
   * @param {import('./gozcu-core.js').Watch} w
   * @param {string} url
   */
  async function markAway(watches, w, url) {
    w.away = String(url);
    await saveWatches(api, watches);
  }

  /** Wait (without reloading) until the tab is no longer loading. */
  async function waitComplete(tabId) {
    const until = Date.now() + L.loadTimeoutMs;
    for (;;) {
      const tab = await getTab(tabId);
      if (!tab) return false;
      if (tab.status !== 'loading') return true;
      if (Date.now() > until) return false;
      await sleep(250);
    }
  }

  // ---------------------------------------------------------------- one scan

  /**
   * Reload (or read) the watched tab, check for a wall, read the rows, send the new ones and queue
   * the new listings of the user's model list for their listing page. Updates `w` in place; the
   * caller saves it.
   * @param {import('./gozcu-core.js').Watch[]} watches
   * @param {import('./gozcu-core.js').Watch} w
   * @param {{reload: boolean}} opts
   * @returns {Promise<ScanResult>}
   */
  async function scan(watches, w, { reload }) {
    const site = siteByTag(w.site, sites);
    if (!site) {
      setState(w, ERROR, 'no-site', MSG.notSite);
      return { outcome: 'error', message: MSG.notSite };
    }
    if (!(await hasPermission(site))) {
      setState(w, ERROR, 'no-permission', MSG.noPermission);
      return { outcome: 'no-permission', message: MSG.noPermission };
    }
    let tab = await getTab(w.tabId);
    if (!tab) {
      setState(w, ERROR, 'tab-closed', MSG.tabClosed);
      return { outcome: 'tab-closed', message: MSG.tabClosed };
    }
    let loaded = false;
    if (pathKey(tab.url) !== pathKey(w.url)) {
      // The Gözcü itself left the tab on a listing or result page (the worker stopped midway): back
      // to the saved search. Any other page was opened by the user: never reload that.
      if (w.away && pathKey(tab.url) === pathKey(w.away)) {
        await openInTab(w.tabId, w.url);
        loaded = true;
        tab = (await getTab(w.tabId)) || tab;
      }
      if (pathKey(tab.url) !== pathKey(w.url)) {
        setState(w, ERROR, 'moved', MSG.moved);
        return { outcome: 'moved', message: MSG.moved };
      }
    }
    if (w.away) {
      w.away = null;
      await saveWatches(api, watches);
    }
    const warnings = [];
    if (loaded) {
      // just loaded by the way back
    } else if (reload) {
      if (!(await reloadTab(w.tabId))) warnings.push('Sayfa yüklenmesi beklenenden uzun sürdü');
    } else {
      await waitComplete(w.tabId);
    }
    await sleep(L.settleMs);
    tab = await getTab(w.tabId);
    if (!tab) {
      setState(w, ERROR, 'tab-closed', MSG.tabClosed);
      return { outcome: 'tab-closed', message: MSG.tabClosed };
    }

    // Walls first; rows only on a page without a strong wall signal. A page that has not
    // rendered its rows yet is read again a few times (fixed waits).
    let probe = null;
    let signals = [];
    let list = null;
    let wall = null;
    let failure = null;
    for (let attempt = 0; attempt < L.rowAttempts; attempt += 1) {
      if (attempt) {
        await sleep(L.rowRetryMs);
        tab = (await getTab(w.tabId)) || tab;
      }
      try {
        probe = await runInTab(api, w.tabId, detectWall, [WALL_PATTERNS]);
      } catch (err) {
        failure = err;
        break;
      }
      signals = [...(Array.isArray(probe?.signals) ? probe.signals : []), ...urlSignals(tab.url)];
      wall = classifyWall({ signals });
      if (wall) break;
      try {
        list = await runInTab(api, w.tabId, extractListRows, [gozcuListOptions()]);
        failure = null;
      } catch (err) {
        list = null;
        failure = err;
      }
      if (list && Array.isArray(list.rows) && list.rows.length) break;
    }
    w.lastRefresh = nowIso();
    const rows = list && Array.isArray(list.rows) ? list.rows : [];
    if (!wall && failure && !rows.length) {
      const message = `${MSG.network} (${errorText(failure).slice(0, 120)})`;
      setState(w, ERROR, 'network', message);
      return { outcome: 'error', message };
    }
    if (!wall) wall = classifyWall({ signals, rows: rows.length, hadRows: Number(w.lastRows) > 0 });
    if (wall) {
      setState(w, VERIFY, wall.kind, wall.message);
      return { outcome: 'wall', message: wall.message };
    }

    const href = String(list?.href || probe?.href || tab.url || '').split('#')[0];
    if (!rows.length) {
      if (pathKey(href) !== pathKey(w.url)) {
        setState(w, ERROR, 'moved', MSG.moved);
        return { outcome: 'moved', message: MSG.moved };
      }
      w.lastRows = 0;
      setState(w, ERROR, 'no-rows', MSG.noRows);
      return { outcome: 'no-rows', message: MSG.noRows };
    }
    const kind = decidePageKind({
      href, site: w.site, rows, strong: Boolean(list.strong), limits: { ...LIMITS, minListRowsGeneric: 1 },
    });
    if (kind !== PAGE_KIND.list) {
      setState(w, ERROR, 'not-list', MSG.notList);
      return { outcome: 'not-list', message: MSG.notList };
    }

    const seen = await loadSeen(api, w.site);
    const fresh = newRows(rows, seen);
    const known = seenIds(seen);
    const unique = uniqueRows(rows);
    const newOnes = unique.filter((r) => !known.has(String(r.key)));
    const baseline = !w.baselineDone;
    const batch = now().getTime();
    // New listings of the user's model list wait for their listing page (U20; the first scan's
    // rows after the news); rows.json says which ones ("detail_queued").
    const items = queueItems(newOnes, { list: await modelList(), baseline, nowMs: batch, seq: 0 });
    let capture = null;
    if (fresh.length) {
      capture = await writeListCapture({ w, href, title: tab.title || '', rows: fresh, baseline, warnings, queued: items });
      if (!capture.ok) {
        setState(w, ERROR, 'save', capture.message);
        return { outcome: 'error', message: capture.message };
      }
      // Marked only once meta.json is written: a failed capture is sent again next time. The
      // entry carries the price, so a later price change sends the row again (seenToken).
      await addSeen(api, w.site, fresh.map(seenToken));
      await enqueue(w.site, items);
    }
    const nowMs = now().getTime();
    w.baselineDone = true;
    w.lastRows = rows.length;
    w.url = href;
    w.hits = pruneHits(!baseline && fresh.length ? [...(w.hits || []), [nowMs, fresh.length]] : w.hits, nowMs);
    setState(w, WATCHING);
    return {
      outcome: 'ok', rows: rows.length, sent: fresh.length, baseline, captureId: capture ? capture.captureId : null,
      allNew: unique.length > 0 && newOnes.length === unique.length, batch,
    };
  }

  /**
   * Add queue items (gozcu-plan.js queueItems: the rows the Gözcü should open) to the site's queue.
   * Every page of one refresh gives its items the same `added` time (the refresh's batch), so page
   * order decides within the refresh (page 1 before page 2).
   * @param {string} siteTag
   * @param {import('./gozcu-plan.js').QueueItem[]} items
   * @returns {Promise<void>}
   */
  async function enqueue(siteTag, items) {
    if (!items.length) return;
    const queue = mergeQueue(await loadQueue(api, siteTag), items, {
      nowMs: now().getTime(), max: L.detailQueueMax, ttlMs: L.detailQueueTtlMs,
    });
    await saveQueue(api, siteTag, queue);
  }

  // ---------------------------------------------------------------- 1.3: pages 2-3, listing pages

  /**
   * Result pages 2..maxPages after a page 1 whose rows were all new (more listings appeared since the
   * last refresh than a page holds). Only the page parameter of the saved URL changes. Each page's
   * rows up to the first one seen before go into their own "liste" capture; the reading stops at a
   * page without rows, at a seen row, at a page that is gone, or at a wall (the tab stops).
   * @param {import('./gozcu-core.js').Watch[]} watches
   * @param {import('./gozcu-core.js').Watch} w
   * @param {{tag: string, paging?: object}} site
   * @param {ScanResult} first  the page-1 scan
   * @returns {Promise<{sent: number, pages: number, halt: boolean}>}  halt: the tab stopped (wall, error)
   */
  async function extraPages(watches, w, site, first) {
    const out = { sent: 0, pages: 0, halt: false };
    if (!site.paging || !morePagesPossible(w.url, site.paging, first.rows || 0)) return out;
    for (let n = 2; n <= L.maxPages; n += 1) {
      const url = pageUrl(w.url, site.paging, n, { rows: first.rows || 0 });
      if (!url || pathKey(url) !== pathKey(w.url)) break;
      await pace();
      await markAway(watches, w, url);
      const loadedOk = await openInTab(w.tabId, url);
      await sleep(L.settleMs);
      const { tab, signals } = await probeTab(w.tabId);
      if (!tab) {
        setState(w, ERROR, 'tab-closed', MSG.tabClosed);
        out.halt = true;
        break;
      }
      const verdict = pageVerdict(signals);
      if (verdict === 'gone') break;
      if (verdict) {
        setState(w, VERIFY, verdict.kind, `${verdict.message} (${n}. sonuç sayfası)`);
        out.halt = true;
        break;
      }
      let list = null;
      try {
        list = await runInTab(api, w.tabId, extractListRows, [gozcuListOptions()]);
      } catch {
        list = null;
      }
      const rows = uniqueRows(list && Array.isArray(list.rows) ? list.rows : []);
      if (!rows.length) break;
      out.pages += 1;
      const known = seenIds(await loadSeen(api, w.site));
      const fresh = [];
      let reachedSeen = false;
      for (const row of rows) {
        if (known.has(String(row.key))) {
          reachedSeen = true;
          break;
        }
        fresh.push(row);
      }
      if (fresh.length) {
        const items = queueItems(fresh, {
          list: await modelList(), baseline: false, nowMs: first.batch ?? now().getTime(), seq: (n - 1) * 1000,
        });
        const capture = await writeListCapture({
          w, href: String(list.href || url).split('#')[0], title: tab.title || '', rows: fresh, baseline: false,
          warnings: loadedOk ? [] : ['Sayfa yüklenmesi beklenenden uzun sürdü'], queued: items,
        });
        if (!capture.ok) {
          setState(w, ERROR, 'save', capture.message);
          out.halt = true;
          break;
        }
        await addSeen(api, w.site, fresh.map(seenToken));
        await enqueue(w.site, items);
        out.sent += fresh.length;
      }
      if (reachedSeen) break;
    }
    return out;
  }

  /**
   * Open queued listings of this site in the watched tab one by one, within the caps (U20), and
   * write a "Gözcü detay: evet" capture for each one that loads.
   * @param {import('./gozcu-core.js').Watch[]} watches
   * @param {import('./gozcu-core.js').Watch} w
   * 1.4: the user's requests stand at the front of the queue; each one's outcome goes into the next
   * status capture (`request_results`). The request alarm passes `only` (its `ilk` requests) and its
   * own `budget` (requestsPerHour) instead of the refresh caps.
   * @param {{tag: string, detailsPerRefresh?: number}} site
   * @param {{only?: (item: object) => boolean, budget?: number, onOpen?: () => Promise<void>}} [opts]
   * @returns {Promise<{read: number, opened: number, halt: boolean}>}
   */
  async function readDetails(watches, w, site, { only = null, budget = null, onOpen = null } = {}) {
    const out = { read: 0, opened: 0, halt: false };
    const nowMs = now().getTime();
    let visits = pruneVisits(await loadVisits(api, w.site), nowMs, L.detailsWindowMs);
    let queue = mergeQueue(await loadQueue(api, w.site), [], { nowMs, max: L.detailQueueMax, ttlMs: L.detailQueueTtlMs });
    const allowed = budget ?? detailBudget({
      perRefresh: site.detailsPerRefresh ?? L.detailsPerRefresh, perHour: L.detailsPerHour, used: visits.length,
    });
    const retry = [];
    for (let i = 0; i < allowed; i += 1) {
      const index = only ? queue.findIndex(only) : queue.length ? 0 : -1;
      if (index < 0) break;
      const [item] = queue.splice(index, 1);
      await saveQueue(api, w.site, queue);
      visits = [...visits, now().getTime()];
      await saveVisits(api, w.site, visits);
      if (onOpen) await onOpen();
      out.opened += 1;
      const info = { landed: null };
      const result = await visitListing(watches, w, item, info);
      if (result === 'ok') out.read += 1;
      const again = result === 'retry' && (Number(item.tries) || 0) + 1 < L.detailAttempts;
      if (again) retry.push({ ...item, tries: (Number(item.tries) || 0) + 1 });
      if (item.request && !again) {
        // ok / gone; failed = retries used up, a wall, a closed tab or a save error
        await reportRequests([requestResult(item.request, result === 'ok' || result === 'gone' ? result : 'failed', nowIso(), info.landed)]);
      }
      if (result === 'halt') {
        // A wall kept the page from being read: the listing waits for the user's restart (a
        // user's request was reported failed instead; the app asks again if it wants).
        if (w.state === VERIFY && !item.request) retry.push(item);
        out.halt = true;
        break;
      }
    }
    if (retry.length) {
      const later = mergeQueue(await loadQueue(api, w.site), retry, { nowMs, max: L.detailQueueMax, ttlMs: L.detailQueueTtlMs });
      await saveQueue(api, w.site, later);
    }
    return out;
  }

  /**
   * One listing page: open it in the tab, wall check, 1.6 open its section tabs (openTabs), read it
   * with the manual capture's readers (page text, hidden sections, damage diagram, fields, report
   * links, photos) plus readDamage, take its screenshots (1.3.2 top and damage section, 1.6 the
   * ekspertiz part), write the capture. Only the page's own section tabs are clicked.
   * @param {import('./gozcu-core.js').Watch[]} watches
   * @param {import('./gozcu-core.js').Watch} w
   * 1.4: a request for a short / share link (`item.any`) takes whatever listing page of the site the
   * link lands on (no listing id to compare); `info.landed` gets the listing id of the page read.
   * @param {import('./gozcu-plan.js').QueueItem & {request?: string, any?: boolean}} item
   * @param {{landed: string|null}} [info]
   * @returns {Promise<'ok'|'gone'|'retry'|'halt'>}  halt: the tab stopped (wall, closed tab, save error)
   */
  async function visitListing(watches, w, item, info = { landed: null }) {
    const isItem = (url) => (item.any ? Boolean(listingIdFromUrl(String(url || ''), w.site)) : sameListing(url, item.key));
    await pace();
    await markAway(watches, w, item.url);
    const loadedOk = await openInTab(w.tabId, item.url);
    await sleep(L.settleMs);
    const { tab, signals, failure } = await probeTab(w.tabId);
    if (!tab) {
      setState(w, ERROR, 'tab-closed', MSG.tabClosed);
      return 'halt';
    }
    // A short link landed elsewhere: that page is where the Gözcü left the tab.
    if (item.any && tab.url && pathKey(tab.url) !== pathKey(item.url)) await markAway(watches, w, tab.url);
    const verdict = pageVerdict(signals);
    if (verdict === 'gone') return 'gone';
    if (verdict) {
      setState(w, VERIFY, verdict.kind, `${verdict.message} (ilan sayfasında)`);
      return 'halt';
    }
    if (failure) return loadedOk ? 'gone' : 'retry';
    // Redirected elsewhere (a removed listing goes to a search or the home page): nothing to read.
    if (!isItem(tab.url)) return 'gone';
    let page;
    try {
      page = await runInTab(api, w.tabId, extractPage, [extractOptions()]);
    } catch {
      return 'retry';
    }
    if (!page || typeof page.href !== 'string' || !isItem(page.href)) return 'gone';
    const errors = (page.errors || []).map((e) => `Sayfa okuma: ${e}`);
    if (!loadedOk) errors.push('Sayfa yüklenmesi beklenenden uzun sürdü');
    // 1.6: then the page's own tabs (description, damage, ekspertiz) are opened, like a reader does; the
    // page text read above stays the page as it loaded, each tab adds what its click brought.
    const opened = item.noTabs ? { sections: [], damage: null, moved: false } : await openTabs(w.tabId, tab.url, errors);
    if (opened.moved) {
      // A click led to another page after all: the listing is read again later, without its tabs.
      item.noTabs = true;
      return 'retry';
    }
    // Per-part damage from the page itself when the diagram has no sahibinden classes (arabam's colours).
    if (!(page.damage || []).length) {
      let best = opened.damage;
      try {
        const reading = await runInTab(api, w.tabId, readDamage, [damageOptions()]);
        for (const e of reading?.errors || []) errors.push(`Sayfa okuma: ${e}`);
        if (reading && (reading.lines || []).length >= (best?.lines || []).length) best = reading;
      } catch (err) {
        errors.push(`Sayfa okuma: hasar şeması: ${errorText(err)}`);
      }
      page.damage = pickDamage(page.damage, best);
    }
    page.opened = keptTabTexts(opened.sections, page, { perTab: L.tabTextMax, total: L.tabTextTotal });
    let photos = [];
    if (L.detailPhotos > 0) {
      try {
        const found = await runInTab(api, w.tabId, extractPhotos, [photoOptions()]);
        if (found && String(found.href).split('#')[0] === page.href.split('#')[0]) {
          for (const e of found.errors || []) errors.push(`Sayfa okuma: ${e}`);
          photos = planPhotos(found.candidates || [], { max: L.detailPhotos });
        } else {
          errors.push('Sayfa okuma: fotoğraf: sayfa değişti');
        }
      } catch (err) {
        errors.push(`Sayfa okuma: fotoğraf: ${errorText(err)}`);
      }
    }
    // After the readers, before the next page: the page as it is shown (no page load).
    const shots = await pageShots(w.tabId, tab.url, page.href, errors);
    const capture = await writeDetailCapture({ w, item, page, photos, shots, errors });
    if (!capture.ok) {
      setState(w, ERROR, 'save', capture.message);
      return 'halt';
    }
    info.landed = capture.listingId || null;
    return 'ok';
  }

  /**
   * 1.6 (user request 2026-12-03): open the listing page's own section tabs one by one with a click,
   * like a person reading the page (page-sections.js openSections: description, damage, ekspertiz,
   * vehicle information; never phone / message / offer controls or links to other pages), each one
   * after the previous one's content has settled, damage tabs last. The text each click brought onto
   * the page is kept; after a damage tab the per-part damage is read while it is on screen.
   * @param {number} tabId
   * @param {string} tabUrl   the listing's address (a click that leads elsewhere stops it: `moved`)
   * @param {string[]} errors appended (Turkish)
   * @returns {Promise<{sections: Array<{label: string, text: string}>,
   *   damage: import('./page-damage.js').DamageReading|null, moved: boolean}>}
   */
  async function openTabs(tabId, tabUrl, errors) {
    const out = { sections: [], damage: null, moved: false };
    if (!L.detailTabs) return out;
    const samePage = (href) => String(href || '').split('#')[0] === String(tabUrl || '').split('#')[0];
    let list;
    try {
      list = await runInTab(api, tabId, openSections, [tabListOptions(L.maxTabClicks)]);
    } catch (err) {
      errors.push(`Sayfa okuma: sekmeler: ${errorText(err)}`);
      return out;
    }
    if (!list || !samePage(list.href)) return out;
    for (const control of list.controls || []) {
      if (control.open) continue;
      let res;
      try {
        res = await runInTab(api, tabId, openSections, [{
          action: 'open', index: control.index, settleMs: L.tabSettleMs, waitMs: L.tabWaitMs, maxChars: L.tabTextMax,
        }]);
      } catch (err) {
        errors.push(`Sayfa okuma: sekme "${control.label}": ${errorText(err)}`);
        continue;
      }
      const tab = await getTab(tabId);
      if (!res || !samePage(res.href) || !tab || !samePage(tab.url)) {
        errors.push(`Sayfa okuma: sekme "${control.label}" başka bir sayfaya götürdü`);
        out.moved = true;
        return out;
      }
      for (const e of res.errors || []) errors.push(`Sayfa okuma: sekme "${control.label}": ${e}`);
      if (res.text) out.sections.push({ label: control.label, text: res.text });
      if (control.damage) {
        try {
          const reading = await runInTab(api, tabId, readDamage, [damageOptions()]);
          if (reading && (reading.lines || []).length > (out.damage?.lines || []).length) out.damage = reading;
        } catch {
          // read again after the last tab (visitListing)
        }
      }
    }
    return out;
  }

  /**
   * 1.3.3: bring the watched tab and its window to the front for a screenshot (Chrome captures only
   * the tab in front; the Gözcü computer's Chrome is the Gözcü's alone, so they stay in front). A
   * minimized window comes back when it is focused.
   * @param {number} tabId
   * @returns {Promise<{ok: boolean, moved: boolean, windowId?: number}>}  ok: the tab is in front now;
   *   moved: the Gözcü had to bring it (wait for it to paint)
   */
  async function bringToFront(tabId) {
    let tab = await getTab(tabId);
    if (!tab) return { ok: false, moved: false };
    let moved = false;
    try {
      if (!tab.active) {
        await api.tabs.update(tabId, { active: true });
        moved = true;
      }
      const win = typeof api.windows?.get === 'function' ? await api.windows.get(tab.windowId) : null;
      if (win && (!win.focused || win.state === 'minimized')) {
        await api.windows.update(tab.windowId, { focused: true });
        moved = true;
      }
    } catch {
      return { ok: false, moved };
    }
    tab = await getTab(tabId);
    return { ok: Boolean(tab && tab.active), moved, windowId: tab ? tab.windowId : undefined };
  }

  /**
   * The two screenshots of the listing page in the tab (1.3.2), JPEG via chrome.tabs.captureVisibleTab:
   * the top of the page (title, price, main photo, info table) and the damage section (paint diagram,
   * "Boya, Değişen" / damage title, embedded ekspertiz report) brought into view with scrollIntoView
   * (page-scripts.js focusSection: nothing is clicked; a closed tab stays closed). Without a visible
   * damage section, or with one the first screenshot already shows, only the first. Before each one
   * the tab and its window are brought to the front (1.3.3; they stay there); Chrome captures only
   * with <all_urls> (the optional permission the user grants once in the popup) or the activeTab
   * grant of the user's click on the Kelepir icon in that tab. A blank (one-colour) picture is
   * dropped. Any problem: no screenshot, the reason goes to `errors`, the capture goes on.
   * @param {number} tabId
   * @param {string} tabUrl   the tab's URL when the page was read (lib/screenshots.js stops on another page)
   * @param {string} pageHref location.href of the page that was read
   * @param {string[]} errors appended (Turkish)
   * 1.6: then the listing's ekspertiz part the same way (focusSection 'report': a report picture or
   * viewer, an ekspertiz title) as foto-93, when the last screenshot does not show it already.
   * @returns {Promise<Array<{name: string, part: 'top'|'damage'|'ekspertiz', url: string}>>}  JPEG data URLs
   */
  async function pageShots(tabId, tabUrl, pageHref, errors) {
    const shots = [];
    if (!L.detailShots) return shots;
    const front = await bringToFront(tabId);
    if (!front.ok) {
      // Chrome would capture another tab: never that, and no scrolling for nothing.
      errors.push(SHOT_NOT_FRONT);
      return shots;
    }
    const limits = { ...LIMITS, jpegQuality: L.shotQuality };
    const samePage = (href) => String(href || '').split('#')[0] === String(pageHref || '').split('#')[0];
    const focus = async (cmd, label) => {
      try {
        const res = await runInTab(api, tabId, focusSection, [cmd]);
        if (!res || !samePage(res.href)) {
          errors.push(`Sayfa okuma: ${label}: sayfa değişti`);
          return null;
        }
        for (const e of res.errors || []) errors.push(`Sayfa okuma: ${label}: ${e}`);
        return res;
      } catch (err) {
        errors.push(`Sayfa okuma: ${label}: ${errorText(err)}`);
        return null;
      }
    };
    /** One screenshot: the tab in front (again, should it have lost it), capture, a blank picture dropped. */
    const shoot = async (part) => {
      const inFront = await bringToFront(tabId);
      if (!inFront.ok) {
        errors.push(SHOT_NOT_FRONT);
        return false;
      }
      if (inFront.moved) await sleep(L.shotFrontMs);
      const problems = [];
      const [url] = await takeScreenshots(api, {
        tabId, windowId: inFront.windowId, url: tabUrl, fullPage: false, limits, errors: problems,
      });
      errors.push(...problems.map(shotProblem));
      if (!url) return false;
      let blank = false;
      try {
        blank = await isBlankShot(url, { share: L.blankShare, spread: L.blankSpread });
      } catch {
        blank = false; // the check failed: keep the picture
      }
      if (blank) {
        errors.push(SHOT_BLANK);
        return false;
      }
      shots.push({ name: SHOT_FILES[part], part, url });
      return true;
    };

    const top = await focus({ action: 'top' }, 'sayfa başı');
    if (!top) return shots;
    if (front.moved) await sleep(L.shotFrontMs);
    else if (top.moved) await sleep(L.shotSettleMs);
    // 1.6: the gallery at the top has loaded (the first screenshot showed it blank before).
    if (L.imageWaitMs > 0) await waitForPictures(api, tabId, L.imageWaitMs);
    // No first screenshot (no permission, not in front, blank): no scrolling for the second either.
    if (!(await shoot('top'))) return shots;
    const section = await focus(sectionOptions(), 'hasar bölümü');
    if (section && section.found && !section.inView && section.moved) {
      await sleep(L.shotSettleMs);
      await shoot('damage');
    }
    // 1.6: the ekspertiz part (a report picture or viewer, an "Ekspertiz Raporu" title), unless the
    // last screenshot (taken where the page is now) shows it already.
    const report = L.detailReportShot ? await focus(reportSectionOptions(), 'ekspertiz bölümü') : null;
    if (report && report.found && !report.inView && report.moved) {
      await sleep(L.shotSettleMs);
      await shoot('ekspertiz');
    }
    return shots;
  }

  /**
   * Back to the saved search (page 1) after listing or result pages; that page is checked for a
   * wall too.
   * @param {import('./gozcu-core.js').Watch[]} watches
   * @param {import('./gozcu-core.js').Watch} w
   */
  async function returnToSearch(watches, w) {
    await pace();
    await openInTab(w.tabId, w.url);
    await sleep(L.settleMs);
    const { tab, signals } = await probeTab(w.tabId);
    if (!tab) {
      setState(w, ERROR, 'tab-closed', MSG.tabClosed);
      return;
    }
    if (pathKey(tab.url) === pathKey(w.url)) w.away = null;
    else w.away = String(tab.url || w.away || '');
    const wall = classifyWall({ signals });
    if (wall) setState(w, VERIFY, wall.kind, wall.message);
    else if (w.away) setState(w, ERROR, 'moved', MSG.moved);
    await saveWatches(api, watches);
  }

  /**
   * One refresh of a watched tab: reload page 1 and send its new rows; read pages 2-3 when every row
   * of page 1 was new; open queued listings within the caps; come back to the saved search.
   * @param {import('./gozcu-core.js').Watch[]} watches
   * @param {import('./gozcu-core.js').Watch} w
   * @returns {Promise<ScanResult>}
   */
  async function refresh(watches, w) {
    const continuing = Boolean(w.baselineDone);
    const result = await scan(watches, w, { reload: true });
    if (result.outcome !== 'ok') return result;
    const site = siteByTag(w.site, sites);
    let more = { sent: 0, pages: 0, halt: false };
    if (continuing && (result.allNew || w.pageNext)) {
      w.pageNext = false;
      more = await extraPages(watches, w, site, result);
      if (more.sent) {
        const nowMs = now().getTime();
        w.hits = pruneHits([...(w.hits || []), [nowMs, more.sent]], nowMs);
      }
    }
    let details = { read: 0, opened: 0, halt: false };
    if (!more.halt) details = await readDetails(watches, w, site);
    if (!more.halt && !details.halt && w.away) await returnToSearch(watches, w);
    return { ...result, sent: (result.sent || 0) + more.sent, pages: more.pages, details: details.read };
  }

  // ---------------------------------------------------------------- captures

  /**
   * Thumbnails of the new rows as foto-<listing id>.<ext> (type from the response MIME type).
   * @returns {Promise<Map<string, string>>} listing id -> saved file name
   */
  async function saveThumbs(sink, plan, { files, errors }) {
    const names = new Map();
    if (!plan.length) return names;
    const slots = new Map(plan.map((p) => [p.url, p]));
    const stopNaming = nameByMime(api, (item) => {
      const slot = slots.get(item.url);
      return slot ? joinPath(sink.folder, `${slot.stem}${photoExtFromMime(item.mime) || slot.ext}`) : null;
    });
    const jobs = [];
    try {
      for (const [i, p] of plan.entries()) {
        if (i > 0) await sleep(L.thumbStartGapMs);
        const rename = (mime) => `${p.stem}${photoExtFromMime(mime) || p.ext}`;
        jobs.push(sink.save(`${p.stem}${p.ext}`, p.url, L.thumbTimeoutMs, { rename }).then((r) => ({ r, p })));
      }
      for (const { r, p } of await Promise.all(jobs)) {
        if (r.ok && looksLikeImage(r)) {
          files.push({ name: r.name, kind: 'photo', bytes: r.bytes, url: p.url });
          names.set(p.key, r.name);
        } else if (r.ok) {
          await sink.discard(r);
          errors.push(`${r.name}: resim değil (${r.mime || 'bilinmeyen tür'}), silindi`);
        } else {
          errors.push(`${p.stem}${p.ext} indirilemedi: ${downloadErrorText(r.error)}`);
        }
      }
    } finally {
      await Promise.allSettled(jobs); // no thumbnail may land after meta.json
      stopNaming();
    }
    return names;
  }

  /**
   * The new (or re-priced) rows as a "liste" capture: sayfa.txt (Gözcü header, only those rows), up to
   * L.maxThumbs thumbnails, rows.json (1.3: `detail_queued` = the row waits for its listing page),
   * and meta.json LAST.
   * @param {{w: import('./gozcu-core.js').Watch, href: string, title: string, rows: object[], baseline: boolean,
   *   warnings: string[], queued?: import('./gozcu-plan.js').QueueItem[]}} args
   * @returns {Promise<{ok: boolean, message?: string, captureId?: string}>}
   */
  async function writeListCapture({ w, href, title, rows, baseline, warnings, queued = [] }) {
    const date = uniqueDate(w.site);
    const capturedAt = istanbulIso(date);
    const captureId = makeCaptureId({ date, site: w.site, maxChars: LIMITS.captureIdMaxChars });
    const sink = await sinkFor(captureId);
    const errors = [...warnings];
    const files = [];
    const timeoutMs = L.dataTimeoutMs;
    const page = { href, title: scrubPhones(title).slice(0, 1000), text: '', textTruncated: false, jsonLd: [], og: {} };

    const text = buildPageText({
      page, capturedAt, note: '', site: w.site, listingId: null, reportLinks: [], pageUrl: href,
      pageKind: PAGE_KIND.list, rows, extraHeader: gozcuHeader(baseline),
    });
    const textFile = fitTextDataUrl(text, 'text/plain', LIMITS.maxDataUrlChars, '\n[... metin kısaltıldı]\n');
    const saved = await sink.save('sayfa.txt', textFile.url, timeoutMs);
    if (!saved.ok) return { ok: false, message: `${MESSAGES.saveFailed} Hata: ${downloadErrorText(saved.error)}` };
    files.push({ name: saved.name, kind: 'text', bytes: saved.bytes });

    const photos = await saveThumbs(sink, planThumbs(rows, L.maxThumbs), { files, errors });
    const waiting = new Set(queued.map((it) => String(it.key)));
    const mapping = rows.map((row) => ({
      url: rowUrl(row), listing_id: String(row.key), photo: photos.get(row.key) || null, detail_queued: waiting.has(String(row.key)),
    }));
    const rowsFile = await sink.save(L.rowsFile, textDataUrl(`${JSON.stringify(mapping, null, 2)}\n`, 'application/json'), timeoutMs);
    if (rowsFile.ok) files.push({ name: rowsFile.name, kind: 'data', bytes: rowsFile.bytes });
    else errors.push(`${L.rowsFile} kaydedilemedi: ${downloadErrorText(rowsFile.error)}`);

    const version = api.runtime.getManifest().version;
    const metaFile = await sink.finish(({ errors: extra, drop }) => metaDataUrl(buildMeta({
      captureId, page, site: w.site, listingId: null, capturedAt, note: '', files: files.filter((f) => !drop.has(f.name)),
      reportLinks: [], errors: [...errors, ...extra], version, url: href,
    }), LIMITS.maxDataUrlChars), timeoutMs);
    eraseHistory(sink.ids);
    if (!metaFile.ok) return { ok: false, message: `meta.json kaydedilemedi: ${downloadErrorText(metaFile.error)}` };
    return { ok: true, captureId };
  }

  /**
   * A listing page the Gözcü opened (1.3) as an "ilan" capture in the manual capture's folder format,
   * marked "Gözcü detay: evet": sayfa.txt (page text, 1.6 opened tabs, hidden sections, damage
   * diagram, fields, report links), foto-01..06 (kind photo, extension from the MIME type), 1.3.2 the
   * page screenshots foto-91.jpg / foto-92.jpg (kind photo, `screenshot` top / damage; 1.6 foto-93.jpg
   * `ekspertiz`), 1.6 the listing's own ekspertiz report: PDFs the page links (ekspertiz-N.pdf, at
   * most detailPdfs; before 1.6 links only) and report pictures (foto-94 ... foto-96, `report_image`),
   * meta.json LAST. Other report links stay links (report_links).
   * @param {{w: import('./gozcu-core.js').Watch, item: import('./gozcu-plan.js').QueueItem,
   *   page: import('./page-scripts.js').PageExtract, photos: Array<{url: string, ext: string}>,
   *   shots?: Array<{name: string, part: string, url: string}>, errors: string[]}} args
   * @returns {Promise<{ok: boolean, message?: string, captureId?: string}>}
   */
  async function writeDetailCapture({ w, item, page, photos, shots = [], errors }) {
    const date = uniqueDate(`${w.site}#detay`);
    const capturedAt = istanbulIso(date);
    const pageUrl = pickPageUrl(page);
    const listingId = listingIdFromUrl(pageUrl, w.site) || listingIdFromUrl(page.href, w.site) || (item.any ? null : String(item.key));
    const captureId = makeCaptureId({ date, site: w.site, listingId, maxChars: LIMITS.captureIdMaxChars });
    const sink = await sinkFor(captureId);
    const files = [];
    // 1.6: the report PDFs the page links are downloaded (at most detailPdfs); the rest stay links.
    const reports = planReportLinks(page.links || [], { pdfs: L.detailPdfs > 0, maxPdf: L.detailPdfs });
    const reportLinks = reports.links.filter((u) => typeof u === 'string' && u);
    const save = sink.save;

    const text = buildPageText({
      page, capturedAt, note: '', site: w.site, listingId, reportLinks, pageUrl, pageKind: PAGE_KIND.listing,
      // the result-row link it was opened from (the app ties the capture to that row)
      // 1.4: a user's request also names its token (the app answers that request)
      extraHeader: [DETAIL_HEADER, `Satır URL: ${rowUrl({ url: item.url })}`, ...(item.request ? [`${REQUEST_HEADER}: ${item.request}`] : [])],
    });
    const textFile = fitTextDataUrl(text, 'text/plain', LIMITS.maxDataUrlChars, '\n[... metin kısaltıldı]\n');
    if (textFile.truncated) errors.push('sayfa.txt çok büyüktü, kısaltıldı');
    const saved = await save('sayfa.txt', textFile.url, L.dataTimeoutMs);
    if (!saved.ok) {
      eraseHistory(sink.ids);
      return { ok: false, message: `${MESSAGES.saveFailed} Hata: ${downloadErrorText(saved.error)}` };
    }
    files.push({ name: saved.name, kind: 'text', bytes: saved.bytes });
    await savePhotos(api, sink, save, photos, { photoStartGapMs: L.thumbStartGapMs, photoDownloadTimeoutMs: L.thumbTimeoutMs },
      { files, errors });
    // The page screenshots in the photo number range (gozcu-plan.js SHOT_FILES): the app takes them as photos.
    for (const shot of shots) {
      const r = await save(shot.name, shot.url, L.dataTimeoutMs);
      if (r.ok) files.push({ name: r.name, kind: 'photo', bytes: r.bytes, screenshot: shot.part });
      else errors.push(`${shot.name} kaydedilemedi: ${downloadErrorText(r.error)}`);
    }
    await saveReportImages(sink, save, page.reportImages || [], { files, errors });
    await savePdfs(sink, save, reports.download, { pdfDownloadTimeoutMs: L.pdfTimeoutMs }, { files, errors, reportLinks });

    const version = api.runtime.getManifest().version;
    const metaFile = await sink.finish(({ errors: extra, drop }) => metaDataUrl(buildMeta({
      captureId, page, site: w.site, listingId, capturedAt, note: '', files: files.filter((f) => !drop.has(f.name)), reportLinks,
      errors: [...errors, ...extra], version, url: pageUrl,
    }), LIMITS.maxDataUrlChars), L.dataTimeoutMs);
    eraseHistory(sink.ids);
    if (!metaFile.ok) return { ok: false, message: `meta.json kaydedilemedi: ${downloadErrorText(metaFile.error)}` };
    return { ok: true, captureId, listingId };
  }

  /**
   * 1.6: pictures of the listing's own ekspertiz report (PageExtract.reportImages: an <img> or a link
   * the page itself names as the report) as foto-94 ... foto-96 (kind photo, `report_image`; the
   * extension follows the response's MIME type), one after another. An answer that is no picture is
   * deleted; problems are warnings.
   * @param {ReturnType<typeof createSink>} sink
   * @param {Function} save
   * @param {Array<{url: string, text: string}>} images
   * @param {{files: Object[], errors: string[]}} out  appended
   */
  async function saveReportImages(sink, save, images, { files, errors }) {
    const list = images.filter((x) => x && typeof x.url === 'string').slice(0, Math.min(L.detailReportImages, REPORT_IMAGE_STEMS.length));
    if (!list.length) return;
    const extOf = (url) => (url.split(/[?#]/)[0].match(/\.(jpe?g|png|webp|gif|avif)$/i)?.[0] || '.jpg').toLowerCase();
    const slots = new Map(list.map((x, i) => [x.url, { stem: REPORT_IMAGE_STEMS[i], ext: extOf(x.url) }]));
    const stopNaming = nameByMime(api, (item) => {
      const slot = slots.get(item.url);
      return slot ? joinPath(sink.folder, `${slot.stem}${photoExtFromMime(item.mime) || slot.ext}`) : null;
    });
    try {
      for (const [i, image] of list.entries()) {
        const { stem, ext } = slots.get(image.url);
        if (i > 0) await sleep(L.thumbStartGapMs);
        const r = await save(`${stem}${ext}`, image.url, L.thumbTimeoutMs, { rename: (mime) => `${stem}${photoExtFromMime(mime) || ext}` });
        if (r.ok && looksLikeImage(r)) {
          files.push({ name: r.name, kind: 'photo', bytes: r.bytes, url: image.url, report_image: true });
        } else if (r.ok) {
          await sink.discard(r);
          errors.push(`${stem}: ekspertiz resmi değil (${r.mime || 'bilinmeyen tür'}), silindi`);
        } else {
          errors.push(`${stem} (ekspertiz resmi) indirilemedi: ${downloadErrorText(r.error)}`);
        }
      }
    } finally {
      stopNaming();
    }
  }

  /**
   * Status capture <stamp>_gozcu-durum: gozcu-durum.json, then meta.json.
   * @param {string} reason
   * @returns {Promise<boolean>}
   */
  async function writeStatus(reason) {
    const [watches, settings] = await Promise.all([loadWatches(api), loadGozcuSettings(api)]);
    const date = uniqueDate(L.statusSite);
    const capturedAt = istanbulIso(date);
    const version = api.runtime.getManifest().version;
    const alarms = new Map();
    for (const a of await api.alarms.getAll().catch(() => [])) {
      const tabId = tabIdFromAlarm(a.name);
      if (tabId !== null && Number.isFinite(a.scheduledTime)) alarms.set(tabId, a.scheduledTime);
    }
    const visits = {};
    const waiting = {};
    for (const tag of new Set(watches.map((w) => w.site))) {
      visits[tag] = pruneVisits(await loadVisits(api, tag), now().getTime(), L.detailsWindowMs).length;
      waiting[tag] = mergeQueue(await loadQueue(api, tag), [], {
        nowMs: now().getTime(), max: L.detailQueueMax, ttlMs: L.detailQueueTtlMs,
      }).length;
    }
    const screenshotPermission = await shotPermission();
    const requestResults = await loadRequestResults(api).catch(() => []);
    const status = buildStatus({
      watches, settings, capturedAt, reason, inHours: inActiveHours(date, settings), version, nowMs: date.getTime(), sites,
      alarms, visits, waiting, updatedFrom, screenshotPermission, requestResults,
    });
    const captureId = makeCaptureId({ date, site: L.statusSite });
    const sink = await sinkFor(captureId);
    const json = await sink.save(L.statusFile, textDataUrl(`${JSON.stringify(status, null, 2)}\n`, 'application/json'), L.dataTimeoutMs);
    if (!json.ok) {
      eraseHistory(sink.ids);
      return false;
    }
    const metaFile = await sink.finish(({ errors: extra }) => metaDataUrl(buildMeta({
      captureId, page: { href: '', title: 'Gözcü durumu', jsonLd: [], og: {} }, site: L.statusSite, listingId: null,
      capturedAt, note: '', files: [{ name: json.name, kind: 'data', bytes: json.bytes }], reportLinks: [], errors: [...extra],
      version, url: '',
    }), LIMITS.maxDataUrlChars), L.dataTimeoutMs);
    eraseHistory(sink.ids);
    if (!metaFile.ok) return false;
    updatedFrom = null; // reported once
    if (requestResults.length) await dropRequestResults(api, requestResults.length).catch(() => {});
    await api.storage.local.set({ [GOZCU_KEYS.lastStatus]: { at: capturedAt, reason, captureId } }).catch(() => {});
    return true;
  }

  /** Write the pending status capture, if any. */
  async function flush() {
    if (!dirty) return;
    const reason = dirty;
    dirty = '';
    await writeStatus(reason).catch((err) => console.error('Kelepir Gözcü status failed', err));
  }

  // ---------------------------------------------------------------- alarms

  /** The heartbeat and (1.4) the request alarm, while any tab is watched (a browser without watches has no Gözcü). */
  async function ensureHeartbeat(watches) {
    if (!watches.length) {
      await api.alarms.clear(L.heartbeatAlarm);
      await api.alarms.clear(L.requestAlarm);
      return;
    }
    if (!(await api.alarms.get(L.heartbeatAlarm))) {
      await api.alarms.create(L.heartbeatAlarm, { delayInMinutes: L.heartbeatMin, periodInMinutes: L.heartbeatMin });
    }
    if (!(await api.alarms.get(L.requestAlarm))) {
      await api.alarms.create(L.requestAlarm, { delayInMinutes: L.requestMin, periodInMinutes: L.requestMin });
    }
  }

  /**
   * One alarm per watched tab that keeps one, each with the tab's own interval, the first times
   * spaced out (fixed times, gozcu-core.js staggerPlan).
   * @param {import('./gozcu-core.js').Watch[]} watches
   * @param {Set<import('./gozcu-core.js').Watch>} [hold]  watches whose tab is still being looked for
   */
  async function restagger(watches, hold = new Set()) {
    const active = watches.filter((w) => keepsAlarm(w) && !hold.has(w));
    const intervals = active.map((w) => intervalOf(w, sites));
    const plan = staggerPlan(intervals, now().getTime());
    const keep = new Set();
    for (const [i, w] of active.entries()) {
      const name = alarmName(w.tabId);
      keep.add(name);
      await api.alarms.create(name, { when: plan[i], periodInMinutes: intervals[i] });
    }
    for (const alarm of await api.alarms.getAll()) {
      if (tabIdFromAlarm(alarm.name) !== null && !keep.has(alarm.name)) await api.alarms.clear(alarm.name);
    }
    await ensureHeartbeat(watches);
  }

  // ---------------------------------------------------------------- commands (inside the lock)

  /** Next stagger position. */
  const nextOrder = (watches) => watches.reduce((max, w) => Math.max(max, Number(w.order) || 0), 0) + 1;

  /** Popup text for the result of a first scan. */
  function startMessage(result, w, settings) {
    const every = `Her ${w ? intervalOf(w, sites) : GOZCU.defaultIntervalMin} dakikada yenilenecek.`;
    let text;
    if (result.outcome === 'ok') {
      if (result.baseline && result.sent) text = `İzleniyor: ilk taramada ${result.sent} ilan satırı uygulamaya sessizce gönderildi. ${every}`;
      else if (result.sent) text = `İzleniyor: ${result.sent} yeni ilan satırı gönderildi. ${every}`;
      else text = `İzleniyor: ${result.rows} satır, hepsi daha önce görülmüş. ${every}`;
    } else if (result.outcome === 'wall') {
      text = `Doğrulama sayfası var: ${result.message}. Önce sayfada çöz, sonra tekrar dene.`;
    } else {
      text = result.message || MSG.noRows;
    }
    if (w && w.state === PAUSED) text += ` Şu an etkin saatlerin dışında (${settings.activeStart}–${settings.activeEnd}); o saatlerde yeniler.`;
    return text;
  }

  async function start(tabId, windowId) {
    const tab = await getTab(tabId);
    if (!tab) return { ok: false, message: MSG.noTab };
    const [watches, settings] = await Promise.all([loadWatches(api), loadGozcuSettings(api)]);
    let w = watches.find((x) => x.tabId === tabId) || null;
    // A tab the Gözcü itself left on a listing or result page (a wall stopped it there) keeps its
    // watch's site, whatever page the wall showed.
    const site = gozcuSiteOf(tab.url, sites) || (w && w.away ? siteByTag(w.site, sites) : null);
    if (!site) return { ok: false, message: MSG.notSite };
    if (!(await hasPermission(site))) return { ok: false, message: MSG.noPermission };
    if (!w) {
      // The same search whose tab was closed or lost: take it over (its baseline stays done, so
      // listings that appeared meanwhile are sent as new).
      for (const x of watches) {
        if (x.site === site.tag && searchKey(x.url) === searchKey(tab.url) && !(await getTab(x.tabId))) {
          w = x;
          break;
        }
      }
    }
    const isNew = !w;
    const dirtyBefore = dirty;
    const continuing = Boolean(w && w.baselineDone);
    if (isNew) {
      w = newWatch({
        tabId, windowId: Number.isInteger(windowId) ? windowId : tab.windowId, site: site.tag, url: tab.url, nowIso: nowIso(),
        order: nextOrder(watches), intervalMin: siteInterval(site.tag, sites),
      });
    } else {
      w.tabId = tabId;
      if (Number.isInteger(tab.windowId)) w.windowId = tab.windowId;
      if (pathKey(tab.url) !== pathKey(w.url) && w.away) {
        // The Gözcü left this tab on a listing or result page (a wall stopped it there): on the
        // user's restart click it goes back to the saved search.
        await openInTab(tabId, w.url);
      } else if (pathKey(tab.url) !== pathKey(w.url)) {
        // Another search opened in this tab: its current rows are a new baseline, not news.
        w.url = String(tab.url).split('#')[0];
        w.baselineDone = false;
        w.lastRows = 0;
      }
      setState(w, WATCHING);
    }
    const result = await scan(watches, w, { reload: false });
    if (isNew && REFUSED_AT_START.has(result.outcome)) {
      dirty = dirtyBefore; // nothing was kept
      return { ok: false, message: startMessage(result, null, settings) };
    }
    // A restart that finds page 1 all new (a long stop): pages 2-3 are read at the next refresh.
    if (!isNew && continuing && result.outcome === 'ok' && result.allNew) w.pageNext = true;
    if (isNew) watches.push(w);
    applyHours(w, inActiveHours(now(), settings));
    dirty = isNew ? 'start' : 'restart';
    await saveWatches(api, watches);
    await restagger(watches);
    await flush();
    const level = result.outcome === 'ok' ? 'ok' : result.outcome === 'no-rows' ? 'warn' : 'error';
    return { ok: level !== 'error', level, message: startMessage(result, w, settings), state: w.state };
  }

  async function stop(tabId) {
    const watches = await loadWatches(api);
    const index = watches.findIndex((w) => w.tabId === tabId);
    if (index < 0) return { ok: true, message: MSG.notWatched };
    watches.splice(index, 1);
    await api.alarms.clear(alarmName(tabId));
    await saveWatches(api, watches);
    await restagger(watches);
    dirty = 'stop';
    await flush();
    return { ok: true, message: MSG.stopped };
  }

  /** Popup text for a refresh. */
  function refreshMessage(result) {
    if (result.outcome === 'wall') return `Doğrulama sayfası çıktı: ${result.message}. Sekme durduruldu; sayfada çöz, sonra "Yeniden başlat".`;
    if (result.outcome !== 'ok') return result.message || MSG.noRows;
    const parts = [result.sent ? `${result.sent} yeni ilan satırı gönderildi` : `${result.rows} satır, yeni ilan yok`];
    if (result.pages) parts.push(`${result.pages + 1} sonuç sayfası okundu`);
    if (result.details) parts.push(`${result.details} ilan sayfası okundu`);
    return `Yenilendi: ${parts.join('; ')}.`;
  }

  async function refreshNow(tabId) {
    const [watches, settings] = await Promise.all([loadWatches(api), loadGozcuSettings(api)]);
    const w = watches.find((x) => x.tabId === tabId);
    if (!w) return { ok: false, message: MSG.notWatched };
    if (w.state === VERIFY) return { ok: false, message: MSG.verifyFirst };
    if (needsRestart(w)) return { ok: false, message: w.error || MSG.moved };
    const last = Date.parse(w.lastRefresh || '');
    if (Number.isFinite(last) && now().getTime() - last < L.minManualGapMs) return { ok: false, message: MSG.tooSoon };
    const result = await refresh(watches, w);
    applyHours(w, inActiveHours(now(), settings));
    if (!keepsAlarm(w)) await api.alarms.clear(alarmName(w.tabId));
    await saveWatches(api, watches);
    await ensureHeartbeat(watches);
    await flush();
    let message = refreshMessage(result);
    // A wall or an error on a listing or result page after the list itself was fine.
    if (result.outcome === 'ok' && w.state === VERIFY) message = `${message} Sonra doğrulama sayfası çıktı: ${w.error}. Sekme durduruldu; sayfada çöz, sonra "Yeniden başlat".`;
    else if (result.outcome === 'ok' && w.state === ERROR) message = `${message} Sonra: ${w.error}`;
    const fine = result.outcome === 'ok' && (w.state === WATCHING || w.state === PAUSED);
    const level = fine ? 'ok' : result.outcome === 'no-rows' ? 'warn' : 'error';
    return { ok: level !== 'error', level, message, state: w.state };
  }

  async function setSettings(patch) {
    const raw = patch && typeof patch === 'object' ? patch : {};
    for (const key of ['activeStart', 'activeEnd']) {
      if (raw[key] !== undefined && parseClock(raw[key]) === null) return { ok: false, message: MSG.badSettings };
    }
    const settings = await saveGozcuSettings(api, normalizeGozcuSettings({ ...(await loadGozcuSettings(api)), ...raw }));
    const watches = await loadWatches(api);
    for (const w of watches) applyHours(w, inActiveHours(now(), settings));
    await saveWatches(api, watches);
    await restagger(watches);
    if (watches.length) dirty = 'settings';
    await flush();
    return {
      ok: true,
      message: `Gözcü ayarları kaydedildi: ${settings.activeStart}–${settings.activeEnd} arası.`,
      settings,
    };
  }

  /**
   * The refresh interval of one watched tab (5–60 minutes; the popup's "Aralık" field; empty =
   * back to the site's default).
   * @param {number} tabId
   * @param {unknown} minutes
   */
  async function setTabInterval(tabId, minutes) {
    const watches = await loadWatches(api);
    const w = watches.find((x) => x.tabId === tabId);
    if (!w) return { ok: false, message: MSG.notWatched };
    const empty = minutes === '' || minutes === null || minutes === undefined || String(minutes).trim() === '';
    if (!empty && !Number.isFinite(Number(minutes))) return { ok: false, message: MSG.badInterval };
    w.intervalMin = empty ? siteInterval(w.site, sites) : normalizeInterval(minutes, intervalOf(w, sites));
    await saveWatches(api, watches);
    await restagger(watches);
    dirty = 'settings';
    await flush();
    const label = siteByTag(w.site, sites)?.label || w.site;
    return { ok: true, message: `${label} sekmesi her ${w.intervalMin} dakikada yenilenecek.`, intervalMin: w.intervalMin };
  }

  async function alarm(name) {
    if (name === L.heartbeatAlarm) {
      const watches = await loadWatches(api);
      if (!watches.length) {
        await api.alarms.clear(L.heartbeatAlarm);
        return;
      }
      const settings = await loadGozcuSettings(api);
      const nowMs = now().getTime();
      for (const w of watches) w.hits = pruneHits(w.hits, nowMs);
      await saveWatches(api, watches);
      if (inActiveHours(now(), settings) && !dirty) dirty = 'heartbeat';
      await flush();
      return;
    }
    if (name === L.startupAlarm) {
      await reconcile('startup');
      return;
    }
    const tabId = tabIdFromAlarm(name);
    if (tabId === null) return;
    const [watches, settings] = await Promise.all([loadWatches(api), loadGozcuSettings(api)]);
    const w = watches.find((x) => x.tabId === tabId);
    if (!w || !keepsAlarm(w)) {
      await api.alarms.clear(name);
      return;
    }
    const inside = inActiveHours(now(), settings);
    applyHours(w, inside);
    if (inside) {
      await refresh(watches, w);
      if (!keepsAlarm(w)) await api.alarms.clear(name);
    }
    await saveWatches(api, watches);
    await ensureHeartbeat(watches);
    await flush();
  }

  /**
   * After a browser start or an extension update: find the watched tabs again (restored tabs
   * get new ids; matched by their search URL) and set the alarms again. Tabs that are not
   * restored yet are looked for again a few times before they are reported. After an update to
   * another version (1.3.2: also the self-update) a status capture says `updated_from`; the watches,
   * seen lists and queues are untouched (chrome.storage), so the next refresh is a normal one.
   * @param {string} reason
   * @param {string|null} [previousVersion]  onInstalled's previousVersion (reason "update")
   */
  async function reconcile(reason, previousVersion = null) {
    if (typeof previousVersion === 'string' && previousVersion && previousVersion !== api.runtime.getManifest().version) {
      updatedFrom = previousVersion;
    }
    if (await forgetRemovedSites() && !dirty) dirty = reason;
    const watches = await loadWatches(api);
    if (!watches.length) {
      for (const a of await api.alarms.getAll()) if (String(a.name).startsWith('gozcu-')) await api.alarms.clear(a.name);
      await flush();
      // No Gözcü in this browser (the user's own PC, say): an update writes no status file there.
      updatedFrom = null;
      return;
    }
    if (updatedFrom && !dirty) dirty = reason;
    let tabs = [];
    try {
      tabs = await api.tabs.query({});
    } catch {
      tabs = [];
    }
    const claimed = new Set();
    const missing = new Set();
    let changed = false;
    for (const w of watches) {
      const same = (t) => Boolean(t && t.url && searchKey(t.url) === searchKey(w.url));
      let t = tabs.find((x) => x.id === w.tabId && same(x));
      if (!t) t = tabs.find((x) => !claimed.has(x.id) && same(x) && !watches.some((o) => o !== w && o.tabId === x.id));
      if (t) {
        claimed.add(t.id);
        if (t.id !== w.tabId) {
          await api.alarms.clear(alarmName(w.tabId));
          w.tabId = t.id;
          w.windowId = t.windowId;
          changed = true;
        }
      } else if (keepsAlarm(w)) {
        missing.add(w);
      }
    }
    let hold = new Set();
    if (missing.size && startupAttempt < L.startupRetries) {
      startupAttempt += 1;
      hold = missing;
      await api.alarms.create(L.startupAlarm, { delayInMinutes: L.startupRetryMin });
    } else {
      for (const w of missing) setState(w, ERROR, 'tab-missing', MSG.tabMissing);
      startupAttempt = 0;
    }
    if (changed && !dirty) dirty = reason;
    await saveWatches(api, watches);
    await restagger(watches, hold);
    await flush();
  }

  /**
   * Self-update (1.3.2), at the end of each refresh job (never in the middle of one: it runs inside
   * the job's turn of the shared queue). manifest.json of the extension folder is read without a
   * cache; a version other than the running one is loaded with chrome.runtime.reload() once an
   * earlier check saw it at least updateSettleMs before (a folder still being copied is never
   * loaded) and no other job waits (a manual capture, another tab's refresh). An unpacked copy then
   * runs the new files; Chrome keeps chrome.storage (watches, seen lists, queues), clears the alarms
   * and reports onInstalled ("update"), which sets them again (reconcile). A packed copy never
   * differs. Never throws.
   */
  async function checkUpdate() {
    if (typeof api.runtime?.getURL !== 'function' || typeof api.runtime?.reload !== 'function') return;
    try {
      let disk = null;
      try {
        const res = await fetch(api.runtime.getURL('manifest.json'), { cache: 'no-store' });
        if (res.ok) disk = (await res.json())?.version ?? null;
      } catch {
        disk = null; // missing or half-written while the folder is copied: nothing to do now
      }
      const running = api.runtime.getManifest().version;
      const stored = (await api.storage.local.get(GOZCU_KEYS.update).catch(() => ({})))[GOZCU_KEYS.update] ?? null;
      const decision = updateDecision({
        running, disk, pending: stored, nowMs: now().getTime(), settleMs: L.updateSettleMs, retryMs: L.updateRetryMs,
        busy: lock.waiting > 0 || Boolean(hooks.busy && hooks.busy()),
      });
      if (JSON.stringify(decision.pending) !== JSON.stringify(stored)) {
        if (decision.pending) await api.storage.local.set({ [GOZCU_KEYS.update]: decision.pending });
        else await api.storage.local.remove(GOZCU_KEYS.update);
      }
      if (decision.action !== 'reload') return;
      console.info(`Kelepir: eklenti klasöründe ${disk} var (çalışan ${running}); yeniden yükleniyor`);
      api.runtime.reload();
    } catch (err) {
      console.error('Kelepir self-update check failed', err);
    }
  }

  // ---------------------------------------------------------------- 1.4 (U29): the user's link requests

  /**
   * Store request results for the next status capture (written at the end of this job: flush).
   * @param {ReturnType<typeof requestResult>[]} results
   */
  async function reportRequests(results) {
    if (!results.length) return;
    await addRequestResults(api, results);
    if (!dirty) dirty = 'request';
  }

  /**
   * The request file of the extension folder (deploy/windows/sync-captures.ps1 copies it there), read
   * like checkUpdate reads manifest.json. Missing, unreadable or not a request file: null.
   * @returns {Promise<ReturnType<typeof parseRequests>>}
   */
  async function readRequestFile(link = null) {
    if (link) {
      // 1.5: the app's own request file (GET /api/gozcu/istekler); unreachable or none: null.
      const data = await fetchAppRequests(link, { fetchImpl: hooks.fetch || undefined });
      return data ? parseRequests(data, { sites, anyHost: Boolean(hooks.anyRequestHost) }) : null;
    }
    if (typeof api.runtime?.getURL !== 'function') return null;
    try {
      const res = await fetch(api.runtime.getURL(L.requestFile), { cache: 'no-store' });
      if (!res.ok) return null;
      return parseRequests(await res.json(), { sites, anyHost: Boolean(hooks.anyRequestHost) });
    } catch {
      return null;
    }
  }

  /**
   * 1.5: the app's active hours (its ping, at every request alarm) become the Gözcü's: a change is
   * stored, applied to the watched tabs at once (paused / watching) and reported in the next status
   * capture (reason `settings`). 1.5.1: a new whitelist_rev in the ping fetches the app's model list
   * into the cache (modelList). An unreachable app changes nothing.
   * @param {import('./app-link.js').AppLink} link
   * @param {import('./gozcu-core.js').Watch[]} watches  updated in place and saved
   */
  async function syncHours(link, watches) {
    const ping = await pingApp(link, { fetchImpl: hooks.fetch || undefined });
    await saveAppStatus(api, { ping: { ok: ping.ok, at: nowIso(), message: ping.message } });
    const rev = ping.ok ? pingWhitelistRev(ping.data) : null;
    if (rev && !hooks.whitelist) {
      await syncAppWhitelist(api, link, rev, { fetchImpl: hooks.fetch || undefined, nowMs: now().getTime() });
    }
    if (!ping.ok || !ping.hours) return;
    const current = await loadGozcuSettings(api);
    const next = normalizeGozcuSettings({ ...current, ...ping.hours });
    if (next.activeStart === current.activeStart && next.activeEnd === current.activeEnd) return;
    await saveGozcuSettings(api, next);
    const inside = inActiveHours(now(), next);
    for (const w of watches) applyHours(w, inside);
    await saveWatches(api, watches);
    if (!dirty) dirty = 'settings';
  }

  /**
   * The watch that reads a site's requests: one whose tab runs (watching or paused); null when every
   * watch of that site waits for the user (a wall, an error).
   * @param {import('./gozcu-core.js').Watch[]} watches
   * @param {string} tag
   */
  const requestWatch = (watches, tag) => watches.find((w) => w.site === tag && (w.state === WATCHING || w.state === PAUSED)) || null;

  /** A site without a watched tab (no watch, or only watches whose tab is gone). */
  const noTab = (watches, tag) => !watches.some((w) => w.site === tag && !['tab-closed', 'tab-missing'].includes(String(w.errorCode || '')));

  /**
   * The request alarm (every requestMin minutes, also outside the active hours; at the front of the
   * shared queue, so never in parallel with a refresh or a capture): read the request file, put each
   * new token at the front of its site's queue (each token once; tokens the file no longer lists are
   * forgotten), report `no_tab` for a site without a watched tab, then open the `ilk` requests in that
   * site's watched tab (at most requestsPerHour in any 60 minutes, pace() between pages as always, back
   * to the saved search after them). `takip` requests wait for the site's next refresh (active hours,
   * the usual caps). A status capture follows any result.
   */
  async function requestTick() {
    const link = await appLink();
    const watches = await loadWatches(api);
    if (!watches.length) {
      await api.alarms.clear(L.requestAlarm);
      return;
    }
    if (link) await syncHours(link, watches);
    const parsed = await readRequestFile(link);
    const nowMs = now().getTime();
    if (parsed) {
      const stored = await loadHandledRequests(api);
      const handled = pruneHandled(stored, [...parsed.requests.map((r) => r.token), ...parsed.invalid]);
      const results = [];
      for (const token of parsed.invalid.filter((t) => !handled.includes(t))) {
        handled.push(token);
        results.push(requestResult(token, 'failed', nowIso()));
      }
      const bySite = new Map();
      for (const req of freshRequests(parsed.requests, handled)) {
        handled.push(req.token);
        if (noTab(watches, req.site)) {
          results.push(requestResult(req.token, 'no_tab', nowIso()));
          continue;
        }
        if (!bySite.has(req.site)) bySite.set(req.site, []);
        bySite.get(req.site).push(requestItem(req, nowMs));
      }
      for (const [tag, items] of bySite) await enqueue(tag, items);
      if (JSON.stringify(handled) !== JSON.stringify(stored)) await saveHandledRequests(api, handled);
      await reportRequests(results);
    }

    // `ilk` requests already queued (this pass or an earlier one) are opened now, within the hourly cap.
    let runs = pruneVisits(await loadRequestRuns(api), nowMs, L.detailsWindowMs);
    for (const tag of new Set(watches.map((w) => w.site))) {
      if (requestBudget({ perHour: L.requestsPerHour, used: runs.length }) <= 0) break;
      const queue = mergeQueue(await loadQueue(api, tag), [], { nowMs, max: L.detailQueueMax, ttlMs: L.detailQueueTtlMs });
      if (!queue.some(isFirstRequest)) continue;
      const w = requestWatch(watches, tag);
      const site = siteByTag(tag, sites);
      if (!w || !site || !(await hasPermission(site))) continue; // waits for the user's restart
      const tab = await getTab(w.tabId);
      // Only a tab on its saved search (or on a page the Gözcü itself left it on): never the user's page.
      if (!tab || (pathKey(tab.url) !== pathKey(w.url) && !(w.away && pathKey(tab.url) === pathKey(w.away)))) continue;
      const details = await readDetails(watches, w, site, {
        only: isFirstRequest,
        budget: requestBudget({ perHour: L.requestsPerHour, used: runs.length }),
        onOpen: async () => {
          runs = [...runs, now().getTime()];
          await saveRequestRuns(api, runs);
        },
      });
      if (!details.halt && w.away) await returnToSearch(watches, w);
      if (!keepsAlarm(w)) await api.alarms.clear(alarmName(w.tabId));
      await saveWatches(api, watches);
    }
    // Results a failed status write left behind go out with the next pass.
    if (!dirty && (await loadRequestResults(api)).length) dirty = 'request';
    await flush();
  }

  /**
   * Sites the Gözcü no longer watches (any site tag not in GOZCU_SITES: U20 removed two, U22 two
   * more; "sil, aklında kalmasın"): their watched tabs, alarms, seen lists, queues and visit times
   * are deleted (after an install, update or reload of the extension and at every browser start).
   * @returns {Promise<boolean>} whether a watched tab was removed
   */
  async function forgetRemovedSites() {
    const watches = await loadWatches(api);
    const kept = watches.filter((w) => siteByTag(w.site, sites));
    for (const w of watches) if (!kept.includes(w)) await api.alarms.clear(alarmName(w.tabId));
    if (kept.length !== watches.length) await saveWatches(api, kept);
    const stored = await api.storage.local.get(null).catch(() => ({}));
    const stale = Object.keys(stored || {}).filter((key) => {
      const m = key.match(/^gozcu(?:Seen|Queue|Visits)_(.+)$/);
      return Boolean(m) && !siteByTag(m[1], sites);
    });
    if (stale.length) await api.storage.local.remove(stale).catch(() => {});
    return kept.length !== watches.length;
  }

  async function tabRemoved(tabId) {
    const watches = await loadWatches(api);
    const w = watches.find((x) => x.tabId === tabId);
    if (!w) return;
    await api.alarms.clear(alarmName(tabId));
    setState(w, ERROR, 'tab-closed', MSG.tabClosed);
    await saveWatches(api, watches);
    await flush();
  }

  async function tabReplaced(addedTabId, removedTabId) {
    const watches = await loadWatches(api);
    const w = watches.find((x) => x.tabId === removedTabId);
    if (!w) return;
    const old = await api.alarms.get(alarmName(removedTabId));
    await api.alarms.clear(alarmName(removedTabId));
    w.tabId = addedTabId;
    if (old && keepsAlarm(w)) {
      await api.alarms.create(alarmName(addedTabId), { when: old.scheduledTime, periodInMinutes: old.periodInMinutes });
    }
    await saveWatches(api, watches);
  }

  /**
   * The start the popup recorded before asking Chrome for the site permission (Chrome's dialog
   * can close the popup, so the worker may have to start the watch itself). Taken only once.
   * @param {{id?: string, origins?: string[]}} match
   */
  async function takePending({ id = '', origins = [] }) {
    const data = await api.storage.session.get(GOZCU_KEYS.pending).catch(() => ({}));
    const pending = data[GOZCU_KEYS.pending];
    if (!pending || typeof pending !== 'object') return null;
    const fresh = Date.now() - Number(pending.at || 0) < PENDING_MAX_MS;
    const matches = id ? pending.id === id : origins.includes(pending.origin);
    if (fresh && !matches) return null;
    await api.storage.session.remove(GOZCU_KEYS.pending).catch(() => {});
    return fresh ? pending : null;
  }

  /** Popup answer for a tab that is already watched (its start ran when the permission came). */
  async function current(tabId) {
    const watches = await loadWatches(api);
    const w = watches.find((x) => x.tabId === tabId);
    if (!w) return null;
    const fine = w.state === WATCHING || w.state === PAUSED;
    const level = fine ? 'ok' : keepsAlarm(w) ? 'warn' : 'error';
    const message = fine
      ? `İzleniyor: ${Number(w.lastRows) || 0} satır. Her ${intervalOf(w, sites)} dakikada yenilenecek.`
      : `${stateLabel(w.state)}: ${w.error || ''}`.trim();
    return { ok: level !== 'error', level, message, state: w.state };
  }

  async function permissionsAdded(origins) {
    const pending = await takePending({ origins: Array.isArray(origins) ? origins : [] });
    if (pending && Number.isInteger(Number(pending.tabId))) await start(Number(pending.tabId), Number(pending.windowId));
    // 1.3.3: the screenshot permission was granted: the status file says so at once.
    if (touchesShots(origins) && (await loadWatches(api)).length && !dirty) dirty = 'settings';
    await flush();
  }

  async function permissionsRemoved(origins) {
    const gone = new Set(origins || []);
    const watches = await loadWatches(api);
    for (const w of watches) {
      const site = siteByTag(w.site, sites);
      // A site's access may also have come with <all_urls> (1.3.3) and gone with it.
      if (!site || (!gone.has(site.origin) && (await hasPermission(site)))) continue;
      await api.alarms.clear(alarmName(w.tabId));
      setState(w, ERROR, 'no-permission', MSG.noPermission);
    }
    if (touchesShots(origins) && watches.length && !dirty) dirty = 'settings';
    await saveWatches(api, watches);
    await flush();
  }

  /** Message from the popup -> response object {ok, message, ...}. */
  async function handleMessage(msg) {
    const tabId = Number(msg?.tabId);
    switch (msg?.type) {
      case 'gozcu-start':
      case 'gozcu-restart':
        if (!Number.isInteger(tabId)) return { ok: false, message: MSG.noTab };
        return exclusive(async () => {
          if (msg.pendingId && !(await takePending({ id: String(msg.pendingId) }))) {
            // Already started when Chrome reported the new permission: answer, do not scan again.
            const answer = await current(tabId);
            if (answer) return answer;
          }
          return start(tabId, Number(msg.windowId));
        }, GOZCU_SCAN_JOB);
      case 'gozcu-stop':
        return exclusive(() => stop(tabId));
      case 'gozcu-refresh':
        return exclusive(() => refreshNow(tabId), GOZCU_SCAN_JOB);
      case 'gozcu-settings':
        return exclusive(() => setSettings(msg.settings));
      case 'gozcu-interval':
        if (!Number.isInteger(tabId)) return { ok: false, message: MSG.noTab };
        return exclusive(() => setTabInterval(tabId, msg.intervalMin));
      default:
        return { ok: false, message: 'Bilinmeyen Gözcü isteği.' };
    }
  }

  return {
    lock,
    handleMessage,
    start: (tabId, windowId) => exclusive(() => start(tabId, windowId), GOZCU_SCAN_JOB),
    stop: (tabId) => exclusive(() => stop(tabId)),
    refreshNow: (tabId) => exclusive(() => refreshNow(tabId), GOZCU_SCAN_JOB),
    setSettings: (patch) => exclusive(() => setSettings(patch)),
    setTabInterval: (tabId, minutes) => exclusive(() => setTabInterval(tabId, minutes)),
    onAlarm: (a) => {
      const name = String(a?.name || '');
      // 1.4: the request alarm goes before the jobs already waiting (never into the running one).
      if (name === L.requestAlarm) return exclusive(() => requestTick(), GOZCU_SCAN_JOB, { front: true });
      const tabAlarm = tabIdFromAlarm(name) !== null;
      return exclusive(async () => {
        await alarm(name);
        // 1.3.2: between two refreshes (the tab is back on its search), in the same turn of the queue.
        if (tabAlarm) await checkUpdate();
      }, tabAlarm ? GOZCU_SCAN_JOB : 'gozcu');
    },
    /**
     * @param {string} reason
     * @param {{fresh?: boolean, previousVersion?: string}} [opts] fresh: a new browser start or an
     *   install/update; previousVersion: onInstalled's (an update), reported as `updated_from`
     */
    reconcile: (reason, opts = {}) => exclusive(() => {
      if (opts.fresh) startupAttempt = 0;
      return reconcile(reason, opts.previousVersion ?? null);
    }),
    onTabRemoved: (tabId, info) => (info && info.isWindowClosing ? Promise.resolve() : exclusive(() => tabRemoved(tabId))),
    onTabReplaced: (added, removed) => exclusive(() => tabReplaced(added, removed)),
    onPermissionsAdded: (perms) => exclusive(() => permissionsAdded(perms?.origins), GOZCU_SCAN_JOB),
    onPermissionsRemoved: (perms) => exclusive(() => permissionsRemoved(perms?.origins)),
  };
}

/**
 * Register the Gözcü's event listeners (synchronously, at the top level of the service worker).
 * @param {typeof chrome} api
 * @param {ReturnType<typeof createGozcu>} gozcu
 */
export function listenGozcu(api, gozcu) {
  const report = (what) => (err) => console.error(`Kelepir Gözcü ${what} failed`, err);
  api.alarms?.onAlarm?.addListener((a) => {
    gozcu.onAlarm(a).catch(report('alarm'));
  });
  api.tabs?.onRemoved?.addListener((tabId, info) => {
    gozcu.onTabRemoved(tabId, info).catch(report('tab removal'));
  });
  api.tabs?.onReplaced?.addListener((added, removed) => {
    gozcu.onTabReplaced(added, removed).catch(report('tab replacement'));
  });
  api.permissions?.onAdded?.addListener((perms) => {
    gozcu.onPermissionsAdded(perms).catch(report('permission grant'));
  });
  api.permissions?.onRemoved?.addListener((perms) => {
    gozcu.onPermissionsRemoved(perms).catch(report('permission removal'));
  });
  api.runtime?.onStartup?.addListener(() => {
    gozcu.reconcile('startup', { fresh: true }).catch(report('startup'));
  });
}
