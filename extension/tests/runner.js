/**
 * Browser test runner for the extension (node is not needed). Start it with
 * tools/run_browser_tests.py: it serves the extension folder on 127.0.0.1 and runs headless
 * Chrome with every other host blocked. Results are shown in the page and POSTed to /results.
 * Marketplace URLs below are plain strings for the URL parsers; nothing fetches them.
 */
import {
  activeAppLink, clearAppLink, fetchAppRequests, fetchAppWhitelist, loadAppLink, loadAppStatus, loadAppWhitelist, normalizeAppUrl,
  normalizeToken, originPattern, pingApp, pingHours, pingWhitelistRev, postCapture, saveAppLink, syncAppWhitelist,
} from '../lib/app-link.js';
import { CaptureError, normalizeOptions, runCapture } from '../lib/capture.js';
import { buildPageText, damageOptions, extractOptions, isPdfCandidate, metaDataUrl, planReportLinks } from '../lib/compose.js';
import {
  APP_LINK, DEFAULT_SUBFOLDER, GOZCU, GOZCU_SITES, LIMITS, LIST_COLUMNS_LINE, LIST_MARKER, PHONE_PLACEHOLDER, SCREENSHOT_ORIGINS,
  WALL_MESSAGES, WALL_PATTERNS,
} from '../lib/constants.js';
import { downloadErrorText, looksLikePdf, nameByMime, saveFile } from '../lib/downloads.js';
import {
  base64ToBytes, bytesToBase64, bytesToBase64Chunked, fitTextDataUrl, textDataUrl, truncateUtf8,
} from '../lib/encode.js';
import { createGozcu, GOZCU_SCAN_JOB } from '../lib/gozcu.js';
import {
  GOZCU_MESSAGES, alarmName, buildStatus, classifyWall, gozcuHeader, gozcuSiteOf, hitsTotal, inActiveHours, intervalOf, keepsAlarm,
  mergeSeen, needsRestart, newRows, newWatch, normalizeGozcuSettings, normalizeInterval, parseClock, planThumbs, pruneHits,
  seenToken, siteInterval, staggerPlan, tabIdFromAlarm, updateDecision, urlSignals,
} from '../lib/gozcu-core.js';
import {
  DETAIL_HEADER, MAX_ROW_KM, REQUEST_HEADER, SHOT_FILES, detailBudget, detailCheck, foldWords, freshRequests, isFirstRequest, matchModel,
  mergeQueue, morePagesPossible, normalizeWhitelist, pageUrl, pageVerdict, parseRequests, pruneHandled, pruneVisits, queueItems, queueOrder, requestBudget,
  reportSectionOptions, requestItem, requestResult, rowKm, rowText, sameListing, sectionOptions, seenIds, tabListOptions,
} from '../lib/gozcu-plan.js';
import { MODEL_WHITELIST } from '../lib/models-whitelist.js';
import {
  decidePageKind, describesOneItem, formatRow, gozcuListOptions, listOptions, needsRowScan, urlShape,
} from '../lib/list-rows.js';
import { createLock } from '../lib/lock.js';
import {
  basename, captureStamp, istanbulIso, listingIdFromUrl, makeCaptureId, normalizeSubfolder, pickPageUrl,
  sanitizeSegment, siteTag,
} from '../lib/naming.js';
import { readDamage } from '../lib/page-damage.js';
import { extractListRows } from '../lib/page-list.js';
import { extractPhotos } from '../lib/page-photos.js';
import { extractPage, focusSection, pageScroll } from '../lib/page-scripts.js';
import { openSections } from '../lib/page-sections.js';
import { detectWall } from '../lib/page-wall.js';
import {
  looksLikeImage, photoCountOf, photoExtFromMime, photoExtFromUrl, photoKey, photoOptions, planPhotos,
} from '../lib/photos.js';
import { MESSAGES, messageForScriptError, restrictedReason } from '../lib/restricted.js';
import { scrubDeep, scrubPhones } from '../lib/scrub.js';
import { fitJpegDataUrl, isBlankShot } from '../lib/screenshots.js';
import {
  loadGozcuSettings, loadHandledRequests, loadQueue, loadRequestResults, loadRequestRuns, loadSeen, loadVisits, loadWatches,
} from '../lib/storage.js';
import { dataUrlBlob } from '../lib/sink.js';
import { doneMessage, startWorker } from '../lib/worker.js';
import { APP_LINK_OK, APP_ORIGIN, APP_TOKEN, createFakeApp } from './fake-app.js';
import { createFakeChrome, createFakePort, makeBlankJpeg, makeHugeJpeg, makeJpeg } from './fake-chrome.js';

const frame = /** @type {HTMLIFrameElement} */ (document.getElementById('frame'));
const tests = [];

const FIXED_DATE = new Date(Date.UTC(2026, 10, 29, 18, 30, 5)); // 21:30:05 in Istanbul
const SAHIBINDEN_URL = 'https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-flame-x-pack-1310352887/detay';
const ARABAM_URL = 'https://www.arabam.com/ilan/galeriden-satilik-renault-megane-1-3-tce-touch/temiz-megane-edc/45794833';
const RENEW_URL = 'https://renewturkiye.com/ilan/renault-megane-sedan-1.3-tce-joy-365345';
const SAHIBINDEN_LIST_URL = 'https://www.sahibinden.com/otomobil-toyota-corolla?date=15days&pagingOffset=0';
const ARABAM_LIST_URL = 'https://www.arabam.com/ikinci-el/otomobil/renault-megane?take=50&date=15';
/** The gallery fixture's canonical link is SAHIBINDEN_URL; the tab shows it with a query. */
const GALLERY_URL = `${SAHIBINDEN_URL}?ref=vitrin`;
const META_KEYS = [
  'schema', 'capture_id', 'url', 'site', 'listing_id', 'title', 'captured_at', 'note', 'files', 'report_links',
  'json_ld', 'og', 'errors', 'extension_version',
];

/** @param {string} name @param {() => (void|Promise<void>)} fn */
function test(name, fn) {
  tests.push({ name, fn });
}

function assert(condition, message = 'assertion failed') {
  if (!condition) throw new Error(message);
}

function eq(actual, expected, message = 'values differ') {
  const a = JSON.stringify(actual);
  const e = JSON.stringify(expected);
  if (a !== e) throw new Error(`${message}\n  actual:   ${a}\n  expected: ${e}`);
}

async function rejects(promise, check) {
  try {
    await promise;
  } catch (err) {
    check(err);
    return;
  }
  throw new Error('expected a rejection');
}

async function waitFor(predicate, timeoutMs = 30000) {
  const until = Date.now() + timeoutMs;
  while (Date.now() < until) {
    if (await predicate()) return;
    await new Promise((r) => setTimeout(r, 25));
  }
  throw new Error('waitFor timed out');
}

function loadFixture(name) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`fixture timeout: ${name}`)), 10000);
    frame.onload = () => {
      clearTimeout(timer);
      resolve(frame);
    };
    frame.src = `fixtures/${name}?t=${Date.now()}`;
  });
}

function decodeDataUrl(url) {
  return new TextDecoder('utf-8').decode(base64ToBytes(url.slice(url.indexOf(',') + 1)));
}

async function extractFixture(name) {
  return runOnFixture(name, extractPage, [extractOptions()]);
}

/** Run an injected page function on a fixture through the fake executeScript (source serialised). */
async function runOnFixture(name, func, args) {
  await loadFixture(name);
  const { api } = createFakeChrome({ frame, tabUrl: 'http://127.0.0.1/' });
  const [{ result }] = await api.scripting.executeScript({ target: { tabId: 7 }, func, args });
  return result;
}

/** Fixture image URL as the page resolves it. */
const galleryUrl = (name) => `${location.origin}/tests/fixtures/files/gallery/${name}`;

/** Row lines of the LİSTE SATIRLARI section. */
const listLines = (text) => {
  const lines = text.split('\n');
  return lines.slice(lines.indexOf(LIST_MARKER) + 1).filter((l) => l.startsWith('http'));
};

/** A row without its url/key, for comparisons. */
const rowFields = ({ url, key, ...rest }) => rest;

async function captureFixture({ fixture, url, options, fake = {}, limits, scrollTo = 0, prepare = null }) {
  await loadFixture(fixture);
  if (prepare) await prepare(frame.contentDocument);
  if (scrollTo) frame.contentWindow.scrollTo(0, scrollTo);
  const f = createFakeChrome({ frame, tabUrl: url, hrefOverride: url, ...fake });
  const progress = [];
  const result = await runCapture(
    { tabId: 7, windowId: 3, options },
    { api: f.api, now: () => FIXED_DATE, onProgress: (p) => progress.push(p.text), limits },
  );
  return { ...f, result, progress };
}

const fileNames = (state) => state.downloads.map((d) => basename(d.filename));

// ---------------------------------------------------------------- phone scrubbing

test('scrub: removes Turkish phone numbers in common formats', () => {
  const phones = [
    '0532 123 45 67', '+90 532 123 4567', '0(532) 123-45-67', '5321234567', '05321234567',
    '(0532) 123 45 67', '0532-123-4567', '532 123 45 67', '+905321234567', '0090 532 123 45 67',
    '+90 (532) 123 45 67', '+90 (0532) 123 45 67', '0 532 123 45 67', '0532.123.45.67',
    '(0332) 321 54 76', '0332 321 5476', '0850 123 45 67', '90 532 123 45 67', 'wa.me/905321234567',
  ];
  for (const p of phones) {
    const out = scrubPhones(`Ara: ${p} lütfen`);
    assert(out.includes(PHONE_PLACEHOLDER), `not scrubbed: ${p} -> ${out}`);
    assert(!/\d/.test(out), `digits left: ${p} -> ${out}`);
  }
});

test('scrub: keeps prices, km, years, dates and listing numbers', () => {
  const keep = [
    '1.150.000 TL', '950.000 TL', '1.300.000', '85.000 km', '92.400 km', '2019', 'Model 2019-2020',
    'İlan No 1310352887', '1310352887', '1053212345', 'arabam 45794833', 'Tramer 12.500 TL', '3.250 TL',
    '05.11.2026', '25.11.2026 05:32', 'Motor 1.598 cc', '500.000 km', '532000 TL', '1 150 000 TL',
    'TR33 0006 1005 1978 6457 8413 26', '365345', '75958', 'Kasko 1.251.000 - 1.538.000 TL',
    'İlan no: 1234567890', 'İlan no: 1234567890 · 85.000 km · 2019',
  ];
  for (const k of keep) eq(scrubPhones(k), k, `changed: ${k}`);
  const mixed = 'Fiyat 1.150.000 TL, 85.000 km, 2019 model, ilan no 1310352887, tel 0532 123 45 67.';
  eq(scrubPhones(mixed), `Fiyat 1.150.000 TL, 85.000 km, 2019 model, ilan no 1310352887, tel ${PHONE_PLACEHOLDER}.`);
  eq(scrubPhones(''), '');
  eq(scrubPhones(null), '');
});

test('scrub: JSON-LD contact keys are dropped and strings scrubbed', () => {
  const out = scrubDeep({
    name: 'X',
    telephone: '+90 532 111 22 33',
    seller: { email: 'a@b.c', faxNumber: '1', description: 'Ara 0532 111 22 33' },
    list: ['0532 111 22 33', 5, null],
  });
  eq(out, { name: 'X', seller: { description: `Ara ${PHONE_PLACEHOLDER}` }, list: [PHONE_PLACEHOLDER, 5, null] });
});

// ---------------------------------------------------------------- naming

test('naming: site tags and listing ids from URL strings', () => {
  const cases = [
    [SAHIBINDEN_URL, 'sahibinden', '1310352887'],
    ['https://www.sahibinden.com/ilan/1310352887', 'sahibinden', '1310352887'],
    ['https://m.sahibinden.com/ilan/vasita-otomobil-x-1310352887/detay?ref=a#foto', 'sahibinden', '1310352887'],
    ['https://www.sahibinden.com/toyota-corolla?a5_min=2019', 'sahibinden', null],
    [ARABAM_URL, 'arabam', '45794833'],
    [`${ARABAM_URL}?utm_source=x`, 'arabam', '45794833'],
    ['https://www.arabam.com/ikinci-el/otomobil/toyota-corolla', 'arabam', null],
    [RENEW_URL, 'renew', '365345'],
    ['https://www.otokocikinciel.com/ilan/vasita-sedan-toyota-corolla-toyota-corolla-18-hybrid-dream-e-cvt-75958', 'otokoc', '75958'],
    ['https://www.toyota.com.tr/ikinci-el/arac-detay.corolla-1-8-hybrid-dream-3f2a1b9c-12ab-4cde-9f00-123456789abc', 'toyota', '3f2a1b9c-12ab-4cde-9f00-123456789abc'],
    ['https://www.letgo.com/item/toyota-corolla-hybrid-iid-1234567890', 'letgo', '1234567890'],
    ['https://www.vavacars.com.tr/arac/toyota-corolla/98765', 'vavacars', '98765'],
    ['https://ornek-galeri.com/araba-al/toyota/corolla/06841974', 'ornek-galeri', '06841974'],
    ['https://www.ornekoto.com.tr/ikinci-el-araclar/fiat/egea', 'ornekoto', null],
    ['https://ikinciel.example.co.uk/a/2019', 'example', null],
    ['http://127.0.0.1:8765/x', 'yerel', null],
    ['not a url', 'site', null],
  ];
  for (const [url, site, id] of cases) {
    eq(siteTag(url), site, `site of ${url}`);
    eq(listingIdFromUrl(url), id, `id of ${url}`);
  }
});

test('naming: Istanbul timestamps and capture ids', () => {
  eq(istanbulIso(FIXED_DATE), '2026-11-29T21:30:05+03:00');
  eq(captureStamp(FIXED_DATE), '20261129-213005');
  eq(istanbulIso(new Date(Date.UTC(2026, 10, 29, 22, 30, 0))), '2026-11-30T01:30:00+03:00');
  eq(makeCaptureId({ date: FIXED_DATE, site: 'sahibinden', listingId: '1310352887' }), '20261129-213005_sahibinden_1310352887');
  eq(makeCaptureId({ date: FIXED_DATE, site: 'renew' }), '20261129-213005_renew');
  const long = makeCaptureId({ date: FIXED_DATE, site: 'x', listingId: '9'.repeat(200) });
  eq(long.length, 80);
  assert(/^\d{8}-\d{6}_x_9+$/.test(long), long);
});

test('naming: Windows-safe segments and subfolder setting', () => {
  eq(sanitizeSegment('a<b>c:d"e/f\\g|h?i*j\u0001k. '), 'abcdefghijk');
  eq(sanitizeSegment('ilan. . '), 'ilan');
  eq(sanitizeSegment('CON'), 'CON_');
  eq(sanitizeSegment('...gizli'), 'gizli');
  // Names chrome.downloads refuses: "~", format characters, device names with an extension, shell files.
  eq(sanitizeSegment('Kelepir~gelen​﻿'), 'Kelepirgelen');
  eq(sanitizeSegment('con.txt'), 'con_.txt');
  eq(sanitizeSegment('clock$'), 'clock$_');
  eq(sanitizeSegment('desktop.ini'), 'desktop_.ini');
  eq(sanitizeSegment('kisayol.lnk'), 'kisayol.lnk_');
  eq(normalizeSubfolder('%USERPROFILE%\\Downloads\\Kelepir\\gelen\\'), 'Kelepir/gelen');
  eq(normalizeSubfolder('%USERPROFILE%\\Masaustu'), null);
  eq(normalizeSubfolder(''), DEFAULT_SUBFOLDER);
  eq(normalizeSubfolder('  '), DEFAULT_SUBFOLDER);
  eq(normalizeSubfolder('Kelepir\\gelen'), 'Kelepir/gelen');
  eq(normalizeSubfolder('/Kelepir/gelen/'), 'Kelepir/gelen');
  eq(normalizeSubfolder('Downloads/Kelepir/gelen'), 'Kelepir/gelen');
  eq(normalizeSubfolder('C:\\Users\\test\\Downloads\\Kelepir\\gelen'), 'Kelepir/gelen');
  eq(normalizeSubfolder('C:\\Kelepir'), null);
  eq(normalizeSubfolder('../../Windows'), 'Windows');
  eq(normalizeSubfolder('Kelepir/gel:en?'), 'Kelepir/gelen');
  eq(normalizeSubfolder('a/b/c/d/e/f/g'), 'a/b/c/d/e');
  eq(basename('C:\\Users\\test\\Downloads\\Kelepir\\gelen\\x\\ekran-01 (1).jpg'), 'ekran-01 (1).jpg');
});

test('naming: options from the popup are validated', () => {
  eq(normalizeOptions(undefined), {
    fullPage: true, pdfs: true, photos: true, photoCount: 8, note: '', subfolder: DEFAULT_SUBFOLDER,
  });
  eq(normalizeOptions({ fullPage: false, pdfs: false, photos: false, photoCount: '99', note: 7, subfolder: 'C:\\x' }), {
    fullPage: false, pdfs: false, photos: false, photoCount: 15, note: '', subfolder: DEFAULT_SUBFOLDER,
  });
  eq(normalizeOptions({ photoCount: 0 }).photoCount, 0);
  eq([photoCountOf(undefined), photoCountOf(''), photoCountOf('5'), photoCountOf(-3), photoCountOf(2.6), photoCountOf('x'), photoCountOf(true)],
    [8, 8, 5, 0, 3, 8, 8]);
});

test('naming: meta.url is the canonical listing link (same site, same listing id), else location.href', () => {
  const canonical = SAHIBINDEN_URL;
  eq(pickPageUrl({ href: `${SAHIBINDEN_URL}?ref=vitrin#foto-2`, canonical }), canonical);
  eq(pickPageUrl({ href: 'https://m.sahibinden.com/ilan/1310352887', canonical: null, og: { 'og:url': canonical } }), canonical);
  // Another site, another listing, the home page or a category page: ignored.
  eq(pickPageUrl({ href: `${SAHIBINDEN_URL}?a=1`, canonical: 'https://evil.example/ilan/x-1310352887/detay' }), `${SAHIBINDEN_URL}?a=1`);
  eq(pickPageUrl({ href: SAHIBINDEN_URL, canonical: 'https://www.sahibinden.com/ilan/vasita-otomobil-x-1199999999/detay' }), SAHIBINDEN_URL);
  eq(pickPageUrl({ href: SAHIBINDEN_URL, canonical: 'https://www.sahibinden.com/' }), SAHIBINDEN_URL);
  eq(pickPageUrl({ href: SAHIBINDEN_URL, canonical: 'https://www.sahibinden.com/otomobil-toyota-corolla' }), SAHIBINDEN_URL);
  // A relative canonical is resolved; the first usable candidate wins; #hash is dropped.
  eq(pickPageUrl({ href: `${RENEW_URL}?utm_source=x`, canonical: '/ilan/renault-megane-sedan-1.3-tce-joy-365345' }), RENEW_URL);
  eq(pickPageUrl({ href: ARABAM_URL, canonical: 'javascript:void(0)', og: { 'og:url': `${ARABAM_URL}#foto` } }), ARABAM_URL);
  eq(pickPageUrl({ href: 'https://www.vavacars.com.tr/arac/x', canonical: 'https://www.vavacars.com.tr/arac/x-98765' }),
    'https://www.vavacars.com.tr/arac/x-98765');
  eq(pickPageUrl({ href: 'not a url', canonical }), 'not a url');
});

// ---------------------------------------------------------------- encoding

test('encode: UTF-8 text survives the data URL round trip', () => {
  const text = 'Şişli Çağlayan ĞÜÖİı ğüşöç — 1.150.000 TL 🚗\nikinci satır\n';
  const url = textDataUrl(text);
  assert(url.startsWith('data:text/plain;charset=utf-8;base64,'));
  eq(decodeDataUrl(url), text);
});

test('encode: chunked base64 matches btoa for 1 MB of random bytes', () => {
  const bytes = new Uint8Array(1024 * 1024 + 7);
  for (let i = 0; i < bytes.length; i += 65536) crypto.getRandomValues(bytes.subarray(i, i + 65536));
  const chunked = bytesToBase64Chunked(bytes);
  let bin = '';
  for (let i = 0; i < bytes.length; i += 1) bin += String.fromCharCode(bytes[i]);
  assert(chunked === btoa(bin), 'chunked base64 differs from btoa');
  assert(bytesToBase64(bytes) === chunked, 'bytesToBase64 differs');
  const back = base64ToBytes(chunked);
  eq(back.length, bytes.length);
  assert(back.every((b, i) => b === bytes[i]), 'round trip differs');
});

test('encode: truncation never splits a character and respects the limit', () => {
  eq(truncateUtf8('ağaç', 3), 'ağ');
  eq(truncateUtf8('ağaç', 2), 'a');
  eq(truncateUtf8('ağaç', 99), 'ağaç');
  const big = fitTextDataUrl('ş'.repeat(1_000_000), 'text/plain', LIMITS.maxDataUrlChars, '\n[kısaltıldı]\n');
  assert(big.truncated, 'not truncated');
  assert(big.url.length <= LIMITS.maxDataUrlChars, `too long: ${big.url.length}`);
  assert(decodeDataUrl(big.url).endsWith('\n[kısaltıldı]\n'), 'marker missing');
  eq(fitTextDataUrl('kısa', 'text/plain', LIMITS.maxDataUrlChars).truncated, false);
});

// ---------------------------------------------------------------- restricted pages

test('restricted: Chrome pages, Web Store, files and PDFs are refused', () => {
  const cases = [
    ['chrome://extensions/', 'restricted'], ['chrome-extension://abc/popup.html', 'restricted'],
    ['edge://settings', 'restricted'], ['about:blank', 'restricted'], ['view-source:https://example.com/', 'restricted'],
    ['devtools://devtools/bundled/x.html', 'restricted'], ['data:text/html,hi', 'restricted'],
    ['https://chromewebstore.google.com/detail/abc', 'restricted'], ['https://chrome.google.com/webstore/detail/abc', 'restricted'],
    ['file:///C:/Users/test/ilan.html', 'file'], ['https://example.com/rapor.PDF', 'pdf'],
    [SAHIBINDEN_URL, null], ['https://renewturkiye.com/ilan/x-1', null], ['', null], [undefined, null],
  ];
  for (const [url, reason] of cases) eq(restrictedReason(url), reason, `reason for ${url}`);
  eq(messageForScriptError('chrome://newtab/'), MESSAGES.restricted);
  eq(messageForScriptError('https://example.com/ilan/1'), MESSAGES.noAccess);
  // Unknown or normal-looking URL: Chrome's error text decides.
  eq(messageForScriptError(undefined, 'Cannot access a chrome:// URL'), MESSAGES.restricted);
  eq(messageForScriptError(undefined, 'The extensions gallery cannot be scripted.'), MESSAGES.restricted);
  eq(messageForScriptError('https://example.com/belge?id=1',
    'Cannot access contents of url "chrome-extension://mhjfbmdgcfjbbpaeojofohoefgiehjai/index.html".'), MESSAGES.pdf);
  eq(messageForScriptError('https://example.com/ilan/1',
    'Cannot access contents of the page. Extension manifest must request permission to access the respective host.'), MESSAGES.noAccess);
});

// ---------------------------------------------------------------- compose

test('compose: which report links are downloaded', () => {
  eq(isPdfCandidate({ url: 'https://x.example/a.pdf', tag: 'a' }), true);
  eq(isPdfCandidate({ url: 'https://img.example.invalid/expertise/72/95/01/x', tag: 'a' }), true);
  eq(isPdfCandidate({ url: 'https://x.example/rapor', tag: 'a' }), false);
  // Only a real PDF signal leads to a download (no request for pages that are not PDFs).
  eq(isPdfCandidate({ url: 'https://x.example/rapor', tag: 'embed' }), false);
  eq(isPdfCandidate({ url: 'https://x.example/rapor', tag: 'object', type: 'application/pdf', pdf: true }), true);
  eq(isPdfCandidate({ url: 'https://img.example.invalid/expertise/talep', tag: 'a' }), false);
  eq(isPdfCandidate({ url: 'https://x.example/rapor', tag: 'iframe' }), false);
  eq(isPdfCandidate({ url: 'https://x.example/r', tag: 'a', pdf: true }), true);
  const five = [1, 2, 3, 4, 5].map((n) => ({ url: `https://x.example/${n}.pdf`, tag: 'a', pdf: true }));
  eq(planReportLinks(five, { pdfs: true, maxPdf: 3 }), {
    download: five.slice(0, 3).map((c) => c.url), links: five.slice(3).map((c) => c.url),
  });
  eq(planReportLinks(five, { pdfs: false, maxPdf: 3 }), { download: [], links: five.map((c) => c.url) });
  eq(planReportLinks(undefined, { pdfs: true, maxPdf: 3 }), { download: [], links: [] });
});

test('compose: sayfa.txt header and sections', () => {
  const page = {
    href: SAHIBINDEN_URL, title: 'Başlık 0532 123 45 67', text: 'Metin\n\n\n\nikinci', textTruncated: true,
    hidden: ['Boyalı\nSol Ön Kapı'], hiddenTruncated: false, damage: ['Tavan: Orijinal'], fields: [['KM', '85.000']],
    links: [], jsonLd: [], og: {}, errors: [],
  };
  const text = buildPageText({
    page, capturedAt: '2026-11-29T21:30:05+03:00', note: 'satır 1\nsatır 2', site: 'sahibinden', listingId: '1310352887',
    reportLinks: ['https://x.example/a.pdf'],
  });
  eq(text.split('\n').slice(0, 10), [
    `URL: ${SAHIBINDEN_URL}`, `Başlık: Başlık ${PHONE_PLACEHOLDER}`, 'Yakalama zamanı: 2026-11-29T21:30:05+03:00',
    'Kullanıcı notu: satır 1 / satır 2', 'Site: sahibinden', 'İlan no: 1310352887', 'Sayfa türü: ilan', '',
    '--- SAYFA METNİ ---', 'Metin',
  ]);
  assert(!text.includes(LIST_MARKER), 'a listing page has no result rows section');
  for (const s of ['Metin\n\nikinci', '[... metin kısaltıldı]', '--- GİZLİ BÖLÜMLER ---\n[1]\nBoyalı\nSol Ön Kapı',
    '--- HASAR ŞEMASI (sayfa kodundan) ---\nTavan: Orijinal', '--- ALANLAR ---\nKM: 85.000',
    '--- RAPOR BAĞLANTILARI ---\nhttps://x.example/a.pdf']) {
    assert(text.includes(s), `missing: ${s}`);
  }
  assert(text.endsWith('\n'));
});

test('compose: meta.json drops a huge JSON-LD to stay under the limit', () => {
  const meta = { schema: 'kelepir-capture/1', json_ld: [{ big: 'x'.repeat(2_000_000) }], og: {}, errors: [] };
  const url = metaDataUrl(meta, LIMITS.maxDataUrlChars);
  assert(url.length <= LIMITS.maxDataUrlChars, `${url.length}`);
  const back = JSON.parse(decodeDataUrl(url));
  eq(back.json_ld, []);
  eq(back.errors, ['json_ld çok büyük, atlandı']);
});

test('manifest: version 1.6.0, five permissions, host access only optional: the two Gözcü sites (U22) and <all_urls> (screenshots; 1.5 the app origin lies inside it)', async () => {
  const manifest = await (await fetch('../manifest.json', { cache: 'no-store' })).json();
  eq(manifest.version, '1.6.0');
  eq(manifest.permissions, ['activeTab', 'scripting', 'downloads', 'storage', 'alarms']);
  const two = ['https://*.sahibinden.com/*', 'https://*.arabam.com/*'];
  eq(manifest.optional_host_permissions, [...two, ...SCREENSHOT_ORIGINS]);
  eq([GOZCU_SITES.map((s) => s.origin), SCREENSHOT_ORIGINS], [two, ['<all_urls>']], 'GOZCU_SITES and the manifest disagree');
  for (const key of ['host_permissions', 'optional_permissions', 'content_scripts', 'externally_connectable', 'web_accessible_resources']) {
    assert(!(key in manifest), `manifest has ${key}`);
  }
  assert(!JSON.stringify({ ...manifest, optional_host_permissions: [] }).includes('<all_urls>'), '<all_urls> outside the optional host permissions');
  for (const p of ['notifications', 'tabs', 'webRequest', 'webNavigation', 'cookies', 'proxy', 'debugger', 'declarativeNetRequest', 'history']) {
    assert(!manifest.permissions.includes(p), `permission ${p}`);
  }
  assert(manifest.description.length <= 132, `description is ${manifest.description.length} characters`);
  eq(manifest.content_security_policy, { extension_pages: "script-src 'self'; object-src 'self'" });
  const popup = await (await fetch('../popup/popup.html', { cache: 'no-store' })).text();
  eq((popup.match(/<script\b[^>]*>/gi) || []), ['<script type="module" src="popup.js">'], 'popup.html scripts');
  assert(!/\son[a-z]+=/i.test(popup), 'inline event handler in popup.html');
});

// ---------------------------------------------------------------- results pages and photos (pure)

test('list: results page ("liste") or listing page ("ilan")', () => {
  const rows = (urls) => urls.map((url) => ({ url }));
  const sahibindenRows = rows([1, 2, 3].map((n) => `https://www.sahibinden.com/ilan/vasita-otomobil-x-131035280${n}/detay`));
  const arabamRows = rows([1, 2].map((n) => `https://www.arabam.com/ilan/galeriden-satilik-x/y/4579480${n}`));
  // sahibinden / arabam: the URL decides; similar listings on a detail page do not make it a list.
  eq(decidePageKind({ href: SAHIBINDEN_LIST_URL, site: 'sahibinden', rows: sahibindenRows, strong: true }), 'liste');
  eq(decidePageKind({ href: SAHIBINDEN_LIST_URL, site: 'sahibinden', rows: sahibindenRows.slice(0, 1), strong: true }), 'liste');
  eq(decidePageKind({ href: SAHIBINDEN_URL, site: 'sahibinden', rows: sahibindenRows, strong: true }), 'ilan');
  eq(decidePageKind({ href: SAHIBINDEN_LIST_URL, site: 'sahibinden', rows: [], strong: false }), 'ilan');
  eq(decidePageKind({ href: SAHIBINDEN_LIST_URL, site: 'sahibinden', rows: sahibindenRows, strong: false }), 'ilan');
  eq(decidePageKind({ href: ARABAM_LIST_URL, site: 'arabam', rows: arabamRows, strong: true }), 'liste');
  eq(decidePageKind({ href: ARABAM_URL, site: 'arabam', rows: arabamRows, strong: true }), 'ilan');
  eq([needsRowScan(SAHIBINDEN_URL, 'sahibinden'), needsRowScan(ARABAM_URL, 'arabam')], [false, false]);
  eq([needsRowScan(SAHIBINDEN_LIST_URL, 'sahibinden'), needsRowScan(RENEW_URL, 'renew')], [true, true]);
  // Other sites: at least 3 rows, and the page must not look like one of its rows.
  const renewRows = rows([1, 2, 3].map((n) => `https://renewturkiye.com/ilan/renault-clio-1-0-tce-joy-36500${n}`));
  eq(decidePageKind({ href: 'https://renewturkiye.com/ikinci-el-araclar?marka=renault', site: 'renew', rows: renewRows }), 'liste');
  eq(decidePageKind({ href: RENEW_URL, site: 'renew', rows: renewRows }), 'ilan');
  eq(decidePageKind({ href: 'https://renewturkiye.com/ikinci-el-araclar', site: 'renew', rows: renewRows.slice(0, 2) }), 'ilan');
  const otherShape = 'https://galeri.example.invalid/arac/12345678';
  eq(decidePageKind({ href: otherShape, site: 'example', rows: renewRows, jsonLd: [] }), 'liste');
  eq(decidePageKind({ href: otherShape, site: 'example', rows: renewRows, jsonLd: [{ '@type': 'Car', name: 'x' }] }), 'ilan');
  eq([urlShape('https://renewturkiye.com/ilan/renault-clio-365345'), urlShape(SAHIBINDEN_URL), urlShape(ARABAM_URL)],
    ['ilan/#', 'ilan/#/*', 'ilan/*/*/#']);
  eq(describesOneItem([{ '@type': 'Car' }, { '@type': 'BreadcrumbList' }]), true);
  eq(describesOneItem([{ '@type': 'ItemList' }, { '@type': 'Car' }]), false);
  eq(describesOneItem([{ '@graph': [{ '@type': 'Product' }, { '@type': 'Product' }] }]), false);
  eq(describesOneItem([{ unparsed: '{' }]), false);
});

test('list: LİSTE SATIRLARI section of sayfa.txt (columns, phones scrubbed, no "|", "-" when missing)', () => {
  const page = {
    href: SAHIBINDEN_LIST_URL, title: 'Toyota Corolla 0532 123 45 67', text: 'liste metni', textTruncated: false,
    hidden: ['Boyalı kaput'], hiddenTruncated: false, damage: ['Tavan: Orijinal'], fields: [['KM', '1']], links: [], jsonLd: [], og: {}, errors: [],
  };
  const rows = [
    {
      url: 'https://www.sahibinden.com/ilan/vasita-otomobil-a-1310352801/detay', key: '1310352801', title: 'ACİL 0532 111 22 33 | temiz',
      price: '1.150.000 TL', year: '2020', km: '85.000 km', color: 'Beyaz', location: 'Konya / Selçuklu', date: '29 Kasım 2026', seller: '',
    },
    {
      url: 'https://www.arabam.com/ilan/x/y/45794801', key: '45794801', title: '  Megane\n 1.3  ', price: '', year: '', km: '', color: '',
      location: '', date: '', seller: 'Galeriden',
    },
  ];
  const text = buildPageText({
    page, capturedAt: '2026-11-29T21:30:05+03:00', note: '', site: 'sahibinden', listingId: null,
    reportLinks: ['https://x.example/a.pdf'], pageUrl: SAHIBINDEN_LIST_URL, pageKind: 'liste', rows,
  });
  const lines = text.split('\n');
  eq(lines.slice(0, 9), [
    `URL: ${SAHIBINDEN_LIST_URL}`, `Başlık: Toyota Corolla ${PHONE_PLACEHOLDER}`, 'Yakalama zamanı: 2026-11-29T21:30:05+03:00',
    'Kullanıcı notu: -', 'Site: sahibinden', 'İlan no: -', 'Sayfa türü: liste', '', '--- SAYFA METNİ ---',
  ]);
  const at = lines.indexOf(LIST_MARKER);
  assert(at > lines.indexOf('--- SAYFA METNİ ---'), 'rows must follow the page text');
  eq(lines.slice(at - 1), [
    '', LIST_MARKER, LIST_COLUMNS_LINE,
    `https://www.sahibinden.com/ilan/vasita-otomobil-a-1310352801/detay | ACİL ${PHONE_PLACEHOLDER} / temiz | 1.150.000 TL | 2020 | 85.000 km | Beyaz | Konya / Selçuklu | 29 Kasım 2026 | -`,
    'https://www.arabam.com/ilan/x/y/45794801 | Megane 1.3 | - | - | - | - | - | - | Galeriden',
    '',
  ]);
  for (const s of ['--- GİZLİ BÖLÜMLER ---', '--- HASAR ŞEMASI', '--- ALANLAR ---', '--- RAPOR BAĞLANTILARI ---']) {
    assert(!text.includes(s), `listing section on a results page: ${s}`);
  }
  eq(formatRow({ url: 'https://x.example/a b|c', title: '0 532 123 45 67' }), `https://x.example/a%20b%7Cc | ${PHONE_PLACEHOLDER} | - | - | - | - | - | - | -`);
  eq(LIST_COLUMNS_LINE.split(' | ').length, 9);
});

test('photos: plan keeps gallery order, de-duplicates by picture, follows og:image and the limit', () => {
  const c = (url, source, order, extra = {}) => ({ url, source, order, width: 0, height: 0, large: false, loaded: false, ...extra });
  const base = 'https://img.example.invalid/photos/35/20/52/';
  const candidates = [
    c(`${base}x16_aaa.jpg?w=1200`, 'og', 0),
    c('https://img.example.invalid/kapak/paylas.png', 'og', 1),
    c(`${base}x16_bbb.jpg`, 'img', 2, { large: true }),
    c(`${base}x16_aaa.jpg`, 'img', 3, { width: 800, height: 600, loaded: true }),
    c(`${base}x5_aaa.jpg`, 'img', 4, { width: 120, height: 90, loaded: true }),
    c(`${base}ddd-300x200.jpg`, 'img', 5, { width: 300, height: 200 }),
    c(`${base}ccc.webp`, 'jsonld', 6),
    c(`${base}x16_bbb.jpg`, 'jsonld', 7),
    c(`${base}ddd.jpg`, 'jsonld', 8, { width: 1200, height: 900 }),
  ];
  eq(planPhotos(candidates, { max: 8 }), [
    { url: `${base}x16_aaa.jpg`, ext: '.jpg' }, // og:image's picture first, as the loaded 800x600 file
    { url: `${base}x16_bbb.jpg`, ext: '.jpg' },
    { url: `${base}ddd.jpg`, ext: '.jpg' }, // JSON-LD's 1200x900 replaces the 300x200 thumbnail, same place
    { url: `${base}ccc.webp`, ext: '.webp' },
    { url: 'https://img.example.invalid/kapak/paylas.png', ext: '.png' }, // og:image not in the gallery: last
  ]);
  eq(planPhotos(candidates, { max: 2 }).length, 2);
  eq(planPhotos(candidates, { max: 0 }), []);
  eq(planPhotos(undefined, { max: 8 }), []);
  const many = Array.from({ length: 20 }, (_, i) => c(`${base}foto-${i}.jpg`, 'img', i));
  eq(planPhotos(many, { max: 99 }).length, LIMITS.maxPhotos);
  eq(planPhotos([c('https://e.invalid/p/resim', 'img', 0)], { max: 1 }), [{ url: 'https://e.invalid/p/resim', ext: '.jpg' }]);

  eq(photoKey('https://i0.example.invalid/photos/1/x5_abc.jpg'), photoKey('https://i1.example.invalid/photos/1/x16_abc.jpg'));
  eq(photoKey('https://e.invalid/a/thumbs/foto-1.png'), photoKey('https://e.invalid/a/big/foto-1.png?w=1200&v=3'));
  eq(photoKey('https://e.invalid/a/foto-1-300x200.jpg'), photoKey('https://e.invalid/a/foto-1.webp'));
  eq(photoKey('https://e.invalid/image?id=5&w=400'), photoKey('https://e.invalid/image?w=1200&id=5'));
  assert(photoKey('https://e.invalid/a/IMG_1234.jpg') !== photoKey('https://e.invalid/a/IMG_1235.jpg'), 'numbered photos merged');
  assert(photoKey('https://e.invalid/image?id=5') !== photoKey('https://e.invalid/image?id=6'), 'query ids merged');
  assert(photoKey('https://e.invalid/a/foto-1.jpg') !== photoKey('https://e.invalid/a/foto-2.jpg'), 'different photos merged');

  eq(['image/jpeg', 'image/png; charset=binary', 'image/webp', 'IMAGE/GIF', 'text/html', ''].map(photoExtFromMime),
    ['.jpg', '.png', '.webp', '.gif', '', '']);
  eq(['https://e.invalid/a.JPEG?x=1', 'https://e.invalid/a.png#b', 'https://e.invalid/a', 'nope'].map(photoExtFromUrl),
    ['.jpg', '.png', '', '']);
  eq([
    looksLikeImage({ mime: 'image/png', name: 'foto-01.png' }), looksLikeImage({ mime: 'image/svg+xml', name: 'x.svg' }),
    looksLikeImage({ mime: 'text/html', name: 'foto-01.jpg' }), looksLikeImage({ mime: '', name: 'foto-01.jpg' }),
    looksLikeImage({ mime: 'application/octet-stream', name: 'foto-01' }),
  ], [true, false, false, true, false]);
});

// ---------------------------------------------------------------- page scripts (run inside the fixture iframe)

test('extractPage: sahibinden-like page', async () => {
  const page = await extractFixture('listing-sahibinden-like.html');
  eq(page.errors, []);
  assert(page.text.includes('Toyota Corolla 1.8 Hybrid Flame X-Pack 2020'), 'visible text missing');
  assert(!page.text.includes('Değişen Parçalar'), 'hidden tab leaked into innerText');
  const hidden = page.hidden.join('\n---\n');
  assert(hidden.includes('Değişen Parçalar') && hidden.includes('Sağ Arka Kapı'), `damage list missing: ${hidden}`);
  assert(hidden.includes('Lokal Boyalı Parçalar\nSol Ön Çamurluk'), 'hidden block lines not separated');
  assert(!hidden.includes('should-not-appear'), 'script text leaked');
  eq(page.hidden.filter((h) => h.includes('Satıcı notu')).length, 1, 'duplicate hidden block kept');
  assert(!page.hidden.some((h) => h.trim() === 'Tramer kaydı 12.500 TL.'), 'hidden copy of visible text kept');
  assert(`${page.text}\n${hidden}`.includes('Lokal boya sağ arka kapıda yapıldı'), 'closed <details> text missing');
  eq(page.jsonLd.length, 2);
  eq(page.jsonLd[0]['@type'], 'Car');
  assert(typeof page.jsonLd[1].unparsed === 'string', 'invalid JSON-LD not kept as text');
  eq(page.og, { 'og:title': 'Toyota Corolla 1.8 Hybrid Flame X-Pack', 'og:type': 'product' });
  const base = new URL('fixtures/', location.href).href;
  eq(page.links.map((l) => l.url), [
    `${base}files/ekspertiz-1310352887.pdf`, `${base}files/notpdf-rapor.pdf`, `${location.origin}/hizmetler/ekspertiz-yaptir`,
    `${base}rapor-sayfasi.html`, 'https://cdn.example.invalid/report/abc',
  ]);
  eq(page.links.map((l) => l.pdf), [true, true, false, false, false]);
  eq(page.damage.length, 13);
  for (const line of ['Motor Kaputu: Orijinal', 'Tavan: Orijinal', 'Sağ Ön Çamurluk: Boyalı', 'Sağ Arka Kapı: Değişmiş',
    'Sol Ön Çamurluk: Lokal boyalı', 'Arka Tampon: Boyalı']) {
    assert(page.damage.includes(line), `damage line missing: ${line}`);
  }
  assert(page.fields.some(([k, v]) => k === 'İlan No' && v === '1310352887'), 'li field missing');
  assert(page.fields.some(([k, v]) => k === 'Kimden' && v === 'Galeriden'), 'dt/dd field missing');
});

test('extractPage: renew-like page keeps hidden text but never script data', async () => {
  const page = await extractFixture('listing-renew-like.html');
  const hidden = page.hidden.join('\n');
  assert(hidden.includes('hasar sorulursa ekspertize'), `hidden modal missing: ${hidden}`);
  assert(!JSON.stringify(page).includes('__remixContext'), 'script content leaked');
  eq(page.links.map((l) => l.url), ['https://cdn.example.invalid/ekspertiz/365345.pdf']);
  eq(page.jsonLd.length, 1);
  eq(page.damage, []);
});

test('pageScroll: app-shell page uses the inner scroller and restores it', async () => {
  await loadFixture('app-shell.html');
  const { api } = createFakeChrome({ frame, tabUrl: 'http://127.0.0.1/' });
  const run = async (cmd) => (await api.scripting.executeScript({ target: { tabId: 7 }, func: pageScroll, args: [cmd] }))[0].result;
  const start = await run({ action: 'measure' });
  eq([start.y, start.viewport], [0, 600]);
  assert(start.height >= 3000, `height ${start.height}`);
  eq((await run({ action: 'scroll', y: 1000 })).y, 1000);
  eq(frame.contentDocument.getElementById('scroller').scrollTop, 1000);
  eq((await run({ action: 'restore', x: 0, y: 0 })).y, 0);
});

test('extractListRows: sahibinden-like results table gives 20 rows with date and il / ilçe', async () => {
  const out = await runOnFixture('results-sahibinden-like.html', extractListRows, [listOptions()]);
  eq([out.errors, out.strong, out.rows.length], [[], true, 20]);
  eq(out.rows.map((r) => r.key), Array.from({ length: 20 }, (_, i) => `13103528${String(i + 1).padStart(2, '0')}`));
  for (const r of out.rows) {
    const u = new URL(r.url);
    assert(u.origin === location.origin && u.pathname.startsWith('/ilan/vasita-otomobil-toyota-corolla-')
      && u.pathname.endsWith(`-${r.key}/detay`), r.url);
    assert(/^[\d.]+ TL$/.test(r.price) && /^20\d\d$/.test(r.year) && /^[\d.]+ km$/.test(r.km)
      && /^\d{2} Kasım 2026$/.test(r.date) && / \/ /.test(r.location) && r.color && !r.seller, JSON.stringify(r));
  }
  eq(rowFields(out.rows[0]), {
    title: '1.8 Hybrid Flame X-Pack - SAHİBİNDEN HATASIZ COROLLA HYBRID', price: '1.150.000 TL', year: '2020', km: '85.000 km',
    color: 'Beyaz', location: 'Konya / Selçuklu', date: '29 Kasım 2026', seller: '',
  });
  eq(out.rows[2].title, '1.5 Dream - ACİL SATILIK 0532 111 22 33 ARAYIN'); // scrubbed when written (formatRow)
  eq(out.rows[4].title, 'Bakımlı Corolla 1.6 Flame otomatik'); // whitespace normalised, model already in the title
  eq([out.rows[5].color, out.rows[6].title], ['Gümüş Gri', '1.8 Hybrid Flame X-Pack - İlk sahibinden hybrid']);
  eq([out.rows[19].date, out.rows[19].location, out.rows[19].km], ['16 Kasım 2026', 'Konya / Selçuklu', '22.100 km']);
  // Header, filter sidebar, footer, ad and promo rows are not results.
  const all = JSON.stringify(out.rows);
  for (const s of ['1399999999', '1388888888', '1377777777', 'ads.example', 'doping', 'kampanya']) assert(!all.includes(s), `not a result: ${s}`);
});

test('extractListRows: arabam-like card list (kimden, crossed-out old price, one-line meta)', async () => {
  const out = await runOnFixture('results-arabam-like.html', extractListRows, [listOptions()]);
  eq([out.errors, out.strong, out.rows.length], [[], true, 12]);
  eq(rowFields(out.rows[0]), {
    title: 'Renault Megane 1.3 TCe Touch EDC', price: '1.095.000 TL', year: '2020', km: '92.400 km', color: 'Beyaz',
    location: 'İstanbul, Kadıköy', date: '29 Kasım 2026', seller: 'Galeriden',
  });
  eq(rowFields(out.rows[1]), {
    title: 'Renault Megane 1.5 dCi Joy', price: '960.000 TL', year: '2019', km: '110.000 km', color: 'Gri',
    location: 'Konya, Selçuklu', date: 'Bugün', seller: 'Sahibinden',
  });
  eq([out.rows[2].price, out.rows[2].seller], ['1.050.000 TL', 'Yetkili Bayiden']);
  eq([out.rows[9].color, out.rows[9].location, out.rows[9].year], ['Gümüş Gri', 'Aksaray, Merkez', '2017']);
  eq(out.rows.map((r) => r.key), Array.from({ length: 12 }, (_, i) => `457948${String(i + 1).padStart(2, '0')}`));
  assert(out.rows.every((r) => r.url.endsWith(`/${r.key}`) && r.price && r.year && r.km && r.date && r.seller), JSON.stringify(out.rows));
  assert(!JSON.stringify(out.rows).includes('Favorilere'), 'button text in a row');
});

test('extractListRows: listing pages have no result rows besides their similar listings', async () => {
  const detail = await runOnFixture('listing-sahibinden-like.html', extractListRows, [listOptions()]);
  eq([detail.errors, detail.rows], [[], []]);
  const gallery = await runOnFixture('listing-gallery.html', extractListRows, [listOptions()]);
  eq(gallery.rows.map((r) => r.key), ['1310352901', '1310352902', '1310352903', '1310352904', '1310352905', '1310352906']);
  eq(decidePageKind({ href: GALLERY_URL, site: 'sahibinden', rows: gallery.rows, strong: gallery.strong }), 'ilan');
  // Served under its own detail-like path (as in the real-browser check) the URL shape also says "ilan".
  const local = `${location.origin}/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-flame-x-pack-1310352887/detay`;
  eq(decidePageKind({ href: local, site: 'yerel', rows: gallery.rows, strong: gallery.strong }), 'ilan');
});

test('extractPhotos: og:image, JSON-LD and gallery; icons, logos, avatar, ad, sprite, pixel, other listings skipped', async () => {
  const out = await runOnFixture('listing-gallery.html', extractPhotos, [photoOptions()]);
  eq(out.errors, []);
  const urls = (source) => out.candidates.filter((c) => c.source === source).map((c) => c.url);
  eq(urls('og'), [galleryUrl('big/foto-01.png?w=1200')]);
  eq(urls('jsonld'), [galleryUrl('big/foto-01.png'), galleryUrl('big/foto-08.png'), galleryUrl('big/foto-09.png')]);
  eq(urls('img'), ['big/foto-01.png', 'big/foto-02.png', 'big/foto-03.png', 'big/foto-04-mimepng.jpg', 'big/foto-05.png',
    'big/foto-06.png', 'big/foto-07.png'].map(galleryUrl));
  const img = out.candidates.filter((c) => c.source === 'img');
  eq([img[0].width, img[0].height, img[0].loaded], [800, 600, true]); // the photo the page shows
  eq([img[1].large, img[1].loaded], [true, false]); // zoom variant of a thumbnail
  eq([img[2].width, img[2].large], [800, true]); // largest srcset variant
  eq([img[6].width, img[6].height, img[6].loaded], [800, 600, false]); // lazy slide (data-src, declared size)
  const all = JSON.stringify(out.candidates);
  for (const s of ['zoom.png', 'ui-kamera', 'badge-360', 'logo-', 'avatar', 'kampanya', 'sprite', 'px.png', 'benzer-', 'thumbs/', 'data:']) {
    assert(!all.includes(s), `not a listing photo: ${s}`);
  }
  eq(planPhotos(out.candidates, { max: 8 }).map((p) => p.url), ['big/foto-01.png', 'big/foto-02.png', 'big/foto-03.png',
    'big/foto-04-mimepng.jpg', 'big/foto-05.png', 'big/foto-06.png', 'big/foto-07.png', 'big/foto-08.png'].map(galleryUrl));
});

// ---------------------------------------------------------------- downloads and images

test('downloads: completion events before download() resolves are not lost', async () => {
  await loadFixture('listing-arabam-like.html');
  const { api } = createFakeChrome({ frame, tabUrl: ARABAM_URL, emitBeforeResolve: true });
  const r = await saveFile(api, { url: textDataUrl('merhaba'), filename: 'Kelepir/gelen/x/sayfa.txt', timeoutMs: 2000 });
  eq([r.ok, r.name, r.bytes, r.mime], [true, 'sayfa.txt', 7, 'text/plain']);
});

test('downloads: an interrupted download reports the Chrome error code', async () => {
  const { api } = createFakeChrome({ frame, tabUrl: ARABAM_URL });
  const r = await saveFile(api, { url: 'https://x.example/fail.pdf', filename: 'k/ekspertiz-1.pdf', timeoutMs: 2000 });
  eq([r.ok, r.error], [false, 'NETWORK_FAILED']);
  eq(looksLikePdf({ mime: 'application/pdf', name: 'a.pdf' }), true);
  eq(looksLikePdf({ mime: 'text/html', name: 'a.pdf' }), false);
  eq(looksLikePdf({ mime: '', name: 'a.pdf' }), true);
  eq(downloadErrorText('TIMEOUT'), 'zaman aşımı (TIMEOUT)');
  eq(downloadErrorText('SERVER_FORBIDDEN'), 'site izin vermedi (SERVER_FORBIDDEN)');
  eq(downloadErrorText('NETWORK_FAILED'), 'bağlantı hatası (NETWORK_FAILED)');
  eq(downloadErrorText('FILE_NO_SPACE'), 'disk dolu (FILE_NO_SPACE)');
  eq(downloadErrorText('Invalid filename'), 'geçersiz dosya adı (Invalid filename)');
  eq(downloadErrorText('NO_DOWNLOAD_ID'), 'NO_DOWNLOAD_ID');
});

test('downloads: a timed-out download is cancelled and waited for, and stays TIMEOUT', async () => {
  const { api, state } = createFakeChrome({ frame, tabUrl: ARABAM_URL });
  const r = await saveFile(api, { url: 'https://x.example/hang.pdf', filename: 'k/ekspertiz-1.pdf', timeoutMs: 100 });
  eq([r.ok, r.error, state.cancelled.length], [false, 'TIMEOUT', 1]);
  assert(state.cancelDoneAt !== null, 'resolved before the cancel finished');
});

test('downloads: a photo is named after the response MIME type; other downloads are left alone', async () => {
  const { api, state } = createFakeChrome({ frame, tabUrl: ARABAM_URL });
  const pick = (item) => (item.url.includes('/foto') ? `k/foto-01${photoExtFromMime(item.mime) || '.jpg'}` : null);
  const stop = nameByMime(api, pick);
  const photo = await saveFile(api, { url: 'https://img.example.invalid/foto-mimewebp', filename: 'k/foto-01.jpg', timeoutMs: 2000 });
  const text = await saveFile(api, { url: textDataUrl('x'), filename: 'k/sayfa.txt', timeoutMs: 2000 });
  // Downloads of the user or of another extension never get a suggestion.
  const calls = [];
  api.downloads.onDeterminingFilename.emit({ id: 90, url: 'https://img.example.invalid/foto-a.png', mime: 'image/png' }, (s) => calls.push(s));
  api.downloads.onDeterminingFilename.emit(
    { id: 91, url: 'https://img.example.invalid/foto-b.png', mime: 'image/png', byExtensionId: 'baska-eklenti' }, (s) => calls.push(s),
  );
  stop();
  const after = await saveFile(api, { url: 'https://img.example.invalid/foto-mimewebp', filename: 'k/foto-02.jpg', timeoutMs: 2000 });
  eq([photo.name, text.name, after.name, calls.length], ['foto-01.webp', 'sayfa.txt', 'foto-02.jpg', 0]);
  eq(state.suggested.map((s) => [s.filename, s.conflictAction]), [['k/foto-01.webp', 'uniquify']]);
  eq(api.downloads.onDeterminingFilename.size, 0, 'listener not removed');
});

test('screenshots: an oversized JPEG is re-encoded below the data URL limit', async () => {
  const huge = makeHugeJpeg();
  assert(huge.length > LIMITS.maxDataUrlChars, `test image too small: ${huge.length}`);
  const small = await fitJpegDataUrl(huge, LIMITS.maxDataUrlChars);
  assert(small.length <= LIMITS.maxDataUrlChars, `still too big: ${small.length}`);
  assert(small.startsWith('data:image/jpeg;base64,'));
  const bitmap = await createImageBitmap(new Blob([base64ToBytes(small.slice(small.indexOf(',') + 1))], { type: 'image/jpeg' }));
  assert(bitmap.width > 0 && bitmap.width <= 2400, `width ${bitmap.width}`);
  bitmap.close();
});

// ---------------------------------------------------------------- full captures

test('capture: sahibinden-like page, full page, PDFs on', async () => {
  const note = 'Satıcı kaput orijinal dedi.\nTel 0532 999 88 77';
  const { state, result, progress } = await captureFixture({
    fixture: 'listing-sahibinden-like.html', url: SAHIBINDEN_URL, options: { fullPage: true, pdfs: true, note }, scrollTo: 300,
  });
  const id = '20261129-213005_sahibinden_1310352887';
  eq([result.captureId, result.folder], [id, `Kelepir/gelen/${id}`]);

  const names = fileNames(state);
  const shots = names.filter((n) => n.startsWith('ekran-'));
  assert(shots.length >= 3 && shots.length <= LIMITS.maxScreenshots, `shots: ${shots.length}`);
  eq(names, ['sayfa.txt', ...shots.map((_, i) => `ekran-${String(i + 1).padStart(2, '0')}.jpg`), 'ekspertiz-1.pdf', 'ekspertiz-2.pdf', 'meta.json']);
  for (const d of state.downloads) {
    assert(d.filename.startsWith(`Kelepir/gelen/${id}/`), d.filename);
    eq([d.saveAs, d.conflictAction], [false, 'uniquify']);
    if (d.url.startsWith('data:')) assert(d.url.length <= LIMITS.maxDataUrlChars, `${d.filename} too big`);
  }
  const metaDownload = state.downloads[state.downloads.length - 1];
  for (const d of state.downloads.slice(0, -1)) {
    const item = state.items.get(d.id);
    assert(item.completedAt !== null && item.completedAt <= metaDownload.at, `${d.filename} unfinished before meta.json`);
  }

  eq(state.captures.length, shots.length);
  eq(state.captures[0].scrollY, 0);
  for (let i = 1; i < state.captures.length; i += 1) {
    assert(state.captures[i].at - state.captures[i - 1].at >= LIMITS.minCaptureGapMs, `capture gap ${i} too short`);
    assert(state.captures[i].scrollY > state.captures[i - 1].scrollY, `capture ${i} did not scroll down`);
  }
  eq(state.captures[0].options, { format: 'jpeg', quality: 80 });
  eq(Math.round(frame.contentWindow.scrollY), 300, 'scroll position not restored');
  eq(state.removed.length, 1, 'the HTML "PDF" should be deleted');

  const text = decodeDataUrl(state.downloads[0].url);
  eq(text.split('\n').slice(0, 8), [
    `URL: ${SAHIBINDEN_URL}`, 'Başlık: Toyota Corolla 1.8 Hybrid Flame X-Pack 2020 - Test İlanı',
    'Yakalama zamanı: 2026-11-29T21:30:05+03:00', `Kullanıcı notu: Satıcı kaput orijinal dedi. / Tel ${PHONE_PLACEHOLDER}`,
    'Site: sahibinden', 'İlan no: 1310352887', 'Sayfa türü: ilan', '',
  ]);
  for (const s of ['--- SAYFA METNİ ---', '--- GİZLİ BÖLÜMLER ---', 'Değişen Parçalar', '--- HASAR ŞEMASI (sayfa kodundan) ---',
    'Motor Kaputu: Orijinal', '--- ALANLAR ---', 'İlan No: 1310352887', '--- RAPOR BAĞLANTILARI ---', '1.150.000 TL',
    '85.000 km', '12.500 TL', 'Sağ Ön Çamurluk', PHONE_PLACEHOLDER]) {
    assert(text.includes(s), `sayfa.txt lacks: ${s}`);
  }
  for (const s of ['123 45 67', '123 4567', '123-45-67', '1234567', '321 54 76', '999 88 77', 'should-not-appear']) {
    assert(!text.includes(s), `sayfa.txt still has: ${s}`);
  }

  const meta = JSON.parse(decodeDataUrl(metaDownload.url));
  eq(Object.keys(meta), META_KEYS);
  eq([meta.schema, meta.capture_id, meta.url, meta.site, meta.listing_id, meta.captured_at],
    ['kelepir-capture/1', id, SAHIBINDEN_URL, 'sahibinden', '1310352887', '2026-11-29T21:30:05+03:00']);
  eq(meta.title, 'Toyota Corolla 1.8 Hybrid Flame X-Pack 2020 - Test İlanı');
  eq(meta.note, `Satıcı kaput orijinal dedi.\nTel ${PHONE_PLACEHOLDER}`);
  eq(meta.files.map((f) => f.kind), ['text', ...shots.map(() => 'screenshot'), 'pdf']);
  const pdf = meta.files[meta.files.length - 1];
  eq(pdf.name, 'ekspertiz-1.pdf');
  assert(pdf.url.endsWith('/tests/fixtures/files/ekspertiz-1310352887.pdf'), pdf.url);
  assert(meta.files.every((f) => f.bytes > 0), 'file sizes missing');
  eq(meta.report_links.length, 4);
  assert(meta.report_links[3].endsWith('/files/notpdf-rapor.pdf'), JSON.stringify(meta.report_links));
  const ld = JSON.stringify(meta.json_ld);
  assert(!ld.includes('telephone') && !ld.includes('111 22 33'), 'JSON-LD phone kept');
  eq(meta.og['og:title'], 'Toyota Corolla 1.8 Hybrid Flame X-Pack');
  eq(meta.errors, ['ekspertiz-2.pdf: PDF değil (text/html), bağlantı olarak eklendi']);
  eq(meta.extension_version, '1.3.3');
  eq(result.files.length, meta.files.length);
  eq(progress[0], 'Sayfa okunuyor…');
  assert(progress.some((p) => p.startsWith('Ekran görüntüsü')) && progress.some((p) => p.startsWith('Kaydediliyor')), JSON.stringify(progress));
});

test('capture: arabam-like page, one visible screenshot, PDFs off', async () => {
  const { state, result } = await captureFixture({
    fixture: 'listing-arabam-like.html', url: ARABAM_URL, options: { fullPage: false, pdfs: false, note: '' },
  });
  eq(result.captureId, '20261129-213005_arabam_45794833');
  eq(state.captures.length, 1);
  // Visible mode must not scroll the page; a known detail URL is not scanned for result rows.
  eq(state.scriptFuncs, ['extractPage', 'extractPhotos', 'readDamage'], '1.6: a page without damage classes is read for its damage diagram');
  eq(fileNames(state), ['sayfa.txt', 'ekran-01.jpg', 'meta.json']);
  const text = decodeDataUrl(state.downloads[0].url);
  assert(text.includes('Kullanıcı notu: -'), 'empty note line');
  assert(text.includes('Motor kaputu orijinal, tavan orijinal'), 'hidden expertiz tab missing');
  assert(text.includes('Vites Tipi: Yarı Otomatik'), 'table field missing');
  assert(!text.includes('765 43 21'), 'phone kept');
  const meta = JSON.parse(decodeDataUrl(state.downloads[2].url));
  eq([meta.site, meta.listing_id, meta.note], ['arabam', '45794833', '']);
  assert(meta.report_links.some((u) => u.includes('ekspertiz-viewer.html?rapor=1')), JSON.stringify(meta.report_links));
  eq(meta.files.map((f) => f.name), ['sayfa.txt', 'ekran-01.jpg']);
  eq(meta.errors, []);
});

test('capture: listing with a gallery saves foto-01..08 (kind photo, type from the MIME), canonical meta.url, meta.json last', async () => {
  const { state, result } = await captureFixture({
    fixture: 'listing-gallery.html', url: GALLERY_URL, options: { fullPage: false, pdfs: true, note: '' },
  });
  const id = '20261129-213005_sahibinden_1310352887';
  eq([result.captureId, result.pageKind, result.pageUrl, result.rows], [id, 'ilan', SAHIBINDEN_URL, 0]);
  eq(state.scriptFuncs, ['extractPage', 'extractPhotos', 'readDamage'], '1.6: a page without damage classes is read for its damage diagram');
  const photos = Array.from({ length: LIMITS.defaultPhotoCount }, (_, i) => `foto-${String(i + 1).padStart(2, '0')}`);
  // Requested names come from the URL (foto-04's URL ends in .jpg) ...
  eq(fileNames(state), ['sayfa.txt', 'ekran-01.jpg', ...photos.map((p, i) => `${p}${i === 3 ? '.jpg' : '.png'}`), 'meta.json']);
  // ... and Chrome's MIME type (image/png) decides the final one.
  eq(state.suggested.map((s) => [s.filename, s.conflictAction]), photos.map((p) => [`Kelepir/gelen/${id}/${p}.png`, 'uniquify']));
  for (const d of state.downloads) {
    assert(d.filename.startsWith(`Kelepir/gelen/${id}/`), d.filename);
    eq([d.saveAs, d.conflictAction], [false, 'uniquify']);
  }
  const photoStarts = state.downloads.filter((d) => basename(d.filename).startsWith('foto-')).map((d) => d.at);
  for (let i = 1; i < photoStarts.length; i += 1) {
    assert(photoStarts[i] - photoStarts[i - 1] >= LIMITS.photoStartGapMs, `photo ${i + 1} started ${photoStarts[i] - photoStarts[i - 1]} ms after the previous`);
  }
  const metaDownload = state.downloads.at(-1);
  for (const d of state.downloads.slice(0, -1)) {
    const item = state.items.get(d.id);
    assert(item.completedAt !== null && item.completedAt <= metaDownload.at, `${d.filename} unfinished before meta.json`);
  }

  const meta = JSON.parse(decodeDataUrl(metaDownload.url));
  eq(Object.keys(meta), META_KEYS);
  eq([meta.url, meta.listing_id, meta.errors, meta.report_links], [SAHIBINDEN_URL, '1310352887', [], []]);
  eq(meta.files.map((f) => f.kind), ['text', 'screenshot', ...photos.map(() => 'photo')]);
  const saved = meta.files.filter((f) => f.kind === 'photo');
  eq(saved.map((f) => f.name), photos.map((p) => `${p}.png`));
  eq(saved.map((f) => f.url), ['big/foto-01.png', 'big/foto-02.png', 'big/foto-03.png', 'big/foto-04-mimepng.jpg',
    'big/foto-05.png', 'big/foto-06.png', 'big/foto-07.png', 'big/foto-08.png'].map(galleryUrl));
  assert(saved.every((f) => f.bytes > 0) && meta.files.filter((f) => f.kind !== 'photo').every((f) => !('url' in f)), JSON.stringify(meta.files));
  assert(!JSON.stringify(meta.json_ld).includes('111 22 33'), 'JSON-LD phone kept');

  const text = decodeDataUrl(state.downloads[0].url);
  eq(text.split('\n').slice(0, 7), [
    `URL: ${SAHIBINDEN_URL}`, 'Başlık: Toyota Corolla 1.8 Hybrid Flame X-Pack 2020 - Galeri Test İlanı',
    'Yakalama zamanı: 2026-11-29T21:30:05+03:00', 'Kullanıcı notu: -', 'Site: sahibinden', 'İlan no: 1310352887', 'Sayfa türü: ilan',
  ]);
  assert(!text.includes(LIST_MARKER) && !text.includes('123 45 67'), 'list section or phone in a listing capture');
});

test('capture: photo count setting, photos off, and a photo answer that is not a picture', async () => {
  const three = await captureFixture({
    fixture: 'listing-gallery.html', url: GALLERY_URL, options: { fullPage: false, pdfs: false, photoCount: 3 },
  });
  eq(three.result.files.filter((f) => f.kind === 'photo').map((f) => f.name), ['foto-01.png', 'foto-02.png', 'foto-03.png']);
  for (const options of [{ photos: false }, { photoCount: 0 }]) {
    const none = await captureFixture({ fixture: 'listing-gallery.html', url: GALLERY_URL, options: { fullPage: false, pdfs: false, ...options } });
    eq(fileNames(none.state), ['sayfa.txt', 'ekran-01.jpg', 'meta.json'], JSON.stringify(options));
    eq(none.state.scriptFuncs, ['extractPage', 'readDamage'], 'photos must not even be looked for');
  }
  const html = await captureFixture({
    fixture: 'listing-gallery.html', url: GALLERY_URL, options: { fullPage: false, pdfs: false, photoCount: 2 },
    fake: { downloadMode: (u) => (u.includes('foto-02') ? 'html' : 'ok') },
  });
  eq(html.state.removed.length, 1);
  eq(html.result.errors, ['foto-02.png: resim değil (text/html), silindi']);
  eq(html.result.files.map((f) => f.name), ['sayfa.txt', 'ekran-01.jpg', 'foto-01.png']);
  eq(fileNames(html.state).at(-1), 'meta.json');
  const failed = await captureFixture({
    fixture: 'listing-gallery.html', url: GALLERY_URL, options: { fullPage: false, pdfs: false, photoCount: 2 },
    fake: { downloadMode: (u) => (u.includes('foto-01') ? 'fail' : 'ok') },
  });
  eq(failed.result.errors, ['foto-01.png indirilemedi: bağlantı hatası (NETWORK_FAILED)']);
  eq(failed.result.files.filter((f) => f.kind === 'photo').map((f) => f.name), ['foto-02.png']);
});

test('capture: sahibinden-like results page is a "liste": rows in sayfa.txt, full-page shots, no photos or PDFs', async () => {
  const note = 'son 15 gün, sayfa 1, 0532 111 22 33 aradım';
  const { state, result, progress } = await captureFixture({
    fixture: 'results-sahibinden-like.html', url: SAHIBINDEN_LIST_URL, options: { fullPage: false, pdfs: true, photos: true, note },
  });
  eq([result.captureId, result.pageKind, result.rows, result.listingId, result.pageUrl],
    ['20261129-213005_sahibinden', 'liste', 20, null, SAHIBINDEN_LIST_URL]);
  const names = fileNames(state);
  const shots = names.filter((n) => n.startsWith('ekran-'));
  assert(shots.length >= 2 && shots.length <= LIMITS.maxScreenshots, `a results page always gets full-page shots: ${shots.length}`);
  eq(names, ['sayfa.txt', ...shots, 'meta.json']);
  eq(state.scriptFuncs.filter((f) => f !== 'pageScroll'), ['extractPage', 'extractListRows']);
  assert(progress.some((p) => p.startsWith('Ekran görüntüsü 2/')), JSON.stringify(progress));

  const text = decodeDataUrl(state.downloads[0].url);
  eq(text.split('\n').slice(0, 9), [
    `URL: ${SAHIBINDEN_LIST_URL}`, 'Başlık: Toyota Corolla - Son 15 gün - Test Arama Sonuçları', 'Yakalama zamanı: 2026-11-29T21:30:05+03:00',
    `Kullanıcı notu: son 15 gün, sayfa 1, ${PHONE_PLACEHOLDER} aradım`, 'Site: sahibinden', 'İlan no: -', 'Sayfa türü: liste', '',
    '--- SAYFA METNİ ---',
  ]);
  const rows = listLines(text);
  eq(rows.length, 20);
  eq(rows[0], `${location.origin}/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-flame-x-pack-1310352801/detay | 1.8 Hybrid Flame X-Pack - SAHİBİNDEN HATASIZ COROLLA HYBRID | 1.150.000 TL | 2020 | 85.000 km | Beyaz | Konya / Selçuklu | 29 Kasım 2026 | -`);
  eq(rows[2].split(' | ')[1], `1.5 Dream - ACİL SATILIK ${PHONE_PLACEHOLDER} ARAYIN`);
  eq(rows[3].split(' | ')[1], '1.8 Hybrid Dream - Corolla / Hybrid / Boyasız');
  assert(rows.every((r) => r.split(' | ').length === 9), 'every row has 9 columns');
  assert(text.includes(`\n${LIST_MARKER}\n${LIST_COLUMNS_LINE}\n`), 'section marker and column line');
  for (const s of ['111 22 33', '--- GİZLİ BÖLÜMLER ---', '--- RAPOR BAĞLANTILARI ---']) assert(!text.includes(s), `sayfa.txt has: ${s}`);

  const meta = JSON.parse(decodeDataUrl(state.downloads.at(-1).url));
  eq(Object.keys(meta), META_KEYS);
  eq([meta.url, meta.listing_id, meta.report_links, meta.errors], [SAHIBINDEN_LIST_URL, null, [], []]);
  eq(meta.files.map((f) => f.kind), ['text', ...shots.map(() => 'screenshot')]);
  eq(doneMessage(result), `Gönderildi: liste sayfası, 20 ilan satırı, ${meta.files.length} dosya. Uygulama birkaç saniyede alır.`);
});

test('capture: arabam-like card list is a "liste" with the seller type of every row', async () => {
  const { state, result } = await captureFixture({
    fixture: 'results-arabam-like.html', url: ARABAM_LIST_URL, options: { fullPage: true, pdfs: true },
  });
  eq([result.captureId, result.pageKind, result.rows], ['20261129-213005_arabam', 'liste', 12]);
  const rows = listLines(decodeDataUrl(state.downloads[0].url));
  eq(rows.map((r) => r.split(' | ')[8]), ['Galeriden', 'Sahibinden', 'Yetkili Bayiden', 'Sahibinden', 'Galeriden', 'Galeriden',
    'Sahibinden', 'Galeriden', 'Galeriden', 'Sahibinden', 'Galeriden', 'Galeriden']);
  eq(rows[1].split(' | ').slice(1), ['Renault Megane 1.5 dCi Joy', '960.000 TL', '2019', '110.000 km', 'Gri', 'Konya, Selçuklu', 'Bugün', 'Sahibinden']);
  eq(rows[3].split(' | ')[1], `Acil Megane 1.3 TCe Joy ${PHONE_PLACEHOLDER}`);
  assert(!fileNames(state).some((n) => n.startsWith('foto-') || n.startsWith('ekspertiz-')), JSON.stringify(fileNames(state)));
  eq(fileNames(state).at(-1), 'meta.json');
});

test('capture: renew-like page, a hanging PDF download is cancelled after the timeout', async () => {
  const { state, result } = await captureFixture({
    fixture: 'listing-renew-like.html', url: RENEW_URL, options: { fullPage: false, pdfs: true },
    fake: { downloadMode: (u) => (u.includes('365345.pdf') ? 'hang' : 'ok') }, limits: { pdfDownloadTimeoutMs: 300 },
  });
  eq(result.captureId, '20261129-213005_renew_365345');
  eq(state.cancelled.length, 1);
  eq(result.errors, ['ekspertiz-1.pdf indirilemedi: zaman aşımı (TIMEOUT)']);
  eq(result.reportLinks, ['https://cdn.example.invalid/ekspertiz/365345.pdf']);
  const text = decodeDataUrl(state.downloads[0].url);
  assert(text.includes('hasar sorulursa ekspertize'), 'hidden modal missing');
  assert(!text.includes('222 33 44') && !text.includes('05442223344'), 'phone kept');
  assert(fileNames(state).at(-1) === 'meta.json', 'meta.json not last');
  assert(state.cancelDoneAt !== null && state.downloads.at(-1).at >= state.cancelDoneAt,
    'meta.json started before the cancel of the PDF finished');
});

test('capture: a tab switch during the wait before a shot never captures the other tab', async () => {
  // The user switches tabs 400 ms after the first shot: after the scroll and settle (~200 ms),
  // before the 600 ms gap is over. The check must run after the wait, right before the shot.
  const { state, result } = await captureFixture({
    fixture: 'listing-sahibinden-like.html', url: SAHIBINDEN_URL, options: { fullPage: true, pdfs: false },
    fake: { tabActive: (call, s) => !(s.captures.length >= 1 && Date.now() - s.captures[0].at >= 400) },
  });
  eq(state.captures.length, 1);
  assert(result.errors.includes('Ekran görüntüsü 2 alınamadı: sekme değişti'), JSON.stringify(result.errors));
  eq(fileNames(state), ['sayfa.txt', 'ekran-01.jpg', 'meta.json']);
});

test('capture: navigating to another page stops the screenshots and leaves that page alone', async () => {
  const other = 'https://www.sahibinden.com/ilan/vasita-otomobil-renault-megane-1199999999/detay';
  const { state, result } = await captureFixture({
    fixture: 'listing-sahibinden-like.html', url: SAHIBINDEN_URL, options: { fullPage: true, pdfs: false }, scrollTo: 300,
    fake: { tabUrlFor: (call) => (call <= 2 ? SAHIBINDEN_URL : other) }, // 1 = read page, 2 = first shot
  });
  eq(state.captures.length, 1);
  assert(result.errors.includes('Ekran görüntüsü 2 alınamadı: sayfa değişti'), JSON.stringify(result.errors));
  eq(fileNames(state), ['sayfa.txt', 'ekran-01.jpg', 'meta.json']);
  assert(Math.round(frame.contentWindow.scrollY) !== 300, 'the new page was scrolled back to the old position');

  // A #fragment change (gallery photo, section link) is the same page: all shots are taken.
  const hash = await captureFixture({
    fixture: 'listing-sahibinden-like.html', url: SAHIBINDEN_URL, options: { fullPage: true, pdfs: false },
    fake: { tabUrlFor: (call) => (call <= 2 ? SAHIBINDEN_URL : `${SAHIBINDEN_URL}#foto-3`) },
  });
  assert(hash.state.captures.length >= 3, `shots: ${hash.state.captures.length}`);
  eq(hash.result.errors, []);
});

test('capture: never more than maxScreenshots shots, and the scroll position comes back', async () => {
  const { state, result } = await captureFixture({
    fixture: 'listing-sahibinden-like.html', url: SAHIBINDEN_URL, options: { fullPage: true, pdfs: false },
    scrollTo: 250, limits: { maxScreenshots: 2 },
  });
  eq(state.captures.length, 2);
  eq(fileNames(state), ['sayfa.txt', 'ekran-01.jpg', 'ekran-02.jpg', 'meta.json']);
  eq(result.errors, []);
  eq(Math.round(frame.contentWindow.scrollY), 250, 'scroll position not restored');
});

test('capture: switching tabs stops the screenshots but the rest is saved', async () => {
  const { state, result } = await captureFixture({
    fixture: 'listing-sahibinden-like.html', url: SAHIBINDEN_URL, options: { fullPage: true, pdfs: false },
    fake: { tabActive: (call) => call <= 3 }, // call 1 = read page, 2-3 = first two shots
  });
  eq(state.captures.length, 2);
  assert(result.errors.some((e) => e === 'Ekran görüntüsü 3 alınamadı: sekme değişti'), JSON.stringify(result.errors));
  eq(fileNames(state), ['sayfa.txt', 'ekran-01.jpg', 'ekran-02.jpg', 'meta.json']);
  eq(Math.round(frame.contentWindow.scrollY), 0, 'scroll position not restored');
});

test('capture: restricted pages and lost access save nothing', async () => {
  await loadFixture('listing-arabam-like.html');
  const cases = [
    ['chrome://extensions/', 'restricted'], ['https://chromewebstore.google.com/detail/x', 'restricted'],
    ['file:///C:/Users/test/ilan.html', 'file'], ['https://example.com/rapor.pdf', 'pdf'],
  ];
  for (const [url, code] of cases) {
    const { api, state } = createFakeChrome({ frame, tabUrl: url });
    await rejects(runCapture({ tabId: 7, windowId: 3, options: {} }, { api }), (err) => {
      assert(err instanceof CaptureError, String(err));
      eq([err.code, err.message], [code, MESSAGES[code]]);
    });
    eq([state.downloads.length, state.scriptCalls, state.captures.length], [0, 0, 0], `side effects for ${url}`);
  }
  const viewer = createFakeChrome({ frame, tabUrl: 'https://example.com/belge?id=1', contentTypeOverride: 'application/pdf' });
  await rejects(runCapture({ tabId: 7, options: {} }, { api: viewer.api }), (err) => eq(err.code, 'pdf'));
  eq(viewer.state.downloads.length, 0);
  const lost = createFakeChrome({ frame, tabUrl: 'https://example.com/ilan/1' });
  lost.state.scriptError = 'Cannot access contents of the page. Extension manifest must request permission to access the respective host.';
  await rejects(runCapture({ tabId: 7, options: {} }, { api: lost.api }), (err) => eq([err.code, err.message], ['no-access', MESSAGES.noAccess]));
  eq(lost.state.downloads.length, 0);
  const noTab = createFakeChrome({ frame, tabUrl: 'https://example.com/ilan/1' });
  await rejects(runCapture({ tabId: 99, options: {} }, { api: noTab.api }), (err) => eq(err.code, 'no-tab'));
});

test('capture: when sayfa.txt cannot be saved, stop without meta.json', async () => {
  await loadFixture('listing-arabam-like.html');
  const { api, state } = createFakeChrome({
    frame, tabUrl: ARABAM_URL, hrefOverride: ARABAM_URL, downloadMode: (u) => (u.startsWith('data:text/plain') ? 'fail' : 'ok'),
  });
  await rejects(runCapture({ tabId: 7, windowId: 3, options: { fullPage: false } }, { api, now: () => FIXED_DATE }), (err) => {
    eq(err.code, 'save-failed');
    assert(err.message.includes('nereye kaydedileceğini sor'), err.message);
  });
  assert(!fileNames(state).includes('meta.json'), 'meta.json written');
});

// ---------------------------------------------------------------- service worker messaging

test('worker: the popup port gets progress and done; history and state are stored', async () => {
  await loadFixture('listing-arabam-like.html');
  const fake = createFakeChrome({ frame, tabUrl: ARABAM_URL, hrefOverride: ARABAM_URL });
  startWorker(fake.api, { now: () => FIXED_DATE });
  fake.api.runtime.onInstalled.emit({ reason: 'install' });
  const port = createFakePort();
  fake.api.runtime.onConnect.emit(port);
  port.onMessage.emit({ type: 'capture', tabId: 7, windowId: 3, options: { fullPage: false, pdfs: false, note: 'not' } });

  const second = createFakePort();
  fake.api.runtime.onConnect.emit(second);
  second.onMessage.emit({ type: 'capture', tabId: 7, windowId: 3, options: {} });
  eq(second.messages, [{ type: 'error', message: MESSAGES.busy }]);

  await waitFor(() => port.messages.some((m) => m.type === 'done' || m.type === 'error'));
  const done = port.messages.find((m) => m.type === 'done');
  assert(done, JSON.stringify(port.messages));
  eq(port.messages[0], { type: 'progress', text: 'Sayfa okunuyor…' });
  eq([done.captureId, done.files], ['20261129-213005_arabam_45794833', ['sayfa.txt', 'ekran-01.jpg']]);
  eq(done.message, 'Gönderildi: 2 dosya. Uygulama birkaç saniyede alır.');
  const { history } = await fake.api.storage.local.get('history');
  eq([history.length, history[0].id, history[0].site, history[0].listingId], [1, done.captureId, 'arabam', '45794833']);
  const { run } = await fake.api.storage.session.get('run');
  eq([run.running, run.ok, run.warn, run.tabId], [false, true, false, 7]);
  const { settings } = await fake.api.storage.local.get('settings');
  eq(settings.subfolder, DEFAULT_SUBFOLDER);
});

test('worker: after a successful capture the sent note draft is forgotten (popup may be closed)', async () => {
  await loadFixture('listing-arabam-like.html');
  const fake = createFakeChrome({ frame, tabUrl: ARABAM_URL, hrefOverride: ARABAM_URL });
  startWorker(fake.api, { now: () => FIXED_DATE });
  const send = async (note) => {
    const port = createFakePort();
    fake.api.runtime.onConnect.emit(port);
    port.onMessage.emit({ type: 'capture', tabId: 7, windowId: 3, options: { fullPage: false, pdfs: false, note } });
    await waitFor(() => port.messages.some((m) => m.type === 'done' || m.type === 'error'));
    assert(port.messages.some((m) => m.type === 'done'), JSON.stringify(port.messages));
  };
  await fake.api.storage.session.set({ draft: { url: ARABAM_URL, text: 'kaput orijinal dedi \n' } });
  await send('kaput orijinal dedi');
  eq((await fake.api.storage.session.get('draft')).draft, undefined, 'sent draft kept');
  await fake.api.storage.session.set({ draft: { url: ARABAM_URL, text: 'yeni not, henüz gönderilmedi' } });
  await send('eski not');
  eq((await fake.api.storage.session.get('draft')).draft.text, 'yeni not, henüz gönderilmedi', 'unsent draft lost');
});

test('worker: a failed capture is stored for the popup with its tab', async () => {
  const fake = createFakeChrome({ frame, tabUrl: 'chrome://extensions/' });
  startWorker(fake.api, { now: () => FIXED_DATE });
  const port = createFakePort();
  fake.api.runtime.onConnect.emit(port);
  port.onMessage.emit({ type: 'capture', tabId: 7, windowId: 3, options: {} });
  await waitFor(() => port.messages.some((m) => m.type === 'error'));
  const { run } = await fake.api.storage.session.get('run');
  eq([run.running, run.ok, run.tabId, run.text], [false, false, 7, MESSAGES.restricted]);
  eq(fake.state.downloads.length, 0);
});

test('worker: closing the popup mid-capture does not stop the capture', async () => {
  await loadFixture('listing-sahibinden-like.html');
  const fake = createFakeChrome({ frame, tabUrl: SAHIBINDEN_URL, hrefOverride: SAHIBINDEN_URL });
  startWorker(fake.api, { now: () => FIXED_DATE });
  let attemptsAfterClose = 0;
  const port = createFakePort({
    onPost: (msg, p) => {
      if (p.messages.length === 2) p.closeFromPopup();
    },
  });
  const realPost = port.postMessage;
  port.postMessage = (msg) => {
    if (port.disconnected) attemptsAfterClose += 1;
    return realPost(msg);
  };
  fake.api.runtime.onConnect.emit(port);
  port.onMessage.emit({ type: 'capture', tabId: 7, windowId: 3, options: { fullPage: true, pdfs: true } });
  await waitFor(async () => ((await fake.api.storage.local.get('history')).history || []).length === 1);
  eq(port.messages.length, 2);
  eq(attemptsAfterClose, 0, 'worker kept posting to a closed popup');
  eq(fileNames(fake.state).at(-1), 'meta.json');
  const { run } = await fake.api.storage.session.get('run');
  eq([run.running, run.ok], [false, true]);
});

test('worker: done message mentions warnings', () => {
  eq(doneMessage({ files: [1, 2, 3], errors: [] }), 'Gönderildi: 3 dosya. Uygulama birkaç saniyede alır.');
  eq(doneMessage({ files: [1], errors: ['a', 'b'] }), 'Gönderildi: 1 dosya. Uygulama birkaç saniyede alır. 2 uyarı: a');
  eq(doneMessage({ pageKind: 'liste', rows: 20, files: [1, 2, 3], errors: [] }),
    'Gönderildi: liste sayfası, 20 ilan satırı, 3 dosya. Uygulama birkaç saniyede alır.');
});

test('worker: a results page capture goes to the history as "liste" with its row count', async () => {
  await loadFixture('results-arabam-like.html');
  const fake = createFakeChrome({ frame, tabUrl: ARABAM_LIST_URL, hrefOverride: ARABAM_LIST_URL });
  startWorker(fake.api, { now: () => FIXED_DATE });
  fake.api.runtime.onInstalled.emit({ reason: 'install' });
  await waitFor(async () => (await fake.api.storage.local.get('settings')).settings);
  const { settings } = await fake.api.storage.local.get('settings');
  eq([settings.photos, settings.photoCount], [true, 8]);
  const port = createFakePort();
  fake.api.runtime.onConnect.emit(port);
  port.onMessage.emit({ type: 'capture', tabId: 7, windowId: 3, options: { note: '' } });
  await waitFor(() => port.messages.some((m) => m.type === 'done' || m.type === 'error'));
  const done = port.messages.find((m) => m.type === 'done');
  assert(done && done.message.startsWith('Gönderildi: liste sayfası, 12 ilan satırı, '), JSON.stringify(port.messages.at(-1)));
  const { history } = await fake.api.storage.local.get('history');
  eq([history[0].id, history[0].kind, history[0].rows, history[0].listingId], ['20261129-213005_arabam', 'liste', 12, null]);
});

// ---------------------------------------------------------------- Gözcü (watcher) mode, pure parts

const SAHIBINDEN_GOZCU_URL = 'https://www.sahibinden.com/otomobil-toyota-corolla?sorting=date_desc&pagingSize=20';
const SAHIBINDEN_ORIGIN = 'https://*.sahibinden.com/*';
const ARABAM_ORIGIN = 'https://*.arabam.com/*';
/** Short waits for the tests (the defaults are seconds). */
const FAST = Object.freeze({
  settleMs: 5, rowRetryMs: 20, rowAttempts: 2, loadTimeoutMs: 5000, thumbStartGapMs: 0, dataTimeoutMs: 5000,
  thumbTimeoutMs: 5000, minManualGapMs: 0, visitGapMs: 0, shotSettleMs: 5, shotFrontMs: 5,
  // 1.6 (tabs, the ekspertiz screenshot, report PDFs / pictures) is off in the tests of 1.3-1.5; its own
  // tests below switch it on (ON_16).
  detailTabs: false, detailReportShot: false, detailPdfs: 0, detailReportImages: 0, imageWaitMs: 0, tabSettleMs: 20, tabWaitMs: 300,
  pdfTimeoutMs: 5000,
});
/** 1.6 switched on (as GOZCU), with short waits. */
const ON_16 = Object.freeze({ detailTabs: true, detailReportShot: true, detailPdfs: 2, detailReportImages: 3, imageWaitMs: 50 });
/** A model list without models: the Gözcü opens no listing page (tests of the list reading alone). */
const NO_MODELS = Object.freeze({ entries: [], exclude: [], priceBand: null });
/** Istanbul wall-clock time on 2026-11-30 (Turkey is UTC+3). */
const trTime = (h, m, day = 30) => new Date(Date.UTC(2026, 10, day, h - 3, m));

test('gozcu-core: the two sites only (U22), settings, per-site intervals, active hours, fixed stagger, alarm names', () => {
  const tags = [
    ['https://www.sahibinden.com/otomobil-toyota-corolla?a=1', 'sahibinden'], ['https://sahibinden.com/otomobil', 'sahibinden'],
    ['https://m.arabam.com/ikinci-el', 'arabam'], ['https://www.arabam.com/ikinci-el/otomobil/renault-megane', 'arabam'],
  ];
  for (const [url, tag] of tags) eq(gozcuSiteOf(url)?.tag, tag, url);
  for (const url of ['http://www.sahibinden.com/x', 'https://sahibinden.com.example.invalid/x', 'https://notsahibinden.com/x',
    'https://renewturkiye.com/ilan', 'chrome://extensions/', 'not a url', 'http://127.0.0.1:8765/', '']) {
    eq(gozcuSiteOf(url), null, url);
  }
  eq(GOZCU_SITES.map((s) => s.tag), ['sahibinden', 'arabam']);
  eq(GOZCU_MESSAGES.notSite, 'Gözcü yalnız sahibinden ve arabam arama sayfalarında çalışır.');
  // settings = active hours; the interval belongs to each tab (U20 defaults: 20 minutes on both sites)
  eq(normalizeGozcuSettings({}), { activeStart: '07:00', activeEnd: '24:00' });
  eq(normalizeGozcuSettings({ intervalMin: 30, activeStart: '7:30', activeEnd: '23.00' }), { activeStart: '07:30', activeEnd: '23:00' });
  eq(normalizeGozcuSettings({ activeStart: '24:00', activeEnd: '25:00' }), { activeStart: '07:00', activeEnd: '24:00' });
  eq(['sahibinden', 'arabam', 'baska'].map((t) => siteInterval(t)), [20, 20, 30]);
  eq([2, 99, '15', 'abc', 7.6, '', null].map((v) => normalizeInterval(v, 20)), [5, 60, 15, 20, 8, 20, 20]);
  eq([intervalOf({ site: 'arabam' }), intervalOf({ site: 'arabam', intervalMin: 10 }), intervalOf({ site: 'arabam', intervalMin: 'x' })],
    [20, 10, 20]);
  eq(newWatch({ tabId: 1, windowId: 2, site: 'arabam', url: 'https://www.arabam.com/ikinci-el#x', nowIso: 'x', order: 1 }).intervalMin, 20);
  eq(['07:00', '24:00', '24:01', '7.30', '', '12:60'].map(parseClock), [420, 1440, null, 450, null, null]);
  const def = normalizeGozcuSettings({});
  eq([trTime(6, 59), trTime(7, 0), trTime(12, 0), trTime(23, 59), trTime(0, 0), trTime(2, 30)].map((d) => inActiveHours(d, def)),
    [false, true, true, true, false, false]);
  const night = { activeStart: '22:00', activeEnd: '06:00' };
  eq([trTime(23, 0), trTime(5, 59), trTime(6, 0), trTime(12, 0)].map((d) => inActiveHours(d, night)), [true, true, false, false]);
  eq([trTime(3, 0), trTime(23, 0)].map((d) => inActiveHours(d, { activeStart: '07:00', activeEnd: '00:00' })), [false, true]);
  eq(inActiveHours(trTime(3, 0), { activeStart: '00:00', activeEnd: '24:00' }), true);
  eq(staggerPlan([12, 12, 12], 0), [240000, 480000, 720000]);
  eq(staggerPlan(Array(6).fill(12), 1000).map((t, i, all) => t - (i ? all[i - 1] : 1000)), Array(6).fill(120000));
  eq(staggerPlan([], 0), []);
  // each tab with its own interval: tab k of n first at (k + 1) * interval_k / n
  eq(staggerPlan([20, 20, 45, 45], 0).map((t) => t / 60_000), [5, 10, 33.75, 45]);
  eq([alarmName(42), tabIdFromAlarm('gozcu-tab-42'), tabIdFromAlarm(GOZCU.heartbeatAlarm), tabIdFromAlarm('x')],
    ['gozcu-tab-42', 42, null, null]);
});

test('gozcu-core: new rows by listing id, seen list capped at 5000, thumbnail plan (max 10, one per picture), 24 h counter', () => {
  const rows = ['1', '2', '3', '2', ''].map((key) => ({ key, url: `https://x.invalid/ilan/${key}` }));
  eq(newRows(rows, ['1']).map((r) => r.key), ['2', '3']);
  eq(newRows(rows, []).map((r) => r.key), ['1', '2', '3']);
  // seen entries carry the price: a changed price sends the row again, the same price does not
  const priced = [{ key: '7', price: '1.150.000 TL' }, { key: '8', price: '-' }, { key: '9', price: '990.000 TL' }];
  eq(priced.map(seenToken), ['7|1150000', '8', '9|990000']);
  eq(newRows(priced, ['7|1150000', '8', '9|1010000']).map((r) => r.key), ['9']);
  eq(newRows(priced, ['7', '8', '9']).map((r) => r.key), [], 'a bare id counts as seen at any price');
  const seen = Array.from({ length: GOZCU.seenCap }, (_, i) => `id${i}`);
  const merged = mergeSeen(seen, ['id5', 'yeni1', 'yeni2']);
  eq([merged.length, merged[0], merged.at(-1), merged.includes('id1')], [5000, 'id2', 'yeni2', false]);
  eq(mergeSeen(['a'], ['a', 'b', '', null]), ['a', 'b']);
  const many = Array.from({ length: 14 }, (_, i) => ({
    key: `13103528${String(i).padStart(2, '0')}`, thumb: i === 3 ? '' : `https://img.example.invalid/t/${i % 12}.jpg`,
  }));
  const plan = planThumbs(many);
  eq(plan.length, GOZCU.maxThumbs);
  eq(plan.map((p) => p.key.slice(-2)), ['00', '01', '02', '04', '05', '06', '07', '08', '09', '10']);
  eq(plan[0], { key: '1310352800', url: 'https://img.example.invalid/t/0.jpg', stem: 'foto-1310352800', ext: '.jpg' });
  eq(planThumbs([{ key: 'a1b2c3d4-0000-4000-8000-000000000001', thumb: 'https://img.example.invalid/x.webp?w=200' }])
    .map((p) => [p.stem, p.ext]), [['foto-a1b2c3d4-0000-4000-8000-000000000001', '.webp']]);
  eq(planThumbs([
    { key: '1', thumb: 'data:image/png;base64,AAAA' }, { key: '2', thumb: 'https://img.example.invalid/yok.png' },
    { key: '3', thumb: 'https://img.example.invalid/yok.png' }, { key: '4', thumb: 'https://img.example.invalid/resim' },
  ]).map((p) => `${p.stem}${p.ext}`), ['foto-2.png', 'foto-4.jpg']);
  const nowMs = Date.UTC(2026, 10, 30, 12, 0);
  const hits = [[nowMs - 25 * 3600_000, 5], [nowMs - 3600_000, 2], [nowMs, 1]];
  eq([hitsTotal(hits, nowMs), pruneHits(hits, nowMs).length, hitsTotal(undefined, nowMs)], [3, 2, 0]);
  eq([gozcuHeader(true), gozcuHeader(false)], [['Gözcü: evet', 'Gözcü ilk tarama: evet'], ['Gözcü: evet']]);
});

test('gozcu-core: wall classification (strong alone, weak only without rows, empty after rows) and restart states', () => {
  const s = (kind, strong, detail = '') => ({ kind, strong, detail });
  eq(classifyWall({ signals: [] }), null);
  eq(classifyWall({ signals: [s('captcha', false)] }), null, 'weak signals are not checked before parsing');
  eq(classifyWall({ signals: [s('captcha', false), s('login', false)], rows: 20 }), null);
  eq(classifyWall({ signals: [s('login', false), s('captcha', false)], rows: 0 }), { kind: 'captcha', message: WALL_MESSAGES.captcha });
  eq(classifyWall({ signals: [s('http', true, 'HTTP 403'), s('cloudflare', true)] }).kind, 'cloudflare');
  eq(classifyWall({ signals: [s('http', true, 'HTTP 429')], rows: 20 }), { kind: 'http', message: 'Hata sayfası (HTTP 429)' });
  eq(classifyWall({ signals: [], rows: 0, hadRows: true }), { kind: 'no-rows', message: WALL_MESSAGES['no-rows'] });
  eq(classifyWall({ signals: [], rows: 0, hadRows: false }), null);
  eq(urlSignals('https://secure.sahibinden.com/giris?return_url=%2Fotomobil').map((x) => [x.kind, x.strong]), [['login', true]]);
  eq(urlSignals('https://www.arabam.com/ikinci-el?__cf_chl_rt_tk=abc').map((x) => x.kind), ['cloudflare']);
  eq([urlSignals(SAHIBINDEN_GOZCU_URL), urlSignals(ARABAM_LIST_URL), urlSignals('not a url')], [[], [], []]);
  eq([
    keepsAlarm({ state: 'izleniyor' }), keepsAlarm({ state: 'duraklatildi' }), keepsAlarm({ state: 'hata', errorCode: 'network' }),
    keepsAlarm({ state: 'hata', errorCode: 'no-rows' }), keepsAlarm({ state: 'hata', errorCode: 'moved' }),
    keepsAlarm({ state: 'dogrulama_bekliyor', errorCode: 'cloudflare' }),
  ], [true, true, true, true, false, false]);
  eq([
    needsRestart({ state: 'dogrulama_bekliyor' }), needsRestart({ state: 'hata', errorCode: 'tab-closed' }),
    needsRestart({ state: 'hata', errorCode: 'no-rows' }), needsRestart({ state: 'izleniyor' }),
  ], [true, true, false, false]);
});

test('detectWall: Cloudflare (EN/TR), Turnstile, reCAPTCHA, hCaptcha, access denied, HTTP error and login pages', async () => {
  const cases = [
    ['wall-cloudflare.html', 'cloudflare', true],
    ['wall-cloudflare-tr.html', 'cloudflare', true],
    ['wall-turnstile.html', 'turnstile', true],
    ['wall-recaptcha.html', 'captcha', true],
    ['wall-hcaptcha.html', 'captcha', true],
    ['wall-access-denied.html', 'access-denied', true],
    ['wall-http-error.html', 'access-denied', true],
    ['wall-login.html', 'login', false], // a visible password field: a wall only because there are no rows
  ];
  for (const [fixture, kind, strong] of cases) {
    const probe = await runOnFixture(fixture, detectWall, [WALL_PATTERNS]);
    eq(probe.errors, [], fixture);
    const before = classifyWall({ signals: probe.signals });
    eq(before ? before.kind : null, strong ? kind : null, `${fixture} before parsing: ${JSON.stringify(probe.signals)}`);
    eq(classifyWall({ signals: probe.signals, rows: 0 })?.kind, kind, fixture);
  }
  const tr = await runOnFixture('wall-cloudflare-tr.html', detectWall, [WALL_PATTERNS]);
  eq(tr.signals.map((x) => x.detail), ['Bir dakika lütfen...', 'form#challenge-form', '_cf_chl_opt', 'baglantinizin guvenli']);
  const en = await runOnFixture('wall-cloudflare.html', detectWall, [WALL_PATTERNS]);
  assert(en.signals.some((x) => x.detail === 'challenge-platform orchestrate'), JSON.stringify(en.signals));
  // The page load's own HTTP status: a missing page answers 404.
  const missing = await runOnFixture('yok-boyle-bir-sayfa.html', detectWall, [WALL_PATTERNS]);
  eq([missing.status, classifyWall({ signals: missing.signals })], [404, { kind: 'http', message: 'Hata sayfası (HTTP 404)' }]);
});

test('detectWall: normal results pages are no wall (reCAPTCHA v3 badge, hidden login box, "500.000 TL" title, FAQ wording)', async () => {
  for (const fixture of ['results-sahibinden-like.html', 'results-arabam-like.html', 'results-gozcu-generic.html']) {
    const probe = await runOnFixture(fixture, detectWall, [WALL_PATTERNS]);
    eq([probe.errors, probe.status], [[], 200], fixture);
    eq(classifyWall({ signals: probe.signals }), null, `${fixture}: ${JSON.stringify(probe.signals)}`);
    eq(classifyWall({ signals: probe.signals, rows: 4 }), null, fixture);
  }
  const generic = await runOnFixture('results-gozcu-generic.html', detectWall, [WALL_PATTERNS]);
  eq(generic.signals.map((x) => [x.kind, x.strong, x.detail]),
    [['turnstile', false, 'Turnstile kutusu (gizli)'], ['verify-text', false, 'guvenlik dogrulamasi']]);
});

test('extractListRows (Gözcü options): thumbnails and lazy pictures; the same rows as the manual options', async () => {
  const manual = await runOnFixture('results-sahibinden-like.html', extractListRows, [listOptions()]);
  assert(manual.rows.every((r) => !('thumb' in r)), 'the manual capture reads thumbnails');
  const out = await runOnFixture('results-sahibinden-like.html', extractListRows, [gozcuListOptions()]);
  eq([out.errors, out.rows.length], [[], 20]);
  eq([out.rows[0].thumb, out.rows[7].thumb], [galleryUrl('thumbs/foto-01.png'), `${galleryUrl('thumbs/foto-01.png')}?satir=8`]);
  eq(new Set(out.rows.map((r) => r.thumb)).size, 20);
  const withoutThumb = ({ url, key, thumb, ...rest }) => rest;
  eq(out.rows.map(withoutThumb), manual.rows.map(rowFields), 'the Gözcü reads the same rows');
  eq(Object.keys(out).sort(), ['errors', 'href', 'rows', 'strong'], 'no next-page link or other extras (1.3.1)');
  // a card list whose pictures load lazily (1x1 placeholder, the real picture in data-src)
  const generic = await runOnFixture('results-gozcu-generic.html', extractListRows, [gozcuListOptions()]);
  eq(generic.rows.map((r) => [r.key, r.price, r.year, r.km, r.thumb.split('/').pop()]), [
    ['541491', '1.085.000 TL', '2021', '48.000 km', 'foto-01.png'],
    ['541492', '1.240.000 TL', '2022', '35.500 km', 'foto-02.png'],
    ['541493', '965.000 TL', '2020', '91.000 km', 'foto-03.png'],
    ['541494', '1.010.000 TL', '2021', '52.300 km', 'foto-04.png'],
  ]);
  eq(generic.rows[0].url, `${location.origin}/tr/ikinci-el/renault-clio-1-0-tce-joy-2021-541491`);
  const genericManual = await runOnFixture('results-gozcu-generic.html', extractListRows, [listOptions()]);
  eq(genericManual.rows, generic.rows.map(({ thumb, ...rest }) => rest), 'the manual capture reads the same cards');
});

// ---------------------------------------------------------------- Gözcü engine (fake chrome, real fixtures)

/**
 * A fixture page in the fake tab 7 (shown as `url`), and a Gözcü engine on it with a frozen
 * clock (capture stamps are bumped by a second when they would repeat). Injected scripts see the
 * tab's current URL as location.href (it follows tabs.update navigations). By default the model
 * list is empty, so no listing page is opened; the listing-page tests pass MODEL_WHITELIST.
 */
async function gozcuSetup({ fixture = 'results-sahibinden-like.html', url = SAHIBINDEN_GOZCU_URL, granted = [SAHIBINDEN_ORIGIN],
  clock = () => FIXED_DATE, fake = {}, limits = {}, whitelist = NO_MODELS } = {}) {
  await loadFixture(fixture);
  const f = createFakeChrome({ frame, tabUrl: url, hrefOverride: (t) => t.url, granted, ...fake });
  const gozcu = createGozcu(f.api, { now: clock, limits: { ...FAST, ...limits }, whitelist, anyRequestHost: true });
  return { ...f, gozcu };
}

/** Capture folders in write order: {folder, files: [{name (as requested), url, id}]}. */
function captureFolders(state) {
  const folders = new Map();
  for (const d of state.downloads) {
    const parts = d.filename.split('/');
    const folder = parts.at(-2);
    if (!folders.has(folder)) folders.set(folder, []);
    folders.get(folder).push({ name: parts.at(-1), url: d.url, id: d.id });
  }
  return [...folders].map(([folder, files]) => ({ folder, files }));
}

const fileText = (file) => decodeDataUrl(file.url);
const statusOf = (folder) => JSON.parse(fileText(folder.files[0]));

/** Change the price shown in the row of listing `id` (the seller lowered it). */
function setRowPrice(doc, id, price) {
  const tr = doc.querySelector(`#searchResultsTable a[href*="-${id}/"]`).closest('tr');
  const span = [...tr.querySelectorAll('td span')].find((s) => / TL$/.test(s.textContent.trim()));
  span.textContent = price;
}

/** Put new result rows at the top of the sahibinden-like table (a new listing appeared). */
function addNewRows(doc, ids) {
  const body = doc.querySelector('#searchResultsTable tbody');
  const template = body.querySelector('tr.searchResultsItem');
  for (const id of [...ids].reverse()) {
    const tr = template.cloneNode(true);
    tr.innerHTML = tr.innerHTML.replaceAll('1310352801', id).replace('SAHİBİNDEN HATASIZ COROLLA HYBRID', `Yeni ilan ${id}`)
      .replace('foto-01.png', `foto-01.png?yeni=${id}`);
    body.insertBefore(tr, body.firstElementChild);
  }
}

test('gozcu: start sends the baseline once (Gözcü header, 10 thumbnails, rows.json, meta.json last) plus a status capture', async () => {
  const { gozcu, state, api } = await gozcuSetup();
  const res = await gozcu.start(7, 3);
  eq([res.ok, res.level, res.state], [true, 'ok', 'izleniyor']);
  eq(res.message, 'İzleniyor: ilk taramada 20 ilan satırı uygulamaya sessizce gönderildi. Her 20 dakikada yenilenecek.');
  eq([state.reloads.length, state.navigations.length], [0, 0], 'the first scan reads the open page and opens nothing');
  eq(state.scriptFuncs, ['detectWall', 'extractListRows'], 'wall check before the rows');
  const [list, status, ...rest] = captureFolders(state);
  eq([list.folder, status.folder, rest.length], ['20261129-213005_sahibinden', '20261129-213005_gozcu-durum', 0]);

  const names = list.files.map((f) => f.name);
  const thumbs = names.filter((n) => n.startsWith('foto-'));
  eq(names, ['sayfa.txt', ...thumbs, 'rows.json', 'meta.json']);
  eq(thumbs, Array.from({ length: 10 }, (_, i) => `foto-13103528${String(i + 1).padStart(2, '0')}.png`));
  const metaDownload = state.downloads.find((d) => d.filename.endsWith(`${list.folder}/meta.json`));
  for (const f of list.files.slice(0, -1)) {
    assert(state.items.get(f.id).completedAt <= metaDownload.at, `${f.name} finished after meta.json started`);
  }

  const text = fileText(list.files[0]);
  eq(text.split('\n').slice(0, 13), [
    `URL: ${SAHIBINDEN_GOZCU_URL}`, 'Başlık: Toyota Corolla - Son 15 gün - Test Arama Sonuçları',
    'Yakalama zamanı: 2026-11-29T21:30:05+03:00', 'Kullanıcı notu: -', 'Site: sahibinden', 'İlan no: -', 'Sayfa türü: liste',
    'Gözcü: evet', 'Gözcü ilk tarama: evet', '', '--- SAYFA METNİ ---', '', '',
  ]);
  const rows = listLines(text);
  eq(rows.length, 20);
  assert(rows.every((r) => r.split(' | ').length === 9), 'every row has 9 columns');
  assert(text.includes(`\n${LIST_MARKER}\n${LIST_COLUMNS_LINE}\n`), 'section marker and column line');
  assert(!text.includes('111 22 33'), 'phone kept in a row');

  const rowsJson = JSON.parse(fileText(list.files.at(-2)));
  eq(rowsJson.length, 20);
  eq(rowsJson[0], {
    url: `${location.origin}/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-flame-x-pack-1310352801/detay`, listing_id: '1310352801',
    photo: 'foto-1310352801.png', detail_queued: false,
  });
  eq([rowsJson.filter((r) => r.photo).length, rowsJson[10].photo], [10, null]);
  eq(rowsJson.map((r) => r.url), rows.map((r) => r.split(' | ')[0]), 'rows.json urls = LİSTE SATIRLARI urls');

  const meta = JSON.parse(fileText(list.files.at(-1)));
  eq(Object.keys(meta), META_KEYS);
  eq([meta.schema, meta.capture_id, meta.site, meta.listing_id, meta.url, meta.note, meta.report_links, meta.json_ld, meta.og,
    meta.errors, meta.extension_version],
  ['kelepir-capture/1', list.folder, 'sahibinden', null, SAHIBINDEN_GOZCU_URL, '', [], [], {}, [], '1.3.3']);
  eq(meta.files.map((f) => f.kind), ['text', ...Array(10).fill('photo'), 'data']);
  eq(meta.files.filter((f) => f.kind === 'photo').map((f) => f.name), thumbs);
  assert(meta.files.filter((f) => f.kind === 'photo').every((f) => f.url.startsWith(`${location.origin}/tests/fixtures/files/gallery/thumbs/`)),
    JSON.stringify(meta.files));

  eq(status.files.map((f) => f.name), ['gozcu-durum.json', 'meta.json']);
  const durum = statusOf(status);
  eq(Object.keys(durum), ['schema', 'captured_at', 'reason', 'active', 'in_active_hours', 'interval_min', 'active_hours',
    'heartbeat_min', 'tabs', 'extension_version', 'updated_from', 'screenshot_permission', 'request_results']);
  eq([durum.schema, durum.captured_at, durum.reason, durum.active, durum.in_active_hours, durum.interval_min, durum.active_hours,
    durum.heartbeat_min, durum.extension_version, durum.updated_from, durum.screenshot_permission],
  ['kelepir-gozcu/1', '2026-11-29T21:30:05+03:00', 'start', true, true, 20, { start: '07:00', end: '24:00' }, 30, '1.3.3', null, false]);
  eq(durum.tabs, [{
    site: 'sahibinden', url: SAHIBINDEN_GOZCU_URL, state: 'izleniyor', last_refresh: '2026-11-29T21:30:05+03:00',
    new_rows_24h: 0, error: null, rows: 20, state_since: '2026-11-29T21:30:05+03:00', interval_min: 20,
    next_refresh: '2026-11-29T21:50:05+03:00', details_1h: 0, details_waiting: 0,
  }]);
  const statusMeta = JSON.parse(fileText(status.files[1]));
  eq(Object.keys(statusMeta), META_KEYS);
  eq([statusMeta.schema, statusMeta.capture_id, statusMeta.site, statusMeta.url, statusMeta.listing_id, statusMeta.title,
    statusMeta.files.map((f) => [f.name, f.kind])],
  ['kelepir-capture/1', status.folder, 'gozcu-durum', '', null, 'Gözcü durumu', [['gozcu-durum.json', 'data']]]);

  eq([...state.alarms.keys()].sort(), ['gozcu-heartbeat', 'gozcu-istek', 'gozcu-tab-7']);
  // sahibinden's default interval (U20): 20 minutes
  eq([state.alarms.get('gozcu-tab-7').scheduledTime - FIXED_DATE.getTime(), state.alarms.get('gozcu-tab-7').periodInMinutes], [20 * 60_000, 20]);
  eq(state.alarms.get('gozcu-heartbeat').periodInMinutes, 30);
  eq((await loadSeen(api, 'sahibinden')).length, 20);
  eq([...state.erased].sort((a, b) => a - b), state.downloads.map((d) => d.id), 'download list entries not erased');
  const [w] = await loadWatches(api);
  eq([w.tabId, w.site, w.state, w.baselineDone, w.lastRows], [7, 'sahibinden', 'izleniyor', true, 20]);
});

test('gozcu: an alarm reloads the tab and sends only the new rows; no new rows = no capture', async () => {
  const fx = await gozcuSetup({
    fake: { afterReload: (f, count) => (count === 1 ? addNewRows(f.contentDocument, ['1310352893', '1310352892', '1310352891']) : undefined) },
  });
  await fx.gozcu.start(7, 3);
  const before = captureFolders(fx.state).length;
  await fx.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  eq(fx.state.reloads.length, 1);
  eq(fx.state.navigations.length, 0, 'page 1 still shows rows seen before: no page 2');
  const added = captureFolders(fx.state).slice(before);
  eq(added.map((f) => f.folder), ['20261129-213006_sahibinden'], 'one listing capture, no status capture (state unchanged)');
  const text = fileText(added[0].files[0]);
  assert(text.includes('\nGözcü: evet\n') && !text.includes('Gözcü ilk tarama'), text.slice(0, 400));
  eq(listLines(text).map((r) => r.split(' | ').slice(0, 2)), [
    [`${location.origin}/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-flame-x-pack-1310352893/detay`, '1.8 Hybrid Flame X-Pack - Yeni ilan 1310352893'],
    [`${location.origin}/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-flame-x-pack-1310352892/detay`, '1.8 Hybrid Flame X-Pack - Yeni ilan 1310352892'],
    [`${location.origin}/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-flame-x-pack-1310352891/detay`, '1.8 Hybrid Flame X-Pack - Yeni ilan 1310352891'],
  ]);
  eq(added[0].files.map((f) => f.name), ['sayfa.txt', 'foto-1310352893.png', 'foto-1310352892.png', 'foto-1310352891.png', 'rows.json', 'meta.json']);
  eq(JSON.parse(fileText(added[0].files[4])).map((r) => [r.listing_id, r.photo]),
    [['1310352893', 'foto-1310352893.png'], ['1310352892', 'foto-1310352892.png'], ['1310352891', 'foto-1310352891.png']]);
  let [w] = await loadWatches(fx.api);
  eq([w.state, w.lastRows, hitsTotal(w.hits, FIXED_DATE.getTime())], ['izleniyor', 23, 3]);
  eq((await loadSeen(fx.api, 'sahibinden')).length, 23);

  const count = fx.state.downloads.length;
  await fx.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  eq([fx.state.reloads.length, fx.state.downloads.length], [2, count], 'nothing new: no capture');
  [w] = await loadWatches(fx.api);
  eq([w.state, w.lastRows], ['izleniyor', 20]);
  eq(fx.state.alarms.has('gozcu-tab-7'), true);
});

test('gozcu: a seen listing whose price changed is sent again (once per price); unchanged rows are not', async () => {
  const fx = await gozcuSetup({
    fake: { afterReload: (f, count) => (count <= 2 ? setRowPrice(f.contentDocument, '1310352802', '949.000 TL') : undefined) },
  });
  await fx.gozcu.start(7, 3);
  const before = captureFolders(fx.state).length;
  await fx.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  const added = captureFolders(fx.state).slice(before);
  eq(added.map((f) => f.folder), ['20261129-213006_sahibinden']);
  const text = fileText(added[0].files[0]);
  assert(text.includes('\nGözcü: evet\n') && !text.includes('Gözcü ilk tarama'), text.slice(0, 400));
  eq(listLines(text).map((r) => r.split(' | ')[2]), ['949.000 TL'], 'only the row whose price changed');
  eq(JSON.parse(fileText(added[0].files.at(-2))).map((r) => r.listing_id), ['1310352802']);
  const seen = await loadSeen(fx.api, 'sahibinden');
  assert(seen.includes('1310352802|985000') && seen.includes('1310352802|949000'), JSON.stringify(seen.slice(-3)));
  const count = fx.state.downloads.length;
  await fx.gozcu.onAlarm({ name: 'gozcu-tab-7' }); // same lower price again: nothing new
  eq(fx.state.downloads.length, count, 'the same price is not sent twice');
});

test('gozcu: a challenge after a reload stops that tab, a status capture reports it; restart keeps the baseline', async () => {
  const fx = await gozcuSetup({ fake: { reloadFixture: (n) => (n === 1 ? 'wall-cloudflare.html' : null) } });
  await fx.gozcu.start(7, 3);
  await fx.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  let [w] = await loadWatches(fx.api);
  eq([w.state, w.errorCode, w.error], ['dogrulama_bekliyor', 'cloudflare', WALL_MESSAGES.cloudflare]);
  eq(fx.state.scriptFuncs.slice(2), ['detectWall'], 'rows are not read on a wall page');
  eq([fx.state.alarms.has('gozcu-tab-7'), fx.state.alarms.has('gozcu-heartbeat')], [false, true]);
  const folders = captureFolders(fx.state);
  eq(folders.filter((f) => f.folder.endsWith('_sahibinden')).length, 1, 'no listing capture from a wall page');
  const durum = statusOf(folders.at(-1));
  eq([folders.at(-1).folder, durum.reason, durum.tabs[0].state, durum.tabs[0].error],
    ['20261129-213006_gozcu-durum', 'state_change', 'dogrulama_bekliyor', WALL_MESSAGES.cloudflare]);
  // An alarm that still fires is dropped; "Şimdi yenile" waits for the user.
  await fx.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  eq(fx.state.reloads.length, 1);
  eq((await fx.gozcu.refreshNow(7)).message, GOZCU_MESSAGES.verifyFirst);

  // The user solves it in the tab; two listings appeared meanwhile. "Yeniden başlat":
  await loadFixture('results-sahibinden-like.html');
  addNewRows(frame.contentDocument, ['1310352895', '1310352894']);
  const res = await fx.gozcu.start(7, 3);
  eq([res.ok, res.state, res.message], [true, 'izleniyor', 'İzleniyor: 2 yeni ilan satırı gönderildi. Her 20 dakikada yenilenecek.']);
  const lists = captureFolders(fx.state).filter((f) => f.folder.endsWith('_sahibinden'));
  const text = fileText(lists.at(-1).files[0]);
  assert(!text.includes('Gözcü ilk tarama'), 'a restart is not a new baseline');
  eq(listLines(text).map((r) => r.match(/-(\d{10})\/detay/)[1]), ['1310352895', '1310352894']);
  eq(fx.state.alarms.has('gozcu-tab-7'), true);
  eq([statusOf(captureFolders(fx.state).at(-1)).reason, statusOf(captureFolders(fx.state).at(-1)).tabs[0].state], ['restart', 'izleniyor']);
  [w] = await loadWatches(fx.api);
  eq([w.state, w.errorCode, w.error], ['izleniyor', null, null]);
});

test('gozcu: Turnstile, reCAPTCHA, login (page and redirect), access denied and HTTP errors after a reload stop the tab', async () => {
  const cases = [
    ['wall-turnstile.html', 'turnstile'], ['wall-recaptcha.html', 'captcha'], ['wall-hcaptcha.html', 'captcha'],
    ['wall-login.html', 'login'], ['wall-access-denied.html', 'access-denied'], ['wall-http-error.html', 'access-denied'],
    ['yok-boyle-bir-sayfa.html', 'http'],
  ];
  for (const [fixture, kind] of cases) {
    const fx = await gozcuSetup({ fake: { reloadFixture: () => fixture } });
    await fx.gozcu.start(7, 3);
    await fx.gozcu.onAlarm({ name: 'gozcu-tab-7' });
    const [w] = await loadWatches(fx.api);
    eq([w.state, w.errorCode], ['dogrulama_bekliyor', kind], fixture);
    eq(fx.state.alarms.has('gozcu-tab-7'), false, fixture);
  }
  // A redirect to a login URL is a wall even when the page itself looks harmless.
  let fx = null;
  fx = await gozcuSetup({
    fake: { afterReload: (f, n) => { if (n === 1) fx.tab.url = 'https://secure.sahibinden.com/giris?return_url=%2Fotomobil'; } },
  });
  await fx.gozcu.start(7, 3);
  await fx.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  const [w] = await loadWatches(fx.api);
  eq([w.state, w.errorCode, w.error], ['dogrulama_bekliyor', 'login', WALL_MESSAGES.login]);
});

test('gozcu: an empty page after a page with rows is a wall; an empty first page is kept and retried', async () => {
  const a = await gozcuSetup({ fake: { reloadFixture: () => 'results-empty.html' } });
  await a.gozcu.start(7, 3);
  await a.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  let [w] = await loadWatches(a.api);
  eq([w.state, w.errorCode, w.error], ['dogrulama_bekliyor', 'no-rows', WALL_MESSAGES['no-rows']]);

  const b = await gozcuSetup({ fixture: 'results-empty.html' });
  const res = await b.gozcu.start(7, 3);
  eq([res.ok, res.level, res.state, res.message], [true, 'warn', 'hata', GOZCU_MESSAGES.noRows]);
  [w] = await loadWatches(b.api);
  eq([w.state, w.errorCode, w.baselineDone], ['hata', 'no-rows', false]);
  eq(b.state.alarms.has('gozcu-tab-7'), true, 'retried next round');
  eq(captureFolders(b.state).map((f) => f.folder), ['20261129-213005_gozcu-durum']);
  eq(statusOf(captureFolders(b.state)[0]).tabs[0].state, 'hata');
});

test('gozcu: outside the active hours nothing is reloaded ("duraklatıldı"); heartbeats only inside them', async () => {
  let clock = FIXED_DATE; // 21:30 in Istanbul
  const fx = await gozcuSetup({ clock: () => clock });
  await fx.gozcu.start(7, 3);
  clock = trTime(2, 30);
  await fx.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  let [w] = await loadWatches(fx.api);
  eq([fx.state.reloads.length, w.state], [0, 'duraklatildi']);
  let durum = statusOf(captureFolders(fx.state).at(-1));
  eq([durum.reason, durum.in_active_hours, durum.tabs[0].state], ['state_change', false, 'duraklatildi']);
  const night = fx.state.downloads.length;
  await fx.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  await fx.gozcu.onAlarm({ name: GOZCU.heartbeatAlarm });
  eq([fx.state.reloads.length, fx.state.downloads.length], [0, night], 'no reload, no heartbeat at night');

  clock = trTime(7, 12);
  await fx.gozcu.onAlarm({ name: GOZCU.heartbeatAlarm });
  durum = statusOf(captureFolders(fx.state).at(-1));
  eq([durum.reason, durum.in_active_hours], ['heartbeat', true]);
  await fx.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  [w] = await loadWatches(fx.api);
  eq([fx.state.reloads.length, w.state], [1, 'izleniyor']);
  durum = statusOf(captureFolders(fx.state).at(-1));
  eq([durum.reason, durum.tabs[0].state], ['state_change', 'izleniyor']);
});

test('gozcu: tabs are spaced over their own intervals (site default, then per tab); stop and new hours space them again', async () => {
  const urls = { 8: `${SAHIBINDEN_GOZCU_URL}&a=8`, 9: `${SAHIBINDEN_GOZCU_URL}&a=9` };
  const fx = await gozcuSetup({ fake: { extraTabs: [{ id: 8, url: urls[8] }, { id: 9, url: urls[9] }] } });
  eq((await fx.gozcu.start(7, 3)).ok, true);
  eq((await fx.gozcu.start(8, 3)).message, 'İzleniyor: 20 satır, hepsi daha önce görülmüş. Her 20 dakikada yenilenecek.');
  await fx.gozcu.start(9, 3);
  const t0 = FIXED_DATE.getTime();
  const plan = (ids) => ids.map((id) => {
    const a = fx.state.alarms.get(`gozcu-tab-${id}`);
    return a ? [Math.round((a.scheduledTime - t0) / 1000), a.periodInMinutes] : null;
  });
  // sahibinden default 20 min: first refreshes at 20/3, 40/3 and 20 minutes (seconds here)
  eq(plan([7, 8, 9]), [[400, 20], [800, 20], [1200, 20]]);
  eq((await fx.gozcu.stop(8)).message, GOZCU_MESSAGES.stopped);
  eq(plan([7, 8, 9]), [[600, 20], null, [1200, 20]]);
  eq(statusOf(captureFolders(fx.state).at(-1)).reason, 'stop');
  // one tab set to its own interval ("Aralık"): 30 minutes for tab 7 only
  eq(await fx.gozcu.setTabInterval(7, '30'), { ok: true, message: 'sahibinden sekmesi her 30 dakikada yenilenecek.', intervalMin: 30 });
  eq(plan([7, 9]), [[900, 30], [1200, 20]]);
  eq(await fx.gozcu.setTabInterval(9, 'abc'), { ok: false, message: GOZCU_MESSAGES.badInterval });
  eq((await fx.gozcu.setTabInterval(9, 2)).intervalMin, 5, 'at least 5 minutes');
  eq((await fx.gozcu.setTabInterval(9, ' ')).intervalMin, 20, 'empty: the site default again');
  eq((await fx.gozcu.handleMessage({ type: 'gozcu-interval', tabId: 9, intervalMin: 20 })).intervalMin, 20);
  let durum = statusOf(captureFolders(fx.state).at(-1));
  eq([durum.reason, durum.interval_min, durum.tabs.map((t) => t.interval_min)], ['settings', 20, [30, 20]]);
  const res = await fx.gozcu.setSettings({ intervalMin: 5, activeStart: '08:00', activeEnd: '23:30' });
  eq([res.ok, res.message], [true, 'Gözcü ayarları kaydedildi: 08:00–23:30 arası.']);
  eq(plan([7, 9]), [[900, 30], [1200, 20]], 'a global interval is ignored (each tab has its own)');
  durum = statusOf(captureFolders(fx.state).at(-1));
  eq([durum.reason, durum.interval_min, durum.active_hours, durum.tabs.length], ['settings', 20, { start: '08:00', end: '23:30' }, 2]);
  eq(await fx.gozcu.setSettings({ activeStart: '25:00' }), { ok: false, message: GOZCU_MESSAGES.badSettings });
  await fx.gozcu.stop(7);
  await fx.gozcu.stop(9);
  eq([fx.state.alarms.size, (await loadWatches(fx.api)).length], [0, 0], 'no alarm left (heartbeat included)');
  eq(statusOf(captureFolders(fx.state).at(-1)).active, false);
});

test('gozcu: refusals keep nothing (other site, no permission, a listing page); a revoked permission stops the tab', async () => {
  const other = await gozcuSetup({ url: RENEW_URL, granted: [] });
  eq(await other.gozcu.start(7, 3), { ok: false, message: GOZCU_MESSAGES.notSite });
  const noPermission = await gozcuSetup({ granted: [] });
  eq(await noPermission.gozcu.start(7, 3), { ok: false, message: GOZCU_MESSAGES.noPermission });
  const listing = await gozcuSetup({ fixture: 'listing-gallery.html', url: SAHIBINDEN_URL });
  eq(await listing.gozcu.start(7, 3), { ok: false, message: GOZCU_MESSAGES.notList });
  const wall = await gozcuSetup({ fixture: 'wall-turnstile.html' });
  eq((await wall.gozcu.start(7, 3)).message, `Doğrulama sayfası var: ${WALL_MESSAGES.turnstile}. Önce sayfada çöz, sonra tekrar dene.`);
  for (const fx of [other, noPermission, listing, wall]) {
    eq([(await loadWatches(fx.api)).length, fx.state.downloads.length, fx.state.alarms.size], [0, 0, 0]);
  }

  const fx = await gozcuSetup();
  await fx.gozcu.start(7, 3);
  await fx.gozcu.onPermissionsRemoved({ origins: [SAHIBINDEN_ORIGIN] });
  const [w] = await loadWatches(fx.api);
  eq([w.state, w.errorCode, w.error, fx.state.alarms.has('gozcu-tab-7')], ['hata', 'no-permission', GOZCU_MESSAGES.noPermission, false]);
  eq(statusOf(captureFolders(fx.state).at(-1)).tabs[0].state, 'hata');
});

test('gozcu: "Şimdi yenile" keeps a minimum gap; another page in the tab is never reloaded', async () => {
  const fx = await gozcuSetup({ limits: { minManualGapMs: 60_000 } });
  await fx.gozcu.start(7, 3);
  eq((await fx.gozcu.refreshNow(7)).message, GOZCU_MESSAGES.tooSoon);
  eq(fx.state.reloads.length, 0);
  const free = await gozcuSetup();
  await free.gozcu.start(7, 3);
  eq(await free.gozcu.refreshNow(7), { ok: true, level: 'ok', message: 'Yenilendi: 20 satır, yeni ilan yok.', state: 'izleniyor' });
  eq(free.state.reloads.length, 1);
  free.tab.url = SAHIBINDEN_URL; // the user opened a listing in the watched tab
  await free.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  const [w] = await loadWatches(free.api);
  eq([free.state.reloads.length, w.state, w.errorCode, free.state.alarms.has('gozcu-tab-7')], [1, 'hata', 'moved', false]);
  eq((await free.gozcu.refreshNow(7)).message, GOZCU_MESSAGES.moved);
});

test('gozcu: a closed tab is reported; after a browser restart the restored tab is found by its URL (or reported later)', async () => {
  const fx = await gozcuSetup();
  await fx.gozcu.start(7, 3);
  fx.tabMap.delete(7);
  fx.tabMap.set(21, { id: 21, windowId: 5, url: SAHIBINDEN_GOZCU_URL, status: 'complete' });
  fx.state.alarms.clear(); // alarms may be gone after a restart
  await fx.gozcu.reconcile('startup', { fresh: true });
  let [w] = await loadWatches(fx.api);
  eq([w.tabId, w.windowId, w.state], [21, 5, 'izleniyor']);
  eq([...fx.state.alarms.keys()].sort(), ['gozcu-heartbeat', 'gozcu-istek', 'gozcu-tab-21']);
  eq(statusOf(captureFolders(fx.state).at(-1)).reason, 'startup');
  // The whole window closing (browser exit) changes nothing; the user closing the tab does.
  await fx.gozcu.onTabRemoved(21, { windowId: 5, isWindowClosing: true });
  eq((await loadWatches(fx.api))[0].state, 'izleniyor');
  fx.closeTab(21);
  await fx.gozcu.onTabRemoved(21, { windowId: 5, isWindowClosing: false });
  [w] = await loadWatches(fx.api);
  eq([w.state, w.errorCode, fx.state.alarms.has('gozcu-tab-21')], ['hata', 'tab-closed', false]);
  // Re-opened search in a new tab: "Bu sekmeyi izle" takes the old watch over (no new baseline).
  fx.tabMap.set(30, { id: 30, windowId: 5, url: SAHIBINDEN_GOZCU_URL, status: 'complete' });
  const res = await fx.gozcu.start(30, 5);
  eq([res.state, res.message], ['izleniyor', 'İzleniyor: 20 satır, hepsi daha önce görülmüş. Her 20 dakikada yenilenecek.']);
  eq((await loadWatches(fx.api)).map((x) => [x.tabId, x.baselineDone]), [[30, true]]);

  // Not restored (yet): looked for again, then reported.
  const late = await gozcuSetup({ limits: { startupRetries: 1 } });
  await late.gozcu.start(7, 3);
  late.tabMap.delete(7);
  late.state.alarms.clear();
  await late.gozcu.reconcile('startup', { fresh: true });
  eq([(await loadWatches(late.api))[0].state, late.state.alarms.has(GOZCU.startupAlarm), late.state.alarms.has('gozcu-tab-7')],
    ['izleniyor', true, false]);
  await late.gozcu.onAlarm({ name: GOZCU.startupAlarm });
  [w] = await loadWatches(late.api);
  eq([w.state, w.errorCode, w.error], ['hata', 'tab-missing', GOZCU_MESSAGES.tabMissing]);
});

test('gozcu: popup messages go through the worker; a capture waits for a running Gözcü job (one queue)', async () => {
  await loadFixture('results-sahibinden-like.html');
  const fake = createFakeChrome({ frame, tabUrl: SAHIBINDEN_GOZCU_URL, hrefOverride: SAHIBINDEN_GOZCU_URL, granted: [SAHIBINDEN_ORIGIN] });
  const { lock } = startWorker(fake.api, {
    now: () => FIXED_DATE, gozcu: { now: () => FIXED_DATE, limits: { ...FAST, settleMs: 300 }, whitelist: NO_MODELS },
  });
  eq([fake.api.alarms.onAlarm.size, fake.api.tabs.onRemoved.size, fake.api.runtime.onStartup.size, fake.api.runtime.onMessage.size,
    fake.api.permissions.onAdded.size, fake.api.permissions.onRemoved.size], [1, 1, 1, 1, 1, 1]);
  const send = (msg, sender = { id: 'kelepir-test' }) => new Promise((resolve) => {
    fake.api.runtime.onMessage.emit(msg, sender, resolve);
  });
  const res = await send({ type: 'gozcu-start', tabId: 7, windowId: 3 });
  assert(res.ok && res.message.startsWith('İzleniyor: ilk taramada 20 ilan satırı'), JSON.stringify(res));
  let answered = false;
  fake.api.runtime.onMessage.emit({ type: 'gozcu-stop', tabId: 7 }, { id: 'baska-eklenti' }, () => { answered = true; });
  eq((await send({ type: 'gozcu-bilinmeyen' })).ok, false);

  const order = [];
  const run = lock.run.bind(lock);
  lock.run = (label, fn) => run(label, async () => {
    order.push(`${label}:başla`);
    try {
      return await fn();
    } finally {
      order.push(`${label}:bitti`);
    }
  });
  fake.fireAlarm('gozcu-tab-7'); // the Gözcü reloads the tab (300 ms settle) ...
  await waitFor(() => lock.holder === GOZCU_SCAN_JOB);
  const port = createFakePort(); // ... while the user clicks "Kelepir'e gönder"
  fake.api.runtime.onConnect.emit(port);
  port.onMessage.emit({ type: 'capture', tabId: 7, windowId: 3, options: { fullPage: false, pdfs: false } });
  await waitFor(() => port.messages.some((m) => m.type === 'done' || m.type === 'error'));
  eq(port.messages[0], { type: 'progress', text: 'Gözcü bir sekmeyi yeniliyor; bitince başlıyor…' });
  assert(port.messages.at(-1).type === 'done', JSON.stringify(port.messages.at(-1)));
  eq(order, [`${GOZCU_SCAN_JOB}:başla`, `${GOZCU_SCAN_JOB}:bitti`, 'capture:başla', 'capture:bitti']);
  eq([fake.state.reloads.length, answered], [1, false]);
  fake.api.runtime.onInstalled.emit({ reason: 'update' }); // alarms come back after an update
  await waitFor(async () => !lock.holder && !lock.waiting && fake.state.alarms.has('gozcu-tab-7'));
});

test('gozcu: a permission granted after the popup closed still starts the watch; the popup message then does not scan again', async () => {
  const pending = { id: 'p1', type: 'gozcu-start', tabId: 7, windowId: 3, origin: SAHIBINDEN_ORIGIN, at: Date.now() };
  const fx = await gozcuSetup({ granted: [] });
  await fx.api.storage.session.set({ gozcuPending: pending });
  await fx.api.permissions.request({ origins: [SAHIBINDEN_ORIGIN] });
  await fx.gozcu.onPermissionsAdded({ origins: [SAHIBINDEN_ORIGIN] });
  const [w] = await loadWatches(fx.api);
  eq([w.tabId, w.state, w.baselineDone], [7, 'izleniyor', true]);
  eq((await fx.api.storage.session.get('gozcuPending')).gozcuPending, undefined, 'pending start kept');
  const calls = fx.state.scriptCalls;
  eq(await fx.gozcu.handleMessage({ type: 'gozcu-start', tabId: 7, windowId: 3, pendingId: 'p1' }),
    { ok: true, level: 'ok', message: 'İzleniyor: 20 satır. Her 20 dakikada yenilenecek.', state: 'izleniyor' });
  eq(fx.state.scriptCalls, calls, 'the page was read twice');

  const stale = await gozcuSetup();
  await stale.api.storage.session.set({ gozcuPending: { ...pending, at: Date.now() - 4 * 60_000 } });
  await stale.gozcu.onPermissionsAdded({ origins: [SAHIBINDEN_ORIGIN] });
  const otherSite = await gozcuSetup();
  await otherSite.api.storage.session.set({ gozcuPending: pending });
  await otherSite.gozcu.onPermissionsAdded({ origins: [ARABAM_ORIGIN] });
  eq([(await loadWatches(stale.api)).length, (await loadWatches(otherSite.api)).length], [0, 0]);

  const open = await gozcuSetup(); // the popup stayed open: its own message starts the watch
  await open.api.storage.session.set({ gozcuPending: { ...pending, id: 'p2' } });
  const res = await open.gozcu.handleMessage({ type: 'gozcu-start', tabId: 7, windowId: 3, pendingId: 'p2' });
  assert(res.ok && res.message.startsWith('İzleniyor: ilk taramada 20 ilan satırı'), JSON.stringify(res));
});

// ---------------------------------------------------------------- Gözcü 1.3: listing pages and pages 2-3 (U20)

const detailUrl = (id, slug = 'toyota-corolla-1-8-hybrid-flame-x-pack') => `${location.origin}/ilan/vasita-otomobil-${slug}-${id}/detay`;
/** Fake navigation: a listing link shows the listing fixture, anything else the results page. */
const openListings = (detail = 'listing-gozcu-detail.html') => (url) => (/\/ilan\//.test(url) ? detail : 'results-sahibinden-like.html');

/** Give the first rows of the sahibinden-like table these listing ids, in order. */
function setRowIds(doc, ids) {
  const rows = [...doc.querySelectorAll('#searchResultsTable tr.searchResultsItem')];
  ids.forEach((id, i) => {
    const old = rows[i].querySelector('a[href*="/detay"]').getAttribute('href').match(/-(\d{10})\/detay/)[1];
    rows[i].innerHTML = rows[i].innerHTML.replaceAll(old, id);
  });
}

test('gozcu-plan: the model list (P1/P2 + U19 favourites without 1.0 engines, generated from models.yaml), years, "Corolla Cross", price band', async () => {
  const families = MODEL_WHITELIST.entries.map((e) => e.family);
  eq(families.length, 35); // U28 (2026-11-30 evening): the Corolla 1.5 Dynamic Force family left the list
  assert(!families.includes('corolla_e210_sedan_15'), 'Corolla 1.5 (U28) still on the list');
  assert(MODEL_WHITELIST.exclude.some((x) => x.words.includes('corolla 1 5')), 'Corolla 1.5 rows (U28) not excluded');
  for (const f of ['corolla_e210_sedan_hybrid', 'corolla_e210_hb_ts_hybrid', 'clio5_13tce', 'megane4_13tce', 'egea_16_mjet_130_dct', 'golf_7',
    'chr_ax10_hybrid', 'auris_e180_hybrid', 'prius_xw50_hybrid']) {
    assert(families.includes(f), `missing ${f}`);
  }
  // U23: no 1.0 engines (tier X); megane4_12tce is P3
  for (const f of ['qashqai_j11', 'clio4', 'peugeot_308_t9_bluehdi', 'chr_ax20_hybrid', 'clio5_10tce_xtronic', 'taliant_10tce_xtronic',
    'sandero3_10tce_cvt', 'megane4_12tce']) {
    assert(!families.includes(f), `not on the list: ${f}`);
  }
  // U19 favourites after U23: the Corolla 1.8 Hybrid sedan / HB-TS, Clio 5 1.3 TCe and three Megane 4 engines
  eq(MODEL_WHITELIST.entries.filter((e) => e.fav).map((e) => e.family).sort(), [
    'clio5_13tce', 'corolla_e210_hb_ts_hybrid', 'corolla_e210_sedan_hybrid', 'megane4_13tce', 'megane4_15bluedci', 'megane4_15dci_110',
  ]);
  eq(MODEL_WHITELIST.priceBand, { min: 950000, max: 1300000 });
  assert(MODEL_WHITELIST.exclude.some((x) => x.words.includes('corolla cross')), 'Corolla Cross (X) not excluded');
  const engine10 = MODEL_WHITELIST.exclude.find((x) => x.id === 'engine_10_litre');
  assert(engine10 && ['1 0', '1 0tce', '999 cc'].every((w) => engine10.words.includes(w)), 'the 1.0 engines are not excluded (U23)');
  assert(Object.isFrozen(MODEL_WHITELIST.entries[0].words), 'the list is not frozen');
  eq(foldWords('Mégane 1.3 TCe İÇİN Şık-Çağ'), 'megane 1 3 tce icin sik cag');
  eq(rowText({ title: 'SAHİBİNDEN HATASIZ', url: detailUrl('1310352801') }).split(' ').slice(0, 10),
    ['sahibinden', 'hatasiz', 'ilan', 'vasita', 'otomobil', 'toyota', 'corolla', '1', '8', 'hybrid']);

  const S = (slug, id) => `https://www.sahibinden.com/ilan/vasita-otomobil-${slug}-${id}/detay`;
  const row = (title, url, year, price = '') => ({ key: (url.match(/(\d{5,})(?:\/detay)?\/?(?:$|\?)/) || [])[1] || '1', title, url, year, price });
  const brief = (m) => (m ? [m.family, m.tier, m.favourite] : null);
  // the row title alone may not name the model (sahibinden table): the link's words do
  eq(brief(matchModel(row('SAHİBİNDEN HATASIZ', S('toyota-corolla-1-8-hybrid-flame-x-pack', 1310352801), '2020'))),
    ['corolla_e210_sedan_hybrid', 'P1', true]);
  // U28 (2026-11-30 evening): a Corolla 1.5 row is never opened (the user never buys the 1.5 Dynamic Force)
  eq(brief(matchModel(row('Corolla 1.5 Vision', S('toyota-corolla-1-5-vision', 1310352806), '2021'))), null);
  eq(brief(matchModel(row('Corolla 1.6 Flame', S('toyota-corolla-1-6-flame', 1310352805), '2018'))), ['corolla_e170', 'P2', false]);
  eq(matchModel(row('Corolla temiz', S('toyota-corolla', 1310352830), '2020')).tier, 'P1', 'no engine word: best tier');
  eq(matchModel(row('Corolla temiz', S('toyota-corolla', 1310352830), '2020')).favourite, false, '... but not a favourite');
  eq(brief(matchModel({ key: '45794801', title: 'Renault Megane 1.3 TCe Touch EDC', year: '2020',
    url: 'https://www.arabam.com/ilan/galeriden-satilik-renault-megane-1-3-tce-touch/temiz-megane-edc/45794801' })), ['megane4_13tce', 'P1', true]);
  eq(brief(matchModel({ key: '45794803', title: 'Renault Clio 1.3 TCe EDC Touch', year: '2020',
    url: 'https://www.arabam.com/ilan/galeriden-satilik-renault-clio-1-3-tce-edc-touch/temiz-clio/45794803' })), ['clio5_13tce', 'P1', true]);
  // C-HR, Auris and Prius hybrids are P1 but no favourites (U23)
  eq(brief(matchModel(row('C-HR 1.8 Hybrid Flame', S('toyota-c-hr-1-8-hybrid-flame', 1310352850), '2019'))), ['chr_ax10_hybrid', 'P1', false]);
  // not on the list: Corolla Cross (X), Clio 4 years, a P3 model, a Corolla of a later model year, another make named
  eq(matchModel(row('Toyota Corolla Cross 1.8 Hybrid', S('toyota-corolla-cross-1-8-hybrid', 1310352840), '2022')), null);
  eq(matchModel(row('Clio 1.2 TCe EDC Touch', S('renault-clio-1-2-tce-edc-touch', 1310352841), '2017')), null);
  eq(matchModel(row('Peugeot 308 1.5 BlueHDi EAT8', S('peugeot-308-1-5-bluehdi', 1310352842), '2020')), null);
  eq(matchModel(row('Corolla Hybrid Dream', S('toyota-corolla-hybrid-dream', 1310352843), '2023')), null);
  eq(matchModel({ key: '1', title: 'Renault Fluence corolla ayarında', url: 'https://x.invalid/ilan/1', year: '2015' }), null);
  // price band and link
  eq(detailCheck(row('Corolla 1.6 Vision LPG yok', S('toyota-corolla-1-6-vision', 1310352810), '2017', '820.000 TL')).why, 'price');
  eq(detailCheck(row('Corolla 1.6 Vision', S('toyota-corolla-1-6-vision', 1310352802), '2019', '985.000 TL')).ok, true);
  eq(detailCheck({ key: '', url: 'x' }).why, 'link');
  eq(detailCheck(row('Peugeot 308', S('peugeot-308', 1310352842), '2020', '1.000.000 TL')).why, 'model');

  // the sahibinden-like fixture: 20 rows -> 9 to open (4 under 950.000 TL, 2 of model year 2023, 5 Corolla 1.5: U28)
  const rows = (await runOnFixture('results-sahibinden-like.html', extractListRows, [gozcuListOptions()])).rows;
  const items = queueItems(rows, { nowMs: 1000 });
  eq(items.length, 9); // U28: the 5 Corolla 1.5 rows are not opened any more
  eq(items.filter((i) => i.fav).map((i) => i.key.slice(-2)), ['01', '04', '07', '15', '18']);
  eq(Object.keys(items[0]), ['key', 'url', 'price', 'year', 'tier', 'fav', 'baseline', 'added', 'seq', 'tries'], 'no title kept (phones, names)');
});

const SAH_ROW_URL = (slug, id) => `https://www.sahibinden.com/ilan/vasita-otomobil-${slug}-${id}/detay`;
const ARB_ROW_URL = (slug, id) => `https://www.arabam.com/ilan/galeriden-satilik-${slug}/temiz/${id}`;

test('gozcu-plan: a 1.0 engine row is never opened (U23); 11.0, 1.05 and 10.000 km are no 1.0 engine', () => {
  const brief = (m) => (m ? [m.family, m.tier, m.favourite] : null);
  const clio10 = { key: '45794802', title: 'Renault Clio 1.0 TCe Joy X-Tronic', year: '2021', price: '1.050.000 TL',
    url: ARB_ROW_URL('renault-clio-1-0-tce-joy-x-tronic', 45794802) };
  eq([matchModel(clio10), detailCheck(clio10).why], [null, 'model']);
  // the link alone names the engine (a sahibinden table title may not), or the title gives the displacement
  eq(matchModel({ key: '1310352860', title: 'SAHİBİNDEN TEMİZ', year: '2021', url: SAH_ROW_URL('renault-clio-1-0-tce-joy-x-tronic', 1310352860) }), null);
  eq(matchModel({ key: '1310352861', title: 'Renault Clio 999 cc Turbo', year: '2020', url: SAH_ROW_URL('renault-clio', 1310352861) }), null);
  eq(matchModel({ key: '1310352862', title: 'Megane 1.0 TCe Joy', year: '2021', url: SAH_ROW_URL('renault-megane', 1310352862) }), null);
  // look-alikes stay on the list
  eq(brief(matchModel({ key: '45794804', title: 'Renault Megane 1.3 TCe Touch EDC', year: '2020',
    url: ARB_ROW_URL('renault-megane-1-3-tce-touch', 45794804) })), ['megane4_13tce', 'P1', true]);
  const hybrid = (key, title) => ({ key, title, year: '2021', price: '1.200.000 TL', url: SAH_ROW_URL('toyota-corolla-1-8-hybrid-flame', key) });
  for (const row of [hybrid('1310352863', 'Corolla 1.8 Hybrid Flame 11.0 inç ekran'), hybrid('1310352864', 'Corolla 1.8 Hybrid 1.05 milyon'),
    hybrid('1310352865', "Corolla 1.8 Hybrid 10.000 km'de")]) {
    eq(brief(matchModel(row)), ['corolla_e210_sedan_hybrid', 'P1', true], row.title);
  }
  eq(queueItems([clio10, hybrid('1310352863', 'Corolla 1.8 Hybrid Flame')], { nowMs: 1 }).map((i) => i.key), ['1310352863']);
});

test('gozcu-plan: a row above its model\'s km limit is not opened (U26); exactly at the limit or without km it is', () => {
  const hybrid = (km) => ({ key: '1310352870', title: 'Corolla 1.8 Hybrid Dream', year: '2020', price: '1.100.000 TL', km,
    url: SAH_ROW_URL('toyota-corolla-1-8-hybrid-dream', 1310352870) });
  const megane = (km) => ({ key: '45794810', title: 'Renault Megane 1.3 TCe Touch EDC', year: '2020', price: '1.050.000 TL', km,
    url: ARB_ROW_URL('renault-megane-1-3-tce-touch', 45794810) });
  const corolla16 = (km) => ({ key: '1310352871', title: 'Corolla 1.6 Vision', year: '2019', price: '985.000 TL', km,
    url: SAH_ROW_URL('toyota-corolla-1-6-vision', 1310352871) });
  // the Corolla 1.8 Hybrid: its favourite ceiling, 220,000 km (exempt from the 200,000 km rule)
  eq([matchModel(hybrid('')).kmMax, detailCheck(hybrid('220.001 km')).why, detailCheck(hybrid('220.000 km')).ok], [220000, 'km', true]);
  // the Clio 5 / Megane 4 favourites: a visible ❌ above 180,000 km
  eq([matchModel(megane('')).kmMax, detailCheck(megane('180.001 km')).why, detailCheck(megane('180.000 km')).ok], [180000, 'km', true]);
  // every other family: hidden above 200,000 km
  eq([matchModel(corolla16('')).kmMax, detailCheck(corolla16('200.001 km')).why, detailCheck(corolla16('200.000 km')).ok],
    [200000, 'km', true]);
  // no km on the row, or an implausible one (a misread price): opened
  eq([detailCheck(hybrid('')).ok, detailCheck(hybrid('-')).ok, detailCheck(hybrid('12.500.000 km')).ok], [true, true, true]);
  eq([rowKm({ km: '85.000 km' }), rowKm({ km: '' }), rowKm({ km: '2.000.001 km' }), rowKm({ kilometre: '12.345' }), rowKm({}),
    MAX_ROW_KM], [85000, null, null, 12345, null, 2_000_000]);
  // a Corolla row that names no engine may still be the hybrid: the highest limit of its families counts
  eq(matchModel({ key: '1310352872', title: 'Corolla temiz', year: '2020', url: SAH_ROW_URL('toyota-corolla', 1310352872) }).kmMax, 220000);
  // a list without km limits (an older whitelist): no km check
  const noLimits = { ...MODEL_WHITELIST, entries: MODEL_WHITELIST.entries.map(({ kmMax: _limit, ...e }) => e) };
  eq([matchModel(hybrid(''), noLimits).kmMax, detailCheck(hybrid('500.000 km'), noLimits).ok], [null, true]);
  // the queue never holds a row above its limit (rows.json then says detail_queued: false)
  eq(queueItems([hybrid('230.000 km'), megane('150.000 km'), corolla16('200.000 km')], { nowMs: 1 }).map((i) => i.key),
    ['45794810', '1310352871']);
});

test('gozcu-plan: reading order (news, favourites, P1, P2), 24 h queue, caps per refresh and per hour', async () => {
  const rows = (await runOnFixture('results-sahibinden-like.html', extractListRows, [gozcuListOptions()])).rows;
  const first = queueItems(rows.slice(0, 10), { nowMs: 1000, baseline: true });
  const news = queueItems(rows.slice(10), { nowMs: 2000 });
  const queue = mergeQueue([], [...first, ...news], { nowMs: 2000 });
  // U28: the fixture's five Corolla 1.5 rows (13, 17, 03, 06, 09) are no longer opened at all
  eq(queue.map((i) => i.key.slice(-2)), ['15', '18', '14', '19', '01', '04', '07', '02', '08']);
  eq([...queue].sort(queueOrder).map((i) => i.key), queue.map((i) => i.key));
  eq(mergeQueue(queue, [], { nowMs: 2000, max: 3 }).length, 3);
  eq(mergeQueue(queue, [], { nowMs: 1000 + GOZCU.detailQueueTtlMs + 1 }).map((i) => i.baseline), Array(4).fill(false), 'older than 24 h dropped'); // U28: 6 - 2
  eq(mergeQueue(queue, [{ ...queue[0], baseline: true, added: 3000 }], { nowMs: 3000 })[0], queue[0], 'one entry per listing, the older kept');
  eq(mergeQueue([{ key: 'x', url: 'javascript:alert(1)', added: 1 }, null, 'x'], [], { nowMs: 2 }), []);
  eq(pruneVisits([1, 2, 3_600_001, 'x', 7_200_000, 9_999_999_999], 7_200_000), [3_600_001, 7_200_000]);
  eq([
    detailBudget({ perRefresh: 3, perHour: 8, used: 0 }), detailBudget({ perRefresh: 3, perHour: 8, used: 6 }),
    detailBudget({ perRefresh: 2, perHour: 8, used: 9 }),
  ], [3, 2, 0]);
  eq(GOZCU_SITES.map((s) => [s.tag, s.intervalMin, s.detailsPerRefresh ?? GOZCU.detailsPerRefresh]),
    [['sahibinden', 20, 3], ['arabam', 20, 3]]);
  eq([GOZCU.detailsPerHour, GOZCU.visitGapMs, GOZCU.maxPages, GOZCU.detailPhotos, DETAIL_HEADER], [8, 20_000, 3, 6, 'Gözcü detay: evet']);
});

test('gozcu-plan: result pages 2-3 change only the page parameter of the saved URL (filters byte for byte)', () => {
  const [sah, arb] = GOZCU_SITES.map((s) => s.paging);
  eq(pageUrl(SAHIBINDEN_GOZCU_URL, sah, 2), `${SAHIBINDEN_GOZCU_URL}&pagingOffset=20`);
  eq(pageUrl(SAHIBINDEN_GOZCU_URL, sah, 3), `${SAHIBINDEN_GOZCU_URL}&pagingOffset=40`);
  eq(pageUrl('https://www.sahibinden.com/otomobil-toyota-corolla?pagingOffset=0&pagingSize=50&a5_max=1300000', sah, 2),
    'https://www.sahibinden.com/otomobil-toyota-corolla?pagingOffset=50&pagingSize=50&a5_max=1300000');
  eq(pageUrl('https://www.sahibinden.com/otomobil-toyota-corolla?a5_max=1300000#ust', sah, 2),
    'https://www.sahibinden.com/otomobil-toyota-corolla?a5_max=1300000&pagingOffset=20');
  eq(pageUrl(ARABAM_LIST_URL, arb, 2), `${ARABAM_LIST_URL}&page=2`);
  eq(pageUrl('https://www.arabam.com/ikinci-el/otomobil/renault-megane?take=50&page=1&sort=startedAt.desc&q=a+b', arb, 3),
    'https://www.arabam.com/ikinci-el/otomobil/renault-megane?take=50&page=3&sort=startedAt.desc&q=a+b');
  // a site entry without a page parameter (none any more since 1.3.1): never an invented parameter
  eq(pageUrl('https://www.arabam.com/ikinci-el/otomobil?sayfa=1', { step: 'page' }, 2), null);
  eq([pageUrl(SAHIBINDEN_GOZCU_URL, sah, 1), pageUrl('not a url', sah, 2), pageUrl(SAHIBINDEN_GOZCU_URL, undefined, 2)], [null, null, null]);
  eq([
    morePagesPossible(SAHIBINDEN_GOZCU_URL, sah, 20), morePagesPossible(SAHIBINDEN_GOZCU_URL, sah, 12), morePagesPossible(ARABAM_LIST_URL, arb, 30),
    morePagesPossible(ARABAM_LIST_URL, arb, 50), morePagesPossible('https://www.arabam.com/ikinci-el/otomobil?page=1', arb, 7),
    morePagesPossible(ARABAM_LIST_URL, arb, 0),
  ], [true, false, false, true, true, false]);
  eq([
    sameListing('https://www.sahibinden.com/ilan/vasita-x-1310352801/detay', '1310352801'),
    sameListing('https://www.sahibinden.com/ilan/vasita-x-13103528011/detay', '1310352801'),
    sameListing('https://www.arabam.com/ilan/galeriden-satilik-renault-clio/temiz/45794802', '45794802'),
    sameListing('https://www.sahibinden.com/otomobil', '1310352801'),
  ], [true, false, true, false]);
  eq(pageVerdict([{ kind: 'http', strong: true, detail: 'HTTP 404' }]), 'gone');
  eq(pageVerdict([{ kind: 'http', strong: true, detail: 'HTTP 403' }]), { kind: 'http', message: 'Hata sayfası (HTTP 403)' });
  eq(pageVerdict([{ kind: 'captcha', strong: false }, { kind: 'login', strong: false }]), null, 'weak signals are normal on a listing page');
  eq(pageVerdict([{ kind: 'http', strong: true, detail: 'HTTP 410' }, { kind: 'cloudflare', strong: true }]).kind, 'cloudflare');
  eq([...seenIds(['1|100', '2', '', '3|'])], ['1', '2', '3']);
});

test('gozcu-core: status file 1.3 (per tab interval, next refresh, listing pages read in the last hour and waiting)', () => {
  const w = (tabId, site, order, extra = {}) => ({ ...newWatch({ tabId, windowId: 1, site, url: `https://www.${site}.com/x`, nowIso: 'x', order }), ...extra });
  const status = buildStatus({
    watches: [w(9, 'arabam', 2), w(7, 'sahibinden', 1, { intervalMin: 15 })], settings: {}, capturedAt: 'x', reason: 'heartbeat',
    inHours: true, version: '1.3.1', nowMs: 0, alarms: new Map([[7, Date.UTC(2026, 10, 30, 9, 0)]]), visits: { sahibinden: 3 },
    waiting: { sahibinden: 11, arabam: 2 },
  });
  eq(status.interval_min, 15);
  eq(status.tabs.map((t) => [t.site, t.interval_min, t.next_refresh, t.details_1h, t.details_waiting]),
    [['sahibinden', 15, '2026-11-30T12:00:00+03:00', 3, 11], ['arabam', 20, null, 0, 2]]);
  eq(buildStatus({ watches: [], settings: {}, capturedAt: 'x', reason: 'stop', inHours: true, version: '1.3.1', nowMs: 0 }).interval_min, null);
});

test('gozcu detail: new rows of the model list are opened in the same tab, read like a manual capture (plus a screenshot of the top, no clicks), then back to the search', async () => {
  const fx = await gozcuSetup({
    whitelist: MODEL_WHITELIST, limits: { visitGapMs: 40 },
    fake: {
      navigateFixture: openListings(),
      afterReload: (f, n) => (n === 1 ? addNewRows(f.contentDocument, ['1310352893', '1310352892', '1310352891']) : undefined),
    },
  });
  await fx.gozcu.start(7, 3);
  eq(fx.state.navigations.length, 0, 'the first scan opens no listing page');
  eq((await loadQueue(fx.api, 'sahibinden')).length, 9, "the first scan's rows of the model list wait"); // U28: 14 - 5 Corolla 1.5
  const before = captureFolders(fx.state).length;
  const funcs = fx.state.scriptFuncs.length;
  const res = await fx.gozcu.refreshNow(7);
  eq(res, { ok: true, level: 'ok', message: 'Yenilendi: 3 yeni ilan satırı gönderildi; 3 ilan sayfası okundu.', state: 'izleniyor' });
  const ids = ['1310352893', '1310352892', '1310352891'];
  eq(fx.state.navigations.map((n) => n.url), [...ids.map((id) => detailUrl(id)), SAHIBINDEN_GOZCU_URL], 'the news first (3 on sahibinden), then back');
  const starts = [fx.state.reloads[0].at, ...fx.state.navigations.map((n) => n.at)];
  for (let i = 1; i < starts.length; i += 1) assert(starts[i] - starts[i - 1] >= 40, `page ${i} opened ${starts[i] - starts[i - 1]} ms after the previous`);
  eq(fx.state.scriptFuncs.slice(funcs), ['detectWall', 'extractListRows',
    ...Array(3).fill(['detectWall', 'extractPage', 'extractPhotos', 'focusSection', 'focusSection']).flat(), 'detectWall'],
  'a wall check on every page before it is read; then the screenshots (top, damage section)');
  eq(fx.state.captures.map((c) => [c.windowId, c.options, c.scrollY]), Array(3).fill([3, { format: 'jpeg', quality: 70 }, 0]),
    '1.3.2: one screenshot per page, its top (the damage tab of the fixture is closed and stays closed)');

  const added = captureFolders(fx.state).slice(before);
  eq(added.map((f) => f.folder), ['20261129-213006_sahibinden', '20261129-213005_sahibinden_1310352893',
    '20261129-213006_sahibinden_1310352892', '20261129-213007_sahibinden_1310352891']);
  eq(JSON.parse(fileText(added[0].files.at(-2))).map((r) => [r.listing_id, r.detail_queued]), ids.map((id) => [id, true]),
    'rows.json says which rows wait for their listing page');
  const baselineRows = JSON.parse(fileText(captureFolders(fx.state)[0].files.find((f) => f.name === 'rows.json')));
  eq(baselineRows.filter((r) => r.detail_queued).length, 9, 'first scan: 9 of 20 rows (4 under 950.000 TL, 2 of 2023, 5 Corolla 1.5: U28)');
  const detail = added[1];
  eq(detail.files.map((f) => f.name), ['sayfa.txt', 'foto-01.png', 'foto-02.png', 'foto-03.png', 'foto-04.jpg', 'foto-05.png', 'foto-06.png',
    'foto-91.jpg', 'meta.json']);
  const metaDownload = fx.state.downloads.find((d) => d.filename.endsWith(`${detail.folder}/meta.json`));
  for (const f of detail.files.slice(0, -1)) assert(fx.state.items.get(f.id).completedAt <= metaDownload.at, `${f.name} after meta.json`);

  const text = fileText(detail.files[0]);
  eq(text.split('\n').slice(0, 11), [
    `URL: ${detailUrl('1310352893')}`, 'Başlık: Toyota Corolla 1.8 Hybrid Flame X-Pack 2020 - Gözcü Detay Test İlanı',
    'Yakalama zamanı: 2026-11-29T21:30:05+03:00', 'Kullanıcı notu: -', 'Site: sahibinden', 'İlan no: 1310352893', 'Sayfa türü: ilan',
    'Gözcü detay: evet', `Satır URL: ${detailUrl('1310352893')}`, '', '--- SAYFA METNİ ---',
  ]);
  for (const s of ['--- GİZLİ BÖLÜMLER ---', 'Lokal Boyalı Parçalar', '--- HASAR ŞEMASI (sayfa kodundan) ---', 'Sağ Arka Kapı: Lokal boyalı',
    'Motor Kaputu: Orijinal', 'Tavan: Orijinal', 'Arka Tampon: Boyalı', '--- ALANLAR ---', 'Kimden: Sahibinden', 'Tramer kaydı 12.500 TL',
    '--- RAPOR BAĞLANTILARI ---', `${location.origin}/tests/fixtures/files/ekspertiz-1310352891.pdf`, PHONE_PLACEHOLDER]) {
    assert(text.includes(s), `sayfa.txt lacks: ${s}`);
  }
  for (const s of ['123 45 67', 'TELEFON-GOSTERILDI', LIST_MARKER, 'Gözcü: evet']) assert(!text.includes(s), `sayfa.txt has: ${s}`);

  const meta = JSON.parse(fileText(detail.files.at(-1)));
  eq(Object.keys(meta), META_KEYS);
  eq([meta.capture_id, meta.url, meta.site, meta.listing_id, meta.note, meta.extension_version],
    [detail.folder, detailUrl('1310352893'), 'sahibinden', '1310352893', '', '1.3.3']);
  eq(meta.files.map((f) => [f.name, f.kind, f.screenshot]), [['sayfa.txt', 'text', undefined],
    ...[1, 2, 3, 4, 5, 6].map((n) => [`foto-0${n}.png`, 'photo', undefined]), ['foto-91.jpg', 'photo', 'top']]);
  eq(meta.files[4].url, galleryUrl('big/foto-04-mimepng.jpg'), 'the .jpg answered as image/png is saved as .png');
  eq([meta.report_links, meta.errors], [[`${location.origin}/tests/fixtures/files/ekspertiz-1310352891.pdf`], []]);
  assert(!JSON.stringify(meta.json_ld).includes('111 22 33'), 'JSON-LD phone kept');

  eq(fx.tab.url, SAHIBINDEN_GOZCU_URL, 'the tab is back on the saved search');
  const [w] = await loadWatches(fx.api);
  eq([w.state, w.away, w.url, w.lastRows], ['izleniyor', null, SAHIBINDEN_GOZCU_URL, 23]);
  eq([(await loadQueue(fx.api, 'sahibinden')).length, (await loadVisits(fx.api, 'sahibinden')).length], [9, 3]); // U28
  await fx.gozcu.onAlarm({ name: GOZCU.heartbeatAlarm });
  const durum = statusOf(captureFolders(fx.state).at(-1));
  eq([durum.reason, durum.tabs[0].details_1h, durum.tabs[0].details_waiting], ['heartbeat', 3, 9]); // U28
});

test('gozcu detail: at most 3 listing pages per refresh, 8 per site per hour; the rest waits', async () => {
  let clock = FIXED_DATE;
  const fx = await gozcuSetup({ whitelist: MODEL_WHITELIST, clock: () => clock, limits: { detailPhotos: 0 }, fake: { navigateFixture: openListings() } });
  await fx.gozcu.start(7, 3);
  const opened = () => fx.state.navigations.filter((n) => /\/ilan\//.test(n.url)).length;
  const counts = [];
  for (let i = 0; i < 4; i += 1) {
    const before = opened();
    await fx.gozcu.onAlarm({ name: 'gozcu-tab-7' });
    counts.push(opened() - before);
  }
  eq(counts, [3, 3, 2, 0], '3 + 3 + 2 = 8 in one hour, then none');
  eq([(await loadVisits(fx.api, 'sahibinden')).length, (await loadQueue(fx.api, 'sahibinden')).length], [8, 1]); // U28: 5 Corolla 1.5 rows fewer
  eq(fx.state.navigations.at(-1).url, SAHIBINDEN_GOZCU_URL, 'nothing opened in the 4th refresh: nothing to come back from');
  eq(fx.state.navigations.length, 8 + 3);
  eq(captureFolders(fx.state).filter((f) => /_sahibinden_\d+$/.test(f.folder)).map((f) => f.files.map((x) => x.name)),
    Array(8).fill(['sayfa.txt', 'foto-91.jpg', 'meta.json']), 'the screenshot of each page (1.3.2) adds no page and no visit');
  clock = new Date(FIXED_DATE.getTime() + 61 * 60_000);
  const before = opened();
  await fx.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  eq(opened() - before, 1, 'an hour later: the one row left (U28: 5 Corolla 1.5 rows are never queued)');
});

test('gozcu detail: a wall on a listing page stops the tab and is reported; the restart goes back to the search', async () => {
  const fx = await gozcuSetup({
    whitelist: MODEL_WHITELIST,
    fake: { navigateFixture: (url, n) => (/\/ilan\//.test(url) ? (n === 1 ? 'wall-cloudflare.html' : 'listing-gozcu-detail.html') : 'results-sahibinden-like.html') },
  });
  await fx.gozcu.start(7, 3);
  await fx.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  let [w] = await loadWatches(fx.api);
  const error = `${WALL_MESSAGES.cloudflare} (ilan sayfasında)`;
  eq([w.state, w.errorCode, w.error, w.away], ['dogrulama_bekliyor', 'cloudflare', error, detailUrl('1310352801')]);
  eq(fx.state.navigations.length, 1, 'stopped on the wall: no other listing, no way back');
  eq(fx.state.alarms.has('gozcu-tab-7'), false);
  eq(fx.state.scriptFuncs.slice(-1), ['detectWall'], 'a wall page is never read');
  const folders = captureFolders(fx.state);
  eq(folders.filter((f) => /_sahibinden_\d+$/.test(f.folder)).length, 0);
  const durum = statusOf(folders.at(-1));
  eq([durum.reason, durum.tabs[0].state, durum.tabs[0].error], ['state_change', 'dogrulama_bekliyor', error]);
  assert((await loadQueue(fx.api, 'sahibinden')).some((i) => i.key === '1310352801'), 'the unread listing left the queue');
  // The user solves it in the tab and restarts: back to the saved search, no new baseline.
  const res = await fx.gozcu.start(7, 3);
  eq([res.ok, res.state, res.message], [true, 'izleniyor', 'İzleniyor: 20 satır, hepsi daha önce görülmüş. Her 20 dakikada yenilenecek.']);
  eq(fx.state.navigations.at(-1).url, SAHIBINDEN_GOZCU_URL);
  [w] = await loadWatches(fx.api);
  eq([w.state, w.away, w.baselineDone, w.url], ['izleniyor', null, true, SAHIBINDEN_GOZCU_URL]);
  eq(fx.state.alarms.has('gozcu-tab-7'), true);
});

test('gozcu detail: a removed listing (HTTP 404, redirect away) is skipped without stopping the tab', async () => {
  const fx = await gozcuSetup({
    whitelist: MODEL_WHITELIST, limits: { detailPhotos: 0 },
    fake: {
      navigateFixture: (url, n) => (/\/ilan\//.test(url) ? (n === 1 ? 'yok-boyle-bir-sayfa.html' : 'listing-gozcu-detail.html') : 'results-sahibinden-like.html'),
      afterNavigate: (f, url, n, tab) => {
        if (n === 2) tab.url = `${location.origin}/otomobil-toyota-corolla`; // the site sent the second one to a search page
      },
    },
  });
  await fx.gozcu.start(7, 3);
  await fx.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  eq(fx.state.navigations.map((n) => n.url), [detailUrl('1310352801'), detailUrl('1310352804', 'toyota-corolla-1-8-hybrid-dream'),
    detailUrl('1310352807'), SAHIBINDEN_GOZCU_URL]);
  eq(captureFolders(fx.state).filter((f) => /_sahibinden_\d+$/.test(f.folder)).map((f) => f.folder), ['20261129-213005_sahibinden_1310352807']);
  const [w] = await loadWatches(fx.api);
  eq([w.state, w.away, fx.state.alarms.has('gozcu-tab-7')], ['izleniyor', null, true]);
  eq((await loadQueue(fx.api, 'sahibinden')).length, 6, 'gone listings are not tried again'); // U28: 5 Corolla 1.5 rows fewer
});

test('gozcu paging: page 1 all new -> page 2 up to the first seen row, page 3 only after a full new page 2, never more; back to page 1', async () => {
  const ids = (from, n) => Array.from({ length: n }, (_, i) => String(1310353000 + from + i));
  const fx = await gozcuSetup({
    limits: { visitGapMs: 30 },
    fake: {
      afterReload: (f, n) => (n === 1 ? setRowIds(f.contentDocument, ids(0, 20)) : undefined),
      navigateFixture: () => 'results-sahibinden-like.html',
      afterNavigate: (f, url) => (/pagingOffset=20/.test(url) ? setRowIds(f.contentDocument, ids(20, 2)) : undefined),
    },
  });
  await fx.gozcu.start(7, 3);
  const before = captureFolders(fx.state).length;
  const res = await fx.gozcu.refreshNow(7);
  eq(res.message, 'Yenilendi: 22 yeni ilan satırı gönderildi; 2 sonuç sayfası okundu.');
  const page2Url = `${SAHIBINDEN_GOZCU_URL}&pagingOffset=20`;
  eq(fx.state.navigations.map((n) => n.url), [page2Url, SAHIBINDEN_GOZCU_URL], 'page 2, then back to page 1 (no page 3)');
  assert(fx.state.navigations[0].at - fx.state.reloads[0].at >= 30, 'page 2 opened too soon');
  const added = captureFolders(fx.state).slice(before);
  eq(added.map((f) => f.folder), ['20261129-213006_sahibinden', '20261129-213007_sahibinden']);
  eq(listLines(fileText(added[0].files[0])).length, 20);
  const page2 = fileText(added[1].files[0]);
  assert(page2.startsWith(`URL: ${page2Url}\n`) && page2.includes('\nGözcü: evet\n') && !page2.includes('Gözcü ilk tarama'), page2.slice(0, 300));
  eq(listLines(page2).map((r) => r.match(/-(\d{10})\/detay/)[1]), ids(20, 2), 'the rows before the first one seen before (1310352803)');
  eq(JSON.parse(fileText(added[1].files.at(-1))).url, page2Url);
  const [w] = await loadWatches(fx.api);
  eq([w.state, w.url, w.away, w.lastRows, hitsTotal(w.hits, FIXED_DATE.getTime())], ['izleniyor', SAHIBINDEN_GOZCU_URL, null, 20, 22]);
  assert((await loadSeen(fx.api, 'sahibinden')).some((s) => s.startsWith('1310353021|')), 'page 2 rows not marked as seen');

  // with the model list and a running clock, one refresh's rows keep page order in the queue (page 2 is older news)
  let tick = 0;
  const fxq = await gozcuSetup({
    whitelist: MODEL_WHITELIST, clock: () => new Date(FIXED_DATE.getTime() + (tick++) * 1000), limits: { detailsPerHour: 0 },
    fake: {
      afterReload: (f, n) => (n === 1 ? setRowIds(f.contentDocument, ids(500, 20)) : undefined),
      navigateFixture: () => 'results-sahibinden-like.html',
      afterNavigate: (f, url) => (/pagingOffset=20/.test(url) ? setRowIds(f.contentDocument, ids(520, 2)) : undefined),
    },
  });
  await fxq.gozcu.start(7, 3);
  await fxq.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  eq((await loadQueue(fxq.api, 'sahibinden')).filter((i) => !i.baseline).slice(0, 6).map((i) => i.key),
    ['1310353500', '1310353503', '1310353506', '1310353514', '1310353517', '1310353520'], 'favourites of page 1, then of page 2');

  // page 2 entirely new as well: page 3, and never a 4th page
  const fx3 = await gozcuSetup({
    fake: {
      afterReload: (f, n) => (n === 1 ? setRowIds(f.contentDocument, ids(100, 20)) : undefined),
      navigateFixture: () => 'results-sahibinden-like.html',
      afterNavigate: (f, url) => {
        if (/pagingOffset=20/.test(url)) setRowIds(f.contentDocument, ids(200, 20));
        if (/pagingOffset=40/.test(url)) setRowIds(f.contentDocument, ids(300, 20));
      },
    },
  });
  await fx3.gozcu.start(7, 3);
  await fx3.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  eq(fx3.state.navigations.map((n) => n.url), [page2Url, `${SAHIBINDEN_GOZCU_URL}&pagingOffset=40`, SAHIBINDEN_GOZCU_URL]);
  eq(hitsTotal((await loadWatches(fx3.api))[0].hits, FIXED_DATE.getTime()), 60);

  // a wall on page 2 stops the tab there (page 1's rows were already sent)
  const fxw = await gozcuSetup({
    fake: {
      afterReload: (f, n) => (n === 1 ? setRowIds(f.contentDocument, ids(400, 20)) : undefined),
      navigateFixture: (url) => (/pagingOffset/.test(url) ? 'wall-turnstile.html' : 'results-sahibinden-like.html'),
    },
  });
  await fxw.gozcu.start(7, 3);
  await fxw.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  const [ww] = await loadWatches(fxw.api);
  eq([ww.state, ww.errorCode, ww.error], ['dogrulama_bekliyor', 'turnstile', `${WALL_MESSAGES.turnstile} (2. sonuç sayfası)`]);
  eq(fxw.state.navigations.length, 1, 'no way back past a wall');
  eq(captureFolders(fxw.state).filter((f) => /_sahibinden$/.test(f.folder)).length, 2, 'baseline + the new page 1');
});

test('gozcu: after the update to 1.3 the watched tabs and stored lists of the two removed sites are deleted', async () => {
  const fx = await gozcuSetup({ fake: { extraTabs: [{ id: 8, url: 'https://www.example.invalid/arama?x=1' }] } });
  await fx.gozcu.start(7, 3);
  const [own] = await loadWatches(fx.api);
  const gone = { ...own, tabId: 8, site: 'eskisite', url: 'https://www.example.invalid/arama?x=1', order: 2 };
  await fx.api.storage.local.set({
    gozcuTabs: [own, gone], gozcuSeen_eskisite: ['1|100'], gozcuQueue_eskisite: [], gozcuVisits_eskisite: [1],
  });
  await fx.api.alarms.create('gozcu-tab-8', { delayInMinutes: 5 });
  await fx.gozcu.reconcile('installed', { fresh: true });
  eq((await loadWatches(fx.api)).map((w) => [w.tabId, w.site]), [[7, 'sahibinden']]);
  const stored = await fx.api.storage.local.get(null);
  eq(Object.keys(stored).filter((k) => k.includes('eskisite')), []);
  assert('gozcuSeen_sahibinden' in stored, 'a watched site lost its seen list');
  eq([fx.state.alarms.has('gozcu-tab-8'), fx.state.alarms.has('gozcu-tab-7')], [false, true]);
  const durum = statusOf(captureFolders(fx.state).at(-1));
  eq([durum.reason, durum.tabs.map((t) => t.site)], ['installed', ['sahibinden']]);
});

test('gozcu: 1.3.1 (U22) deletes the stored Borusan Next and Spoticar watches, alarms and lists after the update and at a browser start', async () => {
  // What 1.3.0 left in a profile: a sahibinden watch plus one watched tab on each of the two sites U22 removed.
  const removed = [
    { tabId: 8, site: 'borusannext', url: 'https://www.borusannext.com/araba-al?marka=toyota&sayfa=1' },
    { tabId: 9, site: 'spoticar', url: 'https://www.spoticar.com.tr/ikinci-el-araclar?page=1&sort=relevance' },
  ];
  const nowIso = '2026-11-29T20:00:00+03:00';
  const seed = async (f) => {
    const own = { ...newWatch({ tabId: 7, windowId: 3, site: 'sahibinden', url: SAHIBINDEN_GOZCU_URL, nowIso, order: 1 }), baselineDone: true, lastRows: 20 };
    const old = removed.map(({ tabId, site, url }, i) => ({
      ...newWatch({ tabId, windowId: 3, site, url, nowIso, order: i + 2, intervalMin: 45 }), baselineDone: true, lastRows: 12,
    }));
    const lists = {};
    for (const { site, url } of removed) {
      lists[`gozcuSeen_${site}`] = ['541499|1050000', '541500'];
      lists[`gozcuQueue_${site}`] = [{ key: '541499', url, price: '1.050.000 TL', year: '2020', tier: 'P1', fav: true, baseline: false,
        added: FIXED_DATE.getTime(), seq: 0, tries: 0 }];
      lists[`gozcuVisits_${site}`] = [FIXED_DATE.getTime() - 60_000];
    }
    await f.api.storage.local.set({ gozcuTabs: [own, ...old], gozcuSeen_sahibinden: ['1310352801|990000'], ...lists });
    for (const tabId of [7, 8, 9]) await f.api.alarms.create(`gozcu-tab-${tabId}`, { delayInMinutes: 20 });
  };
  const events = [
    ['installed', (f) => f.api.runtime.onInstalled.emit({ reason: 'update', previousVersion: '1.3.0' })],
    ['startup', (f) => f.api.runtime.onStartup.emit()],
  ];
  for (const [reason, fire] of events) {
    await loadFixture('results-sahibinden-like.html');
    const f = createFakeChrome({
      frame, tabUrl: SAHIBINDEN_GOZCU_URL, hrefOverride: (t) => t.url, granted: [SAHIBINDEN_ORIGIN],
      extraTabs: removed.map(({ tabId, url }) => ({ id: tabId, url })),
    });
    const { lock } = startWorker(f.api, { now: () => FIXED_DATE, gozcu: { now: () => FIXED_DATE, limits: FAST, whitelist: NO_MODELS } });
    await seed(f);
    fire(f);
    await waitFor(async () => !lock.holder && !lock.waiting && (await loadWatches(f.api)).length === 1);
    eq((await loadWatches(f.api)).map((w) => [w.tabId, w.site, w.state]), [[7, 'sahibinden', 'izleniyor']], reason);
    const stored = await f.api.storage.local.get(null);
    eq(Object.keys(stored).filter((k) => /borusannext|spoticar/.test(k)), [], `${reason}: a list of a removed site was kept`);
    assert('gozcuSeen_sahibinden' in stored, `${reason}: the watched site lost its seen list`);
    eq(['gozcu-tab-7', 'gozcu-tab-8', 'gozcu-tab-9'].map((a) => f.state.alarms.has(a)), [true, false, false], reason);
    const durum = statusOf(captureFolders(f.state).at(-1));
    eq([durum.reason, durum.tabs.map((t) => t.site), durum.extension_version, durum.updated_from],
      [reason, ['sahibinden'], '1.3.3', reason === 'installed' ? '1.3.0' : null]);
  }
});

test('gozcu detail: a tab the Gözcü left on a listing page (worker stopped midway) is brought back at the next refresh', async () => {
  const fx = await gozcuSetup({ fake: { navigateFixture: () => 'results-sahibinden-like.html' } });
  await fx.gozcu.start(7, 3);
  const watches = await loadWatches(fx.api);
  const away = detailUrl('1310352804', 'toyota-corolla-1-8-hybrid-dream');
  watches[0].away = away;
  await fx.api.storage.local.set({ gozcuTabs: watches });
  fx.tab.url = away;
  await fx.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  eq([fx.state.navigations.map((n) => n.url), fx.state.reloads.length], [[SAHIBINDEN_GOZCU_URL], 0], 'the way back loaded the search once');
  let [w] = await loadWatches(fx.api);
  eq([w.state, w.away, w.lastRows], ['izleniyor', null, 20]);
  // a listing the user opened himself is never navigated away from
  fx.tab.url = detailUrl('1310359999', 'baska-bir-ilan');
  await fx.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  [w] = await loadWatches(fx.api);
  eq([w.state, w.errorCode, fx.state.navigations.length], ['hata', 'moved', 1]);
});

// ---------------------------------------------------------------- Gözcü 1.3.2: page screenshots, self-update

/** Run an injected function on the page that is in the frame now (no fixture load). */
async function runOnFrame(func, args) {
  const { api } = createFakeChrome({ frame, tabUrl: 'http://127.0.0.1/' });
  const [{ result }] = await api.scripting.executeScript({ target: { tabId: 7 }, func, args });
  return result;
}

test('screenshots (1.3.3): a one-colour picture (minimized window, locked screen, nothing painted) is blank; a page with a few lines of text is not', async () => {
  for (const color of ['#000000', '#ffffff', '#1f2933']) eq(await isBlankShot(makeBlankJpeg(color)), true, color);
  eq(await isBlankShot(makeBlankJpeg('#000000', 12)), true, 'a few stray pixels (a mouse pointer) do not make a page');
  eq(await isBlankShot(makeJpeg('shot 1 y=0')), false, 'the fake screenshot with its text');
  // a sparse damage section: six short lines of text on white
  const canvas = document.createElement('canvas');
  canvas.width = 1200;
  canvas.height = 700;
  const ctx = canvas.getContext('2d');
  ctx.fillStyle = '#ffffff';
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.fillStyle = '#000000';
  ctx.font = '18px sans-serif';
  ['Lokal Boyalı Parçalar', 'Sağ Arka Kapı', 'Boyalı Parçalar', 'Arka Tampon', 'Değişen Parçalar', 'Yok']
    .forEach((line, i) => ctx.fillText(line, 40, 300 + i * 26));
  eq(await isBlankShot(canvas.toDataURL('image/jpeg', 0.7)), false, 'six lines of text on white');
  eq(await isBlankShot('not a picture'), true);
});

test('focusSection (1.3.2): the damage section a page shows (diagram, title, report viewer) comes into view; a closed tab, a tab button or a link never', async () => {
  const brief = (r) => [r.found, r.kind, r.label, r.inView, r.moved, r.errors];
  // sahibinden-like: the damage tab is closed, its button and the header menu's "Araç Hasar Sorgula" are no targets
  eq(brief(await runOnFixture('listing-sahibinden-like.html', focusSection, [sectionOptions()])), [false, '', '', false, false, []]);
  eq(brief(await runOnFixture('listing-gozcu-detail.html', focusSection, [sectionOptions()])), [false, '', '', false, false, []]);
  // arabam-like: a visible "Boya - Değişen" heading already on the first screen: nothing to scroll
  eq(brief(await runOnFixture('listing-arabam-like.html', focusSection, [sectionOptions()])), [true, 'title', 'Boya - Değişen', true, false, []]);
  // the same heading far down: brought into view near the top (its text follows it); 'top' scrolls back
  let doc = frame.contentDocument;
  const gap = doc.createElement('div');
  gap.style.height = '2000px';
  doc.querySelector('h2').before(gap);
  eq(brief(await runOnFrame(focusSection, [sectionOptions()])), [true, 'title', 'Boya - Değişen', false, true, []]);
  const heading = doc.querySelector('h2').getBoundingClientRect();
  assert(frame.contentWindow.scrollY > 1000 && heading.top >= 0 && heading.bottom <= frame.contentWindow.innerHeight,
    `heading at ${heading.top}..${heading.bottom}, scrollY ${frame.contentWindow.scrollY}`);
  eq(brief(await runOnFrame(focusSection, [{ action: 'top' }])), [true, 'top', '', false, true, []]);
  eq(frame.contentWindow.scrollY, 0);
  // without the heading: the embedded ekspertiz report viewer
  doc.querySelector('h2').remove();
  eq(brief(await runOnFrame(focusSection, [sectionOptions()])).slice(0, 3), [true, 'report', 'Ekspertiz raporu']);
  // the paint diagram of an opened damage tab, below the fold: the whole section is centred
  await loadFixture('listing-gozcu-detail.html');
  doc = frame.contentDocument;
  const panel = doc.getElementById('damage-tab');
  panel.style.display = 'block';
  const space = doc.createElement('div');
  space.style.height = '1500px';
  panel.before(space);
  eq(brief(await runOnFrame(focusSection, [sectionOptions()])), [true, 'diagram', '9 parça', false, true, []]);
  const box = panel.getBoundingClientRect();
  assert(box.top >= 0 && box.bottom <= frame.contentWindow.innerHeight, `damage section at ${box.top}..${box.bottom}`);
  eq(doc.getElementById('phone-out').textContent, '', 'nothing clicked');
});

test('gozcu detail (1.3.2): screenshots of the top and of the damage section (foto-91 / foto-92, kind photo), scrolled into view without a click or another page load; without a damage section only the top', async () => {
  const clicks = [];
  const fx = await gozcuSetup({
    whitelist: MODEL_WHITELIST, limits: { shotSettleMs: 5 },
    fake: {
      navigateFixture: openListings(),
      afterReload: (f, n) => (n === 1 ? addNewRows(f.contentDocument, ['1310352893', '1310352892', '1310352891']) : undefined),
      afterNavigate: (f, url, n) => {
        if (!/\/ilan\//.test(url)) return;
        const doc = f.contentDocument;
        doc.addEventListener('click', (e) => clicks.push(e.target.id || e.target.localName), true);
        const panel = doc.getElementById('damage-tab');
        if (n === 1) {
          // page 1: the damage section is shown, below the fold
          panel.style.display = 'block';
          const gap = doc.createElement('div');
          gap.style.height = '1500px';
          panel.before(gap);
        } else if (n === 3) {
          // page 3: shown at the very top, so the first screenshot has it already
          panel.style.display = 'block';
          doc.querySelector('main').prepend(panel);
        }
        // page 2: the fixture's closed damage tab stays closed: no damage section to show
      },
    },
  });
  await fx.gozcu.start(7, 3);
  const before = captureFolders(fx.state).length;
  const funcs = fx.state.scriptFuncs.length;
  const res = await fx.gozcu.refreshNow(7);
  eq(res.message, 'Yenilendi: 3 yeni ilan satırı gönderildi; 3 ilan sayfası okundu.');
  const ids = ['1310352893', '1310352892', '1310352891'];
  eq([fx.state.reloads.length, fx.state.navigations.map((n) => n.url)], [1, [...ids.map((id) => detailUrl(id)), SAHIBINDEN_GOZCU_URL]],
    'the screenshots load no page');
  eq(clicks, [], 'nothing clicked');
  eq(fx.state.scriptFuncs.slice(funcs).filter((n) => n === 'focusSection').length, 6, 'the top and the damage section of each page');
  const jpeg70 = { format: 'jpeg', quality: 70 };
  eq(fx.state.captures.map((c) => [c.windowId, c.options, c.scrollY > 0]), [
    [3, jpeg70, false], [3, jpeg70, true], // page 1: the top, then the damage section further down
    [3, jpeg70, false], // page 2: no damage section shown
    [3, jpeg70, false], // page 3: the damage section is on the first screenshot
  ]);
  const details = captureFolders(fx.state).slice(before).filter((f) => /_sahibinden_\d+$/.test(f.folder));
  eq(details.map((f) => f.files.map((x) => x.name).filter((n) => /^foto-9\d/.test(n))), [['foto-91.jpg', 'foto-92.jpg'], ['foto-91.jpg'], ['foto-91.jpg']]);
  for (const f of details) {
    eq(f.files.at(-1).name, 'meta.json', f.folder);
    for (const x of f.files.filter((y) => /^foto-9\d/.test(y.name))) assert(x.url.startsWith('data:image/jpeg;base64,'), `${f.folder}/${x.name}`);
  }
  const meta = JSON.parse(fileText(details[0].files.at(-1)));
  eq(meta.files.filter((x) => x.kind === 'photo').map((x) => [x.name, x.screenshot]), [
    ...[1, 2, 3, 4, 5, 6].map((n) => [`foto-0${n}.png`, undefined]), ['foto-91.jpg', 'top'], ['foto-92.jpg', 'damage'],
  ]);
  assert(meta.files.slice(-2).every((x) => x.bytes > 0 && !('url' in x)), JSON.stringify(meta.files.slice(-2)));
  eq(meta.errors, []);
  // The app's photo pattern (src/kelepir/ingest/capture.py _PHOTO_RE): the names are photos, "foto-ss-01" would not be.
  const appPhoto = /^foto-(\d{1,3})(?: \(\d+\))?\.(?:jpe?g|png|webp|gif|avif|bmp|heic|heif)$/i;
  eq([SHOT_FILES, Object.values(SHOT_FILES).every((n) => appPhoto.test(n)), appPhoto.test('foto-ss-01.jpg')],
    [{ top: 'foto-91.jpg', damage: 'foto-92.jpg', ekspertiz: 'foto-93.jpg' }, true, false]);
  eq([fx.tab.url, (await loadWatches(fx.api))[0].state], [SAHIBINDEN_GOZCU_URL, 'izleniyor']);
});

test('gozcu detail (1.3.3): with the optional <all_urls> grant (popup button) every listing page is photographed, its tab and window brought to the front and left there; without it only after a click on the icon in that tab (activeTab); no grant, a tab that cannot come forward or a blank picture: a warning; the status says screenshot_permission', async () => {
  // strictCapture: captureVisibleTab applies Chrome's rule (<all_urls> or the tab's activeTab grant; the site permission is not enough)
  const setup = (granted, fake = {}) => gozcuSetup({
    whitelist: MODEL_WHITELIST, granted, limits: { detailPhotos: 0 }, fake: { navigateFixture: openListings(), strictCapture: true, ...fake },
  });
  const details = (fx) => captureFolders(fx.state).filter((f) => /_sahibinden_\d+$/.test(f.folder));
  const shots = (fx) => details(fx).map((f) => f.files.filter((x) => /^foto-9\d/.test(x.name)).map((x) => x.name));
  const errorsOf = (fx) => details(fx).map((f) => JSON.parse(fileText(f.files.at(-1))).errors);
  const lastStatus = (fx) => statusOf(captureFolders(fx.state).filter((f) => f.folder.endsWith('_gozcu-durum')).at(-1));
  const three = (x) => Array(3).fill(x);

  // Not granted, no click on the icon in that tab: Chrome refuses. The top is tried once per page, the damage section never.
  const none = await setup([SAHIBINDEN_ORIGIN]);
  await none.gozcu.start(7, 3);
  eq(lastStatus(none).screenshot_permission, false);
  let funcs = none.state.scriptFuncs.length;
  await none.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  eq([shots(none), none.state.captures.length], [three([]), 0]);
  const warning = errorsOf(none)[0][0];
  assert(warning.startsWith('Ekran görüntüsü alınamadı: Chrome izni yok (Kelepir → Gözcü → "Ekran görüntüsü iznini ver"'), warning);
  eq(errorsOf(none), three([warning]));
  eq(none.state.scriptFuncs.slice(funcs).filter((n) => n === 'focusSection').length, 3, 'only the top of each page');
  eq([(await loadWatches(none.api))[0].state, none.state.navigations.at(-1).url], ['izleniyor', SAHIBINDEN_GOZCU_URL]);

  // Not granted, but the user clicked the icon in that tab (activeTab grant): the fallback works.
  const click = await setup([SAHIBINDEN_ORIGIN]);
  click.state.activeTabGrants.add(7);
  await click.gozcu.start(7, 3);
  await click.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  eq([shots(click), errorsOf(click)], [three(['foto-91.jpg']), three([])]);

  // "Ekran görüntüsü iznini ver" (the optional <all_urls>): a status capture says so at once; no click on the icon needed.
  const later = await setup([SAHIBINDEN_ORIGIN]);
  await later.gozcu.start(7, 3);
  eq(await later.api.permissions.request({ origins: [...SCREENSHOT_ORIGINS] }), true);
  await later.gozcu.onPermissionsAdded({ origins: [...SCREENSHOT_ORIGINS] });
  eq([lastStatus(later).reason, lastStatus(later).screenshot_permission], ['settings', true]);
  await later.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  eq([shots(later), errorsOf(later), (await loadWatches(later.api))[0].state], [three(['foto-91.jpg']), three([]), 'izleniyor']);

  // The watched tab is behind another tab of its window, the window not focused (watched tabs share one window):
  // the Gözcü brings both to the front before the screenshot, waits for the paint, and leaves them there.
  const behind = await setup([SAHIBINDEN_ORIGIN, ...SCREENSHOT_ORIGINS],
    { inactive: true, windowFocused: false, extraTabs: [{ id: 8, url: 'https://www.arabam.com/ikinci-el/otomobil?take=50', active: true }] });
  await behind.gozcu.start(7, 3);
  await behind.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  eq([shots(behind), errorsOf(behind)], [three(['foto-91.jpg']), three([])]);
  eq([behind.state.activations.map((a) => a.id), behind.state.windowUpdates.map((u) => [u.id, u.props])], [[7], [[3, { focused: true }]]],
    'brought to the front once: it stays there');
  eq([(await behind.api.tabs.get(7)).active, (await behind.api.tabs.get(8)).active, behind.state.window.focused], [true, false, true]);
  assert(behind.state.captures[0].at - behind.state.activations[0].at >= 5, 'captured before the tab could paint');

  // When it cannot be brought to the front: never a picture of another tab, and no scrolling for it.
  const stuck = await setup([SAHIBINDEN_ORIGIN, ...SCREENSHOT_ORIGINS], { tabActive: () => false });
  await stuck.gozcu.start(7, 3);
  funcs = stuck.state.scriptFuncs.length;
  await stuck.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  eq([shots(stuck), stuck.state.captures.length], [three([]), 0]);
  eq(errorsOf(stuck), three(['Ekran görüntüsü alınamadı: izlenen sekme penceresinin önünde değil (Chrome yalnız öndeki sekmeyi görüntüler)']));
  assert(!stuck.state.scriptFuncs.slice(funcs).includes('focusSection'), 'the page was scrolled for a screenshot that cannot be taken');

  // A blank (one-colour) picture, as from a minimized window or a locked screen, is dropped with the warning;
  // no scrolling to the damage section after it.
  const blank = await setup([SAHIBINDEN_ORIGIN, ...SCREENSHOT_ORIGINS], { capture: () => makeBlankJpeg('#000000') });
  await blank.gozcu.start(7, 3);
  funcs = blank.state.scriptFuncs.length;
  await blank.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  eq([shots(blank), blank.state.captures.length], [three([]), 3]);
  eq(errorsOf(blank), three(['Ekran görüntüsü alınamadı: görüntü boş (tek renk; pencere küçültülmüş ya da ekran kilitli olabilir)']));
  eq(blank.state.scriptFuncs.slice(funcs).filter((n) => n === 'focusSection').length, 3, 'only the top of each page');

  // <all_urls> alone also covers the watched site; taking it back stops that tab, and the status says so.
  const all = await setup([...SCREENSHOT_ORIGINS]);
  eq([(await all.gozcu.start(7, 3)).ok, lastStatus(all).screenshot_permission], [true, true]);
  await all.api.permissions.remove({ origins: [...SCREENSHOT_ORIGINS] });
  await all.gozcu.onPermissionsRemoved({ origins: [...SCREENSHOT_ORIGINS] });
  const [w] = await loadWatches(all.api);
  eq([w.state, w.errorCode, all.state.alarms.has('gozcu-tab-7'), lastStatus(all).screenshot_permission, lastStatus(all).tabs[0].state],
    ['hata', 'no-permission', false, false, 'hata']);
});

test('gozcu self-update (1.3.2): a new version in the folder is loaded between refreshes (settled, never under a waiting job, once); storage survives, the next refresh is a normal one, the status says updated_from', async () => {
  // the decision alone
  const base = { running: '1.3.2', pending: null, nowMs: 1_000_000, settleMs: 60_000, retryMs: 3_600_000, busy: false };
  const decide = (args) => updateDecision({ ...base, ...args });
  const seen = { version: '1.3.3', seenAt: 900_000 };
  eq(decide({ disk: '1.3.2', pending: seen }), { action: 'none', pending: null }, 'the running version on disk clears the record');
  eq(decide({ disk: null, pending: seen }), { action: 'none', pending: seen }, 'an unreadable manifest changes nothing');
  eq(decide({ disk: '1.3.3-beta' }), { action: 'none', pending: null });
  eq(decide({ disk: '1.3.3' }), { action: 'wait', pending: { version: '1.3.3', seenAt: 1_000_000 } }, 'first seen: the copy may still run');
  eq(decide({ disk: '1.3.3', pending: { version: '1.3.3', seenAt: 990_000 } }).action, 'wait', 'seen only 10 s ago');
  eq(decide({ disk: '1.3.3', pending: seen, busy: true }), { action: 'wait', pending: seen }, 'a job waits in the queue');
  eq(decide({ disk: '1.3.3', pending: seen }), { action: 'reload', pending: { ...seen, reloadedAt: 1_000_000 } });
  eq(decide({ disk: '1.3.3', pending: { ...seen, reloadedAt: 999_000 } }).action, 'none', 'reloaded for it already: no loop');
  eq(decide({ disk: '1.3.4', pending: { ...seen, reloadedAt: 999_000 } }), { action: 'wait', pending: { version: '1.3.4', seenAt: 1_000_000 } });
  eq(decide({ disk: '1.3.1' }).action, 'wait', 'an older version (a rollback) too');

  // the engine: every refresh job checks at its end, in its own turn of the queue
  let clock = FIXED_DATE;
  const at = (min) => new Date(FIXED_DATE.getTime() + min * 60_000);
  const hooks = { limits: { ...FAST, detailPhotos: 0, detailShots: false }, whitelist: MODEL_WHITELIST };
  const fx = await gozcuSetup({
    ...hooks, clock: () => clock,
    fake: {
      version: '1.3.2', // the running version; the folder gets 1.3.3 below
      navigateFixture: openListings(),
      afterReload: (f, n) => (n >= 4 ? addNewRows(f.contentDocument, [`131035289${n}`]) : undefined),
    },
  });
  await fx.gozcu.start(7, 3);
  await fx.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  eq(fx.state.runtimeReloads.length, 0, 'the running version is the one on disk');
  fx.state.diskVersion = null; // a manifest half-written by the copy: nothing happens
  clock = at(10);
  await fx.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  eq([fx.state.runtimeReloads.length, (await fx.api.storage.local.get('gozcuUpdate')).gozcuUpdate], [0, undefined]);
  fx.state.diskVersion = '1.3.3';
  clock = at(20);
  await fx.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  eq([fx.state.runtimeReloads.length, (await fx.api.storage.local.get('gozcuUpdate')).gozcuUpdate],
    [0, { version: '1.3.3', seenAt: at(20).getTime() }], 'first seen: not loaded yet');
  clock = at(40);
  const inQueue = [];
  await Promise.all([fx.gozcu.onAlarm({ name: 'gozcu-tab-7' }), fx.gozcu.lock.run('capture', async () => inQueue.push(fx.state.runtimeReloads.length))]);
  eq([fx.state.runtimeReloads.length, inQueue], [0, [0]], 'a capture waited in the queue: no reload under it');
  clock = at(60);
  const navigations = fx.state.navigations.length;
  await fx.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  eq(fx.state.runtimeReloads.length, 1, 'loaded once');
  assert(fx.state.navigations.length > navigations, 'the refresh before it opened no listing page');
  assert(fx.state.runtimeReloads[0] >= fx.state.navigations.at(-1).at && fx.tab.url === SAHIBINDEN_GOZCU_URL,
    'reloaded in the middle of a visit, not back on the search');

  // Chrome reloads the extension: chrome.storage stays, the alarms go, the new worker gets onInstalled ("update").
  const kept = await fx.api.storage.local.get(null);
  fx.state.version = '1.3.3';
  fx.state.alarms.clear();
  const worker = startWorker(fx.api, { now: () => clock, gozcu: { ...hooks, now: () => clock } });
  fx.api.runtime.onInstalled.emit({ reason: 'update', previousVersion: '1.3.2' });
  await waitFor(async () => !worker.lock.holder && !worker.lock.waiting && fx.state.alarms.has('gozcu-tab-7'));
  const stored = await fx.api.storage.local.get(null);
  for (const key of ['gozcuTabs', 'gozcuSeen_sahibinden', 'gozcuQueue_sahibinden', 'gozcuVisits_sahibinden']) eq(stored[key], kept[key], key);
  eq([...fx.state.alarms.keys()].sort(), ['gozcu-heartbeat', 'gozcu-istek', 'gozcu-tab-7'], 'the alarms are set again');
  const durum = statusOf(captureFolders(fx.state).at(-1));
  eq([durum.reason, durum.extension_version, durum.updated_from, durum.tabs.map((t) => [t.site, t.state])],
    ['installed', '1.3.3', '1.3.2', [['sahibinden', 'izleniyor']]]);

  // The first refresh after it is a normal one: only the new row, no first scan again; no further reload.
  clock = at(80);
  const folders = captureFolders(fx.state).length;
  await worker.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  const lists = captureFolders(fx.state).slice(folders).filter((f) => /_sahibinden$/.test(f.folder));
  const text = lists.length === 1 ? fileText(lists[0].files[0]) : '';
  assert(text.includes('\nGözcü: evet\n') && !text.includes('Gözcü ilk tarama'), text.slice(0, 400));
  eq(listLines(text).map((r) => r.match(/-(\d{10})\/detay/)[1]), ['1310352896'], 'only the row that is new since the last refresh');
  eq([fx.state.runtimeReloads.length, (await fx.api.storage.local.get('gozcuUpdate')).gozcuUpdate], [1, undefined]);
  await worker.gozcu.onAlarm({ name: GOZCU.heartbeatAlarm });
  eq(statusOf(captureFolders(fx.state).at(-1)).updated_from, null, 'updated_from is reported once');
});

// ---------------------------------------------------------------- 1.4 (U29): the user's link requests

const requestFile = (requests) => ({ format: 'kelepir-istek/1', generated_at: '2026-11-30T21:40:00+03:00', requests });
/** Header lines of a capture's sayfa.txt (up to the first blank line). */
const headerOf = (folder) => fileText(folder.files.find((f) => f.name === 'sayfa.txt')).split('\n\n')[0].split('\n');

test('gozcu-plan (1.4): the request file is parsed strictly (format, token, site, link on that site, listing id, kind); bad entries with a token are reported', () => {
  const sah = 'https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1234567890/detay';
  const arb = 'https://www.arabam.com/ilan/galeriden-satilik-renault-megane/x/38123456';
  const parsed = parseRequests(requestFile([
    { token: 'r12-0', site: 'sahibinden', listing_id: '1234567890', url: sah, kind: 'ilk' },
    { token: 'r7-3', site: 'arabam', listing_id: 38123456, url: arb, kind: 'takip' },
    { token: 'r8-0', site: 'sahibinden', listing_id: null, url: 'https://shbd.io/s/AbC', kind: 'ilk' },
    { token: 'r9-0', site: 'sahibinden', listing_id: null, url: 'https://m.sahibinden.com/s/AbC', kind: 'ilk' },
    { token: 'r12-0', site: 'arabam', listing_id: '38123456', url: arb, kind: 'ilk' },
    { token: 'r10-0', site: 'arabam', listing_id: '38123456', url: sah, kind: 'ilk' },
    { token: 'r11-0', site: 'sahibinden', listing_id: '1234567890', url: sah.replace('https:', 'http:'), kind: 'ilk' },
    { token: 'r13-0', site: 'borusan', listing_id: '1234567890', url: sah, kind: 'ilk' },
    { token: 'r14-0', site: 'sahibinden', listing_id: '12a', url: sah, kind: 'ilk' },
    { token: 'r15-0', site: 'sahibinden', listing_id: '1234567890', url: sah, kind: 'hemen' },
    { token: 'bad token', site: 'sahibinden', listing_id: '1234567890', url: sah, kind: 'ilk' },
    { site: 'sahibinden', listing_id: '1234567890', url: sah, kind: 'ilk' }, null, 'r16-0',
    { token: 'r17-0', site: 'sahibinden', listing_id: null, url: 'http://shbd.io/s/AbC', kind: 'ilk' },
    { token: 'r18-0', site: 'sahibinden', listing_id: '1234567890', url: 'https://shbd.io/s/AbC', kind: 'ilk' },
    { token: 'r19-0', site: 'arabam', listing_id: null, url: 'https://shbd.io/s/AbC', kind: 'ilk' },
    { token: 'r20-0', site: 'sahibinden', listing_id: null, url: 'https://shbd.io.evil.com/s/AbC', kind: 'ilk' },
  ]));
  eq(parsed.requests, [
    { token: 'r12-0', site: 'sahibinden', listingId: '1234567890', url: sah, kind: 'ilk' },
    { token: 'r7-3', site: 'arabam', listingId: '38123456', url: arb, kind: 'takip' },
    // 1.4.1: sahibinden's share link (shbd.io), only https, only without a listing id, only for sahibinden
    { token: 'r8-0', site: 'sahibinden', listingId: null, url: 'https://shbd.io/s/AbC', kind: 'ilk' },
    { token: 'r9-0', site: 'sahibinden', listingId: null, url: 'https://m.sahibinden.com/s/AbC', kind: 'ilk' },
  ]);
  eq(parsed.invalid, ['r10-0', 'r11-0', 'r13-0', 'r14-0', 'r15-0', 'r17-0', 'r18-0', 'r19-0', 'r20-0'],
    'a link off the site, http, an unknown site, a bad id or kind');
  for (const bad of [null, 'x', [], {}, { format: 'kelepir-istek/2', requests: [] }, { format: 'kelepir-istek/1', requests: {} }]) {
    eq(parseRequests(bad), null, JSON.stringify(bad));
  }
  eq(parseRequests(requestFile([])), { requests: [], invalid: [] });
  const local = parseRequests(requestFile([{ token: 'r1-0', site: 'sahibinden', listing_id: null, url: 'http://127.0.0.1/kisa/x', kind: 'ilk' }]), { anyHost: true });
  eq(local.requests.length, 1, 'the tests\' local pages with anyHost');
  eq(parseRequests(requestFile([{ token: 'r1-0', site: 'sahibinden', listing_id: null, url: 'javascript:alert(1)', kind: 'ilk' }]), { anyHost: true }).invalid, ['r1-0']);
  eq([GOZCU.requestFile, GOZCU.requestFormat, GOZCU.requestMin, GOZCU.requestsPerHour, GOZCU.requestAlarm, REQUEST_HEADER],
    ['istek/istekler.json', 'kelepir-istek/1', 2, 6, 'gozcu-istek', 'Kelepir isteği']);
});

test('gozcu-plan (1.4): each token once (handled tokens pruned when the file drops them), requests at the front of the queue, hourly cap, result shape', () => {
  const reqs = [{ token: 'a', kind: 'ilk' }, { token: 'b', kind: 'takip' }, { token: 'c', kind: 'ilk' }];
  eq(freshRequests(reqs, ['b', 'zz']).map((r) => r.token), ['a', 'c']);
  eq(pruneHandled(['a', 'b', 'a', 'old'], ['a', 'b', 'c']), ['a', 'b']);
  eq(pruneHandled(['a'], []), []);
  const row = (key, extra = {}) => ({ key, url: `https://www.sahibinden.com/ilan/x-${key}/detay`, price: '', year: '', tier: 'P1', fav: true,
    baseline: false, added: 5000, seq: 0, tries: 0, ...extra });
  const queue = mergeQueue([], [row('1111111111'), row('2222222222', { fav: false, tier: 'P2' })], { nowMs: 5000 });
  const takip = requestItem({ token: 'r3-1', site: 'sahibinden', listingId: '2222222222', url: 'https://www.sahibinden.com/ilan/y-2222222222/detay', kind: 'takip' }, 4000);
  const ilk = requestItem({ token: 'r4-0', site: 'sahibinden', listingId: null, url: 'https://shbd.io/s/x', kind: 'ilk' }, 4500);
  eq([ilk.key, ilk.any, ilk.request, ilk.kind, takip.key, takip.any], ['istek-r4-0', true, 'r4-0', 'ilk', '2222222222', false]);
  const merged = mergeQueue(queue, [takip, ilk], { nowMs: 5000 });
  eq(merged.map((i) => [i.key, i.request || null]), [['istek-r4-0', 'r4-0'], ['2222222222', 'r3-1'], ['1111111111', null]],
    'ilk, then takip (it replaced the row entry of its listing), then the rows');
  eq(mergeQueue(merged, [row('2222222222', { added: 6000 })], { nowMs: 6000 })[1].request, 'r3-1', 'a row never replaces a request');
  eq(mergeQueue(merged, [{ ...takip, request: 'r3-2', added: 6000 }], { nowMs: 6000 })[1].request, 'r3-2', 'a new rev replaces the old one');
  eq(mergeQueue([row('3', { added: 1 }), ...merged], [], { nowMs: 5000, max: 2 }).map((i) => i.key), ['istek-r4-0', '2222222222'], 'requests survive the cap');
  eq(merged.filter(isFirstRequest).map((i) => i.request), ['r4-0']);
  eq([requestBudget({ perHour: 6, used: 0 }), requestBudget({ perHour: 6, used: 5 }), requestBudget({ perHour: 6, used: 9 })], [6, 1, 0]);
  eq(requestResult('r1-0', 'ok', 'T', '123'), { token: 'r1-0', result: 'ok', at: 'T', landed_listing_id: '123' });
  eq(requestResult('r1-0', 'gone', 'T', '123'), { token: 'r1-0', result: 'gone', at: 'T', landed_listing_id: null });
  eq(buildStatus({ watches: [], settings: {}, capturedAt: 'x', reason: 'request', inHours: true, version: '1.4.0', nowMs: 0,
    requestResults: [requestResult('r1-0', 'no_tab', 'T')] }).request_results, [{ token: 'r1-0', result: 'no_tab', at: 'T', landed_listing_id: null }]);
});

test('lock (1.4): a front job runs before the jobs already waiting, never inside the running one', async () => {
  const lock = createLock();
  const log = [];
  const job = (name, ms, opts) => lock.run(name, async () => {
    log.push(`${name}+`);
    await new Promise((r) => setTimeout(r, ms));
    log.push(`${name}-`);
  }, opts);
  const all = [job('a', 300), job('b', 1), job('c', 1)];
  await waitFor(() => lock.holder === 'a');
  all.push(job('istek', 1, { front: true }));
  eq(lock.waiting, 3);
  await Promise.all(all);
  eq(log, ['a+', 'a-', 'istek+', 'istek-', 'b+', 'b-', 'c+', 'c-']);
});

test('gozcu requests (1.4): an ilk link is opened at once, also outside the active hours, its token in the header; a site without a watched tab is no_tab; each token once; the status carries the results', async () => {
  const fx = await gozcuSetup({ clock: () => trTime(3, 0), fake: { navigateFixture: openListings() } });
  const res = await fx.gozcu.start(7, 3);
  eq(res.state, 'duraklatildi');
  eq(fx.state.alarms.get('gozcu-istek').periodInMinutes, 2);
  const n0 = fx.state.downloads.length;
  await fx.gozcu.onAlarm({ name: 'gozcu-istek' });
  eq([fx.state.downloads.length, fx.state.navigations.length], [n0, 0], 'no request file: nothing');
  fx.state.requestFile = requestFile([
    { token: 'r12-0', site: 'sahibinden', listing_id: '1310352893', url: detailUrl('1310352893'), kind: 'ilk' },
    { token: 'r7-3', site: 'arabam', listing_id: '45794833', url: ARABAM_URL, kind: 'takip' },
  ]);
  const before = captureFolders(fx.state).length;
  await fx.gozcu.onAlarm({ name: 'gozcu-istek' });
  eq(fx.state.navigations.map((n) => n.url), [detailUrl('1310352893'), SAHIBINDEN_GOZCU_URL], 'the listing, then back to the search');
  eq(fx.state.reloads.length, 0, 'the search itself is not refreshed outside the active hours');
  const added = captureFolders(fx.state).slice(before);
  eq(added.map((f) => f.folder.replace(/^\d{8}-\d{6}_/, '')), ['sahibinden_1310352893', 'gozcu-durum']);
  eq(headerOf(added[0]).slice(-4), ['Sayfa türü: ilan', 'Gözcü detay: evet', `Satır URL: ${detailUrl('1310352893')}`, 'Kelepir isteği: r12-0']);
  const durum = statusOf(added[1]);
  eq(durum.reason, 'request');
  eq(durum.request_results, [
    { token: 'r7-3', result: 'no_tab', at: '2026-11-30T03:00:00+03:00', landed_listing_id: null },
    { token: 'r12-0', result: 'ok', at: '2026-11-30T03:00:00+03:00', landed_listing_id: '1310352893' },
  ]);
  eq(await loadRequestResults(fx.api), [], 'the status capture took them');
  eq((await loadHandledRequests(fx.api)).sort(), ['r12-0', 'r7-3']);
  const [w] = await loadWatches(fx.api);
  eq([w.state, w.away], ['duraklatildi', null]);

  const n1 = fx.state.downloads.length;
  const nav1 = fx.state.navigations.length;
  await fx.gozcu.onAlarm({ name: 'gozcu-istek' });
  eq([fx.state.downloads.length, fx.state.navigations.length], [n1, nav1], 'the same file again: nothing twice, no status');
  fx.state.requestFile = requestFile([{ token: 'r12-1', site: 'sahibinden', listing_id: '1310352893', url: detailUrl('1310352893'), kind: 'ilk' }]);
  await fx.gozcu.onAlarm({ name: 'gozcu-istek' });
  eq(await loadHandledRequests(fx.api), ['r12-1'], 'tokens the file dropped are forgotten');
  eq(fx.state.navigations.slice(nav1).map((n) => n.url), [detailUrl('1310352893'), SAHIBINDEN_GOZCU_URL], 'a new rev is opened again');
  for (const broken of ['{"format": "kelepir-istek/1", "requests": [', null]) {
    fx.state.requestFile = broken;
    const n2 = fx.state.downloads.length;
    await fx.gozcu.onAlarm({ name: 'gozcu-istek' });
    eq([await loadHandledRequests(fx.api), fx.state.downloads.length], [['r12-1'], n2], 'a broken or missing file changes nothing');
  }
  await fx.gozcu.stop(7);
  eq(fx.state.alarms.has('gozcu-istek'), false, 'no watched tab: no request alarm');
});

test('gozcu requests (1.4): at most 6 ilk links an hour through the request alarm; the rest waits for the next hour', async () => {
  let clock = trTime(12, 0);
  const fx = await gozcuSetup({ clock: () => clock, limits: { detailPhotos: 0, detailShots: false }, fake: { navigateFixture: openListings() } });
  await fx.gozcu.start(7, 3);
  const ids = Array.from({ length: 8 }, (_, i) => String(1310352850 + i));
  fx.state.requestFile = requestFile(ids.map((id, i) => ({ token: `r${i + 1}-0`, site: 'sahibinden', listing_id: id, url: detailUrl(id), kind: 'ilk' })));
  const opened = () => fx.state.navigations.filter((n) => /\/ilan\//.test(n.url)).map((n) => n.url.match(/-(\d{10})\/detay/)[1]);
  await fx.gozcu.onAlarm({ name: 'gozcu-istek' });
  eq(opened(), ids.slice(0, 6), 'in the order of the file');
  eq((await loadRequestRuns(fx.api)).length, 6);
  const durum = statusOf(captureFolders(fx.state).at(-1));
  eq(durum.request_results.map((r) => [r.token, r.result]), ids.slice(0, 6).map((_, i) => [`r${i + 1}-0`, 'ok']));
  eq(durum.tabs[0].details_waiting, 2);
  await fx.gozcu.onAlarm({ name: 'gozcu-istek' });
  eq(opened().length, 6, 'the cap holds');
  clock = new Date(trTime(12, 0).getTime() + 61 * 60_000);
  await fx.gozcu.onAlarm({ name: 'gozcu-istek' });
  eq(opened(), ids, 'an hour later: the two left');
  eq(fx.tab.url, SAHIBINDEN_GOZCU_URL);
});

test('gozcu requests (1.4): a takip link waits for the next refresh and goes before the rows; a short link takes the listing it lands on; a removed one is gone; a bad entry failed', async () => {
  const fx = await gozcuSetup({
    whitelist: MODEL_WHITELIST, limits: { detailPhotos: 0, detailShots: false },
    fake: {
      navigateFixture: (url) => (/\/(?:kisa|ilan)\//.test(url) ? (url.includes('1310352860') ? 'yok-boyle-bir-sayfa.html' : 'listing-gozcu-detail.html')
        : 'results-sahibinden-like.html'),
      afterNavigate: (f, url, n, tab) => {
        if (/\/kisa\//.test(url)) tab.url = detailUrl('1310352877'); // the share link redirects to the listing
      },
    },
  });
  await fx.gozcu.start(7, 3);
  const rowsWaiting = (await loadQueue(fx.api, 'sahibinden')).length;
  const shortUrl = `${location.origin}/kisa/AbC123`;
  fx.state.requestFile = requestFile([
    { token: 'r3-1', site: 'sahibinden', listing_id: '1310352866', url: detailUrl('1310352866'), kind: 'takip' },
    { token: 'r4-0', site: 'sahibinden', listing_id: null, url: shortUrl, kind: 'ilk' },
    { token: 'r5-0', site: 'sahibinden', listing_id: '1310352860', url: detailUrl('1310352860'), kind: 'ilk' },
    { token: 'r6-0', site: 'sahibinden', listing_id: '1310352801', url: 'javascript:alert(1)', kind: 'ilk' },
  ]);
  const nav0 = fx.state.navigations.length;
  await fx.gozcu.onAlarm({ name: 'gozcu-istek' });
  eq(fx.state.navigations.slice(nav0).map((n) => n.url), [shortUrl, detailUrl('1310352860'), SAHIBINDEN_GOZCU_URL],
    'only the ilk links; the takip one and the rows wait');
  let durum = statusOf(captureFolders(fx.state).at(-1));
  eq(durum.request_results.map((r) => [r.token, r.result, r.landed_listing_id]),
    [['r6-0', 'failed', null], ['r4-0', 'ok', '1310352877'], ['r5-0', 'gone', null]]);
  const short = captureFolders(fx.state).find((f) => /_sahibinden_1310352877$/.test(f.folder));
  assert(short, 'the landed listing is captured under its own id');
  eq(headerOf(short).filter((l) => /^(İlan no|Kelepir isteği):/.test(l)), ['İlan no: 1310352877', 'Kelepir isteği: r4-0']);
  eq(JSON.parse(fileText(short.files.at(-1))).listing_id, '1310352877');
  eq((await loadQueue(fx.api, 'sahibinden'))[0].request, 'r3-1', 'the takip link waits at the front');

  const nav1 = fx.state.navigations.length;
  await fx.gozcu.onAlarm({ name: 'gozcu-tab-7' });
  const opened = fx.state.navigations.slice(nav1).map((n) => n.url);
  eq([opened.length, opened[0], opened.at(-1)], [4, detailUrl('1310352866'), SAHIBINDEN_GOZCU_URL], 'takip first, then 2 rows (3 per refresh), back');
  durum = statusOf(captureFolders(fx.state).at(-1));
  eq(durum.request_results.map((r) => [r.token, r.result, r.landed_listing_id]), [['r3-1', 'ok', '1310352866']]);
  eq((await loadQueue(fx.api, 'sahibinden')).length, rowsWaiting - 2);
  const [w] = await loadWatches(fx.api);
  eq([w.state, w.away], ['izleniyor', null]);
});

// ---------------------------------------------------------------- 1.5 (release 1.1): the app link (fake app, tests/fake-app.js)

test('app link (1.5): addresses, pairing codes, the permission pattern of exactly that origin, ping hours, data URLs', async () => {
  eq(normalizeAppUrl('192.168.1.20:8765'), 'http://192.168.1.20:8765');
  eq(normalizeAppUrl(' http://127.0.0.1:8765/ayarlar?x=1#y '), 'http://127.0.0.1:8765');
  eq(normalizeAppUrl('https://kelepir.local'), 'https://kelepir.local');
  for (const bad of ['', 'ftp://x', 'javascript:alert(1)', 'http://user:pw@host:1', 'http://', 'chrome-extension://abc']) {
    eq(normalizeAppUrl(bad), null, bad);
  }
  eq(originPattern('http://192.168.1.20:8765'), 'http://192.168.1.20:8765/*');
  eq(normalizeToken(`  ${APP_TOKEN}\n`), APP_TOKEN);
  for (const bad of ['', 'kisa', 'a'.repeat(23), `${'a'.repeat(30)} b`, 'ğ'.repeat(30)]) eq(normalizeToken(bad), null, bad);
  eq(pingHours({ active_hours: { start: '08:00', end: '22:00' } }), { activeStart: '08:00', activeEnd: '22:00' });
  eq(pingHours({ active_hours: { start: '07:00', end: '24:00' } }), { activeStart: '07:00', activeEnd: '24:00' });
  eq([pingHours({}), pingHours({ active_hours: { start: '25:00', end: '22:00' } }), pingHours({ active_hours: { start: '24:00', end: '08:00' } })],
    [null, null, null]);
  const b64 = dataUrlBlob(textDataUrl('Gözcü ✓', 'application/json'));
  eq([b64.mime, await b64.blob.text()], ['application/json', 'Gözcü ✓']);
  eq(await dataUrlBlob('data:text/plain,a%20b').blob.text(), 'a b');
  eq(dataUrlBlob('https://example.invalid/x'), null);
});

test('app link (1.5): a stored link counts only with its host permission (or <all_urls>); clearing goes back to the downloads folder', async () => {
  const { api, state } = createFakeChrome({ frame, tabUrl: 'http://127.0.0.1/' });
  eq(await activeAppLink(api), null);
  eq((await saveAppLink(api, { url: 'kelepir-app.test:8765', token: 'kisa' })).ok, false);
  eq((await saveAppLink(api, { url: 'ftp://x', token: APP_TOKEN })).ok, false);
  const saved = await saveAppLink(api, { url: `${APP_ORIGIN}/`, token: APP_TOKEN });
  eq([saved.ok, saved.link.url, (await loadAppLink(api)).token], [true, APP_ORIGIN, APP_TOKEN]);
  eq(await activeAppLink(api), null, 'no permission yet');
  state.granted.add(originPattern(APP_ORIGIN));
  eq((await activeAppLink(api))?.url, APP_ORIGIN);
  await clearAppLink(api);
  eq([await loadAppLink(api), await activeAppLink(api)], [null, null]);
  await saveAppLink(api, APP_LINK_OK);
  state.granted.delete(originPattern(APP_ORIGIN));
  state.granted.add('<all_urls>');
  eq((await activeAppLink(api))?.url, APP_ORIGIN, 'the screenshot permission covers the app origin too');
});

test('app link (1.5): ping, request file and capture POST against the app (token header, Turkish answers, limits before sending)', async () => {
  const app = createFakeApp({ requests: requestFile([{ token: 'r1-0', site: 'sahibinden', listing_id: '1310352893', url: detailUrl('1310352893'), kind: 'ilk' }]) });
  const ok = await pingApp(APP_LINK_OK, { fetchImpl: app.fetch });
  eq([ok.ok, ok.message, ok.hours], [true, 'Bağlantı tamam: Kelepir Radar 1.1.0 (yerel), Gözcü saatleri 08:00–22:00.', { activeStart: '08:00', activeEnd: '22:00' }]);
  eq(app.calls[0], { path: '/api/gozcu/ping', method: 'GET', token: APP_TOKEN });
  const wrong = await pingApp({ url: APP_ORIGIN, token: 'x'.repeat(30) }, { fetchImpl: app.fetch });
  eq([wrong.ok, wrong.message], [false, 'Bağlantı kurulamadı: Eşleşme kodu yanlış. Uygulamadaki kodu eklentiye yeniden girin.']);
  eq((await fetchAppRequests(APP_LINK_OK, { fetchImpl: app.fetch })).requests.map((r) => r.token), ['r1-0']);
  app.requests = null;
  eq(await fetchAppRequests(APP_LINK_OK, { fetchImpl: app.fetch }), null, 'no request file (404)');
  app.down = true;
  const down = await pingApp(APP_LINK_OK, { fetchImpl: app.fetch });
  eq(down.message, `Bağlantı kurulamadı: uygulamaya ulaşılamadı (${APP_ORIGIN}; uygulama açık mı, adres doğru mu?).`);
  eq(await fetchAppRequests(APP_LINK_OK, { fetchImpl: app.fetch }), null);
  app.down = false;
  const notApp = { fetch: async () => new Response('{"hello": 1}', { status: 200 }) };
  eq((await pingApp(APP_LINK_OK, { fetchImpl: notApp.fetch })).message, 'Bu adres Kelepir Radar uygulaması değil.');

  const meta = new Blob(['{"capture_id": "x"}'], { type: 'application/json' });
  const one = [{ name: 'sayfa.txt', blob: new Blob(['a']) }];
  eq((await postCapture(APP_LINK_OK, { files: one, meta }, { fetchImpl: app.fetch })).ok, true);
  eq([app.captures[0].names, app.calls.at(-1)], [['sayfa.txt', 'meta.json'], { path: '/api/gozcu/capture', method: 'POST', token: APP_TOKEN }]);
  app.captureStatus = 409;
  eq(await postCapture(APP_LINK_OK, { files: one, meta }, { fetchImpl: app.fetch }), { ok: true, duplicate: true, message: 'uygulamada zaten vardı' });
  app.captureStatus = 400;
  eq(await postCapture(APP_LINK_OK, { files: one, meta }, { fetchImpl: app.fetch }), { ok: false, message: 'Test: uygulama hatası (HTTP 400)' });
  const calls = app.calls.length;
  const many = Array.from({ length: 30 }, (_, i) => ({ name: `foto-${i}.jpg`, blob: new Blob(['x']) }));
  eq(await postCapture(APP_LINK_OK, { files: many, meta }, { fetchImpl: app.fetch }), { ok: false, message: 'en çok 30 dosya gönderilebilir' });
  const big = [{ name: 'ekspertiz-1.pdf', blob: new Blob([new Uint8Array(61 * 1024 * 1024)]) }];
  eq(await postCapture(APP_LINK_OK, { files: big, meta }, { fetchImpl: app.fetch }), { ok: false, message: 'yakalama çok büyük (en çok 60 MB)' });
  eq(app.calls.length, calls, 'nothing sent over the limits');
});

/** A manual capture of a fixture with the app link (or another link) and the fake app's fetch. */
async function appCapture({ app, fixture = 'listing-gallery.html', url = GALLERY_URL, link = APP_LINK_OK,
  options = { fullPage: false, pdfs: true, note: 'satıcı: kaput orijinal' }, fake = {} }) {
  await loadFixture(fixture);
  const f = createFakeChrome({ frame, tabUrl: url, hrefOverride: url, ...fake });
  const progress = [];
  const result = await runCapture({ tabId: 7, windowId: 3, options }, {
    api: f.api, now: () => FIXED_DATE, onProgress: (p) => progress.push(p.text), appLink: link, fetch: app.fetch,
  });
  return { ...f, result, progress };
}

test('capture over the app link (1.5): one POST of every file with meta.json last, photo names from the response type, nothing in the downloads folder', async () => {
  const app = createFakeApp({ rewrite: (u) => (u.includes('mimepng') ? { type: 'image/png' } : null) });
  const { state, result, progress, api } = await appCapture({ app });
  const id = '20261129-213005_sahibinden_1310352887';
  eq([state.downloads.length, app.captures.length, result.via, result.appFallback, result.captureId], [0, 1, 'http', null, id]);
  const [sent] = app.captures;
  const photos = Array.from({ length: LIMITS.defaultPhotoCount }, (_, i) => `foto-${String(i + 1).padStart(2, '0')}.png`);
  eq(sent.names, ['sayfa.txt', 'ekran-01.jpg', ...photos, 'meta.json']);
  eq(Object.keys(sent.meta), META_KEYS);
  eq([sent.meta.capture_id, sent.meta.url, sent.meta.errors, sent.meta.note, sent.meta.extension_version], [id, SAHIBINDEN_URL, [], 'satıcı: kaput orijinal', '1.3.3']);
  eq(sent.meta.files.map((f) => f.name), sent.names.slice(0, -1), 'meta.json lists exactly the files sent');
  eq(sent.meta.files.map((f) => f.bytes), sent.files.slice(0, -1).map((f) => f.size), 'with their sizes');
  eq(sent.meta.files.filter((f) => f.kind === 'photo').map((f) => f.url)[3], galleryUrl('big/foto-04-mimepng.jpg'));
  const text = await sent.files[0].blob.text();
  eq(text.split('\n').slice(0, 2), [`URL: ${SAHIBINDEN_URL}`, 'Başlık: Toyota Corolla 1.8 Hybrid Flame X-Pack 2020 - Galeri Test İlanı']);
  eq([...new Uint8Array(await sent.files[1].blob.arrayBuffer()).slice(0, 2)], [0xff, 0xd8], 'ekran-01.jpg is a JPEG');
  eq(app.calls.map((c) => [c.path, c.method, c.token]), [['/api/gozcu/capture', 'POST', APP_TOKEN]]);
  eq(app.fetched.map((x) => [x.url.split('/').pop(), x.credentials]), [
    'foto-01.png', 'foto-02.png', 'foto-03.png', 'foto-04-mimepng.jpg', 'foto-05.png', 'foto-06.png', 'foto-07.png', 'foto-08.png',
  ].map((n) => [n, 'omit']), 'photos read once, without cookies (no host permission for that site)');
  assert(progress.includes('Uygulamaya gönderiliyor…'), JSON.stringify(progress));
  eq(doneMessage(result), `Uygulamaya gönderildi: ${result.files.length} dosya.`);
  eq((await loadAppStatus(api)).send.ok, true);
});

test('capture over the app link (1.5): a photo answer that is not a picture is dropped, a failed one is a warning, as with downloads', async () => {
  const app = createFakeApp({ rewrite: (u) => (u.includes('foto-02') ? { type: 'text/html' } : u.includes('foto-03') ? { status: 404 } : null) });
  const { result } = await appCapture({ app, options: { fullPage: false, pdfs: false, photoCount: 3 } });
  eq(result.errors, ['foto-02.png: resim değil (text/html), silindi', 'foto-03.png indirilemedi: dosya bulunamadı (SERVER_BAD_CONTENT)']);
  eq(app.captures[0].names, ['sayfa.txt', 'ekran-01.jpg', 'foto-01.png', 'meta.json']);
  eq(app.captures[0].meta.errors, result.errors);
});

test('capture over the app link (1.5): app unreachable or a wrong code -> the same files in the downloads folder, meta.json last, with the reason', async () => {
  const cases = [
    [{ down: true }, `uygulamaya ulaşılamadı (${APP_ORIGIN}; uygulama açık mı, adres doğru mu?)`],
    [{ token: 'baska-bir-kod-0123456789abcdef' }, 'Eşleşme kodu yanlış. Uygulamadaki kodu eklentiye yeniden girin'],
    [{ captureStatus: 500 }, 'Test: uygulama hatası (HTTP 500)'],
  ];
  for (const [setup, reason] of cases) {
    const app = createFakeApp(setup);
    const { state, result, api } = await appCapture({ app, options: { fullPage: false, pdfs: false, photoCount: 2 } });
    eq(app.captures.length, 0);
    eq(fileNames(state), ['sayfa.txt', 'ekran-01.jpg', 'foto-01.png', 'foto-02.png', 'meta.json'], reason);
    const metaDownload = state.downloads.at(-1);
    for (const d of state.downloads.slice(0, -1)) {
      assert(state.items.get(d.id).completedAt <= metaDownload.at, `${d.filename} finished after meta.json started`);
    }
    const meta = JSON.parse(decodeDataUrl(metaDownload.url));
    const note = `Uygulamaya gönderilemedi: ${reason}; İndirilenler klasörüne kaydedildi`;
    eq([meta.errors, meta.files.map((f) => f.name)], [[note], ['sayfa.txt', 'ekran-01.jpg', 'foto-01.png', 'foto-02.png']]);
    eq([result.via, result.appFallback, result.metaDownloadId], ['downloads', note, metaDownload.id]);
    eq(doneMessage(result), `İndirilenler klasörüne kaydedildi: 4 dosya. ${note}.`);
    eq((await loadAppStatus(api)).send.ok, false);
  }
});

test('capture without the app link (1.5): a stored link without its permission changes nothing; with the permission the capture goes to the app', async () => {
  const app = createFakeApp();
  await loadFixture('listing-gallery.html');
  const f = createFakeChrome({ frame, tabUrl: GALLERY_URL, hrefOverride: GALLERY_URL });
  await saveAppLink(f.api, APP_LINK_OK);
  const options = { fullPage: false, pdfs: false, photoCount: 1 };
  const first = await runCapture({ tabId: 7, windowId: 3, options }, { api: f.api, now: () => FIXED_DATE, fetch: app.fetch });
  eq([first.via, app.calls.length, fileNames(f.state)], ['downloads', 0, ['sayfa.txt', 'ekran-01.jpg', 'foto-01.png', 'meta.json']]);
  eq(doneMessage(first), 'Gönderildi: 3 dosya. Uygulama birkaç saniyede alır.');
  f.state.granted.add(originPattern(APP_ORIGIN));
  const second = await runCapture({ tabId: 7, windowId: 3, options }, { api: f.api, now: () => new Date(FIXED_DATE.getTime() + 1000), fetch: app.fetch });
  eq([second.via, app.captures.length, f.state.downloads.length], ['http', 1, 4]);
  eq(app.captures[0].meta.capture_id, '20261129-213006_sahibinden_1310352887');
});

/** A Gözcü engine with the app link and the fake app (else as gozcuSetup). */
async function gozcuAppSetup({ app, clock = () => FIXED_DATE, fake = {}, whitelist = NO_MODELS, limits = {} }) {
  await loadFixture('results-sahibinden-like.html');
  const f = createFakeChrome({ frame, tabUrl: SAHIBINDEN_GOZCU_URL, hrefOverride: (t) => t.url, granted: [SAHIBINDEN_ORIGIN], ...fake });
  const gozcu = createGozcu(f.api, {
    now: clock, limits: { ...FAST, ...limits }, whitelist, anyRequestHost: true, appLink: APP_LINK_OK, fetch: app.fetch,
  });
  return { ...f, gozcu };
}

const blobJson = async (capture, name) => JSON.parse(await capture.files.find((f) => f.name === name).blob.text());

test('gozcu over the app link (1.5): the baseline and the status capture are POSTed (thumbnails named from the response type); nothing downloaded', async () => {
  const app = createFakeApp();
  const { gozcu, state } = await gozcuAppSetup({ app });
  const res = await gozcu.start(7, 3);
  eq([res.ok, res.state], [true, 'izleniyor']);
  eq(state.downloads.length, 0);
  eq(app.captures.map((c) => c.meta.capture_id), ['20261129-213005_sahibinden', '20261129-213005_gozcu-durum']);
  const [list, status] = app.captures;
  const thumbs = Array.from({ length: 10 }, (_, i) => `foto-13103528${String(i + 1).padStart(2, '0')}.png`);
  eq(list.names, ['sayfa.txt', ...thumbs, 'rows.json', 'meta.json']);
  eq(list.meta.files.map((f) => f.name), list.names.slice(0, -1));
  const rows = await blobJson(list, 'rows.json');
  eq([rows.length, rows[0].photo, rows[10].photo], [20, 'foto-1310352801.png', null]);
  const text = await list.files[0].blob.text();
  eq(text.split('\n').slice(6, 9), ['Sayfa türü: liste', 'Gözcü: evet', 'Gözcü ilk tarama: evet']);
  eq(status.names, ['gozcu-durum.json', 'meta.json']);
  const durum = await blobJson(status, 'gozcu-durum.json');
  eq([durum.reason, durum.tabs.length, status.meta.site], ['start', 1, 'gozcu-durum']);
});

test('gozcu over the app link (1.5): requests come from the app (not the extension folder), its ping sets the active hours; an unreachable app changes nothing', async () => {
  const app = createFakeApp({ hours: { start: '08:00', end: '22:00' } });
  const fx = await gozcuAppSetup({ app, clock: () => trTime(12, 0), fake: { navigateFixture: openListings() }, limits: { detailPhotos: 0, detailShots: false } });
  await fx.gozcu.start(7, 3);
  eq(await loadGozcuSettings(fx.api), { activeStart: '07:00', activeEnd: '24:00' }, 'the start itself does not ask the app');
  fx.state.requestFile = requestFile([{ token: 'r9-0', site: 'sahibinden', listing_id: '1310352894', url: detailUrl('1310352894'), kind: 'ilk' }]);
  await fx.gozcu.onAlarm({ name: 'gozcu-istek' });
  eq(fx.state.navigations.length, 0, 'the request file of the extension folder is not read with the link');
  eq(app.calls.filter((c) => c.method === 'GET').map((c) => c.path), ['/api/gozcu/ping', '/api/gozcu/istekler']);
  eq(await loadGozcuSettings(fx.api), { activeStart: '08:00', activeEnd: '22:00' });
  let durum = await blobJson(app.captures.at(-1), 'gozcu-durum.json');
  eq([durum.reason, durum.active_hours], ['settings', { start: '08:00', end: '22:00' }]);

  app.requests = requestFile([{ token: 'r12-0', site: 'sahibinden', listing_id: '1310352893', url: detailUrl('1310352893'), kind: 'ilk' }]);
  await fx.gozcu.onAlarm({ name: 'gozcu-istek' });
  eq(fx.state.navigations.map((n) => n.url), [detailUrl('1310352893'), SAHIBINDEN_GOZCU_URL]);
  const detail = app.captures.find((c) => c.meta.capture_id.endsWith('_sahibinden_1310352893'));
  assert(detail, 'the listing page went to the app');
  const header = (await detail.files[0].blob.text()).split('\n\n')[0].split('\n');
  eq(header.slice(-3), ['Gözcü detay: evet', `Satır URL: ${detailUrl('1310352893')}`, 'Kelepir isteği: r12-0']);
  durum = await blobJson(app.captures.at(-1), 'gozcu-durum.json');
  eq(durum.request_results.map((r) => [r.token, r.result]), [['r12-0', 'ok']]);
  eq(fx.state.downloads.length, 0);

  app.down = true;
  const before = app.captures.length;
  await fx.gozcu.onAlarm({ name: 'gozcu-istek' });
  eq([await loadHandledRequests(fx.api), (await loadGozcuSettings(fx.api)).activeStart, app.captures.length], [['r12-0'], '08:00', before],
    'an unreachable app: nothing forgotten, the hours stay');
  eq((await loadAppStatus(fx.api)).ping.ok, false);
  // A status capture while the app is down goes to the downloads folder (fallback), meta.json last.
  await fx.gozcu.stop(7);
  const [fallback] = captureFolders(fx.state);
  eq([fallback.folder.endsWith('_gozcu-durum'), fallback.files.map((f) => f.name)], [true, ['gozcu-durum.json', 'meta.json']]);
  const meta = JSON.parse(fileText(fallback.files[1]));
  assert(meta.errors[0].startsWith('Uygulamaya gönderilemedi: uygulamaya ulaşılamadı'), JSON.stringify(meta.errors));
  eq(statusOf(fallback).reason, 'stop');
});

/** 1.5.1: the app's answer of GET /api/gozcu/whitelist for a list (a plain JSON copy, as on the wire). */
const appList = (list, rev) => ({ format: 'kelepir-whitelist/1', rev, whitelist: JSON.parse(JSON.stringify(list)) });
const REV_A = 'aaaaaaaaaaaaaaa1';
const REV_B = 'bbbbbbbbbbbbbbb2';

test('U34: a focus list (only the Corolla Hybrid families, no price band, open upper year) is accepted and opens only those rows', () => {
  const focus = JSON.parse(JSON.stringify({
    ...MODEL_WHITELIST,
    priceBand: null,
    entries: MODEL_WHITELIST.entries.filter((e) => /^corolla.*hybrid/.test(e.family)).map((e) => ({ ...e, years: [2019, null] })),
  }));
  eq(focus.entries.map((e) => e.family), ['corolla_e210_sedan_hybrid', 'corolla_e210_hb_ts_hybrid']);
  const list = normalizeWhitelist(focus);
  assert(list !== null, 'the app list (kelepir.config.gozcu_whitelist, focus.only + notify_all) is refused');
  eq([list.priceBand, list.entries.map((e) => e.years)], [null, [[2019, null], [2019, null]]]);
  const url = 'https://www.sahibinden.com/ilan/vasita-otomobil-toyota-corolla-1-8-hybrid-1310352801/detay';
  const hybrid = { key: '1310352801', url, title: 'Toyota Corolla 1.8 Hybrid Flame X-Pack', price: '2.450.000 TL', year: '2024', km: '12.000' };
  eq([detailCheck(hybrid, list).ok, detailCheck(hybrid, list).match?.family], [true, 'corolla_e210_sedan_hybrid']);
  const clio = { key: '1310352802', url: url.replace('toyota-corolla-1-8-hybrid', 'renault-clio-1-3-tce'),
    title: 'Renault Clio 1.3 TCe EDC Touch', price: '1.000.000 TL', year: '2021' };
  eq(detailCheck(clio, list).why, 'model');
  eq(detailCheck({ ...hybrid, year: '2017' }, list).why, 'model');  // before the first Corolla hybrid year
});

test('app link (1.5.1): the model list from the app is checked, cached per app address and fetched again only for a new rev', async () => {
  const copy = JSON.parse(JSON.stringify(MODEL_WHITELIST));
  eq(normalizeWhitelist(copy), copy, 'the built-in list passes unchanged');
  assert(Object.isFrozen(normalizeWhitelist(copy).entries[0].words), 'not frozen');
  eq(normalizeWhitelist({ ...copy, entries: [] }).entries, [], 'no model at all is a valid list');
  const e0 = copy.entries[0];
  const broken = [
    null, [], 'x', { ...copy, entries: null }, { ...copy, exclude: 'x' }, { ...copy, priceBand: { min: 2, max: 1 } },
    { ...copy, entries: [{ ...e0, words: ['Corolla'] }] }, { ...copy, entries: [{ ...e0, words: [] }] },
    { ...copy, entries: [{ ...e0, tier: 'X' }] }, { ...copy, entries: [{ ...e0, tier: 'toString' }] },
    { ...copy, entries: [{ ...e0, years: [2019] }] }, { ...copy, entries: [{ ...e0, kmMax: -5 }] },
    { ...copy, entries: [{ ...e0, fav: 'yes' }] }, { ...copy, entries: [{ ...e0, family: '' }] },
    { ...copy, exclude: [{ id: 'x', makes: [], words: [] }] }, { ...copy, exclude: [{ id: 'x', makes: [], words: ['1.0'] }] },
  ];
  broken.forEach((b, i) => eq(normalizeWhitelist(b), null, `broken list ${i} accepted`));
  eq([pingWhitelistRev({ whitelist_rev: REV_A }), pingWhitelistRev({ whitelist_rev: null }), pingWhitelistRev({}), pingWhitelistRev({ whitelist_rev: 'x y' })],
    [REV_A, null, null, null]);

  const app = createFakeApp({ whitelist: appList(MODEL_WHITELIST, REV_A) });
  const fetchImpl = app.fetch;
  const got = await fetchAppWhitelist(APP_LINK_OK, { fetchImpl });
  eq([got.rev, got.list], [REV_A, copy]);
  eq(app.calls.at(-1), { path: '/api/gozcu/whitelist', method: 'GET', token: APP_TOKEN });
  eq(await fetchAppWhitelist({ url: APP_ORIGIN, token: 'x'.repeat(30) }, { fetchImpl }), null, 'wrong code');
  eq(await fetchAppWhitelist(APP_LINK_OK, { fetchImpl: createFakeApp().fetch }), null, 'an app without the route (404)');

  const { api } = createFakeChrome({ frame, tabUrl: 'http://127.0.0.1/' });
  const listCalls = () => app.calls.filter((c) => c.path === '/api/gozcu/whitelist').length;
  eq(await loadAppWhitelist(api, APP_LINK_OK), null);
  const before = listCalls();
  eq((await syncAppWhitelist(api, APP_LINK_OK, REV_A, { fetchImpl })).fetched, true);
  eq((await syncAppWhitelist(api, APP_LINK_OK, REV_A, { fetchImpl })).fetched, false, 'same rev: cached');
  eq((await syncAppWhitelist(api, APP_LINK_OK, null, { fetchImpl })).rev, REV_A, 'no rev: the cache');
  eq(listCalls(), before + 1);
  eq((await loadAppWhitelist(api, APP_LINK_OK)).list, copy);
  app.whitelist = { ...appList(MODEL_WHITELIST, REV_B), whitelist: { ...copy, entries: [{ ...e0, words: ['Bad Word'] }] } };
  const kept = await syncAppWhitelist(api, APP_LINK_OK, REV_B, { fetchImpl });
  eq([kept.rev, kept.fetched, listCalls()], [REV_A, false, before + 2], 'an invalid answer keeps the old list');
  app.whitelist = appList({ ...copy, entries: [] }, REV_B);
  const fresh = await syncAppWhitelist(api, APP_LINK_OK, REV_B, { fetchImpl });
  eq([fresh.rev, fresh.fetched, fresh.list.entries, (await loadAppWhitelist(api, APP_LINK_OK)).rev], [REV_B, true, [], REV_B]);
  eq(await loadAppWhitelist(api, { url: 'http://192.168.1.20:8765', token: APP_TOKEN }), null, 'another app address: not this cache');
  app.down = true;
  eq((await syncAppWhitelist(api, APP_LINK_OK, REV_A, { fetchImpl })).rev, REV_B, 'unreachable: the cache stays');
  await saveAppLink(api, APP_LINK_OK);
  await clearAppLink(api);
  eq(await loadAppWhitelist(api, APP_LINK_OK), null, 'forgetting the link forgets its list');
  eq(APP_LINK.whitelistPath, '/api/gozcu/whitelist');
});

test("gozcu over the app link (1.5.1): the app's model list decides which rows wait for their listing page; a new rev in the ping fetches it again", async () => {
  const app = createFakeApp({ whitelist: appList({ ...MODEL_WHITELIST, entries: [] }, REV_A) });
  const fx = await gozcuAppSetup({ app, whitelist: null, clock: () => trTime(12, 0) });
  await fx.gozcu.start(7, 3);
  const listCalls = () => app.calls.filter((c) => c.path === '/api/gozcu/whitelist').length;
  eq((await loadQueue(fx.api, 'sahibinden')).length, 0, "the app's list (no model chosen) wins over the built-in one (9 rows)");
  eq([listCalls(), (await loadAppWhitelist(fx.api, APP_LINK_OK)).rev], [1, REV_A], 'fetched once at the first scan, cached');
  await fx.gozcu.onAlarm({ name: 'gozcu-istek' });
  eq(listCalls(), 1, 'same rev in the ping: not fetched again');
  app.whitelist = appList(MODEL_WHITELIST, REV_B);
  await fx.gozcu.onAlarm({ name: 'gozcu-istek' });
  eq([listCalls(), (await loadAppWhitelist(fx.api, APP_LINK_OK)).rev], [2, REV_B], 'a new rev: fetched at the request alarm');
  eq((await loadAppWhitelist(fx.api, APP_LINK_OK)).list.entries.length, MODEL_WHITELIST.entries.length);
});

test('gozcu (1.5.1): without the app link, or with an app that sends no list, the built-in list applies (a failed fetch is not repeated at once)', async () => {
  const app = createFakeApp(); // an app without the whitelist route (404), no rev in its ping
  const fx = await gozcuAppSetup({ app, whitelist: null, limits: { detailsPerHour: 0 } });
  await fx.gozcu.start(7, 3);
  eq((await loadQueue(fx.api, 'sahibinden')).length, 9, 'the built-in list: 9 of 20 rows');
  const listCalls = () => app.calls.filter((c) => c.path === '/api/gozcu/whitelist').length;
  eq(listCalls(), 1);
  await fx.gozcu.refreshNow(7);
  eq(listCalls(), 1, 'not asked again within whitelistRetryMs');
  eq(await loadAppWhitelist(fx.api, APP_LINK_OK), null);

  await loadFixture('results-sahibinden-like.html');
  const f = createFakeChrome({ frame, tabUrl: SAHIBINDEN_GOZCU_URL, hrefOverride: (t) => t.url, granted: [SAHIBINDEN_ORIGIN] });
  // a list cached from an earlier link does not count once the link is gone
  await f.api.storage.local.set({ [APP_LINK.whitelistKey]: { url: APP_ORIGIN, rev: REV_A, list: { ...MODEL_WHITELIST, entries: [] }, at: 1 } });
  const gozcu = createGozcu(f.api, { now: () => FIXED_DATE, limits: FAST, anyRequestHost: true, appLink: null, fetch: app.fetch });
  const calls = app.calls.length;
  await gozcu.start(7, 3);
  eq([(await loadQueue(f.api, 'sahibinden')).length, app.calls.length], [9, calls], 'no link: the built-in list, nothing asked');
});

// ---------------------------------------------------------------- 1.6: section tabs, damage from the DOM, ekspertiz

/** The 13 parts of listing-arabam-detail.html as its colours say (Tavan white = "Belirtilmemiş"). */
const ARABAM_DAMAGE = ['Ön Tampon: Orijinal', 'Motor Kaputu: Değişmiş', 'Tavan: Belirtilmemiş', 'Sağ Ön Çamurluk: Orijinal',
  'Sağ Ön Kapı: Orijinal', 'Sağ Arka Kapı: Orijinal', 'Sağ Arka Çamurluk: Orijinal', 'Sol Ön Çamurluk: Lokal boyalı',
  'Sol Ön Kapı: Orijinal', 'Sol Arka Kapı: Orijinal', 'Sol Arka Çamurluk: Orijinal', 'Bagaj Kapağı: Orijinal', 'Arka Tampon: Orijinal'];
const ARABAM_FILE = (name) => `${location.origin}/tests/fixtures/files/gallery/arabam/${name}`;

test('readDamage (1.6): the colour of each part matched with the colour legend (arabam-like); rows, attributes, grouped lists and status tables; section names are no state', async () => {
  const closed = await runOnFixture('listing-arabam-detail.html', readDamage, [damageOptions()]);
  eq([closed.lines, closed.legend, closed.errors], [[], 0, []], 'the damage tab is closed: nothing to read');
  const doc = frame.contentDocument;
  doc.querySelector('li[data-pane="p-paint"]').click();
  await waitFor(() => doc.querySelector('#p-paint svg'));
  const open = await runOnFrame(readDamage, [damageOptions()]);
  eq(open.lines, ARABAM_DAMAGE);
  eq([open.counts, open.legend, open.errors], [{ text: 0, attr: 0, colour: 13 }, 5, []]);

  const variant = async (html) => {
    doc.querySelector('main').innerHTML = html;
    const r = await runOnFrame(readDamage, [damageOptions()]);
    eq(r.errors, []);
    return [r.lines, r.counts];
  };
  // the part's own row says it
  eq(await variant(`<h2>Ekspertiz</h2><table>
      <tr><td>Motor Kaputu</td><td>Değişmiş</td></tr><tr><td>Tavan</td><td>Orijinal</td></tr>
      <tr><td>Sol Ön Kapı</td><td>Lokal Boyalı</td></tr><tr><td>Arka Tampon</td><td>Boyalı</td></tr></table>`),
  [['Motor Kaputu: Değişmiş', 'Tavan: Orijinal', 'Sol Ön Kapı: Lokal boyalı', 'Arka Tampon: Boyalı'], { text: 4, attr: 0, colour: 0 }]);
  // classes, data-* and aria-label of the label, its row or a marker; "boya-degisen-item" names the section, not a state
  const box = 'style="display:inline-block;width:10px;height:10px"';
  eq(await variant(`<ul>
      <li class="part-row"><span>Ön Tampon</span> <i class="status-painted" ${box}></i></li>
      <li data-status="degisen"><span>Motor Kaputu</span></li>
      <li><span>Tavan</span> <i class="icon icon-orijinal" ${box}></i></li>
      <li><span aria-label="Sağ Ön Kapı: Lokal boyalı">Sağ Ön Kapı</span></li>
      <li class="boya-degisen-item"><span>Arka Tampon</span></li></ul>`),
  [['Ön Tampon: Boyalı', 'Motor Kaputu: Değişmiş', 'Tavan: Orijinal', 'Sağ Ön Kapı: Lokal boyalı'], { text: 0, attr: 4, colour: 0 }]);
  // grouped lists
  eq(await variant(`<p>Boyalı: Sağ ön çamurluk, Tavan</p>
      <div><h4>Değişen Parçalar</h4> <span>Motor Kaputu</span> <span>Bagaj Kapağı</span>
        <h4>Lokal Boyalı Parçalar</h4> <span>Sol Arka Kapı</span></div>`),
  [['Motor Kaputu: Değişmiş', 'Tavan: Boyalı', 'Sağ Ön Çamurluk: Boyalı', 'Sol Arka Kapı: Lokal boyalı', 'Bagaj Kapağı: Değişmiş'],
    { text: 5, attr: 0, colour: 0 }]);
  // one column per status, the marked cell (a sign or a ticked box)
  eq(await variant(`<table><tr><th>Parça</th><th>Orijinal</th><th>Lokal Boyalı</th><th>Boyalı</th><th>Değişmiş</th></tr>
      <tr><td>Ön Tampon</td><td>✓</td><td></td><td></td><td></td></tr>
      <tr><td>Motor Kaputu</td><td></td><td></td><td></td><td>✓</td></tr>
      <tr><td>Tavan</td><td><input type="checkbox" checked></td><td><input type="checkbox"></td><td><input type="checkbox"></td><td><input type="checkbox"></td></tr>
      <tr><td>Sağ Ön Kapı</td><td></td><td>X</td><td></td><td></td></tr></table>`),
  [['Ön Tampon: Orijinal', 'Motor Kaputu: Değişmiş', 'Tavan: Orijinal', 'Sağ Ön Kapı: Lokal boyalı'], { text: 4, attr: 0, colour: 0 }]);
  // part names in a section named "boya-degisen": no state at all
  eq(await variant(['Ön Tampon', 'Motor Kaputu', 'Tavan', 'Arka Tampon'].map((n) => `<div class="boya-degisen-item"><span>${n}</span></div>`).join('')),
    [[], { text: 0, attr: 0, colour: 0 }]);
  // fewer than 3 parts read: nothing
  eq((await variant('<p>Motor Kaputu: Değişmiş</p><p>Tavan: Orijinal</p>'))[0], []);
});

test('openSections (1.6): the page\'s own tabs and accordions are listed (damage last, open ones not clicked), links to other pages only listed; a click waits for the content and returns the new text', async () => {
  const list = await runOnFixture('listing-arabam-detail.html', openSections, [tabListOptions(8)]);
  eq(list.errors, []);
  eq(list.controls.map((c) => [c.index, c.label, c.damage, c.open, c.kind]), [
    [0, 'İlan Bilgileri', false, true, 'clickable'], [1, 'Açıklama', false, false, 'clickable'],
    [2, 'Donanım Bilgileri', false, false, 'button'], [3, 'Boya, Değişen ve Tramer', true, false, 'clickable'],
  ]);
  eq(list.subpages.map((s) => s.label), ['Ekspertiz raporu (PDF)', 'Ekspertiz Raporu'], 'links to other pages are never clicked');
  const doc = frame.contentDocument;
  const clicks = [];
  doc.addEventListener('click', (e) => clicks.push(e.target.textContent.trim()), true);
  const open = (index) => runOnFrame(openSections, [{ action: 'open', index, settleMs: 20, waitMs: 2000, maxChars: 20000 }]);
  const desc = await open(1);
  eq([desc.clicked, desc.changed, desc.label, desc.errors], [true, true, 'Açıklama', []]);
  for (const s of ['Aracımız 2024 model, 38.500 km, bakımları yetkili serviste yapıldı.', 'Kaput değişti, sol ön çamurlukta lokal boya var; tramer kaydı yok.']) {
    assert(desc.text.includes(s), `description lacks: ${s}\n${desc.text}`);
  }
  assert(!desc.text.includes('Kilometre'), 'the closed info pane is no new text');
  eq((await open(2)).text, 'Klima, hız sabitleyici, park sensörü.');
  const paint = await open(3);
  assert(paint.text.includes('Motor Kaputu') && paint.text.includes('Lokal boyalı -'), paint.text);
  eq(clicks, ['Açıklama', 'Donanım Bilgileri', 'Boya, Değişen ve Tramer']);
  eq(doc.getElementById('phone-out').textContent, '', 'no phone / message button clicked');
  // phone, message, damage-history and sharing controls are never listed, whatever section they name
  doc.querySelector('main').insertAdjacentHTML('beforeend', '<button>Tramer sorgula</button><button>Açıklamayı paylaş</button>'
    + '<button>Telefon numarasını göster</button><button>Ekspertiz yaptır</button>');
  const again = await runOnFrame(openSections, [tabListOptions(8)]);
  eq(again.controls.map((c) => [c.label, c.open]), [['İlan Bilgileri', false], ['Açıklama', false], ['Donanım Bilgileri', true],
    ['Boya, Değişen ve Tramer', true]]);
});

test('ekspertiz (1.6): the report picture and PDF of the listing are found (not the gallery\'s "EKSPERTİZLİ" title, not an advert); focusSection brings the ekspertiz part into view', async () => {
  const page = await runOnFixture('listing-arabam-detail.html', extractPage, [extractOptions()]);
  eq(page.reportImages, [{ url: ARABAM_FILE('ekspertiz-46053797-buyuk.jpg'), text: 'Ekspertiz raporu' }]);
  eq(planReportLinks(page.links, { pdfs: true, maxPdf: 2 }).download, [ARABAM_FILE('ekspertiz-46053797.pdf')]);
  const brief = (r) => [r.found, r.kind, r.label, r.inView, r.moved, r.errors];
  eq(brief(await runOnFrame(focusSection, [reportSectionOptions()])), [true, 'report', 'Ekspertiz raporu', false, true, []]);
  const img = frame.contentDocument.querySelector('#eks img').getBoundingClientRect();
  assert(img.top >= 0 && img.bottom <= frame.contentWindow.innerHeight, `report picture at ${img.top}..${img.bottom}`);
  eq(brief(await runOnFrame(focusSection, [reportSectionOptions()])).slice(0, 4), [true, 'report', 'Ekspertiz raporu', true], 'shown: no second shot');
  // without the picture: its title
  frame.contentDocument.querySelectorAll('#eks img').forEach((x) => x.remove());
  await runOnFrame(focusSection, [{ action: 'top' }]);
  eq(brief(await runOnFrame(focusSection, [reportSectionOptions()])).slice(0, 3), [true, 'title', 'Ekspertiz Raporu']);
  // the sahibinden-like page has no ekspertiz part on show
  eq(brief(await runOnFixture('listing-sahibinden-like.html', focusSection, [reportSectionOptions()])).slice(0, 2), [false, '']);
});

test('gozcu detail (1.6): the listing page\'s tabs are opened (description as text, damage tab last), the damage read from its colours, screenshots of the damage and the ekspertiz part, the report picture and PDF saved; nothing else clicked or opened', async () => {
  const clicks = [];
  const fx = await gozcuSetup({
    whitelist: MODEL_WHITELIST, limits: { ...ON_16 },
    fake: {
      navigateFixture: openListings('listing-arabam-detail.html'),
      afterReload: (f, n) => (n === 1 ? addNewRows(f.contentDocument, ['1310352893']) : undefined),
      afterNavigate: (f, url, n) => {
        if (/\/ilan\//.test(url)) f.contentDocument.addEventListener('click', (e) => clicks.push([n, e.target.textContent.trim()]), true);
      },
    },
  });
  await fx.gozcu.start(7, 3);
  const before = captureFolders(fx.state).length;
  const captures = fx.state.captures.length;
  await fx.gozcu.refreshNow(7);
  assert(fx.state.navigations.every((n) => /\/ilan\/vasita-otomobil-[\w-]+-\d+\/detay$/.test(n.url) || n.url === SAHIBINDEN_GOZCU_URL),
    `only listing pages and the search: ${fx.state.navigations.map((n) => n.url)}`);
  eq(clicks.filter(([n]) => n === 1).map(([, label]) => label), ['Açıklama', 'Donanım Bilgileri', 'Boya, Değişen ve Tramer']);
  eq(clicks.filter(([, label]) => !['Açıklama', 'Donanım Bilgileri', 'Boya, Değişen ve Tramer'].includes(label)), [], 'nothing else');
  const pageCaptures = fx.state.captures.slice(captures, captures + 3);
  eq(pageCaptures.map((c) => c.scrollY > 0), [false, true, true], 'the top, the damage tab, the ekspertiz part');

  const detail = captureFolders(fx.state).slice(before).find((f) => /_sahibinden_1310352893$/.test(f.folder));
  eq(detail.files.map((f) => f.name), ['sayfa.txt', ...[1, 2, 3, 4, 5, 6].map((n) => `foto-0${n}.jpg`),
    'foto-91.jpg', 'foto-92.jpg', 'foto-93.jpg', 'foto-94.jpg', 'ekspertiz-1.pdf', 'meta.json']);
  const meta = JSON.parse(fileText(detail.files.at(-1)));
  eq(meta.files.slice(7).map((f) => [f.name, f.kind, f.screenshot, f.report_image, f.url]), [
    ['foto-91.jpg', 'photo', 'top', undefined, undefined], ['foto-92.jpg', 'photo', 'damage', undefined, undefined],
    ['foto-93.jpg', 'photo', 'ekspertiz', undefined, undefined],
    ['foto-94.jpg', 'photo', undefined, true, ARABAM_FILE('ekspertiz-46053797-buyuk.jpg')],
    ['ekspertiz-1.pdf', 'pdf', undefined, undefined, ARABAM_FILE('ekspertiz-46053797.pdf')],
  ]);
  assert(!meta.report_links.includes(ARABAM_FILE('ekspertiz-46053797.pdf')), 'the saved PDF is no link');
  eq(meta.errors, []);
  const text = fileText(detail.files[0]);
  for (const s of ['--- AÇILAN SEKMELER ---', '[Açıklama]', 'Kaput değişti, sol ön çamurlukta lokal boya var; tramer kaydı yok.',
    '[Donanım Bilgileri]', 'Klima, hız sabitleyici, park sensörü.', '--- HASAR ŞEMASI (sayfa kodundan) ---', ...ARABAM_DAMAGE,
    PHONE_PLACEHOLDER]) {
    assert(text.includes(s), `sayfa.txt lacks: ${s}`);
  }
  for (const s of ['444 55 66', 'TELEFON-GOSTERILDI']) assert(!text.includes(s), `sayfa.txt has: ${s}`);
  const order = ['--- SAYFA METNİ ---', '--- AÇILAN SEKMELER ---', '--- HASAR ŞEMASI (sayfa kodundan) ---'].map((m) => text.indexOf(m));
  eq([...order].sort((a, b) => a - b), order, 'sections in the FORMAT.md order');
  eq([fx.tab.url, (await loadWatches(fx.api))[0].state], [SAHIBINDEN_GOZCU_URL, 'izleniyor']);
});

test('gozcu detail (1.6): on a sahibinden-like page the damage tab is opened with a click and photographed (foto-92); the class diagram stays the HASAR ŞEMASI source', async () => {
  const clicks = [];
  const fx = await gozcuSetup({
    whitelist: MODEL_WHITELIST, limits: { ...ON_16 },
    fake: {
      navigateFixture: openListings(),
      afterReload: (f, n) => (n === 1 ? addNewRows(f.contentDocument, ['1310352893']) : undefined),
      afterNavigate: (f, url) => {
        if (!/\/ilan\//.test(url)) return;
        const doc = f.contentDocument;
        doc.addEventListener('click', (e) => clicks.push(e.target.textContent.trim()), true);
        // the page's tab buttons: the damage one shows its panel (below the fold)
        const panel = doc.getElementById('damage-tab');
        const gap = doc.createElement('div');
        gap.style.height = '1500px';
        panel.before(gap);
        doc.querySelectorAll('.tabs button')[1].addEventListener('click', () => { panel.style.display = 'block'; });
      },
    },
  });
  await fx.gozcu.start(7, 3);
  const before = captureFolders(fx.state).length;
  await fx.gozcu.refreshNow(7);
  eq(clicks.slice(0, 2), ['İlan Detayları', 'Boya, Değişen ve Ekspertiz Bilgisi']);
  assert(!clicks.includes('Telefonu göster'), 'phone clicked');
  const detail = captureFolders(fx.state).slice(before).find((f) => /_sahibinden_1310352893$/.test(f.folder));
  eq(detail.files.map((f) => f.name).filter((n) => /^foto-9/.test(n)), ['foto-91.jpg', 'foto-92.jpg']);
  const text = fileText(detail.files[0]);
  for (const s of ['--- HASAR ŞEMASI (sayfa kodundan) ---', 'Sağ Arka Kapı: Lokal boyalı', 'Arka Tampon: Boyalı']) assert(text.includes(s), s);
});
test('capture (1.6): a manual capture of an arabam-like page whose damage tab the user opened writes its colours as HASAR ŞEMASI; nothing is clicked', async () => {
  const options = { fullPage: false, pdfs: false, photos: false };
  const shut = await captureFixture({ fixture: 'listing-arabam-detail.html', url: ARABAM_URL, options });
  eq(shut.state.scriptFuncs, ['extractPage', 'readDamage']);
  assert(!decodeDataUrl(shut.state.downloads[0].url).includes('--- HASAR ŞEMASI'), 'the closed tab gives nothing');
  const clicks = [];
  const { state } = await captureFixture({
    fixture: 'listing-arabam-detail.html', url: ARABAM_URL, options,
    prepare: async (doc) => {
      doc.querySelector('li[data-pane="p-paint"]').click();
      await waitFor(() => doc.querySelector('#p-paint svg'));
      doc.addEventListener('click', (e) => clicks.push(e.target.textContent), true);
    },
  });
  const text = decodeDataUrl(state.downloads[0].url);
  const lines = text.split('\n');
  const at = lines.indexOf('--- HASAR ŞEMASI (sayfa kodundan) ---');
  eq(lines.slice(at + 1, at + 14), ARABAM_DAMAGE);
  eq(clicks, []);
});
test('lock: jobs run one at a time in order, a failing job does not block the next', async () => {
  const lock = createLock();
  const log = [];
  const job = (name, ms, fail = false) => lock.run(name, async () => {
    log.push(`${name}+`);
    await new Promise((r) => setTimeout(r, ms));
    log.push(`${name}-`);
    if (fail) throw new Error(name);
    return name;
  });
  const results = await Promise.allSettled([job('a', 30), job('b', 5, true), job('c', 1)]);
  eq(log, ['a+', 'a-', 'b+', 'b-', 'c+', 'c-']);
  eq(results.map((r) => r.status), ['fulfilled', 'rejected', 'fulfilled']);
  eq([lock.holder, lock.waiting], [null, 0]);
});

// ---------------------------------------------------------------- runner

async function main() {
  const out = document.getElementById('out');
  const results = [];
  for (const t of tests) {
    const started = performance.now();
    try {
      await t.fn();
      results.push({ name: t.name, ok: true, ms: Math.round(performance.now() - started) });
    } catch (err) {
      results.push({ name: t.name, ok: false, ms: Math.round(performance.now() - started), error: String(err?.stack || err) });
    }
    out.textContent = results.map((r) => `${r.ok ? 'PASS' : 'FAIL'} ${r.name}${r.ok ? '' : `\n${r.error}`}`).join('\n');
  }
  const failed = results.filter((r) => !r.ok).length;
  out.textContent += `\n\n${results.length - failed} passed, ${failed} failed`;
  document.title = failed ? `FAIL ${failed}` : 'PASS';
  try {
    await fetch('/results', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ userAgent: navigator.userAgent, results }),
    });
  } catch {
    // opened without the harness: results are on the page
  }
}

main();
