/**
 * Builds the files of one capture (sayfa.txt and meta.json content) and decides which report
 * links are downloaded. Pure functions.
 */
import {
  CAPTURE_SCHEMA,
  DAMAGE_PARTS,
  DAMAGE_STATUSES,
  DAMAGE_TEXT_PARTS,
  DAMAGE_TEXT_STATUSES,
  HIDDEN_KEYWORDS_SOURCE,
  LIMITS,
  LIST_COLUMNS_LINE,
  LIST_MARKER,
  PAGE_KIND,
  PDF_PATH_SOURCE,
  REPORT_IMAGE_DENY_SOURCE,
  REPORT_IMAGE_SOURCE,
  REPORT_IMAGE_TEXT_SOURCE,
  REPORT_LINK_SOURCE,
} from './constants.js';
import { textDataUrl } from './encode.js';
import { formatRow } from './list-rows.js';
import { scrubDeep, scrubPhones } from './scrub.js';

/**
 * Options object for the injected extractPage function.
 * @param {typeof LIMITS} [limits]
 * @returns {import('./page-scripts.js').ExtractOptions}
 */
export function extractOptions(limits = LIMITS) {
  return {
    maxText: limits.maxTextChars,
    maxHidden: limits.maxHiddenChars,
    blockMax: limits.hiddenBlockMaxChars,
    blockMin: limits.hiddenBlockMinChars,
    hiddenPattern: HIDDEN_KEYWORDS_SOURCE,
    linkPattern: REPORT_LINK_SOURCE,
    pdfPathPattern: PDF_PATH_SOURCE,
    maxLinks: limits.maxReportCandidates,
    maxJsonLdChars: limits.maxJsonLdChars,
    maxJsonLdBlocks: limits.maxJsonLdBlocks,
    maxFields: limits.maxFieldPairs,
    damageParts: { ...DAMAGE_PARTS },
    damageStatuses: DAMAGE_STATUSES.map(([source, label]) => [source, label]),
    // 1.6: pictures of the listing's ekspertiz report (PageExtract.reportImages)
    reportImagePattern: REPORT_IMAGE_SOURCE,
    reportImageText: REPORT_IMAGE_TEXT_SOURCE,
    reportImageDeny: REPORT_IMAGE_DENY_SOURCE,
    maxReportImages: 3,
  };
}

/**
 * 1.6: options of the injected readDamage (page-damage.js).
 * @returns {import('./page-damage.js').DamageOptions}
 */
export function damageOptions() {
  return {
    parts: DAMAGE_TEXT_PARTS.map(([label, variants]) => [label, [...variants]]),
    statuses: DAMAGE_TEXT_STATUSES.map(([label, variants]) => [label, [...variants]]),
    maxRowChars: 80,
    maxMarkerPx: 40,
  };
}

/**
 * 1.6: the damage lines of a page: the diagram classes extractPage read (sahibinden) when there are
 * any, else the lines of readDamage (arabam's colour legend, part rows, grouped lists).
 * @param {string[]|undefined} fromClasses   PageExtract.damage
 * @param {import('./page-damage.js').DamageReading|null|undefined} reading
 * @returns {string[]}
 */
export function pickDamage(fromClasses, reading) {
  if (Array.isArray(fromClasses) && fromClasses.length) return fromClasses;
  return reading && Array.isArray(reading.lines) ? reading.lines.filter((l) => typeof l === 'string') : [];
}

/**
 * Whether a report-link candidate looks like a PDF file that may be downloaded: its path ends
 * in .pdf / is a sahibinden /expertise/<n>/ attachment, or its element says type="...pdf".
 * Anything else (HTML pages, viewers, "report" endpoints, embeds without a PDF type) is only
 * listed as a link, so the extension never requests a page that is not a PDF.
 * @param {import('./page-scripts.js').ReportLinkCandidate} candidate
 * @returns {boolean}
 */
export function isPdfCandidate(candidate) {
  if (!candidate || typeof candidate.url !== 'string') return false;
  if (candidate.pdf) return true;
  try {
    const path = new URL(candidate.url).pathname;
    return /\.pdf$/i.test(path) || new RegExp(PDF_PATH_SOURCE, 'i').test(path);
  } catch {
    return false;
  }
}

/**
 * Split candidates into PDFs to download (at most `maxPdf`, only when enabled) and links that
 * go to meta.json report_links.
 * @param {import('./page-scripts.js').ReportLinkCandidate[]} candidates
 * @param {{pdfs: boolean, maxPdf: number}} options
 * @returns {{download: string[], links: string[]}}
 */
export function planReportLinks(candidates, { pdfs, maxPdf }) {
  const download = [];
  const links = [];
  for (const c of candidates || []) {
    if (pdfs && download.length < maxPdf && isPdfCandidate(c)) download.push(c.url);
    else if (c && typeof c.url === 'string') links.push(c.url);
  }
  return { download, links };
}

/**
 * Collapse a possibly multi-line value into one header line.
 * @param {string} value
 * @returns {string}
 */
function oneLine(value) {
  return String(value || '')
    .split(/\r?\n/)
    .map((line) => line.replace(/\s+/g, ' ').trim())
    .filter(Boolean)
    .join(' / ');
}

/**
 * Content of sayfa.txt: header lines, then the page text and the extra sections.
 * A search-result page ("liste") gets the LİSTE SATIRLARI section after the page text instead
 * of the listing sections (hidden blocks, damage diagram, fields, report links).
 * Phone numbers are scrubbed everywhere except in URLs. `extraHeader` lines (the Gözcü's
 * "Gözcü: evet" / "Gözcü ilk tarama: evet") follow the "Sayfa türü" line.
 * @param {{page: import('./page-scripts.js').PageExtract, capturedAt: string, note: string,
 *   site: string, listingId: string|null, reportLinks: string[], pageUrl?: string,
 *   pageKind?: 'ilan'|'liste', rows?: import('./page-list.js').ListRow[], extraHeader?: string[]}} args
 * @returns {string}
 */
export function buildPageText({
  page, capturedAt, note, site, listingId, reportLinks, pageUrl = page.href, pageKind = PAGE_KIND.listing, rows = [],
  extraHeader = [],
}) {
  const isList = pageKind === PAGE_KIND.list;
  const lines = [
    `URL: ${pageUrl}`,
    `Başlık: ${oneLine(scrubPhones(page.title)) || '-'}`,
    `Yakalama zamanı: ${capturedAt}`,
    `Kullanıcı notu: ${oneLine(scrubPhones(note)) || '-'}`,
    `Site: ${site}`,
    `İlan no: ${listingId || '-'}`,
    `Sayfa türü: ${isList ? PAGE_KIND.list : PAGE_KIND.listing}`,
    ...extraHeader.map((line) => oneLine(line)).filter(Boolean),
    '',
    '--- SAYFA METNİ ---',
    scrubPhones(page.text).replace(/\n{3,}/g, '\n\n').trim(),
  ];
  if (page.textTruncated) lines.push('[... metin kısaltıldı]');
  if (isList) {
    lines.push('', LIST_MARKER, LIST_COLUMNS_LINE, ...(rows || []).map(formatRow));
    return `${lines.join('\n')}\n`;
  }
  if (page.opened?.length) {
    // 1.6: the text each opened tab brought onto the page (Gözcü listing pages), "[<tab label>]" per tab.
    lines.push('', '--- AÇILAN SEKMELER ---');
    for (const { label, text } of page.opened) {
      lines.push(`[${oneLine(label).replace(/[[\]]/g, '').slice(0, 80) || 'sekme'}]`, scrubPhones(text).replace(/\n{3,}/g, '\n\n').trim());
    }
  }
  if (page.hidden?.length) {
    lines.push('', '--- GİZLİ BÖLÜMLER ---');
    page.hidden.forEach((text, i) => lines.push(`[${i + 1}]`, scrubPhones(text)));
    if (page.hiddenTruncated) lines.push('[... gizli bölümler kısaltıldı]');
  }
  if (page.damage?.length) lines.push('', '--- HASAR ŞEMASI (sayfa kodundan) ---', ...page.damage);
  if (page.fields?.length) {
    lines.push('', '--- ALANLAR ---', ...page.fields.map(([k, v]) => `${scrubPhones(k)}: ${scrubPhones(v)}`));
  }
  if (reportLinks?.length) lines.push('', '--- RAPOR BAĞLANTILARI ---', ...reportLinks);
  return `${lines.join('\n')}\n`;
}

/**
 * @typedef {Object} CaptureFile
 * @property {string} name   file name inside the capture folder (as saved by Chrome)
 * @property {'text'|'screenshot'|'photo'|'pdf'|'data'} kind  ('data': the Gözcü's rows.json / gozcu-durum.json)
 * @property {number} bytes  size reported by chrome.downloads (0 if unknown)
 * @property {string} [url]  source URL (photos and PDFs)
 * @property {'top'|'damage'|'ekspertiz'} [screenshot]  1.3.2: a Gözcü page screenshot saved as a photo (foto-91 /
 *   foto-92); 1.6 'ekspertiz': the listing's ekspertiz part (foto-93)
 * @property {boolean} [report_image]  1.6: a picture of the listing's ekspertiz report (Gözcü, foto-94 ... foto-96)
 */

/**
 * meta.json object (schema kelepir-capture/1, see FORMAT.md). Always the same 14 keys.
 * @param {{captureId: string, page: import('./page-scripts.js').PageExtract, site: string,
 *   listingId: string|null, capturedAt: string, note: string, files: CaptureFile[],
 *   reportLinks: string[], errors: string[], version: string, url?: string}} args
 * @returns {Object}
 */
export function buildMeta({
  captureId, page, site, listingId, capturedAt, note, files, reportLinks, errors, version, url = page.href,
}) {
  return {
    schema: CAPTURE_SCHEMA,
    capture_id: captureId,
    url,
    site,
    listing_id: listingId || null,
    title: scrubPhones(page.title),
    captured_at: capturedAt,
    note: scrubPhones(note),
    files,
    report_links: reportLinks,
    json_ld: scrubDeep(page.jsonLd || []),
    og: scrubDeep(page.og || {}),
    errors,
    extension_version: version,
  };
}

/**
 * Data URL of meta.json within `maxChars`: drops json_ld, then og, when the page had huge ones.
 * @param {Object} meta
 * @param {number} maxChars
 * @returns {string}
 */
export function metaDataUrl(meta, maxChars) {
  const encode = (m) => textDataUrl(`${JSON.stringify(m, null, 2)}\n`, 'application/json');
  let url = encode(meta);
  if (url.length <= maxChars) return url;
  const slim = { ...meta, json_ld: [], errors: [...meta.errors, 'json_ld çok büyük, atlandı'] };
  url = encode(slim);
  if (url.length <= maxChars) return url;
  return encode({ ...slim, og: {}, errors: [...slim.errors, 'og çok büyük, atlandı'] });
}
