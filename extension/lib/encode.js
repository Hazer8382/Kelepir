/**
 * Encoding helpers for chrome.downloads data URLs (MV3 service workers have no
 * URL.createObjectURL, so every generated file travels as a base64 data URL).
 */

/** Chunk size for the base64 encoder; a multiple of 3 so chunk outputs join without padding. */
const CHUNK_BYTES = 3 * 8192;

/**
 * Base64 of a byte array, encoded in chunks (no giant intermediate strings or argument lists).
 * @param {Uint8Array} bytes
 * @returns {string}
 */
export function bytesToBase64Chunked(bytes) {
  const parts = [];
  for (let i = 0; i < bytes.length; i += CHUNK_BYTES) {
    parts.push(btoa(String.fromCharCode.apply(null, bytes.subarray(i, i + CHUNK_BYTES))));
  }
  return parts.join('');
}

/**
 * Base64 of a byte array; uses the native Uint8Array#toBase64 when the browser has it.
 * @param {Uint8Array} bytes
 * @returns {string}
 */
export function bytesToBase64(bytes) {
  return typeof bytes.toBase64 === 'function' ? bytes.toBase64() : bytesToBase64Chunked(bytes);
}

/**
 * Decode base64 to bytes.
 * @param {string} b64
 * @returns {Uint8Array}
 */
export function base64ToBytes(b64) {
  if (typeof Uint8Array.fromBase64 === 'function') return Uint8Array.fromBase64(b64);
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i += 1) out[i] = bin.charCodeAt(i);
  return out;
}

/**
 * Cut `text` so that its UTF-8 form fits in `maxBytes`, never splitting a character.
 * @param {string} text
 * @param {number} maxBytes
 * @returns {string}
 */
export function truncateUtf8(text, maxBytes) {
  const bytes = new TextEncoder().encode(text);
  if (bytes.length <= maxBytes) return text;
  const cut = new TextDecoder('utf-8').decode(bytes.subarray(0, Math.max(0, maxBytes)));
  return cut.replace(/�+$/, '');
}

/**
 * Data URL prefix for a UTF-8 text MIME type.
 * @param {string} mime
 * @returns {string}
 */
function textPrefix(mime) {
  return `data:${mime};charset=utf-8;base64,`;
}

/**
 * Data URL holding `text` as base64 of its UTF-8 bytes (no BOM).
 * @param {string} text
 * @param {string} [mime]
 * @returns {string}
 */
export function textDataUrl(text, mime = 'text/plain') {
  return textPrefix(mime) + bytesToBase64(new TextEncoder().encode(text));
}

/**
 * Text data URL that stays within `maxChars`; the text is shortened (and `marker` appended)
 * only when needed.
 * @param {string} text
 * @param {string} mime
 * @param {number} maxChars
 * @param {string} [marker]
 * @returns {{url: string, truncated: boolean}}
 */
export function fitTextDataUrl(text, mime, maxChars, marker = '') {
  const maxBytes = Math.floor((maxChars - textPrefix(mime).length) / 4) * 3;
  const size = new TextEncoder().encode(text).length;
  if (size <= maxBytes) return { url: textDataUrl(text, mime), truncated: false };
  const markerBytes = new TextEncoder().encode(marker).length;
  const cut = truncateUtf8(text, maxBytes - markerBytes) + marker;
  return { url: textDataUrl(cut, mime), truncated: true };
}

/**
 * Decoded byte size of a base64 data URL (exact for well-formed input).
 * @param {string} dataUrl
 * @returns {number}
 */
export function dataUrlByteSize(dataUrl) {
  const b64 = dataUrl.slice(dataUrl.indexOf(',') + 1);
  const padding = b64.endsWith('==') ? 2 : b64.endsWith('=') ? 1 : 0;
  return Math.floor((b64.length * 3) / 4) - padding;
}
