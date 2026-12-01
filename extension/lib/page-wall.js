/**
 * Injected into a watched tab with chrome.scripting.executeScript (Gözcü mode, 1.2): signs that
 * the page is a challenge, block, CAPTCHA, login or error page instead of the search results.
 *
 * Self-contained like page-scripts.js (Chrome serialises the source): no imports, settings only
 * through `opts` (constants.js WALL_PATTERNS), plain JSON result. It only reads the page; it never
 * clicks, types, scrolls, solves or dismisses anything. The worker decides what the signals mean
 * (gozcu-core.js classifyWall): a strong signal is a wall by itself, a weak one only when the page
 * has no result rows.
 */

/**
 * @typedef {Object} WallSignal
 * @property {string} kind     cloudflare | turnstile | captcha | access-denied | http | login | verify-text
 * @property {boolean} strong  a wall by itself (else only together with "no result rows")
 * @property {string} detail   short evidence (title, marker, HTTP status)
 */

/**
 * @typedef {Object} WallProbe
 * @property {string} href
 * @property {string} title
 * @property {number} status    HTTP status of the page load (0 when the browser does not tell)
 * @property {WallSignal[]} signals
 * @property {string[]} errors
 */

/**
 * Look for wall markers on the current page.
 * @param {typeof import('./constants.js').WALL_PATTERNS} opts
 * @returns {WallProbe}
 */
export function detectWall(opts) {
  const out = { href: String(location.href), title: String(document.title || '').slice(0, 300), status: 0, signals: [], errors: [] };
  const add = (kind, strong, detail) => {
    if (out.signals.length >= 20) return;
    out.signals.push({ kind, strong: Boolean(strong), detail: String(detail || '').replace(/\s+/g, ' ').trim().slice(0, 160) });
  };
  const step = (name, fn) => {
    try {
      fn();
    } catch (err) {
      out.errors.push(`${name}: ${String((err && err.message) || err)}`);
    }
  };
  /** Comparison form: Turkish lower case, ASCII letters, one space. */
  const fold = (s) => String(s || '').toLocaleLowerCase('tr').replace(/ı/g, 'i').normalize('NFD')
    .replace(/[̀-ͯ]/g, '').replace(/[’`]/g, "'").replace(/\s+/g, ' ').trim();
  /** Rendered, not hidden and at least minW x minH CSS pixels. */
  const shown = (el, minW, minH) => {
    const visible = typeof el.checkVisibility === 'function'
      ? el.checkVisibility({ checkVisibilityCSS: true, visibilityProperty: true, opacityProperty: true })
      : el.getClientRects().length > 0;
    if (!visible) return false;
    const r = el.getBoundingClientRect();
    return r.width >= minW && r.height >= minH;
  };
  const title = fold(document.title);
  const headings = [...document.querySelectorAll('h1, h2')].slice(0, 8).map((h) => fold(h.textContent)).filter((h) => h && h.length <= 160);

  // 1. HTTP status of this page load (PerformanceNavigationTiming.responseStatus, Chrome 109+).
  step('http', () => {
    const nav = performance.getEntriesByType('navigation')[0];
    const status = Number(nav && nav.responseStatus) || 0;
    out.status = status;
    if (status >= 400) add('http', true, `HTTP ${status}`);
  });

  // 2. Title and main headings of challenge / access-denied / error pages.
  step('title', () => {
    const challenge = new RegExp(opts.challengeTitle);
    const denied = new RegExp(opts.deniedTitle);
    if (challenge.test(title)) add('cloudflare', true, document.title);
    if (denied.test(title)) add('access-denied', true, document.title);
    const heading = headings.find((h) => denied.test(h));
    if (heading) add('access-denied', true, heading);
  });

  // 3. Challenge interstitial markup, its orchestrator script, inline options and URL tokens.
  step('challenge', () => {
    const el = document.querySelector(opts.challengeSelector);
    if (el) add('cloudflare', true, `${el.localName}${el.id ? `#${el.id}` : ''}`);
    const script = new RegExp(opts.challengeScript, 'i');
    if ([...document.querySelectorAll('script[src]')].some((s) => script.test(String(s.getAttribute('src') || '')))) {
      add('cloudflare', true, 'challenge-platform orchestrate');
    }
    const inline = [...document.querySelectorAll('script:not([src])')].slice(0, 60);
    if (inline.some((s) => String(s.textContent || '').slice(0, 20000).includes('_cf_chl_opt'))) add('cloudflare', true, '_cf_chl_opt');
    if (/[?&](?:__cf_chl_[a-z_]+|cf_chl_[a-z_]+)=/i.test(location.search)) add('cloudflare', true, '__cf_chl');
  });

  // 4. CAPTCHA widgets. A visible checkbox or image challenge is a wall; hidden/invisible ones
  //    (the reCAPTCHA v3 badge, invisible widgets bound to a button) only count without rows.
  step('captcha', () => {
    for (const frame of document.querySelectorAll('iframe[src]')) {
      const src = String(frame.getAttribute('src') || '').toLowerCase();
      let kind = '';
      if (src.includes('challenges.cloudflare.com')) kind = 'turnstile';
      else if (/\/recaptcha\/(?:api2|enterprise)\/(?:anchor|bframe)/.test(src) || src.includes('hcaptcha.com')
        || src.includes('captcha-delivery.com') || src.includes('arkoselabs.com') || src.includes('funcaptcha')) kind = 'captcha';
      if (!kind || frame.closest('.grecaptcha-badge')) continue;
      const invisible = /[?&#]size=invisible\b/.test(src);
      const visible = !invisible && shown(frame, 60, 40);
      add(kind, visible, `${kind === 'turnstile' ? 'Turnstile' : 'CAPTCHA'} çerçevesi${visible ? '' : ' (gizli)'}`);
    }
    for (const box of [...document.querySelectorAll(opts.captchaBoxSelector)].slice(0, 30)) {
      if (box.closest('.grecaptcha-badge') || /invisible/i.test(box.getAttribute('data-size') || '')) continue;
      if (/^(?:button|input|a|script|style|link|meta)$/.test(box.localName)) continue;
      const kind = /turnstile/i.test(String(box.getAttribute('class') || '')) ? 'turnstile' : 'captcha';
      add(kind, false, `${kind === 'turnstile' ? 'Turnstile' : 'CAPTCHA'} kutusu${shown(box, 60, 40) ? '' : ' (gizli)'}`);
      break;
    }
  });

  // 5. Login / verification pages: the URL path, or a visible password field (weak: a header
  //    login box on a results page is normal).
  step('login', () => {
    let path = location.pathname;
    try {
      path = decodeURIComponent(path);
    } catch {
      // keep the encoded path
    }
    if (new RegExp(opts.loginPath).test(fold(path))) add('login', true, location.pathname);
    const password = [...document.querySelectorAll('input[type="password"]')].find((el) => shown(el, 20, 10));
    if (password) add('login', false, 'şifre alanı');
  });

  // 6. Verification wording: in the title or a heading it is a wall; in the page text only weak.
  step('text', () => {
    const phrases = opts.verifyPhrases || [];
    const hit = (text) => phrases.find((p) => text.includes(p));
    const top = hit(title) || headings.map(hit).find(Boolean);
    if (top) {
      add('verify-text', true, top);
      return;
    }
    const root = document.body || document.documentElement;
    const body = fold(String((root && (root.innerText || root.textContent)) || '').slice(0, opts.maxTextChars));
    const inText = hit(body);
    if (inText) add('verify-text', false, inText);
  });

  return out;
}
