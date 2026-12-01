/**
 * Pages the extension cannot (or must not) capture, and the Turkish messages shown for them.
 * Pure functions.
 */

/** User-facing messages (Turkish, short). */
export const MESSAGES = Object.freeze({
  restricted: "Bu sayfada çalışmaz (Chrome'un kendi sayfaları, Web Mağazası). İlan sayfasını açıp tekrar dene.",
  file: 'Bilgisayardaki dosyalarda çalışmaz. Dosyayı doğrudan Kelepir/gelen klasörüne koyabilirsin.',
  pdf: "PDF görüntüleyicide çalışmaz. PDF'i Kelepir/gelen klasörüne koy ya da ilan sayfasından gönder.",
  noAccess: 'Bu sayfaya erişemedim. Sayfayı yenileyip Kelepir simgesine tekrar tıkla.',
  noTab: 'Açık sekme bulunamadı. İlan sekmesine geçip tekrar dene.',
  busy: 'Önceki gönderim sürüyor, bitince tekrar dene.',
  saveFailed:
    "Dosya kaydedilemedi. Chrome ayarlarında 'Her dosyanın nereye kaydedileceğini sor' kapalı olmalı.",
});

const STORE_HOSTS = new Set(['chromewebstore.google.com', 'microsoftedge.microsoft.com']);

/**
 * Why a URL cannot be captured, or null when it looks fine.
 * Unknown/empty URLs return null: the service worker then simply tries and maps the error.
 * @param {string|undefined|null} url
 * @returns {'restricted'|'file'|'pdf'|null}
 */
export function restrictedReason(url) {
  if (!url) return null;
  let u;
  try {
    u = new URL(url);
  } catch {
    return null;
  }
  if (u.protocol === 'file:') return 'file';
  if (u.protocol !== 'http:' && u.protocol !== 'https:') return 'restricted';
  const host = u.hostname.toLowerCase();
  if (STORE_HOSTS.has(host)) return 'restricted';
  if (host === 'chrome.google.com' && u.pathname.startsWith('/webstore')) return 'restricted';
  if (/\.pdf$/i.test(u.pathname)) return 'pdf';
  return null;
}

/** Chrome's built-in PDF viewer is an internal extension with this id. */
const PDF_VIEWER_ID = 'mhjfbmdgcfjbbpaeojofohoefgiehjai';

/** chrome.scripting errors that mean "a page Chrome never lets extensions script". */
const RESTRICTED_ERROR_RE = /chrome:\/\/|chrome-extension:\/\/|edge:\/\/|extensions gallery|web ?store/i;

/**
 * Why a chrome.scripting call failed, from the tab URL or, when that is unknown or looks
 * normal, from Chrome's error text (e.g. a PDF served without ".pdf" in its URL).
 * @param {string|undefined|null} url
 * @param {string} [error]  the chrome.scripting error message
 * @returns {'restricted'|'file'|'pdf'|null}  null = no access for another reason
 */
export function scriptErrorReason(url, error = '') {
  const reason = restrictedReason(url);
  if (reason) return reason;
  const text = String(error || '');
  if (text.includes(PDF_VIEWER_ID)) return 'pdf';
  if (RESTRICTED_ERROR_RE.test(text)) return 'restricted';
  return null;
}

/**
 * Message for a failed chrome.scripting call on the given tab URL.
 * @param {string|undefined|null} url
 * @param {string} [error]  the chrome.scripting error message
 * @returns {string}
 */
export function messageForScriptError(url, error = '') {
  const reason = scriptErrorReason(url, error);
  return reason ? MESSAGES[reason] : MESSAGES.noAccess;
}
