/**
 * Injected into the listing tab with chrome.scripting.executeScript (1.6): the per-part paint /
 * replacement state of the page's damage section, read from the DOM when the diagram does not carry
 * sahibinden's "<part> <status>" classes (page-scripts.js extractPage, step 'damage').
 *
 * Why: arabam shows the state of each part only as a colour (a coloured car diagram, a colour legend
 * "Orijinal / Lokal boyalı / Boyalı / Değişmiş / Belirtilmemiş", the 13 part names in a list), so the
 * page text has the legend words and the part names but not which part is which (2026-12-03: a
 * replaced hood of listing 46053797 never reached the app). The real arabam markup has never been
 * seen here (the server may not request the site, CLAUDE.md), so this reader assumes no class or id
 * names; it finds the parts by their names and reads a part's state, in this order of trust:
 *   1. text: the part's own row says it ("Motor Kaputu: Değişmiş", "Motor Kaputu  Değişmiş"), a grouped
 *      list does ("Değişen Parçalar" + "Motor Kaputu"; "Boyalı: Sağ ön çamurluk, Tavan"), or a table
 *      with one column per status marks one cell of the part's row (✓ / X / a checked box);
 *   2. attributes: a status word in the class / data-* / aria-label / title / picture file name of
 *      the part, its row or a small marker in the row ("part changed", data-status="degisen",
 *      aria-label="Motor Kaputu: Değişmiş", "kaput-boyali.svg"); only a value that says nothing else
 *      counts (a "boya-degisen-item" class is a section name, not a state);
 *   3. colour: the colour of the part's marker (an SVG shape's fill, a dot's background, a ::before,
 *      at last the label's own text colour) equal to the colour of exactly one legend entry of the
 *      same page (a legend needs at least two statuses with their own colours).
 * A part with conflicting readings of the same kind takes the most severe one; a part's row whose
 * markers match two legend colours gives no colour reading. At least 3 parts must be read (as
 * extractPage's damage step), else nothing is reported.
 *
 * Self-contained like page-scripts.js (no imports, settings through `opts`, JSON result). It reads
 * the DOM and computed styles only; it never clicks, scrolls or fetches. It remembers the element
 * around the parts it read (globalThis.__kelepirDamageBox) for focusSection's damage screenshot.
 */

/**
 * @typedef {Object} DamageOptions
 * @property {Array<[string, string[]]>} parts      [label, folded variants] (constants.js DAMAGE_TEXT_PARTS)
 * @property {Array<[string, string[]]>} statuses   [label, folded variants], least severe first (DAMAGE_TEXT_STATUSES)
 * @property {number} [maxRowChars]                 a part's row is at most this long (folded)
 * @property {number} [maxMarkerPx]                 a colour marker is at most this wide and tall
 */

/**
 * @typedef {Object} DamageReading
 * @property {string} href
 * @property {string[]} lines     "Motor Kaputu: Değişmiş" in the parts' order; [] when fewer than 3 parts were read
 * @property {{text: number, attr: number, colour: number}} counts  parts read by each kind of sign
 * @property {number} legend      legend colours found (0: no colour legend)
 * @property {string[]} errors
 */

/**
 * @param {DamageOptions} opts
 * @returns {DamageReading}
 */
export function readDamage(opts) {
  const out = { href: String(location.href), lines: [], counts: { text: 0, attr: 0, colour: 0 }, legend: 0, errors: [] };
  try {
    const maxRow = Number(opts.maxRowChars) || 80;
    const maxMarker = Number(opts.maxMarkerPx) || 40;
    const SKIP = new Set(['script', 'style', 'noscript', 'template', 'head', 'title', 'meta', 'link', 'iframe', 'object', 'embed']);
    const SHAPES = new Set(['path', 'rect', 'circle', 'ellipse', 'polygon', 'polyline', 'line', 'use']);
    const COMBINING = new RegExp(`[${String.fromCharCode(0x300)}-${String.fromCharCode(0x36f)}]`, 'g');
    /** Words that may stand next to a part / status in a class, data value or file name. */
    const FILLER = new Set(['is', 'has', 'status', 'state', 'durum', 'durumu', 'part', 'parca', 'parcasi', 'parcalar', 'color',
      'colour', 'renk', 'new', 'old', 'item', 'type', 'tip', 'bg', 'fill', 'icon', 'ikon', 'dot', 'box', 'label', 'badge',
      'tag', 'text', 'car', 'arac', 'svg', 'png', 'jpg', 'jpeg', 'webp', 'gif', 'path', 'shape', 'value', 'mod', 'el',
      'active', 'selected', 'img', 'image', 'resim']);
    const MARKS = /^[✓✔✗✘xX×●•◉■□▪+*]$/;

    /** Turkish lower case, ASCII letters and digits, one space ("Sağ Ön Çamurluk:" -> "sag on camurluk"). */
    const fold = (s) => String(s || '')
      .replace(/([a-zçğıöşü])([A-ZÇĞİÖŞÜ])/g, '$1 $2')
      .toLocaleLowerCase('tr')
      .replace(/ı/g, 'i')
      .normalize('NFD')
      .replace(COMBINING, '')
      .replace(/[^a-z0-9]+/g, ' ')
      .trim();

    // Vocabularies: variants as word lists, longest first (so "arka kaput" wins over "kaput").
    const vocab = (entries) => {
      const list = [];
      entries.forEach(([label, variants], index) => {
        for (const v of variants) list.push({ index, label, words: fold(v).split(' ') });
      });
      return list.sort((a, b) => b.words.length - a.words.length);
    };
    const PARTS = vocab(opts.parts || []);
    const STATUSES = vocab(opts.statuses || []);
    const partLabels = (opts.parts || []).map(([label]) => label);
    const statusLabels = (opts.statuses || []).map(([label]) => label);
    const rank = (status) => statusLabels.indexOf(status); // least severe first
    const [, , LOCAL, PAINTED] = statusLabels;

    /** Non-overlapping vocabulary hits of a folded text, and its words. */
    const hits = (folded, list) => {
      const words = folded ? folded.split(' ') : [];
      const found = [];
      for (let i = 0; i < words.length;) {
        const hit = list.find((v) => v.words.every((w, k) => words[i + k] === w));
        if (hit) {
          found.push({ index: hit.index, label: hit.label, start: i, end: i + hit.words.length });
          i += hit.words.length;
        } else {
          i += 1;
        }
      }
      return { found, words };
    };
    /** The folded text is exactly one entry, apart from words of `extra` (and digits when `digits`). */
    const exactly = (folded, list, extra = [], digits = false) => {
      const { found, words } = hits(folded, list);
      if (found.length !== 1) return null;
      const rest = words.filter((w, i) => i < found[0].start || i >= found[0].end);
      return rest.every((w) => extra.includes(w) || (extra instanceof Set && extra.has(w)) || (digits && /^\d+$/.test(w)))
        ? found[0] : null;
    };
    /**
     * A class / data value / file name: {part, status} it names, when it names nothing else than one
     * part and/or one status plus filler words ("front-hood", "part--changed", "kaput_boyali.svg").
     */
    const parseName = (value) => {
      const f = fold(value);
      if (!f || f.length > 60) return { part: null, status: null };
      const p = hits(f, PARTS);
      if (p.found.length > 1) return { part: null, status: null };
      const rest = p.found.length ? p.words.filter((w, i) => i < p.found[0].start || i >= p.found[0].end).join(' ') : f;
      const s = hits(rest, STATUSES);
      const restWords = s.words.filter((w, i) => !s.found.some((h) => i >= h.start && i < h.end));
      if (!restWords.every((w) => FILLER.has(w) || /^\d+$/.test(w))) return { part: null, status: null };
      const labels = new Set(s.found.map((h) => h.label));
      if (labels.size === 2 && labels.has(LOCAL) && labels.has(PAINTED)) labels.delete(PAINTED);
      return { part: p.found.length ? p.found[0] : null, status: labels.size === 1 ? [...labels][0] : null };
    };
    /** One status named by a set of attribute values (two different ones: none). */
    const oneStatus = (values) => {
      const seen = new Set(values.map((v) => parseName(v).status).filter(Boolean));
      if (seen.size === 2 && seen.has(LOCAL) && seen.has(PAINTED)) return LOCAL;
      return seen.size === 1 ? [...seen][0] : null;
    };

    const collapse = (s) => String(s || '').replace(/\s+/g, ' ').trim();
    const textOf = (el) => collapse(el.textContent);
    const visible = (el) => (typeof el.checkVisibility === 'function'
      ? el.checkVisibility({ checkVisibilityCSS: true, visibilityProperty: true })
      : el.getClientRects().length > 0);
    const pageLevel = (el) => !el.parentElement || !el.parentElement.closest('main, article, section, [role="main"]');
    const outsideContent = (el) => {
      if (el.closest('nav, aside, dialog, [role="navigation"], [role="complementary"], [role="dialog"]')) return true;
      const hf = el.closest('header, footer, [role="banner"], [role="contentinfo"]');
      return Boolean(hf) && pageLevel(hf);
    };
    const skipped = (el) => {
      for (let p = el; p; p = p.parentElement) if (SKIP.has(p.localName)) return true;
      return false;
    };
    /** Values of an element that may name a part or a status: classes, data-*, aria-label, title, picture file name. */
    const attrValues = (el) => {
      const list = [...(el.classList || [])];
      for (const a of el.attributes || []) {
        if (/^(?:data-|aria-label$|title$)/i.test(a.name) && a.value.length <= 80) list.push(a.value);
        if (/^(?:src|href|xlink:href)$/i.test(a.name)) list.push(a.value.split(/[?#]/)[0].split('/').pop() || '');
      }
      const titleChild = [...(el.children || [])].find((c) => c.localName === 'title');
      if (titleChild) list.push(titleChild.textContent);
      return list;
    };

    // ------------------------------------------------------------------ colours
    const bodyColour = document.body ? getComputedStyle(document.body).color : '';
    /** "rgb(232, 76, 61)" -> "232,76,61"; transparent / none / gradients -> null. */
    const rgbKey = (value) => {
      const m = String(value || '').match(/^rgba?\(\s*(\d+)[,\s]+(\d+)[,\s]+(\d+)(?:\s*[,/]\s*([\d.]+%?))?\s*\)$/i);
      if (!m || (m[4] !== undefined && parseFloat(m[4]) === 0)) return null;
      return `${m[1]},${m[2]},${m[3]}`;
    };
    /** Colours an element shows as a mark: its fill (SVG), its background, its ::before / ::after. */
    const markColours = (el, { own = true } = {}) => {
      const list = [];
      if (own) {
        const cs = getComputedStyle(el);
        if (el instanceof SVGElement) list.push(rgbKey(cs.fill));
        list.push(rgbKey(cs.backgroundColor));
      }
      for (const pseudo of ['::before', '::after']) {
        const ps = getComputedStyle(el, pseudo);
        if (!ps.content || ps.content === 'none' || ps.content === 'normal') continue;
        list.push(rgbKey(ps.backgroundColor));
        if (ps.content.replace(/["']/g, '').trim()) list.push(rgbKey(ps.color));
      }
      return list.filter(Boolean);
    };
    /** A small element without its own text: a dot, a square, an icon, an SVG shape. */
    const isMarker = (el) => {
      if (SHAPES.has(el.localName)) return true;
      if ([...el.childNodes].some((n) => n.nodeType === 3 && n.data.trim())) return false;
      const r = el.getBoundingClientRect();
      return r.width > 0 && r.height > 0 && r.width <= maxMarker && r.height <= maxMarker;
    };
    /**
     * Colours of a row / legend entry, in two tiers: marks (markers in it, the label's background,
     * ::before / ::after of the label and the row), then the label's text colour when it is not the
     * page's text colour.
     */
    const rowColours = (box, label) => {
      const marks = [];
      for (const el of box.querySelectorAll('*')) if (el !== label && isMarker(el)) marks.push(...markColours(el));
      marks.push(...markColours(label), ...markColours(box, { own: false }));
      const cs = getComputedStyle(label);
      const text = cs.color !== bodyColour ? [rgbKey(cs.color)].filter(Boolean) : [];
      return { marks, text };
    };

    // ------------------------------------------------------------------ candidates
    const elements = document.body ? [...document.body.querySelectorAll('*')].filter((el) => !skipped(el)) : [];
    const texts = new Map(elements.map((el) => [el, textOf(el)]));
    /** Innermost elements whose whole short text is exactly one part / status (with a dash or "parçalar"). */
    const labelElements = (list, extra) => {
      const found = [];
      for (const el of elements) {
        const t = texts.get(el);
        if (!t || t.length > 40) continue;
        const hit = exactly(fold(t), list, extra, true);
        if (!hit) continue;
        if ([...el.children].some((c) => texts.get(c) && fold(texts.get(c)) === fold(t))) continue; // the child says it
        found.push({ el, hit });
      }
      return found;
    };
    /** The row of a label: grown up to 3 levels while it stays short and names no other part (status: no part, one status). */
    const rowOf = (el, kind) => {
      let row = el;
      for (let i = 0; i < 3 && row.parentElement && row.parentElement !== document.body; i += 1) {
        const f = fold(row.parentElement.textContent);
        if (f.length > maxRow) break;
        const parts = hits(f, PARTS).found.length;
        const statuses = hits(f, STATUSES).found.length;
        if (kind === 'part' ? parts !== 1 : parts !== 0 || statuses !== 1) break;
        row = row.parentElement;
      }
      return row;
    };

    // ------------------------------------------------------------------ legend: colour -> status
    const legend = new Map();
    const clash = new Set();
    const legendBoxes = [];
    for (const { el, hit } of labelElements(STATUSES, ['parcalar', 'parca'])) {
      if (outsideContent(el) || !visible(el)) continue;
      const box = rowOf(el, 'status');
      const { marks, text } = rowColours(box, el);
      const key = marks[0] || text[0];
      if (!key) continue;
      legendBoxes.push(box);
      if (legend.has(key) && legend.get(key) !== hit.label) clash.add(key);
      else legend.set(key, hit.label);
    }
    for (const key of clash) legend.delete(key);
    if (new Set(legend.values()).size < 2) legend.clear();
    out.legend = legend.size;
    /** The one status the colours of a tier match in the legend (none, or two: null). */
    const legendStatus = (colours) => {
      const found = new Set(colours.filter((c) => legend.has(c)).map((c) => legend.get(c)));
      return found.size === 1 ? [...found][0] : null;
    };

    // ------------------------------------------------------------------ readings per part
    /** part label -> {text: Set, attr: Set, colour: Set, els: Element[]} */
    const readings = new Map();
    const note = (part, kind, status, el) => {
      if (!part || !status) return;
      if (!readings.has(part)) readings.set(part, { text: new Set(), attr: new Set(), colour: new Set(), els: [] });
      const r = readings.get(part);
      r[kind].add(status);
      if (el) r.els.push(el);
    };

    // 1. Part names: the row's text, the attributes of the label, the row and its markers, the marker colours.
    for (const { el, hit } of labelElements(PARTS, [])) {
      if (outsideContent(el)) continue;
      const row = rowOf(el, 'part');
      const { found, words } = hits(fold(texts.get(row) ?? textOf(row)), PARTS);
      const rest = found.length === 1 ? words.filter((w, i) => i < found[0].start || i >= found[0].end).join(' ') : '';
      const status = rest ? exactly(rest, STATUSES, ['parca']) : null;
      if (status) note(hit.label, 'text', status.label, row);
      const markers = [...row.querySelectorAll('*')].filter(isMarker).slice(0, 12);
      note(hit.label, 'attr', oneStatus([el, ...(row === el ? [] : [row]), ...markers].flatMap(attrValues)), row);
      if (legend.size) {
        const { marks, text } = rowColours(row, el);
        note(hit.label, 'colour', legendStatus(marks) || (marks.some((c) => legend.has(c)) ? null : legendStatus(text)), row);
      }
    }

    // 2. Grouped lists: "Boyalı: Sağ ön çamurluk, Tavan"; "Değişen Parçalar" followed by part items.
    for (const el of elements) {
      const t = texts.get(el);
      if (!t || t.length > 200 || outsideContent(el)) continue;
      if ([...el.children].some((c) => texts.get(c) === t)) continue;
      const pieces = t.split(':');
      if (pieces.length === 2 && pieces[0].length <= 30) {
        const status = exactly(fold(pieces[0]), STATUSES, ['parcalar', 'parca']);
        if (status) {
          for (const piece of pieces[1].split(/[,;/]| ve /)) note((exactly(fold(piece), PARTS) || {}).label, 'text', status.label, el);
        }
      }
      const f = fold(t);
      if (t.length <= 30 && / parcala?r?$/.test(f) && el.parentElement) {
        const status = exactly(f, STATUSES, ['parcalar', 'parca']);
        if (!status) continue;
        const sibs = [...el.parentElement.children];
        for (const sib of sibs.slice(sibs.indexOf(el) + 1)) {
          const st = fold(texts.get(sib));
          if (exactly(st, STATUSES, ['parcalar', 'parca'])) break;
          note((exactly(st, PARTS) || {}).label, 'text', status.label, sib);
        }
      }
    }

    // 3. Tables with one column per status: the marked cell of a part's row.
    for (const table of document.querySelectorAll('table')) {
      if (outsideContent(table)) continue;
      let columns = null;
      for (const tr of table.querySelectorAll('tr')) {
        const cells = [...tr.children].filter((c) => /^t[hd]$/.test(c.localName));
        const heads = cells.map((c) => exactly(fold(c.textContent), STATUSES, ['parcalar', 'parca']));
        if (heads.filter(Boolean).length >= 2) {
          columns = heads;
          continue;
        }
        if (!columns || !cells.length) continue;
        const part = exactly(fold(cells[0].textContent), PARTS);
        if (!part) continue;
        const marked = cells.map((c, i) => {
          if (!columns[i]) return false;
          const t = collapse(c.textContent);
          if (MARKS.test(t)) return true;
          if (c.querySelector('input:checked, [aria-checked="true"]')) return true;
          return !t && Boolean(c.querySelector('svg, img, i, span[class]'));
        });
        if (marked.filter(Boolean).length === 1) note(part.label, 'text', columns[marked.indexOf(true)].label, tr);
      }
    }

    // 4. Diagram pieces named by their attributes (id, class, data-*, aria-label, title, <title>, file name).
    for (const el of elements) {
      if ((texts.get(el) || '').length > 40 || outsideContent(el)) continue;
      const values = [el.id, ...attrValues(el)].filter(Boolean);
      const named = values.map(parseName).filter((n) => n.part);
      const parts = new Set(named.map((n) => n.part.label));
      if (parts.size !== 1) continue;
      const [part] = parts;
      note(part, 'attr', oneStatus(values), el);
      if (legend.size) {
        const shape = SHAPES.has(el.localName) ? el : el.querySelector('path, rect, circle, ellipse, polygon, polyline');
        note(part, 'colour', legendStatus([...(shape ? markColours(shape) : []), ...markColours(el)]), el);
      }
    }

    // ------------------------------------------------------------------ verdict per part
    const most = (set) => [...set].sort((a, b) => rank(b) - rank(a))[0];
    const final = [];
    const boxEls = [];
    for (const label of partLabels) {
      const r = readings.get(label);
      if (!r) continue;
      const kind = r.text.size ? 'text' : r.attr.size ? 'attr' : r.colour.size ? 'colour' : null;
      if (!kind) continue;
      final.push(`${label}: ${most(r[kind])}`);
      out.counts[kind] += 1;
      boxEls.push(...r.els);
    }
    const around = (els) => {
      const live = els.filter((e) => e && e.isConnected);
      let lca = live.length ? live[0].parentElement : null;
      for (const e of live) while (lca && !lca.contains(e)) lca = lca.parentElement;
      return lca && lca !== document.body && lca !== document.documentElement ? lca : null;
    };
    if (final.length >= 3) {
      out.lines = final;
      globalThis.__kelepirDamageBox = around([...boxEls, ...(legend.size ? legendBoxes : [])]);
    } else {
      out.counts = { text: 0, attr: 0, colour: 0 };
      // No parts, but a colour legend on the page: still the damage section for the screenshot.
      if (legend.size) globalThis.__kelepirDamageBox = around(legendBoxes);
    }
  } catch (err) {
    out.errors.push(`hasar şeması: ${String((err && err.message) || err)}`);
  }
  return out;
}
