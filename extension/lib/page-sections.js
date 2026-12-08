/**
 * Injected into the listing tab with chrome.scripting.executeScript (1.6, user request 2026-12-03:
 * "arabam'da da sahibinden'deki gibi sayfayı tara, alt sekmelere de bak"): the listing page's own
 * section tabs and accordions (Açıklama, "Boya, Değişen ve Tramer", Ekspertiz, Araç bilgileri, ...)
 * are opened one by one the way a reader does, with a click, so their content is on the page when the
 * readers run (page-scripts.js extractPage, page-damage.js readDamage) and the damage screenshot is
 * taken; the text each click brought onto the page is returned.
 *
 * What is clicked: a visible control of the main content (button, tab, summary, an in-page link, or
 * an element the page made clickable) whose own short label names such a section
 * (constants.js DETAIL_TAB_SOURCE), never one of DETAIL_TAB_DENY_SOURCE (phone, message, favourites,
 * offers, damage-history purchase, similar listings, ...), never a link to another page (those are
 * only listed), never a control already open (aria-selected / aria-expanded / an open <details>:
 * a second click would close it). Damage tabs come last, so their content stays on screen.
 *
 * Self-contained like page-scripts.js. Two actions: 'list' finds the controls (kept in the isolated
 * world, globalThis.__kelepirSections) and 'open' clicks one of them and waits until the page text
 * stops changing. Nothing is typed, no page is loaded, nothing is fetched.
 */

/**
 * @typedef {Object} SectionTabOptions
 * @property {'list'|'open'} action
 * @property {string} [tabPattern]     RegExp source on the folded label (DETAIL_TAB_SOURCE)
 * @property {string} [damagePattern]  RegExp source: the damage tabs among them (opened last)
 * @property {string} [denyPattern]    RegExp source: labels never clicked
 * @property {number} [maxControls]
 * @property {number} [index]          'open': the control's index in the list
 * @property {number} [settleMs]       'open': wait at least this long after the click
 * @property {number} [waitMs]         'open': then until the text is stable, at most this long in all
 * @property {number} [maxChars]       'open': text returned at most
 */

/**
 * @typedef {Object} SectionControl
 * @property {number} index
 * @property {string} label
 * @property {boolean} damage   a damage / ekspertiz tab
 * @property {boolean} open     already open (not clicked)
 * @property {string} kind      button | tab | summary | link | clickable
 */

/**
 * @param {SectionTabOptions} cmd
 * @returns {Promise<{href: string, controls?: SectionControl[], subpages?: Array<{label: string, url: string}>,
 *   label?: string, text?: string, changed?: boolean, clicked?: boolean, errors: string[]}>}
 */
export async function openSections(cmd) {
  const out = { href: String(location.href), errors: [] };
  const KEY = '__kelepirSections';
  const COMBINING = new RegExp(`[${String.fromCharCode(0x300)}-${String.fromCharCode(0x36f)}]`, 'g');
  const fold = (s) => String(s || '').toLocaleLowerCase('tr').replace(/ı/g, 'i').normalize('NFD').replace(COMBINING, '')
    .replace(/[^a-z0-9]+/g, ' ')
    .trim();
  const collapse = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const bodyText = () => String((document.body && document.body.innerText) || '');
  try {
    if (cmd.action === 'open') {
      const list = globalThis[KEY] || [];
      const el = list[Number(cmd.index)];
      if (!el || !el.isConnected) {
        out.errors.push('sekme bulunamadı');
        return out;
      }
      out.label = collapse(el.textContent).slice(0, 80);
      const before = bodyText();
      el.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'instant' });
      el.click();
      out.clicked = true;
      const settle = Math.max(0, Number(cmd.settleMs) || 0);
      const until = Date.now() + Math.max(settle, Number(cmd.waitMs) || 0);
      const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
      await pause(settle);
      let last = bodyText();
      while (Date.now() < until) {
        await pause(200);
        const now = bodyText();
        if (now === last && now !== before) break;
        last = now;
      }
      const after = bodyText();
      out.href = String(location.href);
      out.changed = after !== before;
      // The lines the click brought onto the page (a multiset difference keeps repeated lines apart).
      const counts = new Map();
      for (const line of before.split('\n')) {
        const k = collapse(line);
        if (k) counts.set(k, (counts.get(k) || 0) + 1);
      }
      const added = [];
      for (const line of after.split('\n')) {
        const k = collapse(line);
        if (!k) continue;
        if (counts.get(k)) counts.set(k, counts.get(k) - 1);
        else added.push(k);
      }
      out.text = added.join('\n').slice(0, Number(cmd.maxChars) || 20000);
      return out;
    }

    // ---------------------------------------------------------------- 'list'
    const tabRe = new RegExp(cmd.tabPattern || '$^');
    const damageRe = new RegExp(cmd.damagePattern || '$^');
    const denyRe = new RegExp(cmd.denyPattern || '$^');
    const visible = (el) => {
      const shown = typeof el.checkVisibility === 'function'
        ? el.checkVisibility({ checkVisibilityCSS: true, visibilityProperty: true })
        : el.getClientRects().length > 0;
      if (!shown) return false;
      const r = el.getBoundingClientRect();
      return r.width >= 2 && r.height >= 2;
    };
    const pageLevel = (el) => !el.parentElement || !el.parentElement.closest('main, article, section, [role="main"]');
    const outsideContent = (el) => {
      if (el.closest('nav, aside, dialog, [role="navigation"], [role="complementary"], [role="dialog"]')) return true;
      const hf = el.closest('header, footer, [role="banner"], [role="contentinfo"]');
      return Boolean(hf) && pageLevel(hf);
    };
    const SEMANTIC = 'button, [role="tab"], [role="button"], summary, a[href], [aria-controls], [aria-expanded], '
      + '[data-toggle], [data-bs-toggle], label[for]';
    const SKIP = new Set(['script', 'style', 'noscript', 'template', 'svg', 'head', 'title', 'select', 'option', 'textarea', 'input']);
    const here = new URL(location.href);
    /** An <a href> that only moves inside this page (#section, javascript:, the same address). */
    const inPage = (a) => {
      const raw = String(a.getAttribute('href') || '').trim();
      if (!raw || raw.startsWith('#') || /^javascript:/i.test(raw)) return true;
      try {
        const u = new URL(raw, document.baseURI);
        return u.origin === here.origin && u.pathname === here.pathname && u.search === here.search;
      } catch {
        return false;
      }
    };
    const isOpen = (el) => {
      if (el.getAttribute('aria-selected') === 'true' || el.getAttribute('aria-expanded') === 'true') return true;
      if (el.localName === 'summary' && el.parentElement && el.parentElement.open) return true;
      const own = `${el.getAttribute('class') || ''} ${(el.parentElement && el.parentElement.localName === 'li' && el.parentElement.getAttribute('class')) || ''}`;
      return /(?:^|[\s_-])(?:active|selected|current|is-open|opened)(?:$|[\s_-])/i.test(own);
    };
    const kindOf = (el) => (el.localName === 'summary' ? 'summary'
      : el.localName === 'a' ? 'link'
        : el.getAttribute('role') === 'tab' ? 'tab'
          : el.localName === 'button' || el.getAttribute('role') === 'button' ? 'button' : 'clickable');

    const found = [];
    const subpages = [];
    const seen = new Set();
    if (document.body) {
      for (const el of document.body.querySelectorAll('*')) {
        if (SKIP.has(el.localName)) continue;
        const raw = String(el.textContent || '');
        if (raw.length > 240) continue;
        const label = collapse(raw);
        const f = fold(label);
        if (!label || label.length > 60 || !tabRe.test(f) || denyRe.test(f)) continue;
        if ([...el.children].some((c) => collapse(c.textContent) === label)) continue; // innermost element of the label
        // The control: a semantic one around the label (same label), else the highest same-label
        // ancestor the page made clickable (pointer cursor, onclick, a tab / accordion class).
        let control = null;
        const sem = el.closest(SEMANTIC);
        if (sem && collapse(sem.textContent) === label) control = sem;
        // A tab bar or a list is no control: an element the page made clickable has one label, not several.
        if (!control && [...el.children].filter((c) => collapse(c.textContent)).length < 2) {
          let top = el;
          for (let i = 0; i < 3 && top.parentElement && collapse(top.parentElement.textContent) === label; i += 1) top = top.parentElement;
          const cls = `${top.getAttribute('class') || ''} ${top.id || ''}`;
          if (getComputedStyle(top).cursor === 'pointer' || top.hasAttribute('onclick') || /tab|accordion|collapse|toggle|sekme/i.test(cls)) {
            control = top;
          }
        }
        if (!control || seen.has(control) || /^h[1-6]$/.test(control.localName) && getComputedStyle(control).cursor !== 'pointer') continue;
        if (outsideContent(control) || !visible(control)) continue;
        if (control.localName === 'label' && control.htmlFor) {
          const target = document.getElementById(control.htmlFor);
          if (!target || !/^(?:radio|checkbox)$/i.test(target.getAttribute('type') || '')) continue;
        }
        seen.add(control);
        const anchor = control.localName === 'a' ? control : control.closest('a[href]');
        if (anchor && !inPage(anchor)) {
          subpages.push({ label, url: new URL(anchor.getAttribute('href'), document.baseURI).href.split('#')[0] });
          continue;
        }
        found.push({ el: control, label, damage: damageRe.test(f), open: isOpen(control), kind: kindOf(control) });
      }
    }
    // Other sections first, damage tabs last (their content stays on screen); document order within.
    const ordered = [...found.filter((c) => !c.damage), ...found.filter((c) => c.damage)].slice(0, Number(cmd.maxControls) || 8);
    globalThis[KEY] = ordered.map((c) => c.el);
    out.controls = ordered.map((c, index) => ({ index, label: c.label, damage: c.damage, open: c.open, kind: c.kind }));
    out.subpages = subpages.slice(0, 10);
  } catch (err) {
    out.errors.push(String((err && err.message) || err));
  }
  return out;
}
