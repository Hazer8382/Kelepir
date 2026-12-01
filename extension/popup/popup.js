/**
 * Popup UI. It only collects the user's choices and shows progress: the capture itself runs in
 * the service worker (lib/worker.js), so closing the popup does not stop it. The Gözcü section
 * asks for one site's host permission on the user's click and sends gozcu-* messages; the
 * watching itself runs in the service worker (lib/gozcu.js). 1.3.3: it shows whether the optional
 * <all_urls> permission for the Gözcü's page screenshots is granted and asks for it on a click.
 * 1.5: "Uygulama bağlantısı" stores the app address and pairing code, asks for the host permission
 * of exactly that origin on the "Bağlantıyı test et" click and pings the app (lib/app-link.js).
 */
import {
  clearAppLink, hasAppPermission, loadAppLink, loadAppStatus, normalizeAppUrl, normalizeToken, originPattern,
  pingApp, saveAppLink, saveAppStatus,
} from '../lib/app-link.js';
import { APP_LINK, GOZCU, GOZCU_SITES, LIMITS, PORT_NAME, SCREENSHOT_ORIGINS } from '../lib/constants.js';
import {
  GOZCU_MESSAGES, gozcuSiteOf, hitsTotal, intervalOf, keepsAlarm, needsRestart, parseClock, siteByTag, stateLabel,
} from '../lib/gozcu-core.js';
import { mergeQueue, pruneVisits } from '../lib/gozcu-plan.js';
import { istanbulIso, normalizeSubfolder } from '../lib/naming.js';
import { photoCountOf } from '../lib/photos.js';
import { MESSAGES, restrictedReason } from '../lib/restricted.js';
import {
  GOZCU_KEYS, loadGozcuSettings, loadHistory, loadQueue, loadRunState, loadSettings, loadVisits, loadWatches, saveSettings,
} from '../lib/storage.js';

/** A "running" state older than this is treated as stale (worker died mid-capture). */
const STALE_RUN_MS = 2 * 60_000;
const SEND_LABEL = "Kelepir'e gönder";

const $ = (id) => document.getElementById(id);
const els = {
  send: $('send'),
  where: $('where'),
  note: $('note'),
  fullPage: $('fullPage'),
  pdfs: $('pdfs'),
  photos: $('photos'),
  photoCount: $('photoCount'),
  status: $('status'),
  history: $('history'),
  historyEmpty: $('history-empty'),
  subfolder: $('subfolder'),
  saveFolder: $('saveFolder'),
  gozcuToggle: $('gozcuToggle'),
  gozcuStatus: $('gozcuStatus'),
  gozcuTabs: $('gozcuTabs'),
  gozcuEmpty: $('gozcuEmpty'),
  gozcuDefaults: $('gozcuDefaults'),
  gozcuStart: $('gozcuStart'),
  gozcuEnd: $('gozcuEnd'),
  gozcuSave: $('gozcuSave'),
  shotState: $('shotState'),
  shotGrant: $('shotGrant'),
  shotNote: $('shotNote'),
  gozcuHoursNote: $('gozcuHoursNote'),
  appSection: $('appSection'),
  appState: $('appState'),
  appUrl: $('appUrl'),
  appToken: $('appToken'),
  appTest: $('appTest'),
  appClear: $('appClear'),
  appStatus: $('appStatus'),
};

/** 1.5: the app link in use (address + code, permission granted), or null (downloads folder). */
let appActive = null;
/** The subfolder setting (shown when no app link is in use). */
let subfolderShown = '';

/** @type {chrome.tabs.Tab|undefined} */
let activeTab;
let blocked = false;
let busy = false;
let draftTimer = 0;
/** @type {import('../lib/gozcu-core.js').Watch[]} */
let watches = [];
/** Listing-page reading per site: pages opened in the last hour, listings waiting. */
let detailStats = new Map();
let gozcuBusy = false;

/**
 * @param {string} text
 * @param {'info'|'ok'|'warn'|'error'} [kind]
 */
function setStatus(text, kind = 'info') {
  els.status.textContent = text;
  els.status.dataset.kind = kind;
}

/** @param {boolean} value */
function setBusy(value) {
  busy = value;
  els.send.disabled = value || blocked || !activeTab;
  els.send.textContent = value ? 'Gönderiliyor…' : SEND_LABEL;
}

/**
 * Status colour of a finished run.
 * @param {import('../lib/storage.js').RunState} run
 * @returns {'ok'|'warn'|'error'}
 */
function runKind(run) {
  if (!run.ok) return 'error';
  return run.warn ? 'warn' : 'ok';
}

/** @param {string} subfolder */
function showWhere(subfolder) {
  subfolderShown = subfolder;
  els.where.textContent = appActive
    ? `Gönderilecek yer: uygulama (${appActive.url}); ulaşılamazsa İndirilenler/${subfolder}`
    : `Kaydedilecek yer: İndirilenler/${subfolder}`;
}

/**
 * "29.11 21:30" from "2026-11-29T21:30:05+03:00".
 * @param {string} iso
 * @returns {string}
 */
function shortTime(iso) {
  const s = String(iso || '');
  return s.length >= 16 ? `${s.slice(8, 10)}.${s.slice(5, 7)} ${s.slice(11, 16)}` : s;
}

/**
 * Open the capture folder in Explorer, or the download folder when it was already moved.
 * @param {import('../lib/storage.js').HistoryEntry} entry
 */
async function openFolder(entry) {
  try {
    if (entry.metaDownloadId != null) {
      const [item] = await chrome.downloads.search({ id: entry.metaDownloadId });
      if (item && item.state === 'complete' && item.exists !== false) {
        chrome.downloads.show(entry.metaDownloadId);
        return;
      }
    }
  } catch {
    // fall through to the download folder
  }
  chrome.downloads.showDefaultFolder();
}

/** @param {import('../lib/storage.js').HistoryEntry[]} history */
function renderHistory(history) {
  els.history.replaceChildren();
  const shown = history.slice(0, LIMITS.historyShown);
  els.historyEmpty.hidden = shown.length > 0;
  for (const entry of shown) {
    const li = document.createElement('li');
    const button = document.createElement('button');
    button.type = 'button';
    const parts = [shortTime(entry.time), entry.site];
    if (entry.listingId) parts.push(entry.listingId);
    if (entry.kind === 'liste') parts.push(`liste, ${entry.rows || 0} satır`);
    if (entry.errors) parts.push(`${entry.errors} uyarı`);
    button.textContent = parts.join(' · ');
    button.title = `${entry.id}\n${entry.title || ''}\nKlasörü açmak için tıkla`;
    button.addEventListener('click', () => openFolder(entry));
    li.append(button);
    els.history.append(li);
  }
}

async function refreshHistory() {
  renderHistory(await loadHistory(chrome));
}

/** Keep the typed note across popup closes (per page, until sent). */
function saveDraft() {
  clearTimeout(draftTimer);
  draftTimer = setTimeout(() => {
    chrome.storage.session.set({ draft: { url: activeTab?.url || '', text: els.note.value } }).catch(() => {});
  }, 250);
}

async function restoreDraft() {
  try {
    const { draft } = await chrome.storage.session.get('draft');
    if (draft && draft.text && draft.url && draft.url === activeTab?.url) els.note.value = draft.text;
  } catch {
    // no draft
  }
}

function clearDraft() {
  chrome.storage.session.remove('draft').catch(() => {});
}

/** Start a capture in the service worker and follow its progress over a Port. */
function send() {
  if (busy || blocked || !activeTab) return;
  setBusy(true);
  setStatus('Başlıyor…');
  const port = chrome.runtime.connect({ name: PORT_NAME });
  port.onMessage.addListener((msg) => {
    if (msg.type === 'progress') {
      setStatus(msg.text);
    } else if (msg.type === 'done') {
      setStatus(msg.message, msg.errors?.length ? 'warn' : 'ok');
      els.note.value = '';
      clearDraft();
      setBusy(false);
      port.disconnect();
      refreshHistory();
    } else if (msg.type === 'error') {
      setStatus(msg.message, 'error');
      setBusy(false);
      port.disconnect();
    }
  });
  port.onDisconnect.addListener(() => {
    if (busy) {
      setStatus('Bağlantı koptu. Gönderim arka planda sürüyor olabilir; birazdan "Son gönderilenler"e bak.', 'warn');
      setBusy(false);
    }
  });
  port.postMessage({
    type: 'capture',
    tabId: activeTab.id,
    windowId: activeTab.windowId,
    options: {
      fullPage: els.fullPage.checked,
      pdfs: els.pdfs.checked,
      photos: els.photos.checked,
      photoCount: photoCountOf(els.photoCount.value),
      note: els.note.value.trim(),
    },
  });
}

async function savePhotoCount() {
  const value = photoCountOf(els.photoCount.value);
  els.photoCount.value = String(value);
  await saveSettings(chrome, { photoCount: value });
}

async function saveFolder() {
  const value = normalizeSubfolder(els.subfolder.value);
  if (!value) {
    setStatus('Klasör İndirilenler içinde olmalı, örn: Kelepir/gelen', 'error');
    return;
  }
  await saveSettings(chrome, { subfolder: value });
  els.subfolder.value = value;
  showWhere(value);
  setStatus(`Klasör kaydedildi: ${value}`, 'ok');
}

// ---------------------------------------------------------------- Gözcü

/**
 * @param {string} text
 * @param {'info'|'ok'|'warn'|'error'} [kind]
 */
function setGozcuStatus(text, kind = 'info') {
  els.gozcuStatus.textContent = text;
  els.gozcuStatus.dataset.kind = kind;
}

/** The watch of the active tab, if any. */
function activeWatch() {
  return activeTab ? watches.find((w) => w.tabId === activeTab.id) || null : null;
}

/** 'start' | 'stop' | 'restart' for the main Gözcü button. */
function gozcuMode() {
  const w = activeWatch();
  if (!w) return 'start';
  return needsRestart(w) ? 'restart' : 'stop';
}

function renderGozcuButton() {
  const mode = gozcuMode();
  els.gozcuToggle.textContent = { start: 'Bu sekmeyi izle', stop: 'İzlemeyi durdur', restart: 'Yeniden başlat' }[mode];
  const usable = mode !== 'start' || Boolean(gozcuSiteOf(activeTab?.url));
  els.gozcuToggle.disabled = gozcuBusy || !activeTab || !usable;
  els.gozcuToggle.title = usable ? '' : GOZCU_MESSAGES.notSite;
}

/** @param {boolean} value */
function setGozcuBusy(value) {
  gozcuBusy = value;
  renderGozcuButton();
  for (const button of els.gozcuTabs.querySelectorAll('button')) button.disabled = value;
}

/**
 * Send a gozcu-* message to the service worker and show its answer.
 * @param {object} msg
 * @param {string} busyText
 */
async function sendGozcu(msg, busyText) {
  setGozcuBusy(true);
  setGozcuStatus(busyText);
  try {
    const res = await chrome.runtime.sendMessage(msg);
    const level = res?.level || (res?.ok ? 'ok' : 'error');
    setGozcuStatus(res?.message || 'Tamam.', level);
  } catch (err) {
    setGozcuStatus(`Gözcü yanıt vermedi: ${err?.message || err}`, 'error');
  } finally {
    setGozcuBusy(false);
    await refreshGozcu().catch(() => {});
  }
}

/**
 * Ask for this one site's host permission, then start (or restart) watching the tab. The
 * request must be made right in the click handler (Chrome wants a user gesture). Chrome's
 * permission dialog may close this popup: the start is therefore also recorded in
 * storage.session, and the service worker starts the watch itself when the permission arrives.
 * @param {{origin: string}} site
 * @param {{type: string, tabId: number, windowId?: number}} msg
 */
function requestAndSend(site, msg) {
  const pending = {
    id: `${Date.now().toString(36)}-${msg.tabId}`, type: msg.type, tabId: msg.tabId, windowId: msg.windowId,
    origin: site.origin, at: Date.now(),
  };
  let asked;
  try {
    chrome.storage.session.set({ [GOZCU_KEYS.pending]: pending }).catch(() => {});
    asked = chrome.permissions.request({ origins: [site.origin] });
  } catch (err) {
    setGozcuStatus(`İzin istenemedi: ${err?.message || err}`, 'error');
    return;
  }
  setGozcuBusy(true);
  setGozcuStatus('Site izni isteniyor…');
  Promise.resolve(asked)
    .then((granted) => {
      if (!granted) {
        setGozcuBusy(false);
        setGozcuStatus(GOZCU_MESSAGES.permissionDenied, 'error');
        return undefined;
      }
      return sendGozcu({ ...msg, pendingId: pending.id }, 'İlk tarama yapılıyor…');
    })
    .catch((err) => {
      setGozcuBusy(false);
      setGozcuStatus(`İzin istenemedi: ${err?.message || err}`, 'error');
    });
}

function onGozcuToggle() {
  if (gozcuBusy || !activeTab) return;
  const mode = gozcuMode();
  if (mode === 'stop') {
    sendGozcu({ type: 'gozcu-stop', tabId: activeTab.id }, 'Durduruluyor…');
    return;
  }
  const site = gozcuSiteOf(activeTab.url) || siteByTag(activeWatch()?.site || '');
  if (!site) {
    setGozcuStatus(GOZCU_MESSAGES.notSite, 'error');
    return;
  }
  requestAndSend(site, { type: mode === 'restart' ? 'gozcu-restart' : 'gozcu-start', tabId: activeTab.id, windowId: activeTab.windowId });
}

/** Bring a watched tab to the front (e.g. to solve a verification page). */
async function focusTab(w) {
  try {
    await chrome.tabs.update(w.tabId, { active: true });
    if (Number.isInteger(w.windowId)) await chrome.windows.update(w.windowId, { focused: true });
  } catch {
    setGozcuStatus(GOZCU_MESSAGES.tabClosed, 'error');
  }
}

/**
 * @param {string} label
 * @param {() => void} onClick
 */
function actionButton(label, onClick) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'small';
  button.textContent = label;
  button.disabled = gozcuBusy;
  button.addEventListener('click', onClick);
  return button;
}

function renderGozcuTabs() {
  els.gozcuTabs.replaceChildren();
  els.gozcuEmpty.hidden = watches.length > 0;
  const nowMs = Date.now();
  for (const w of watches) {
    const site = siteByTag(w.site);
    const li = document.createElement('li');
    li.dataset.current = String(w.tabId === activeTab?.id);
    const head = document.createElement('div');
    const name = document.createElement('strong');
    name.textContent = site?.label || w.site;
    const state = document.createElement('span');
    state.className = 'gz-state';
    state.dataset.state = w.state;
    state.textContent = stateLabel(w.state);
    head.append(name, ' · ', state);
    const info = document.createElement('div');
    info.className = 'muted';
    const last = w.lastRefresh ? `son yenileme ${shortTime(w.lastRefresh)}` : 'henüz yenilenmedi';
    info.textContent = `${last} · her ${intervalOf(w)} dk · ${w.lastRows || 0} satır · 24 saatte ${hitsTotal(w.hits, nowMs)} yeni ilan`;
    info.title = w.url;
    li.append(head, info);
    const stats = detailStats.get(w.site);
    if (stats && (stats.read || stats.waiting)) {
      const details = document.createElement('div');
      details.className = 'muted';
      details.textContent = `İlan sayfası: son 1 saatte ${stats.read} okundu, ${stats.waiting} sırada`;
      li.append(details);
    }
    if (w.error) {
      const error = document.createElement('div');
      error.className = 'muted gz-error';
      error.textContent = w.error;
      li.append(error);
    }
    const actions = document.createElement('div');
    actions.className = 'gz-actions';
    actions.append(actionButton('Sekmeye git', () => focusTab(w)));
    if (needsRestart(w)) {
      actions.append(actionButton('Yeniden başlat', () => {
        if (site) requestAndSend(site, { type: 'gozcu-restart', tabId: w.tabId, windowId: w.windowId });
      }));
    } else if (keepsAlarm(w)) {
      actions.append(actionButton('Şimdi yenile', () => sendGozcu({ type: 'gozcu-refresh', tabId: w.tabId }, 'Yenileniyor…')));
    }
    actions.append(actionButton('Durdur', () => sendGozcu({ type: 'gozcu-stop', tabId: w.tabId }, 'Durduruluyor…')));
    li.append(actions, intervalEditor(w));
    els.gozcuTabs.append(li);
  }
}

/**
 * "Aralık (dk) [20] [Kaydet]" for one watched tab (5–60 minutes).
 * @param {import('../lib/gozcu-core.js').Watch} w
 */
function intervalEditor(w) {
  const row = document.createElement('div');
  row.className = 'gz-interval';
  const input = document.createElement('input');
  input.type = 'number';
  input.min = String(GOZCU.minIntervalMin);
  input.max = String(GOZCU.maxIntervalMin);
  input.step = '1';
  input.inputMode = 'numeric';
  input.className = 'count';
  input.id = `gzInterval${w.tabId}`;
  input.value = String(intervalOf(w));
  input.disabled = gozcuBusy;
  const label = document.createElement('label');
  label.htmlFor = input.id;
  label.textContent = 'Aralık (dk)';
  const save = actionButton('Kaydet', () => sendGozcu({ type: 'gozcu-interval', tabId: w.tabId, intervalMin: input.value }, 'Kaydediliyor…'));
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') save.click();
  });
  row.append(label, input, save);
  return row;
}

/** @param {import('../lib/gozcu-core.js').GozcuSettings} settings */
function showGozcuSettings(settings) {
  els.gozcuStart.value = settings.activeStart;
  els.gozcuEnd.value = settings.activeEnd;
}

/** "sahibinden 20, arabam 20 dk" from the site list. */
function showGozcuDefaults() {
  const list = GOZCU_SITES.map((s) => `${s.label} ${s.intervalMin || GOZCU.defaultIntervalMin}`).join(', ');
  els.gozcuDefaults.textContent = `Yenileme aralığı her sekmede ayrı (${GOZCU.minIntervalMin}–${GOZCU.maxIntervalMin} dk, sekme satırında değiştir). Varsayılan: ${list} dk.`;
}

async function refreshGozcu() {
  watches = await loadWatches(chrome);
  const stats = new Map();
  const nowMs = Date.now();
  for (const tag of new Set(watches.map((w) => w.site))) {
    const [visits, queue] = await Promise.all([loadVisits(chrome, tag), loadQueue(chrome, tag)]);
    stats.set(tag, { read: pruneVisits(visits, nowMs).length, waiting: mergeQueue(queue, [], { nowMs }).length });
  }
  detailStats = stats;
  renderGozcuTabs();
  renderGozcuButton();
}

// ---------------------------------------------------------------- Gözcü screenshots (1.3.3)

/**
 * The state of the optional <all_urls> permission: granted -> one line; not granted -> the button
 * and its note (to be given on the Gözcü computer only).
 * @param {boolean} granted
 */
function renderShotPermission(granted) {
  els.shotState.textContent = granted
    ? 'Ekran görüntüsü izni: verildi (Gözcü açtığı ilan sayfalarının ekran görüntüsünü alır).'
    : 'Ekran görüntüsü izni: yok (Gözcü yalnız simgesine tıklanmış, öndeki sekmede ekran görüntüsü alabilir).';
  els.shotState.dataset.granted = String(granted);
  els.shotGrant.hidden = granted;
  els.shotNote.hidden = granted;
}

async function refreshShotPermission() {
  let granted = false;
  try {
    granted = Boolean(await chrome.permissions.contains({ origins: [...SCREENSHOT_ORIGINS] }));
  } catch {
    granted = false;
  }
  renderShotPermission(granted);
}

/**
 * Ask for the optional <all_urls> permission. The request must be made right in the click handler
 * (Chrome wants a user gesture); Chrome's dialog may close this popup, the grant stays.
 */
function grantShots() {
  let asked;
  try {
    asked = chrome.permissions.request({ origins: [...SCREENSHOT_ORIGINS] });
  } catch (err) {
    setGozcuStatus(`İzin istenemedi: ${err?.message || err}`, 'error');
    return;
  }
  setGozcuStatus('Ekran görüntüsü izni isteniyor…');
  Promise.resolve(asked)
    .then((granted) => {
      setGozcuStatus(granted ? 'Ekran görüntüsü izni verildi.' : 'Ekran görüntüsü izni verilmedi.', granted ? 'ok' : 'warn');
      return refreshShotPermission();
    })
    .catch((err) => setGozcuStatus(`İzin istenemedi: ${err?.message || err}`, 'error'));
}

// ---------------------------------------------------------------- Uygulama bağlantısı (1.5)

/** The stored link (also without permission), kept for the click handler (no await before Chrome's dialog). */
let storedLink = null;

/**
 * @param {string} text
 * @param {'info'|'ok'|'warn'|'error'} [kind]
 */
function setAppStatus(text, kind = 'info') {
  els.appStatus.textContent = text;
  els.appStatus.dataset.kind = kind;
}

/** The state line, the "where" line and the Gözcü hours fields for the stored link. */
async function refreshAppLink() {
  storedLink = await loadAppLink(chrome);
  const permitted = storedLink ? await hasAppPermission(chrome, storedLink.url) : false;
  appActive = storedLink && permitted ? storedLink : null;
  const { send } = await loadAppStatus(chrome);
  let text;
  let state;
  if (!storedLink) {
    state = 'off';
    text = 'Bağlı değil: gönderimler İndirilenler klasörüne kaydediliyor.';
  } else if (!permitted) {
    state = 'nopermission';
    text = `Adres kayıtlı (${storedLink.url}) ama Chrome izni yok: "Bağlantıyı test et" ile izin ver. O zamana kadar İndirilenler klasörü kullanılıyor.`;
  } else {
    state = 'on';
    text = `Bağlı: ${storedLink.url}. Yakalamalar uygulamaya gönderiliyor.`;
    if (send && send.at) text += ` Son gönderim ${shortTime(send.at)}: ${send.ok ? 'tamam' : `olmadı (${send.message}); İndirilenler'e kaydedildi`}.`;
  }
  els.appState.textContent = text;
  els.appState.dataset.state = state;
  if (storedLink && !els.appUrl.value) els.appUrl.value = storedLink.url;
  els.appToken.placeholder = storedLink ? 'kayıtlı (değiştirmek için yeni kodu yapıştır)' : 'uygulamanın gösterdiği kod';
  els.appClear.disabled = !storedLink;
  for (const el of [els.gozcuStart, els.gozcuEnd, els.gozcuSave]) el.disabled = Boolean(appActive);
  els.gozcuHoursNote.hidden = !appActive;
  if (storedLink && !permitted) els.appSection.open = true;
  showWhere(subfolderShown);
}

/**
 * "Bağlantıyı test et": store the address and code, ask for the host permission of exactly that
 * origin (right in the click handler: Chrome wants a user gesture; its dialog may close this popup,
 * so the link is stored first), then ping the app and take its active hours for the Gözcü.
 */
function testAppLink() {
  const url = normalizeAppUrl(els.appUrl.value);
  if (!url) {
    setAppStatus('Uygulama adresi geçersiz. Örnek: http://127.0.0.1:8765 ya da http://192.168.1.20:8765', 'error');
    return;
  }
  const typed = els.appToken.value.trim();
  const token = typed ? normalizeToken(typed) : (storedLink && storedLink.url === url ? storedLink.token : null);
  if (!token) {
    setAppStatus(typed
      ? 'Eşleşme kodu geçersiz: uygulamanın gösterdiği kodu (en az 24 karakter) olduğu gibi yapıştır.'
      : 'Eşleşme kodunu yapıştır (uygulamanın kurulum sihirbazında / Ayarlar sayfasında yazar).', 'error');
    return;
  }
  let asked;
  try {
    const saving = saveAppLink(chrome, { url, token });
    asked = Promise.all([chrome.permissions.request({ origins: [originPattern(url)] }), saving]);
  } catch (err) {
    setAppStatus(`İzin istenemedi: ${err?.message || err}`, 'error');
    return;
  }
  els.appTest.disabled = true;
  setAppStatus('Chrome izni isteniyor…');
  asked
    .then(async ([granted]) => {
      if (!granted) {
        setAppStatus('Chrome izni verilmedi: bağlantı kullanılmıyor, gönderimler İndirilenler klasörüne kaydediliyor.', 'warn');
        return;
      }
      setAppStatus('Uygulamaya bağlanılıyor…');
      const ping = await pingApp({ url, token });
      await saveAppStatus(chrome, { ping: { ok: ping.ok, at: istanbulIso(new Date()), message: ping.message } });
      setAppStatus(ping.message, ping.ok ? 'ok' : 'error');
      if (ping.ok) els.appToken.value = '';
      if (ping.ok && ping.hours) {
        const current = await loadGozcuSettings(chrome);
        if (current.activeStart !== ping.hours.activeStart || current.activeEnd !== ping.hours.activeEnd) {
          await chrome.runtime.sendMessage({ type: 'gozcu-settings', settings: ping.hours }).catch(() => {});
          showGozcuSettings(ping.hours);
        }
      }
    })
    .catch((err) => setAppStatus(`Bağlantı denenemedi: ${err?.message || err}`, 'error'))
    .finally(() => {
      els.appTest.disabled = false;
      refreshAppLink().catch(() => {});
    });
}

async function removeAppLink() {
  await clearAppLink(chrome);
  els.appUrl.value = '';
  els.appToken.value = '';
  setAppStatus('Bağlantı kaldırıldı: gönderimler İndirilenler klasörüne kaydedilecek.', 'ok');
  await refreshAppLink();
}

function saveGozcuSettings() {
  const activeStart = els.gozcuStart.value.trim();
  const activeEnd = els.gozcuEnd.value.trim();
  if (parseClock(activeStart) === null || parseClock(activeEnd) === null) {
    setGozcuStatus(GOZCU_MESSAGES.badSettings, 'error');
    return;
  }
  sendGozcu({ type: 'gozcu-settings', settings: { activeStart, activeEnd } }, 'Kaydediliyor…');
}

/**
 * Follow a capture started earlier (e.g. before this popup was reopened).
 * @param {Object<string, chrome.storage.StorageChange>} changes
 * @param {string} area
 */
function onStorageChanged(changes, area) {
  if (area === 'local' && changes.history) {
    renderHistory(Array.isArray(changes.history.newValue) ? changes.history.newValue : []);
  }
  const detailKeys = Object.keys(changes).some((k) => k.startsWith('gozcuQueue_') || k.startsWith('gozcuVisits_'));
  if (area === 'local' && (changes[GOZCU_KEYS.tabs] || detailKeys)) {
    refreshGozcu().catch(() => {});
  }
  if (area === 'local' && changes[GOZCU_KEYS.settings]?.newValue && !gozcuBusy) {
    loadGozcuSettings(chrome).then(showGozcuSettings).catch(() => {});
  }
  if (area === 'local' && (changes[APP_LINK.storageKey] || changes[APP_LINK.statusKey])) {
    refreshAppLink().catch(() => {});
  }
  if (area === 'session' && changes.run?.newValue) {
    const run = changes.run.newValue;
    if (run.running) {
      setBusy(true);
      setStatus(run.text);
    } else if (busy) {
      setStatus(run.text, runKind(run));
      setBusy(false);
    }
  }
}

async function init() {
  const [settings, history, run, gozcuSettings] = await Promise.all([
    loadSettings(chrome),
    loadHistory(chrome),
    loadRunState(chrome).catch(() => null),
    loadGozcuSettings(chrome).catch(() => null),
  ]);
  if (gozcuSettings) showGozcuSettings(gozcuSettings);
  showGozcuDefaults();
  els.fullPage.checked = settings.fullPage;
  els.pdfs.checked = settings.pdfs;
  els.photos.checked = settings.photos !== false;
  els.photoCount.value = String(photoCountOf(settings.photoCount));
  els.subfolder.value = settings.subfolder;
  showWhere(settings.subfolder);
  renderHistory(history);

  [activeTab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const reason = restrictedReason(activeTab?.url);
  if (!activeTab) {
    blocked = true;
    setStatus(MESSAGES.noTab, 'error');
  } else if (reason) {
    blocked = true;
    setStatus(MESSAGES[reason], 'error');
  }
  await restoreDraft();

  const recent = run && Date.now() - run.at < STALE_RUN_MS;
  if (recent && run.running) {
    setBusy(true);
    setStatus(run.text);
  } else {
    setBusy(false);
    // A capture that failed after its popup was closed would otherwise only show a "!" badge.
    if (recent && !run.ok && !blocked && run.tabId === activeTab?.id) {
      setStatus(`Son gönderim olmadı: ${run.text}`, 'error');
    }
  }
  await refreshGozcu().catch(() => {});
  await refreshShotPermission();
  await refreshAppLink().catch(() => {});
  const current = activeWatch();
  if (current?.error) setGozcuStatus(`${stateLabel(current.state)}: ${current.error}`, current.state === 'hata' ? 'error' : 'warn');
  chrome.storage.onChanged.addListener(onStorageChanged);
  chrome.permissions?.onAdded?.addListener(() => {
    refreshShotPermission().catch(() => {});
    refreshAppLink().catch(() => {});
  });
  chrome.permissions?.onRemoved?.addListener(() => {
    refreshShotPermission().catch(() => {});
    refreshAppLink().catch(() => {});
  });
}

els.send.addEventListener('click', send);
els.note.addEventListener('input', saveDraft);
els.note.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) send();
});
els.fullPage.addEventListener('change', () => saveSettings(chrome, { fullPage: els.fullPage.checked }));
els.pdfs.addEventListener('change', () => saveSettings(chrome, { pdfs: els.pdfs.checked }));
els.photos.addEventListener('change', () => saveSettings(chrome, { photos: els.photos.checked }));
els.photoCount.addEventListener('change', () => {
  savePhotoCount().catch(() => {});
});
els.saveFolder.addEventListener('click', saveFolder);
els.subfolder.addEventListener('keydown', (e) => {
  if (e.key === 'Enter') saveFolder();
});
els.gozcuToggle.addEventListener('click', onGozcuToggle);
els.gozcuSave.addEventListener('click', saveGozcuSettings);
els.shotGrant.addEventListener('click', grantShots);
els.appTest.addEventListener('click', testAppLink);
els.appClear.addEventListener('click', () => {
  removeAppLink().catch((err) => setAppStatus(`Kaldırılamadı: ${err?.message || err}`, 'error'));
});
for (const input of [els.appUrl, els.appToken]) {
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') testAppLink();
  });
}
for (const input of [els.gozcuStart, els.gozcuEnd]) {
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') saveGozcuSettings();
  });
}

init().catch((err) => setStatus(`Açılış hatası: ${err?.message || err}`, 'error'));
