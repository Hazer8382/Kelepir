/**
 * KVKK helper: removes Turkish phone numbers from captured text before it is saved.
 * Prices ("1.150.000 TL"), km ("85.000 km"), years and 10-digit sahibinden listing numbers
 * (they start with 1) are left alone because a phone needs a 5xx mobile code, or a trunk "0" /
 * "+90" before a 2xx-5xx or 8xx area code, followed by exactly 7 more digits.
 */
import { PHONE_PLACEHOLDER } from './constants.js';

/** One optional separator character inside a phone number. */
const SEP = String.raw`[ \t .\-]`;

/** Area/operator code after a trunk 0 or +90: landlines 2xx-4xx, mobiles 5xx, 8xx (0850, 0800). */
const AREA = String.raw`[2-58]\d{2}`;

const PHONE_RE = new RegExp(
  String.raw`(?<![\d+])(?:` +
    // +90 532 …, (+90) 532 …, 0090 532 …, +90 (0532) …
    String.raw`\(?(?:\+|00)${SEP}?90\)?${SEP}{0,2}\(?0?${SEP}?\(?${AREA}\)?` +
    // 90532… without plus (wa.me links), only before a mobile code
    String.raw`|90${SEP}?\(?5\d{2}\)?` +
    // 0532 …, 0 532 …, (0532) …, 0(532) …, 0332 … (landline)
    String.raw`|\(?0${SEP}{0,2}\(?${AREA}\)?` +
    // 532 123 45 67, 5321234567 (mobile without trunk 0)
    String.raw`|\(?5\d{2}\)?` +
    String.raw`)${SEP}{0,2}\d{3}${SEP}?\d{2}${SEP}?\d{2}(?!\d)`,
  'g',
);

/** JSON-LD keys that only carry contact data. */
const DROP_KEYS = new Set(['telephone', 'faxnumber', 'email']);

/**
 * Replace every Turkish phone number in `text` with "[telefon silindi]".
 * @param {string|null|undefined} text
 * @returns {string}
 */
export function scrubPhones(text) {
  if (!text) return '';
  return String(text).replace(PHONE_RE, PHONE_PLACEHOLDER);
}

/**
 * Deep copy of a JSON value with phone numbers scrubbed from every string and contact keys
 * (telephone, faxNumber, email) removed.
 * @param {unknown} value
 * @param {number} [depth]
 * @returns {unknown}
 */
export function scrubDeep(value, depth = 0) {
  if (typeof value === 'string') return scrubPhones(value);
  if (value === null || typeof value !== 'object' || depth > 25) return value;
  if (Array.isArray(value)) return value.map((v) => scrubDeep(v, depth + 1));
  const out = {};
  for (const [key, v] of Object.entries(value)) {
    if (key === '__proto__' || DROP_KEYS.has(key.toLowerCase())) continue;
    out[key] = scrubDeep(v, depth + 1);
  }
  return out;
}
