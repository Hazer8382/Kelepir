/**
 * Injected into the tab with chrome.scripting.executeScript: candidate URLs of the listing's
 * own photos (og:image, JSON-LD "image" of the car/offer, gallery <img> elements in the main
 * content). The worker de-duplicates, orders and limits them (lib/photos.js planPhotos).
 *
 * Self-contained like page-scripts.js (no imports, settings through `opts`, JSON result). It
 * reads attributes and natural sizes of images the page already has; it never fetches.
 */

/**
 * @typedef {Object} PhotoOptions
 * @property {number} maxCandidates
 * @property {number} minWidth       a photo is at least minWidth x minHeight (either orientation)
 * @property {number} minHeight
 * @property {number} minRatio       width / height range of a photo (and of a gallery thumbnail)
 * @property {number} maxRatio
 * @property {number} minThumb       smallest thumbnail side that may stand for a larger variant
 * @property {string} junkPattern    RegExp source: img class/id/alt or URL path that is never a photo
 * @property {string} junkContextPattern  RegExp source: ancestor class/id of ads, logos, avatars
 * @property {string[]} largeAttrs   attributes holding a larger version (zoom galleries)
 * @property {string[]} lazyAttrs    attributes of lazy loaders
 */

/**
 * @typedef {Object} PhotoCandidate
 * @property {string} url      absolute http(s) URL without #hash
 * @property {'og'|'jsonld'|'img'} source
 * @property {number} width    known or declared size (0 = unknown)
 * @property {number} height
 * @property {boolean} large   a declared larger variant (zoom attribute, image link, srcset)
 * @property {boolean} loaded  the browser has already loaded exactly this URL
 * @property {number} order    position in this list (document order within a source)
 */

/**
 * Collect photo candidates of a listing page.
 * @param {PhotoOptions} opts
 * @returns {{href: string, candidates: PhotoCandidate[], errors: string[]}}
 */
export function extractPhotos(opts) {
  const out = { href: String(location.href), candidates: [], errors: [] };
  const step = (name, fn) => {
    try {
      fn();
    } catch (err) {
      out.errors.push(`${name}: ${String((err && err.message) || err)}`);
    }
  };
  const junk = new RegExp(opts.junkPattern, 'i');
  const junkContext = new RegExp(opts.junkContextPattern, 'i');
  const IMAGE_PATH = /\.(?:jpe?g|png|webp|gif|avif)$/i;
  const seen = new Set();

  /** Absolute http(s) URL of an image, or null for data:/blob:, SVG and junk paths. */
  const resolve = (raw) => {
    const s = String(raw || '').trim();
    if (!s || /^(?:data|blob|javascript):/i.test(s)) return null;
    let u;
    try {
      u = new URL(s, document.baseURI);
    } catch {
      return null;
    }
    if (u.protocol !== 'http:' && u.protocol !== 'https:') return null;
    u.hash = '';
    let path = u.pathname;
    try {
      path = decodeURIComponent(path);
    } catch {
      // keep the encoded path
    }
    if (/\.svg$/i.test(path) || junk.test(path) || u.href.length > 2000) return null;
    return u.href;
  };
  const add = (raw, source, info = {}) => {
    if (out.candidates.length >= opts.maxCandidates) return;
    const url = resolve(raw);
    if (!url || seen.has(`${source} ${url}`)) return;
    seen.add(`${source} ${url}`);
    out.candidates.push({
      url,
      source,
      width: Math.round(Number(info.width) || 0),
      height: Math.round(Number(info.height) || 0),
      large: Boolean(info.large),
      loaded: Boolean(info.loaded),
      order: out.candidates.length,
    });
  };
  const photoShape = (w, h) => w > 0 && h > 0 && w / h >= opts.minRatio && w / h <= opts.maxRatio;
  const bigEnough = (w, h) => Math.max(w, h) >= opts.minWidth && Math.min(w, h) >= opts.minHeight;

  step('og', () => {
    const num = (prop) => Number(document.querySelector(`meta[property="${prop}" i]`)?.getAttribute('content')) || 0;
    const w = num('og:image:width');
    const h = num('og:image:height');
    if (w && h && !bigEnough(w, h)) return;
    const metas = document.querySelectorAll(
      'meta[property="og:image" i], meta[property="og:image:url" i], meta[property="og:image:secure_url" i], meta[name="og:image" i]',
    );
    for (const m of metas) add(m.getAttribute('content'), 'og', { width: w, height: h });
  });

  step('json-ld', () => {
    // "image" of the car / product / offer only: a seller's or brand's image is a logo.
    const ITEM = /^(?:car|vehicle|motorcycle|product|individualproduct|offer|busorcoach|motorizedbicycle)$/i;
    const SKIP_KEYS = new Set(['seller', 'brand', 'manufacturer', 'author', 'publisher', 'provider', 'creator', 'logo',
      'review', 'aggregaterating', 'potentialaction', 'breadcrumb', 'offeredby']);
    const isItem = (node) => {
      const t = node['@type'];
      if (!t) return true;
      return (Array.isArray(t) ? t : [t]).some((x) => ITEM.test(String(x)));
    };
    const images = (value, depth = 0) => {
      if (depth > 3) return;
      if (typeof value === 'string') add(value, 'jsonld');
      else if (Array.isArray(value)) value.slice(0, 50).forEach((v) => images(v, depth + 1));
      else if (value && typeof value === 'object') add(value.contentUrl || value.url, 'jsonld');
    };
    const walk = (node, depth) => {
      if (!node || typeof node !== 'object' || depth > 8) return;
      if (Array.isArray(node)) {
        node.slice(0, 50).forEach((n) => walk(n, depth + 1));
        return;
      }
      if (isItem(node) && node.image !== undefined) images(node.image);
      for (const [key, value] of Object.entries(node)) {
        if (key === 'image' || SKIP_KEYS.has(key.toLowerCase())) continue;
        if (value && typeof value === 'object') walk(value, depth + 1);
      }
    };
    for (const s of document.querySelectorAll('script[type="application/ld+json" i]')) {
      try {
        walk(JSON.parse(String(s.textContent || '')), 0);
      } catch {
        // invalid JSON-LD: extractPage keeps it as text
      }
    }
  });

  step('img', () => {
    const pageLevel = (el) => !el.parentElement || !el.parentElement.closest('main, article, section, [role="main"]');
    const outsideContent = (el) => {
      if (el.closest('nav, aside, [role="navigation"], [role="complementary"]')) return true;
      const hf = el.closest('header, footer, [role="banner"], [role="contentinfo"]');
      return Boolean(hf) && pageLevel(hf);
    };
    const classAndId = (el) => `${el.getAttribute('class') || ''} ${el.id || ''}`;
    const isJunk = (img) => {
      if (junk.test(`${classAndId(img)} ${img.getAttribute('alt') || ''}`)) return true;
      let p = img.parentElement;
      for (let i = 0; p && i < 4; i += 1, p = p.parentElement) if (junkContext.test(classAndId(p))) return true;
      return false;
    };
    const ownPath = location.pathname;
    const ownId = (ownPath.match(/\d{5,}/g) || []).pop() || '';
    /** The picture links to another page (a similar listing, an ad): not a photo of this listing. */
    const linksElsewhere = (a) => {
      if (!a) return false;
      const raw = String(a.getAttribute('href') || '').trim();
      if (!raw || raw.startsWith('#') || /^javascript:/i.test(raw)) return false;
      let u;
      try {
        u = new URL(raw, document.baseURI);
      } catch {
        return false;
      }
      if (u.protocol !== 'http:' && u.protocol !== 'https:') return false;
      if (IMAGE_PATH.test(u.pathname) || u.pathname === ownPath) return false;
      return !(ownId && u.pathname.includes(ownId));
    };
    /** srcset parser (URLs may contain commas, e.g. "w_400,h_300"). */
    const parseSrcset = (value) => {
      const entries = [];
      const s = String(value || '');
      let i = 0;
      while (i < s.length) {
        while (i < s.length && /[\s,]/.test(s[i])) i += 1;
        let j = i;
        while (j < s.length && !/\s/.test(s[j])) j += 1;
        let url = s.slice(i, j);
        i = j;
        let desc = '';
        if (url.endsWith(',')) url = url.replace(/,+$/, '');
        else {
          let k = i;
          while (k < s.length && s[k] !== ',') k += 1;
          desc = s.slice(i, k).trim();
          i = k + 1;
        }
        if (url) entries.push({ url, desc });
      }
      return entries;
    };

    for (const img of document.querySelectorAll('img')) {
      if (out.candidates.length >= opts.maxCandidates) break;
      if (outsideContent(img) || isJunk(img)) continue;
      const link = img.closest('a[href]');
      if (linksElsewhere(link)) continue;

      const current = img.currentSrc || img.getAttribute('src') || '';
      const complete = img.complete && img.naturalWidth > 0;
      const placeholder = !current || /^data:/i.test(current) || (complete && img.naturalWidth <= 2 && img.naturalHeight <= 2);
      const loaded = complete && !placeholder;
      const nw = loaded ? img.naturalWidth : 0;
      const nh = loaded ? img.naturalHeight : 0;
      const rect = img.getBoundingClientRect();
      const aw = Number(img.getAttribute('width')) || 0;
      const ah = Number(img.getAttribute('height')) || 0;
      const tw = nw || aw || rect.width;
      const th = nh || ah || rect.height;

      // 1. A declared larger version: zoom/lightbox attribute or a link to the image file.
      let large = opts.largeAttrs.map((name) => img.getAttribute(name)).find((v) => resolve(v)) || '';
      if (!large && link) {
        const href = link.getAttribute('href');
        try {
          if (IMAGE_PATH.test(new URL(href, document.baseURI).pathname) && resolve(href)) large = href;
        } catch {
          // not a URL
        }
      }
      if (large) {
        if (tw && th && (!photoShape(tw, th) || Math.min(tw, th) < opts.minThumb)) continue;
        add(large, 'img', { large: true });
        continue;
      }

      // 2. The largest srcset variant (img, data-srcset, <picture><source>).
      const sets = [img.getAttribute('srcset'), img.getAttribute('data-srcset')];
      if (img.parentElement && img.parentElement.localName === 'picture') {
        for (const source of img.parentElement.querySelectorAll('source')) {
          sets.push(source.getAttribute('srcset'), source.getAttribute('data-srcset'));
        }
      }
      let best = null;
      for (const set of sets) {
        for (const e of parseSrcset(set)) {
          const m = e.desc.match(/^(\d+(?:\.\d+)?)([wx])$/i);
          const w = m ? (m[2].toLowerCase() === 'w' ? Number(m[1]) : Number(m[1]) * (tw || 0)) : tw || 0;
          if (resolve(e.url) && (!best || w > best.w)) best = { url: e.url, w };
        }
      }
      if (best && best.w >= opts.minWidth && best.w > nw) {
        if (tw && th && !photoShape(tw, th)) continue;
        add(best.url, 'img', { width: best.w, height: best.w * (tw && th ? th / tw : 0.75), large: true });
        continue;
      }

      // 3. The loaded picture itself.
      if (loaded) {
        if (bigEnough(nw, nh) && photoShape(nw, nh)) add(current, 'img', { width: nw, height: nh, loaded: true });
        continue;
      }

      // 4. Not loaded yet (lazy): only with a declared or rendered photo size.
      const lazy = opts.lazyAttrs.map((name) => img.getAttribute(name)).find((v) => resolve(v)) || (placeholder ? '' : current);
      const dw = aw || rect.width;
      const dh = ah || rect.height;
      if (lazy && bigEnough(dw, dh) && photoShape(dw, dh)) add(lazy, 'img', { width: dw, height: dh });
    }
  });

  return out;
}
