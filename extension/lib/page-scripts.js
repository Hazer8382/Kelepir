/**
 * Functions injected into the listing tab with chrome.scripting.executeScript.
 *
 * Chrome serialises each function's source and runs it in the page's isolated world, so every
 * function here MUST be self-contained: no imports, no module constants, no closures. All
 * settings arrive as JSON-serialisable arguments, and results are plain JSON values.
 * They only read the page (and scroll it for screenshots); they never navigate or fetch.
 */

/**
 * @typedef {Object} ExtractOptions
 * @property {number} maxText          cap for document.body.innerText
 * @property {number} maxHidden        cap for all hidden sections together
 * @property {number} blockMax         hidden container larger than this is split into children
 * @property {number} blockMin         matching container smaller than this grows to its parent
 * @property {string} hiddenPattern    RegExp source (case-insensitive) for hidden sections
 * @property {string} linkPattern      RegExp source (case-insensitive) for report links
 * @property {string} pdfPathPattern   RegExp source tested on a URL path ("looks like a PDF")
 * @property {number} maxLinks         max report-link candidates
 * @property {string} [reportImagePattern]  1.6: RegExp source (case-insensitive): a picture of the ekspertiz report
 * @property {string} [reportImageText]     1.6: RegExp source (case-insensitive): a text naming the report itself
 * @property {string} [reportImageDeny]     1.6: RegExp source: adverts, icons (never such a picture)
 * @property {number} [maxReportImages]     1.6: such pictures at most
 * @property {number} maxJsonLdChars   cap for raw JSON-LD text
 * @property {number} maxJsonLdBlocks  max JSON-LD blocks
 * @property {number} maxFields        max label/value pairs
 * @property {Object<string,string>} damageParts   diagram part class -> Turkish label
 * @property {Array<[string,string]>} damageStatuses  [status class RegExp source, Turkish label]
 */

/**
 * @typedef {Object} ReportLinkCandidate
 * @property {string} url    absolute http(s) URL without #hash
 * @property {string} tag    a | iframe | embed | object
 * @property {string} type   the element's type attribute ('' if none)
 * @property {string} text   link text (trimmed, max 120 chars)
 * @property {boolean} pdf   the URL path / type looks like a PDF
 */

/**
 * @typedef {Object} PageExtract
 * @property {string} href
 * @property {string|null} canonical   link[rel=canonical] as an absolute http(s) URL without #hash
 * @property {string} title
 * @property {string} contentType
 * @property {string} text               visible text (innerText), capped
 * @property {boolean} textTruncated
 * @property {string[]} hidden           text of hidden sections matching the damage keywords
 * @property {boolean} hiddenTruncated
 * @property {unknown[]} jsonLd          parsed JSON-LD blocks ({unparsed: "..."} when invalid)
 * @property {Object<string,string>} og  og:* meta values (first occurrence wins)
 * @property {ReportLinkCandidate[]} links
 * @property {Array<{url: string, text: string}>} reportImages  1.6: pictures of the listing's ekspertiz report
 * @property {Array<[string,string]>} fields  label/value pairs (dt/dd, li strong+value, 2-cell rows)
 * @property {string[]} damage           "Motor Kaputu: Boyalı" lines from diagram classes
 * @property {string[]} errors           non-fatal problems while reading
 */

/**
 * Read everything the app needs from the current page.
 * @param {ExtractOptions} opts
 * @returns {PageExtract}
 */
export function extractPage(opts) {
  const out = {
    href: String(location.href),
    canonical: null,
    title: String(document.title || '').slice(0, 1000),
    contentType: String(document.contentType || ''),
    text: '',
    textTruncated: false,
    hidden: [],
    hiddenTruncated: false,
    jsonLd: [],
    og: {},
    links: [],
    reportImages: [],
    fields: [],
    damage: [],
    errors: [],
  };

  /** Run one independent part; a failure is recorded, not fatal. */
  const step = (name, fn) => {
    try {
      fn();
    } catch (err) {
      out.errors.push(`${name}: ${String((err && err.message) || err)}`);
    }
  };

  /** Elements whose text is never page content (or that are not text at all). */
  const SKIP = new Set([
    'script', 'style', 'noscript', 'template', 'svg', 'math', 'canvas', 'iframe', 'object', 'embed',
    'head', 'link', 'meta', 'title', 'select', 'option', 'optgroup', 'datalist', 'video', 'audio',
    'img', 'picture', 'source', 'track', 'input', 'textarea', 'map', 'area', 'br', 'hr', 'wbr',
  ]);
  /** Inline elements: text inside them continues the current line. */
  const INLINE = new Set([
    'a', 'abbr', 'b', 'bdi', 'bdo', 'big', 'cite', 'code', 'data', 'del', 'dfn', 'em', 'font', 'i',
    'ins', 'kbd', 'label', 'mark', 'nobr', 'q', 's', 'samp', 'small', 'span', 'strong', 'sub', 'sup',
    'time', 'tt', 'u', 'var',
  ]);
  const hiddenRe = new RegExp(opts.hiddenPattern, 'i');
  const collapse = (s) => String(s || '').replace(/\s+/g, ' ').trim();

  /** Rendered and not visibility:hidden (display:none, closed <details>, hidden tabs -> false). */
  const isVisible = (el) => (typeof el.checkVisibility === 'function'
    ? el.checkVisibility({ checkVisibilityCSS: true, visibilityProperty: true })
    : el.getClientRects().length > 0);

  /** True when `node` sits inside a SKIP element (checked up to and including `root`). */
  const insideSkipped = (node, root) => {
    for (let p = node.parentElement; p; p = p.parentElement) {
      if (SKIP.has(p.localName)) return true;
      if (p === root) break;
    }
    return false;
  };

  /** Nearest non-inline ancestor (bounded by `root`). */
  const blockOf = (node, root) => {
    let p = node.parentElement;
    while (p && p !== root && INLINE.has(p.localName)) p = p.parentElement;
    return p;
  };

  /**
   * Text of a subtree with line breaks between blocks. Hidden elements have no layout, so
   * innerText would equal textContent there ("Motor KaputuTavan"); this keeps lines apart.
   */
  const blockText = (root) => {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    let s = '';
    let lastBlock = null;
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      if (insideSkipped(n, root)) continue;
      const t = collapse(n.data);
      if (!t) continue;
      const block = blockOf(n, root);
      if (s) s += block === lastBlock ? ' ' : '\n';
      s += t;
      lastBlock = block;
    }
    return s;
  };

  step('text', () => {
    const root = document.body || document.documentElement;
    let t = root ? String(root.innerText || root.textContent || '') : '';
    if (t.length > opts.maxText) {
      t = t.slice(0, opts.maxText);
      out.textTruncated = true;
    }
    out.text = t;
  });

  step('hidden', () => {
    if (!document.body) return;

    // 1. Topmost hidden elements (their whole subtree is hidden too).
    const roots = [];
    const stack = [document.body];
    while (stack.length) {
      const el = stack.pop();
      for (const child of el.children) {
        if (SKIP.has(child.localName)) continue;
        if (isVisible(child)) stack.push(child);
        else roots.push(child);
      }
    }
    roots.sort((a, b) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1));

    // 2. Smallest container holding all keyword matches of a hidden element: the lowest common
    //    ancestor of the matching text nodes, grown until it carries some context.
    const smallest = (root) => {
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      let lca = null;
      for (let n = walker.nextNode(); n; n = walker.nextNode()) {
        if (!hiddenRe.test(n.data) || insideSkipped(n, root)) continue;
        if (!lca) lca = n.parentElement;
        while (lca !== root && !lca.contains(n)) lca = lca.parentElement;
      }
      if (!lca) return root; // the keyword spans several text nodes
      while (lca !== root && blockText(lca).length < opts.blockMin) lca = lca.parentElement;
      return lca;
    };

    const blocks = [];
    const collect = (el, depth) => {
      const text = blockText(el);
      if (!text || !hiddenRe.test(text)) return;
      if (text.length <= opts.blockMax || depth >= 25) {
        const box = smallest(el);
        const t = box === el ? text : blockText(box);
        blocks.push(t.slice(0, opts.blockMax));
        return;
      }
      const before = blocks.length;
      for (const child of el.children) {
        if (!SKIP.has(child.localName)) collect(child, depth + 1);
      }
      if (blocks.length === before) blocks.push(text.slice(0, opts.blockMax));
    };
    for (const root of roots) collect(root, 0);

    // 3. De-duplicate: drop blocks already in the visible text or inside a bigger kept block.
    const norm = (s) => collapse(s).toLocaleLowerCase('tr');
    const visible = norm(out.text);
    const bySize = blocks
      .map((text, order) => ({ text, order, key: norm(text) }))
      .sort((a, b) => b.key.length - a.key.length);
    const kept = [];
    for (const b of bySize) {
      if (!b.key || visible.includes(b.key)) continue;
      if (kept.some((k) => k.key.includes(b.key))) continue;
      kept.push(b);
    }

    // 4. Keep the most keyword-dense blocks within the budget, then restore document order.
    const counter = new RegExp(opts.hiddenPattern, 'gi');
    for (const b of kept) b.score = (b.text.match(counter) || []).length;
    kept.sort((a, b) => b.score - a.score || a.order - b.order);
    let budget = opts.maxHidden;
    const picked = [];
    for (const b of kept) {
      if (budget <= 0) {
        out.hiddenTruncated = true;
        break;
      }
      let t = b.text;
      if (t.length > budget) {
        t = t.slice(0, budget);
        out.hiddenTruncated = true;
      }
      picked.push({ order: b.order, text: t });
      budget -= t.length;
    }
    picked.sort((a, b) => a.order - b.order);
    out.hidden = picked.map((b) => b.text);
  });

  step('json-ld', () => {
    let total = 0;
    for (const s of document.querySelectorAll('script[type="application/ld+json" i]')) {
      if (out.jsonLd.length >= opts.maxJsonLdBlocks) break;
      const raw = String(s.textContent || '').trim();
      if (!raw) continue;
      if (total + raw.length > opts.maxJsonLdChars) {
        out.errors.push('json-ld: kısaltıldı');
        break;
      }
      total += raw.length;
      try {
        out.jsonLd.push(JSON.parse(raw));
      } catch {
        out.jsonLd.push({ unparsed: raw.slice(0, 5000) });
      }
    }
  });

  step('canonical', () => {
    const link = document.querySelector('link[rel~="canonical" i][href]');
    if (!link) return;
    const u = new URL(link.getAttribute('href'), document.baseURI);
    if (u.protocol !== 'http:' && u.protocol !== 'https:') return;
    u.hash = '';
    if (u.href.length <= 2000) out.canonical = u.href;
  });

  step('og', () => {
    for (const m of document.querySelectorAll('meta[property^="og:"], meta[name^="og:"]')) {
      const key = String(m.getAttribute('property') || m.getAttribute('name') || '').trim();
      const value = String(m.getAttribute('content') || '').trim();
      if (key.startsWith('og:') && value && !Object.prototype.hasOwnProperty.call(out.og, key)) {
        out.og[key] = value.slice(0, 2000);
      }
    }
  });

  step('links', () => {
    const linkRe = new RegExp(opts.linkPattern, 'i');
    const pdfRe = new RegExp(opts.pdfPathPattern, 'i');
    const page = String(location.href).split('#')[0];
    const found = new Map();
    const consider = (raw, tag, type, text) => {
      if (!raw) return;
      let u;
      try {
        u = new URL(raw, document.baseURI);
      } catch {
        return;
      }
      if (u.protocol !== 'http:' && u.protocol !== 'https:') return;
      u.hash = '';
      const url = u.href;
      if (url.length > 2000 || url === page || found.has(url)) return;
      const pdf = /\.pdf$/i.test(u.pathname) || pdfRe.test(u.pathname) || /pdf/i.test(type || '');
      if (!pdf && !linkRe.test(url)) return;
      found.set(url, { url, tag, type: String(type || ''), text: collapse(text).slice(0, 120), pdf, order: found.size });
    };
    for (const a of document.querySelectorAll('a[href]')) consider(a.getAttribute('href'), 'a', a.getAttribute('type'), a.textContent);
    for (const f of document.querySelectorAll('iframe[src]')) consider(f.getAttribute('src'), 'iframe', '', f.getAttribute('title'));
    for (const e of document.querySelectorAll('embed[src]')) consider(e.getAttribute('src'), 'embed', e.getAttribute('type'), '');
    for (const o of document.querySelectorAll('object[data]')) consider(o.getAttribute('data'), 'object', o.getAttribute('type'), '');
    const rank = (c) => (c.pdf ? 0 : c.tag !== 'a' ? 1 : 2);
    out.links = [...found.values()]
      .sort((a, b) => rank(a) - rank(b) || a.order - b.order)
      .slice(0, opts.maxLinks)
      .map(({ order, ...rest }) => rest);
  });

  step('reportImages', () => {
    // 1.6: pictures of the listing's own ekspertiz report: an <img> (in the main content, shown or in a
    // closed tab) or a link to a picture file whose own words say so; a picture inside a link to a
    // larger picture file is taken from that link. The file name may say "ekspertiz"; a text (alt,
    // title, caption, link text) must name the report itself (reportImageText). Adverts, icons never.
    if (!opts.reportImagePattern) return;
    const fileRe = new RegExp(opts.reportImagePattern, 'i');
    const textRe = new RegExp(opts.reportImageText || '$^', 'i');
    const denyRe = new RegExp(opts.reportImageDeny || '$^', 'i');
    const PICTURE = /\.(?:jpe?g|png|webp|gif|avif)$/i;
    const fold = (s) => String(s || '').toLocaleLowerCase('tr').replace(/ı/g, 'i').normalize('NFD').replace(/[\u0300-\u036f]/g, '');
    const fileName = (raw) => String(raw || '').split(/[?#]/)[0].split('/').pop() || '';
    const outside = (el) => Boolean(el.closest('nav, aside, dialog, [role="navigation"], [role="complementary"], [role="dialog"]'))
      || Boolean(el.closest('header, footer, [role="banner"], [role="contentinfo"]')
        && !el.closest('main, article, section, [role="main"]'));
    const found = new Map();
    const take = (raw, words, files) => {
      if (found.size >= (Number(opts.maxReportImages) || 3)) return;
      let u;
      try {
        u = new URL(raw, document.baseURI);
      } catch {
        return;
      }
      if (u.protocol !== 'http:' && u.protocol !== 'https:') return;
      u.hash = '';
      const said = `${words} ${fold(words)}`;
      const named = textRe.test(said) || fileRe.test(`${files} ${fold(files)}`);
      if (!named || denyRe.test(`${said} ${files}`) || u.href.length > 2000 || found.has(u.href)) return;
      found.set(u.href, { url: u.href, text: collapse(words).slice(0, 120) });
    };
    for (const img of document.querySelectorAll('img')) {
      if (outside(img)) continue;
      const src = img.currentSrc || img.getAttribute('src') || img.getAttribute('data-src') || '';
      if (!src || /^data:/i.test(src)) continue;
      const link = img.closest('a[href]');
      const href = link ? String(link.getAttribute('href') || '') : '';
      const big = href && PICTURE.test(href.split(/[?#]/)[0]) ? href : '';
      const caption = img.closest('figure')?.querySelector('figcaption')?.textContent || '';
      const words = [img.getAttribute('alt'), img.getAttribute('title'), img.getAttribute('aria-label'), caption,
        link ? link.textContent : ''].filter(Boolean).join(' ');
      take(big || src, words, `${fileName(src)} ${big ? fileName(big) : ''}`);
    }
    for (const a of document.querySelectorAll('a[href]')) {
      const href = String(a.getAttribute('href') || '');
      if (outside(a) || !PICTURE.test(href.split(/[?#]/)[0])) continue;
      take(href, `${a.textContent} ${a.getAttribute('title') || ''}`, fileName(href));
    }
    out.reportImages = [...found.values()];
  });

  step('fields', () => {
    const seen = new Set();
    const add = (k, v) => {
      const key = collapse(k).replace(/\s*:$/, '');
      const value = collapse(v);
      if (!key || !value || key.length > 60 || value.length > 300 || !/\p{L}/u.test(key)) return;
      const id = `${key}\u0000${value}`;
      if (seen.has(id) || out.fields.length >= opts.maxFields) return;
      seen.add(id);
      out.fields.push([key, value]);
    };
    for (const dt of document.querySelectorAll('dt')) {
      const dd = dt.nextElementSibling;
      if (dd && dd.localName === 'dd') add(dt.textContent, dd.textContent);
    }
    for (const li of document.querySelectorAll('li')) {
      const kids = li.children;
      if (kids.length === 2 && /^(strong|b|label|dt|th)$/.test(kids[0].localName)) add(kids[0].textContent, kids[1].textContent);
    }
    for (const tr of document.querySelectorAll('tr')) {
      const cells = tr.children;
      if (cells.length === 2 && /^t[hd]$/.test(cells[0].localName)) add(cells[0].textContent, cells[1].textContent);
    }
  });

  step('damage', () => {
    const parts = opts.damageParts;
    const statuses = opts.damageStatuses.map(([source, label]) => [new RegExp(source, 'i'), label]);
    const found = new Map();
    for (const el of document.querySelectorAll('[class]')) {
      if (el.classList.length < 2) continue;
      let part = null;
      let status = null;
      for (const c of el.classList) {
        if (!part && Object.prototype.hasOwnProperty.call(parts, c)) {
          part = c;
          continue;
        }
        if (!status) {
          const hit = statuses.find(([re]) => re.test(c));
          if (hit) status = hit[1];
        }
      }
      if (part && status && !found.has(part)) found.set(part, status);
    }
    // At least 3 parts, so a random "roof changed" class pair elsewhere is not reported.
    if (found.size >= 3) out.damage = [...found].map(([part, status]) => `${parts[part]}: ${status}`);
  });

  return out;
}

/**
 * @typedef {Object} SectionOptions
 * @property {'top'|'damage'|'report'} action   1.6 'report': the listing's ekspertiz part (report viewer,
 *   report picture, ekspertiz title) instead of the damage section
 * @property {Object<string,string>} [damageParts]       diagram part class -> label (as ExtractOptions)
 * @property {Array<[string,string]>} [damageStatuses]   [status class RegExp source, label]
 * @property {string} [titlePattern]   RegExp source tested on an element's short text in Turkish lower case
 * @property {string} [reportPattern]  RegExp source (case-insensitive) of an embedded report's URL / title
 * @property {string} [reportTitlePattern]  1.6 'report': RegExp source of an ekspertiz title (Turkish lower case)
 * @property {string} [reportImagePattern]  1.6 'report': RegExp source of a report picture's file name
 * @property {string} [reportImageText]     1.6 'report': RegExp source of a report picture's alt / title
 * @property {string} [reportImageDeny]     1.6 'report': adverts, icons
 * @property {number} [maxTitleChars]  longer texts are no title
 * @property {number} [maxBoxRatio]    the section grows to the largest container up to this share of the viewport
 * @property {number} [topMarginRatio] room left above a section scrolled to the top (sticky page headers)
 */

/**
 * @typedef {Object} SectionResult
 * @property {string} href
 * @property {boolean} found      'top': always; 'damage': a visible damage section exists
 * @property {''|'top'|'diagram'|'title'|'report'} kind
 * @property {string} label       short text of what was found (logs and tests)
 * @property {boolean} inView     the section is already fully visible: no scrolling, no second screenshot
 * @property {boolean} moved      the page scrolled
 * @property {string[]} errors
 */

/**
 * Position the page for the Gözcü's screenshots of a listing page (1.3.2). `top`: the page scrolls
 * to its top. `damage`: the damage section the page SHOWS is brought into view with scrollIntoView:
 * the paint diagram (the part/status classes of extractPage's damage step), else a damage title
 * ("Boya, Değişen ve Ekspertiz Bilgisi", "Boyalı Parçalar" ...), else an embedded ekspertiz report.
 * Only visible elements of the main content count: a closed tab or accordion stays closed, nothing
 * is clicked, focused or typed, tab and link labels are never targets. A section that is already
 * fully visible is left where it is (the first screenshot shows it). 1.6: the Gözcü opens the page's
 * damage tab before (page-sections.js), and the section page-damage.js readDamage read comes first.
 * 1.6 `report`: the same for the listing's ekspertiz part: a report picture, else an embedded report
 * viewer, else an ekspertiz title.
 * @param {SectionOptions} cmd
 * @returns {SectionResult}
 */
export function focusSection(cmd) {
  const out = { href: String(location.href), found: false, kind: '', label: '', inView: false, moved: false, errors: [] };
  try {
    const view = window.innerHeight || document.documentElement.clientHeight || 0;
    if (cmd.action === 'top') {
      const [x, y] = [window.scrollX, window.scrollY];
      window.scrollTo({ top: 0, left: 0, behavior: 'instant' });
      out.found = true;
      out.kind = 'top';
      out.moved = window.scrollX !== x || window.scrollY !== y;
      return out;
    }
    const collapse = (s) => String(s || '').replace(/\s+/g, ' ').trim();
    /** Rendered (a closed tab, display:none, visibility:hidden -> false); `sized`: with a visible box. */
    const visible = (el, sized) => {
      const shown = typeof el.checkVisibility === 'function'
        ? el.checkVisibility({ checkVisibilityCSS: true, visibilityProperty: true })
        : el.getClientRects().length > 0;
      if (!shown || !sized) return shown;
      const r = el.getBoundingClientRect();
      return r.width >= 2 && r.height >= 2;
    };
    const pageLevel = (el) => !el.parentElement || !el.parentElement.closest('main, article, section, [role="main"]');
    const outsideContent = (el) => {
      if (el.closest('nav, aside, dialog, [role="navigation"], [role="complementary"], [role="dialog"]')) return true;
      const hf = el.closest('header, footer, [role="banner"], [role="contentinfo"]');
      return Boolean(hf) && pageLevel(hf);
    };
    /**
     * Buttons, links, tab and accordion labels: what a person would click is never a target here,
     * nor an element holding one (a tab bar whose button says "Boya, Değişen ve Ekspertiz Bilgisi").
     */
    const CONTROLS = 'a[href], button, select, option, textarea, input, summary, [role="button"], [role="link"], [role="tab"], '
      + '[role="tablist"], [aria-controls]';
    const control = (el) => Boolean(el.closest(CONTROLS) || el.querySelector(CONTROLS));
    const SKIP = new Set(['script', 'style', 'noscript', 'template', 'svg', 'math', 'head', 'title', 'iframe', 'object', 'embed']);

    let anchor = null;
    const forReport = cmd.action === 'report';
    // 0. 1.6: the damage section page-damage.js readDamage read (its parts / colour legend), when shown.
    const known = forReport ? null : globalThis.__kelepirDamageBox;
    if (known && known.isConnected && !outsideContent(known) && visible(known, true)) {
      anchor = known;
      out.kind = 'diagram';
      out.label = 'hasar şeması';
    }
    // 1. The paint diagram: elements whose classes name a part and a status (13 parts on sahibinden).
    const parts = cmd.damageParts || {};
    const statuses = (cmd.damageStatuses || []).map(([source]) => new RegExp(source, 'i'));
    const pieces = [];
    for (const el of forReport ? [] : document.querySelectorAll('[class]')) {
      if (el.classList.length < 2) continue;
      let part = false;
      let status = false;
      for (const c of el.classList) {
        if (Object.prototype.hasOwnProperty.call(parts, c)) part = true;
        else if (statuses.some((re) => re.test(c))) status = true;
      }
      if (part && status && !outsideContent(el) && visible(el, false)) pieces.push(el);
    }
    if (!anchor && pieces.length >= 3) {
      let lca = pieces[0].parentElement;
      for (const p of pieces) while (lca && !lca.contains(p)) lca = lca.parentElement;
      if (lca && lca !== document.body && lca !== document.documentElement) {
        anchor = lca;
        out.kind = 'diagram';
        out.label = `${pieces.length} parça`;
      }
    }
    /** The innermost visible element whose short text matches `source` (Turkish lower case). */
    const findTitle = (source) => {
      if (!document.body) return;
      const title = new RegExp(source || '$^');
      const max = Number(cmd.maxTitleChars) || 80;
      for (const el of document.body.querySelectorAll('*')) {
        if (SKIP.has(el.localName) || String(el.textContent || '').length > max * 4) continue;
        const text = collapse(el.textContent);
        if (!text || text.length > max || !title.test(text.toLocaleLowerCase('tr'))) continue;
        if ([...el.children].some((c) => collapse(c.textContent) === text)) continue;
        if (control(el) || outsideContent(el) || !visible(el, true)) continue;
        anchor = el;
        out.kind = 'title';
        out.label = text;
        return;
      }
    };
    // 2. A damage title ("Boya, Değişen ve Ekspertiz Bilgisi", "Boyalı Parçalar" ...).
    if (!anchor && !forReport) findTitle(cmd.titlePattern);
    // 1.6 'report': a picture of the ekspertiz report shown on the page.
    if (!anchor && forReport && cmd.reportImagePattern) {
      const fileRe = new RegExp(cmd.reportImagePattern, 'i');
      const textRe = new RegExp(cmd.reportImageText || '$^', 'i');
      const denyRe = new RegExp(cmd.reportImageDeny || '$^', 'i');
      for (const img of document.querySelectorAll('img')) {
        const file = String(img.currentSrc || img.getAttribute('src') || '').split(/[?#]/)[0].split('/').pop() || '';
        const words = `${img.getAttribute('alt') || ''} ${img.getAttribute('title') || ''}`;
        if (!(textRe.test(words) || fileRe.test(file)) || denyRe.test(`${words} ${file}`)) continue;
        if (outsideContent(img) || !visible(img, true) || img.getBoundingClientRect().width < 120) continue;
        anchor = img;
        out.kind = 'report';
        out.label = collapse(img.getAttribute('alt') || file).slice(0, 80);
        break;
      }
    }
    // 3. An embedded ekspertiz report (a viewer in an iframe, embed or object).
    if (!anchor) {
      const report = new RegExp(cmd.reportPattern || '$^', 'i');
      for (const el of document.querySelectorAll('iframe[src], embed[src], object[data]')) {
        const src = String(el.getAttribute('src') || el.getAttribute('data') || '');
        if (!report.test(`${src} ${el.getAttribute('title') || ''}`) || outsideContent(el) || !visible(el, true)) continue;
        anchor = el;
        out.kind = 'report';
        out.label = collapse(el.getAttribute('title') || src).slice(0, 80);
        break;
      }
    }
    // 1.6 'report': at last an ekspertiz title ("Ekspertiz Raporu", "Ekspertiz Sonucu"; its content follows it).
    if (!anchor && forReport) findTitle(cmd.reportTitlePattern);    if (!anchor) return out;
    out.found = true;

    // The section: the largest container around it that still fits the viewport (title, legend,
    // diagram, part lists), never the page's main column.
    const fits = (el) => el.getBoundingClientRect().height <= view * (Number(cmd.maxBoxRatio) || 0.9);
    let box = anchor;
    for (let p = anchor.parentElement; p && p !== document.body && p !== document.documentElement; p = p.parentElement) {
      if (p.matches('main, [role="main"]') || outsideContent(p) || !fits(p)) break;
      box = p;
    }
    const rect = box.getBoundingClientRect();
    if (rect.top >= 0 && rect.bottom <= view) {
      out.inView = true;
      return out;
    }
    const before = anchor.getBoundingClientRect().top;
    if (fits(box) && !(box === anchor && out.kind === 'title')) {
      box.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'instant' });
    } else {
      // A title alone (its content follows it): near the top, below a sticky page header.
      box.scrollIntoView({ block: 'start', inline: 'nearest', behavior: 'instant' });
      window.scrollBy({ top: -Math.round(view * (Number(cmd.topMarginRatio) || 0)), left: 0, behavior: 'instant' });
    }
    out.moved = Math.abs(anchor.getBoundingClientRect().top - before) >= 1;
  } catch (err) {
    out.errors.push(String((err && err.message) || err));
  }
  return out;
}

/**
 * Scroll helper for full-page screenshots. Picks the page's scroller once (the document, or
 * the largest scrollable element on app-shell pages) and remembers it in the isolated world.
 * @param {{action: 'measure'|'scroll'|'restore'|'pending', x?: number, y?: number}} cmd
 * @returns {{x: number, y: number, viewport: number, height: number, pending?: number}}  pending (1.6,
 *   action 'pending'): pictures in view still loading
 */
export function pageScroll(cmd) {
  const KEY = '__kelepirScroller';
  const doc = document.scrollingElement || document.documentElement;
  const pick = () => {
    if (doc.scrollHeight > doc.clientHeight + 4) return doc;
    let best = null;
    let bestArea = 0;
    for (const el of document.querySelectorAll('body *')) {
      if (el.scrollHeight <= el.clientHeight + 4) continue;
      const overflow = getComputedStyle(el).overflowY;
      if (overflow !== 'auto' && overflow !== 'scroll' && overflow !== 'overlay') continue;
      const r = el.getBoundingClientRect();
      if (r.width * r.height > bestArea) {
        best = el;
        bestArea = r.width * r.height;
      }
    }
    return best || doc;
  };
  let el = globalThis[KEY];
  if (cmd.action === 'measure' || !el || !el.isConnected) {
    el = pick();
    globalThis[KEY] = el;
  }
  const isDoc = el === doc;
  if (cmd.action === 'pending') {
    // 1.6: pictures in view that are still loading (the full-page screenshots wait for them a little).
    const vh = window.innerHeight || doc.clientHeight || 0;
    const vw = window.innerWidth || doc.clientWidth || 0;
    let pending = 0;
    for (const img of document.images) {
      if (img.complete) continue;
      const r = img.getBoundingClientRect();
      if (r.bottom > 0 && r.top < vh && r.right > 0 && r.left < vw && r.width > 0 && r.height > 0) pending += 1;
    }
    return { x: isDoc ? window.scrollX : el.scrollLeft, y: isDoc ? window.scrollY : el.scrollTop,
      viewport: isDoc ? window.innerHeight : el.clientHeight, height: el.scrollHeight, pending };
  }
  if (cmd.action === 'scroll' || cmd.action === 'restore') {
    const top = Math.max(0, Number(cmd.y) || 0);
    const left = cmd.action === 'restore' ? Math.max(0, Number(cmd.x) || 0) : (isDoc ? window.scrollX : el.scrollLeft);
    if (isDoc) window.scrollTo({ top, left, behavior: 'instant' });
    else el.scrollTo({ top, left, behavior: 'instant' });
    if (cmd.action === 'restore') delete globalThis[KEY];
  }
  return {
    x: isDoc ? window.scrollX : el.scrollLeft,
    y: isDoc ? window.scrollY : el.scrollTop,
    viewport: isDoc ? window.innerHeight : el.clientHeight,
    height: el.scrollHeight,
  };
}
