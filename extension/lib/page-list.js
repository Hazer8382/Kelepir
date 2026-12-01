/**
 * Injected into the tab with chrome.scripting.executeScript: the rows of a search-results page
 * (one row per listing: link, title, price, year, km, colour, il / ilçe, date, seller type).
 *
 * Like page-scripts.js, the function is self-contained (Chrome serialises its source): no
 * imports, no module constants, settings only through `opts`, plain JSON result. It only reads
 * the page; it never navigates, clicks or fetches.
 */

/**
 * @typedef {Object} ListOptions
 * @property {number} maxRows
 * @property {number} maxRowChars       a row container never grows past this much text
 * @property {string[]} detailPatterns  RegExp sources tested on link paths (group 1 = listing id)
 * @property {string[]} provinces       ASCII-folded province names
 * @property {string[]} colors          ASCII-folded colour names
 * @property {Array<[string, string]>} sellers  [ASCII-folded phrase, label]
 * @property {boolean} [thumbs]         also read each row's thumbnail URL (Gözcü only)
 * @property {string} [junkPattern]     RegExp source: image class/id/alt or URL path that is no car picture
 * @property {string[]} [lazyAttrs]     attributes of lazy image loaders
 */

/**
 * @typedef {Object} ListRow
 * @property {string} url       listing link, absolute, without #hash
 * @property {string} key       listing id taken from the link
 * @property {string} title     row title (table layouts: Marka/Seri/Model columns first)
 * @property {string} price     "1.150.000 TL" ('' when not shown)
 * @property {string} year      "2020"
 * @property {string} km        "85.000 km"
 * @property {string} color     "Beyaz"
 * @property {string} location  "Konya / Selçuklu" (as shown)
 * @property {string} date      "28 Kasım 2026", "Bugün", ...
 * @property {string} seller    "Sahibinden" | "Galeriden" | "Yetkili Bayiden" | "Rent a Car'dan"
 * @property {string} [thumb]   the row's picture as the page shows it (only with opts.thumbs; '' when none)
 */

/**
 * @typedef {Object} ListExtract
 * @property {string} href
 * @property {ListRow[]} rows   document order, one per listing
 * @property {boolean} strong   rows come from known listing-path patterns (else id links in priced cards)
 * @property {string[]} errors
 */

/**
 * Read the result rows of the current page. Links in page-level header/footer, nav and aside
 * are ignored; a row is the largest element around a listing link that holds no other listing
 * (a table row stops at its <tr>).
 * @param {ListOptions} opts
 * @returns {ListExtract}
 */
export function extractListRows(opts) {
  const out = { href: String(location.href), rows: [], strong: false, errors: [] };
  try {
    const collapse = (s) => String(s || '').replace(/\s+/g, ' ').trim();
    /** Comparison form: Turkish lower case, ASCII letters, no apostrophes. */
    const fold = (s) => collapse(s).toLocaleLowerCase('tr').replace(/ı/g, 'i').normalize('NFD')
      .replace(/[̀-ͯ]/g, '').replace(/['’`]/g, '');

    // ------------------------------------------------------------ listing links
    const SECOND_LEVEL = new Set(['com', 'net', 'org', 'gen', 'web', 'k12', 'gov', 'edu', 'bel', 'av', 'pol', 'tsk',
      'biz', 'info', 'name', 'tv', 'co', 'ac']);
    /** Registrable domain, roughly ("www.x.com.tr" -> "x.com.tr"); IP hosts stay as they are. */
    const siteKey = (host) => {
      const h = String(host || '').toLowerCase().replace(/\.$/, '');
      if (!h.includes('.') || /^[\d.]+$/.test(h) || h.includes(':')) return h;
      const labels = h.split('.');
      const n = labels.length >= 3 && labels[labels.length - 1].length === 2
        && SECOND_LEVEL.has(labels[labels.length - 2]) ? 3 : 2;
      return labels.slice(-n).join('.');
    };
    const pageLevel = (el) => !el.parentElement || !el.parentElement.closest('main, article, section, li, td, [role="main"]');
    /** Site chrome: nav/aside anywhere, header/footer only at page level (cards may have their own). */
    const outsideContent = (el) => {
      if (el.closest('nav, aside, [role="navigation"], [role="complementary"], [role="search"]')) return true;
      const hf = el.closest('header, footer, [role="banner"], [role="contentinfo"]');
      return Boolean(hf) && pageLevel(hf);
    };
    const strongRes = (opts.detailPatterns || []).map((s) => new RegExp(s, 'i'));
    const UUID = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i;
    const classify = (u) => {
      let path = u.pathname;
      try {
        path = decodeURIComponent(path);
      } catch {
        // keep the encoded path
      }
      for (const re of strongRes) {
        const m = path.match(re);
        if (m) return { key: m[1], strong: true };
      }
      // A file (PDF report, image, document) is never a listing page.
      if (/\.(?!html?$|php$|aspx?$|jsp$)[a-z0-9]{2,5}$/i.test(path)) return null;
      const tail = path.split('/').filter(Boolean).slice(-2).join('/');
      const uuid = tail.match(UUID);
      if (uuid) return { key: uuid[0].toLowerCase(), strong: false };
      const runs = tail.match(/\d{5,}/g);
      if (runs) return { key: runs[runs.length - 1], strong: false };
      return null;
    };

    const pageUrl = String(location.href).split('#')[0];
    const pageSite = siteKey(location.hostname);
    const found = [];
    for (const a of document.querySelectorAll('a[href]')) {
      const raw = String(a.getAttribute('href') || '').trim();
      if (!raw || raw.startsWith('#') || /^(?:javascript|mailto|tel|sms|whatsapp):/i.test(raw)) continue;
      let u;
      try {
        u = new URL(raw, document.baseURI);
      } catch {
        continue;
      }
      if ((u.protocol !== 'http:' && u.protocol !== 'https:') || siteKey(u.hostname) !== pageSite) continue;
      u.hash = '';
      if (u.href === pageUrl || u.href.length > 2000) continue;
      const c = classify(u);
      if (!c || outsideContent(a)) continue;
      found.push({ a, url: u.href, key: c.key, strong: c.strong });
    }
    out.strong = found.some((l) => l.strong);
    const links = out.strong ? found.filter((l) => l.strong) : found;
    if (!links.length) return out;

    // ------------------------------------------------------------ row containers
    const keyOfLink = new Map(links.map((l) => [l.a, l.key]));
    const sets = new Map();
    for (const l of links) {
      for (let p = l.a.parentElement; p; p = p.parentElement) {
        let s = sets.get(p);
        if (!s) {
          s = new Set();
          sets.set(p, s);
        }
        s.add(l.key);
      }
    }
    const isBoundary = (el) => /^(?:li|article)$/.test(el.localName) || /^(?:listitem|article)$/.test(el.getAttribute('role') || '');
    const textLen = (el) => (el.textContent || '').length;
    const containerOf = (a) => {
      let el = a;
      for (;;) {
        if (el.localName === 'tr' || el.getAttribute('role') === 'row') return el;
        const p = el.parentElement;
        if (!p || p === document.body || p === document.documentElement) return el;
        const s = sets.get(p);
        if (!s || s.size !== 1) return el;
        const len = textLen(p);
        if (len > opts.maxRowChars) return el;
        // A lone card (one result) stops at its li/article when the parent has much more text.
        if (isBoundary(el) && len > textLen(el) * 1.5 + 200) return el;
        el = p;
      }
    };
    const occurrences = [];
    const byKey = new Map();
    for (const l of links) {
      const known = byKey.get(l.key) || [];
      if (known.some((c) => c.contains(l.a))) continue;
      const container = containerOf(l.a);
      known.push(container);
      byKey.set(l.key, known);
      occurrences.push({ key: l.key, url: l.url, container, order: occurrences.length });
    }

    // ------------------------------------------------------------ row text
    const SKIP = new Set(['script', 'style', 'noscript', 'template', 'svg', 'button', 'select', 'option', 'textarea',
      'input', 'del', 's', 'strike', 'iframe', 'object', 'embed', 'video', 'audio', 'canvas', 'img', 'picture', 'map']);
    const displays = new Map();
    const displayOf = (el) => {
      let d = displays.get(el);
      if (d === undefined) {
        d = getComputedStyle(el).display;
        displays.set(el, d);
      }
      return d;
    };
    /** Visual lines of a subtree: a new line per block box, " / " where a <br> splits a block. */
    const linesOf = (root) => {
      const lines = [];
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, {
        acceptNode: (n) => (n.nodeType === 1 && (SKIP.has(n.localName) || displayOf(n) === 'none')
          ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT),
      });
      let current = null;
      let brSeen = false;
      for (let n = walker.nextNode(); n; n = walker.nextNode()) {
        if (n.nodeType === 1) {
          if (n.localName === 'br') brSeen = true;
          continue;
        }
        const t = collapse(n.data);
        if (!t) continue;
        let block = n.parentElement;
        while (block && block !== root && /^(?:inline|contents)$/.test(displayOf(block))) block = block.parentElement;
        if (current && current.block === block) current.text += (brSeen ? ' / ' : ' ') + t;
        else {
          current = { text: t, block };
          lines.push(current);
        }
        brSeen = false;
      }
      return lines.map((l) => l.text);
    };

    // ------------------------------------------------------------ field recognisers
    const MONTHS = 'ocak|[şs]ubat|mart|nisan|may[ıi]s|haziran|temmuz|a[ğg]ustos|eyl[üu]l|ekim|kas[ıi]m|aral[ıi]k';
    const PRICE_RE = /(\d{1,3}(?:[.\s]\d{3})+|\d{4,9})(?:,\d{1,2})?\s*(?:tl|₺|try)(?![\p{L}\d])|(?:₺|tl)\s*(\d{1,3}(?:[.\s]\d{3})+|\d{4,9})(?:,\d{1,2})?(?![\d.])/u;
    const KM_RE = /(?<![\d.,])(\d{1,3}(?:[.\s]\d{3})+|\d{1,7})\s*(?:km|kilometre)(?![\p{L}])/u;
    const DATE_RE = new RegExp(`(?<![\\p{L}\\d])(?:(\\d{1,2})\\s+(${MONTHS})(?:\\s*/?\\s*(\\d{4}))?|\\d{1,2}[./]\\d{1,2}[./]\\d{4}`
      + '|bugün|dün|\\d+\\s+(?:dakika|saat|gün|hafta|ay)\\s+önce)(?![\\p{L}\\d])', 'u');
    const YEAR_RE = /^(?:model(?:\s+y[ıi]l[ıi])?\s*:?\s*)?((?:19[5-9]|20[0-4])\d)(?:\s+model[ıi]?)?$/u;
    const maxYear = new Date().getFullYear() + 1;
    const provinces = new Set(opts.provinces || []);
    const colors = opts.colors || [];
    const sellers = (opts.sellers || []).map(([phrase, label]) => [new RegExp(`(?:^|[^a-z])${phrase}(?:$|[^a-z])`), label]);
    const groupDigits = (raw) => String(raw).replace(/\D/g, '').replace(/\B(?=(\d{3})+(?!\d))/g, '.');
    /** Match on the Turkish lower-case form; positions map back when the length is unchanged. */
    const findIn = (text, re) => {
      const low = text.toLocaleLowerCase('tr');
      const m = low.match(re);
      if (!m) return null;
      const end = m.index + m[0].length;
      const original = low.length === text.length ? text.slice(m.index, end) : m[0];
      return { m, start: m.index, end, original };
    };
    const cut = (text, hit) => `${text.slice(0, hit.start)} ${text.slice(hit.end)}`;
    const priceOf = (text) => {
      const hit = findIn(text, PRICE_RE);
      return hit ? `${groupDigits(hit.m[1] || hit.m[2])} TL` : '';
    };
    const kmOf = (text) => {
      const hit = findIn(text, KM_RE);
      if (hit) return `${groupDigits(hit.m[1])} km`;
      const plain = collapse(text);
      return /^(?:\d{1,3}(?:\.\d{3})+|\d{1,7})$/.test(plain) ? `${groupDigits(plain)} km` : '';
    };
    const dateValue = (hit) => (hit.m[2] ? hit.original.replace(/\s*\/\s*/, ' ') : hit.original);
    const dateOf = (text) => {
      const hit = findIn(text, DATE_RE);
      return hit ? dateValue(hit) : '';
    };
    const yearOf = (text) => {
      const m = collapse(text).toLocaleLowerCase('tr').match(YEAR_RE);
      return m && Number(m[1]) <= maxYear ? m[1] : '';
    };
    const isColor = (f) => f.length <= 25 && colors.some((c) => f === c || f.startsWith(`${c} `));
    const sellerOf = (f) => {
      const hit = sellers.find(([re]) => re.test(f));
      return hit ? hit[1] : '';
    };
    const hasProvince = (f) => f.split(/[^a-z]+/).some((w) => provinces.has(w));

    // ------------------------------------------------------------ table header labels
    const labelKey = (f) => {
      if (!f) return '';
      if (/^(?:ilan )?baslik|^ilan basligi$/.test(f)) return 'title';
      if (/^(?:model )?yil/.test(f)) return 'year';
      if (/^(?:marka|seri|model|versiyon|paket)$/.test(f)) return 'model';
      if (/^(?:km|kilometre)$/.test(f)) return 'km';
      if (/^renk/.test(f)) return 'color';
      if (/^fiyat/.test(f)) return 'price';
      if (/tarih/.test(f)) return 'date';
      if (/^il\b|ilce|konum|sehir|semt|lokasyon|^yer$|bolge/.test(f)) return 'location';
      if (/kimden|satici tipi/.test(f)) return 'seller';
      return '';
    };
    const tableLabels = new Map();
    const headerLabels = (table) => {
      if (tableLabels.has(table)) return tableLabels.get(table);
      let header = null;
      if (table.tHead && table.tHead.rows.length) header = table.tHead.rows[table.tHead.rows.length - 1];
      else header = [...table.rows].find((tr) => [...tr.cells].some((c) => c.localName === 'th')) || null;
      let labels = null;
      if (header) {
        labels = [];
        let col = 0;
        for (const cell of header.cells) {
          const span = Math.max(1, cell.colSpan || 1);
          labels[col] = labelKey(fold(cell.textContent));
          col += span;
        }
      }
      tableLabels.set(table, labels);
      return labels;
    };

    // ------------------------------------------------------------ one row
    const fit = (s) => {
      const t = collapse(s);
      return t.length <= 200 ? t : '';
    };
    const titleOf = (container, key) => {
      for (const h of container.querySelectorAll('h1, h2, h3, h4, h5, h6')) {
        const t = fit(h.textContent);
        if (t) return t;
      }
      for (const el of container.querySelectorAll('[class*="title" i], [class*="baslik" i], [class*="başlık" i], [itemprop="name"]')) {
        const t = fit(el.textContent);
        if (t.length >= 5) return t;
      }
      let best = '';
      for (const a of container.querySelectorAll('a[href]')) {
        if (keyOfLink.get(a) !== key) continue;
        const t = fit(a.textContent);
        if (t.length > best.length && !/^[\d.,\s]+(?:tl|₺)?$/i.test(t)) best = t;
      }
      if (best) return best;
      const img = container.querySelector('img[alt]');
      return img ? fit(img.getAttribute('alt')) : '';
    };
    const linkTitle = (cell, key) => {
      let best = '';
      for (const a of cell.querySelectorAll('a[href]')) {
        const t = fit(a.textContent);
        if (t.length > best.length && (keyOfLink.get(a) === key || !keyOfLink.has(a))) best = t;
      }
      return best;
    };
    /**
     * The row's picture as the page shows it (Gözcü): the loaded image, else its src, else a lazy
     * loader's attribute. Logos, icons, badges, tiny pictures, data:/blob: and SVG are skipped.
     */
    const junkRe = opts.junkPattern ? new RegExp(opts.junkPattern, 'i') : null;
    const thumbUrl = (raw) => {
      const s = String(raw || '').trim();
      if (!s || /^(?:data|blob|javascript):/i.test(s)) return '';
      let u;
      try {
        u = new URL(s, document.baseURI);
      } catch {
        return '';
      }
      if ((u.protocol !== 'http:' && u.protocol !== 'https:') || u.href.length > 2000) return '';
      u.hash = '';
      let path = u.pathname;
      try {
        path = decodeURIComponent(path);
      } catch {
        // keep the encoded path
      }
      if (/\.svg$/i.test(path) || (junkRe && junkRe.test(path))) return '';
      return u.href;
    };
    const thumbOf = (container) => {
      for (const img of container.querySelectorAll('img')) {
        const label = `${img.getAttribute('class') || ''} ${img.id || ''} ${img.getAttribute('alt') || ''}`;
        if (junkRe && junkRe.test(label)) continue;
        const loaded = img.complete && img.naturalWidth > 0;
        if (loaded && img.naturalWidth < 24 && img.naturalHeight < 24) {
          // a 1x1 lazy placeholder: the real picture is in a data attribute
          const lazy = (opts.lazyAttrs || []).map((name) => thumbUrl(img.getAttribute(name))).find(Boolean);
          if (lazy) return lazy;
          continue;
        }
        const shown = thumbUrl(loaded ? img.currentSrc || img.getAttribute('src') : '');
        if (shown) return shown;
        // Not loaded yet: a lazy loader's attribute before a placeholder src.
        const candidates = [...(opts.lazyAttrs || []).map((name) => img.getAttribute(name)), img.getAttribute('src')];
        for (const raw of candidates) {
          const url = thumbUrl(raw);
          if (url) return url;
        }
      }
      return '';
    };

    const extractRow = (container, key, url) => {
      const row = { url, key, title: '', price: '', year: '', km: '', color: '', location: '', date: '', seller: '' };
      const tokens = [];
      let model = '';
      if (container.localName === 'tr') {
        const table = container.closest('table');
        const labels = table ? headerLabels(table) : null;
        let col = 0;
        for (const cell of container.cells) {
          const label = labels ? labels[col] || '' : '';
          col += Math.max(1, cell.colSpan || 1);
          const lines = linesOf(cell);
          if (!lines.length) continue;
          const joined = lines.join(' / ');
          const spaced = lines.join(' ');
          if (label === 'title') {
            if (!row.title) row.title = linkTitle(cell, key) || fit(spaced);
          } else if (label === 'model') {
            model = collapse(`${model} ${spaced}`);
          } else if (label === 'location') {
            if (!row.location) row.location = joined;
          } else if (label === 'color') {
            if (!row.color) row.color = spaced;
          } else if (label === 'seller') {
            if (!row.seller) row.seller = sellerOf(fold(spaced)) || spaced;
          } else if (label === 'price') {
            if (!row.price) row.price = priceOf(joined);
          } else if (label === 'km') {
            if (!row.km) row.km = kmOf(spaced);
          } else if (label === 'year') {
            if (!row.year) row.year = yearOf(spaced);
          } else if (label === 'date') {
            if (!row.date) row.date = dateOf(joined) || spaced.slice(0, 40);
          } else {
            for (const text of lines) tokens.push({ text, cell: true });
          }
        }
      } else {
        for (const text of linesOf(container)) tokens.push({ text, cell: false });
      }
      if (!row.title) row.title = titleOf(container, key);
      if (model && !fold(row.title).includes(fold(model))) row.title = row.title ? `${model} - ${row.title}` : model;

      const titleFold = fold(row.title);
      for (const tok of tokens) {
        const f = fold(tok.text);
        if (!f || f === titleFold || (f.length >= 12 && titleFold.includes(f))) continue;
        let rest = tok.text;
        const price = findIn(rest, PRICE_RE);
        if (price) {
          if (!row.price) row.price = `${groupDigits(price.m[1] || price.m[2])} TL`;
          rest = cut(rest, price);
        }
        const km = findIn(rest, KM_RE);
        if (km) {
          if (!row.km) row.km = `${groupDigits(km.m[1])} km`;
          rest = cut(rest, km);
        }
        const date = findIn(rest, DATE_RE);
        if (date) {
          if (!row.date) row.date = dateValue(date);
          rest = cut(rest, date);
        }
        for (const part of rest.split(/\s*[·•|]\s*/)) {
          const sub = collapse(part);
          if (!sub) continue;
          const sf = fold(sub);
          const year = row.year ? '' : yearOf(sub);
          if (year) row.year = year;
          else if (!row.color && isColor(sf)) row.color = sub;
          else if (!row.seller && sellerOf(sf)) row.seller = sellerOf(sf);
          else if (!row.location && sub.length <= 60 && hasProvince(sf)) row.location = sub;
          else if (tok.cell && !row.km && /^\d{1,3}(?:\.\d{3})+$/.test(sub)) row.km = `${sub} km`;
        }
      }
      for (const k of ['price', 'year', 'km', 'color', 'location', 'date', 'seller']) row[k] = collapse(row[k]).slice(0, 80);
      row.title = collapse(row.title).slice(0, 200);
      if (opts.thumbs) row.thumb = thumbOf(container);
      return row;
    };

    // ------------------------------------------------------------ rows
    const visible = (el) => (typeof el.checkVisibility === 'function'
      ? el.checkVisibility({ checkVisibilityCSS: true, visibilityProperty: true })
      : el.getClientRects().length > 0);
    const filled = (r) => ['title', 'price', 'year', 'km', 'color', 'location', 'date', 'seller'].filter((k) => r[k]).length;
    const best = new Map();
    for (const occ of occurrences) {
      if (!visible(occ.container)) continue;
      const row = extractRow(occ.container, occ.key, occ.url);
      if (!out.strong && !row.price) continue; // id links without a price are not listing cards
      const prev = best.get(occ.key);
      if (!prev) best.set(occ.key, { row, order: occ.order });
      else {
        const thumb = prev.row.thumb || row.thumb;
        if (filled(row) > filled(prev.row)) prev.row = row;
        if (opts.thumbs) prev.row.thumb = thumb || '';
      }
    }
    out.rows = [...best.values()].sort((a, b) => a.order - b.order).slice(0, opts.maxRows).map((b) => b.row);
  } catch (err) {
    out.errors.push(`liste: ${String((err && err.message) || err)}`);
  }
  return out;
}
