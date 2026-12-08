/**
 * In-memory fake of the chrome.* APIs the extension uses, for the browser test runner.
 * executeScript serialises the function source and evaluates it inside the fixture iframe,
 * exactly like Chrome does, so a function that is not self-contained fails here too.
 * tabs.reload reloads the fixture iframe (optionally with another fixture) and tabs.update with a
 * url navigates the tab (a fixture chosen by URL), both reporting "loading" / "complete" through
 * tabs.onUpdated; alarms only record and fire on request. runtime.getURL('manifest.json') is a data
 * URL whose version the test sets (state.diskVersion, the self-update); runtime.reload only records.
 * Nothing in this file performs network requests.
 */
import { dataUrlByteSize } from '../lib/encode.js';

/**
 * Minimal chrome.events.Event look-alike.
 * @returns {{addListener: Function, removeListener: Function, hasListener: Function, emit: Function, size: number}}
 */
export function createEmitter() {
  const listeners = new Set();
  return {
    addListener: (fn) => listeners.add(fn),
    removeListener: (fn) => listeners.delete(fn),
    hasListener: (fn) => listeners.has(fn),
    emit: (...args) => {
      for (const fn of [...listeners]) fn(...args);
    },
    get size() {
      return listeners.size;
    },
  };
}

/**
 * chrome.storage area backed by a Map.
 * @param {ReturnType<typeof createEmitter>} onChanged
 * @param {string} areaName
 */
function createArea(onChanged, areaName) {
  const data = new Map();
  const keyList = (keys) => {
    if (keys == null) return [...data.keys()];
    if (Array.isArray(keys)) return keys;
    if (typeof keys === 'string') return [keys];
    return Object.keys(keys);
  };
  return {
    data,
    async get(keys) {
      const out = {};
      for (const k of keyList(keys)) if (data.has(k)) out[k] = structuredClone(data.get(k));
      return out;
    },
    async set(items) {
      const changes = {};
      for (const [k, v] of Object.entries(items)) {
        changes[k] = { oldValue: data.get(k), newValue: structuredClone(v) };
        data.set(k, structuredClone(v));
      }
      onChanged.emit(changes, areaName);
    },
    async remove(keys) {
      const changes = {};
      for (const k of keyList(keys)) {
        if (!data.has(k)) continue;
        changes[k] = { oldValue: data.get(k) };
        data.delete(k);
      }
      onChanged.emit(changes, areaName);
    },
  };
}

/**
 * Small JPEG data URL showing a label (used as a fake screenshot).
 * @param {string} label
 * @returns {string}
 */
export function makeJpeg(label) {
  const canvas = document.createElement('canvas');
  canvas.width = 400;
  canvas.height = 300;
  const ctx = canvas.getContext('2d');
  ctx.fillStyle = '#e6fffa';
  ctx.fillRect(0, 0, 400, 300);
  ctx.fillStyle = '#134e4a';
  ctx.font = '24px sans-serif';
  ctx.fillText(label, 20, 150);
  return canvas.toDataURL('image/jpeg', 0.8);
}

/**
 * JPEG data URL of one colour (what a minimized window or a locked screen gives), optionally with
 * `specks` single-pixel dots of another colour.
 * @param {string} [color]
 * @param {number} [specks]
 * @returns {string}
 */
export function makeBlankJpeg(color = '#000000', specks = 0) {
  const canvas = document.createElement('canvas');
  canvas.width = 800;
  canvas.height = 450;
  const ctx = canvas.getContext('2d');
  ctx.fillStyle = color;
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.fillStyle = color === '#ffffff' ? '#000000' : '#ffffff';
  for (let i = 0; i < specks; i += 1) ctx.fillRect((i * 97) % canvas.width, (i * 61) % canvas.height, 1, 1);
  return canvas.toDataURL('image/jpeg', 0.7);
}

/**
 * Big, noisy JPEG data URL (well above the 1.8 MB data-URL limit).
 * @returns {string}
 */
export function makeHugeJpeg() {
  const canvas = document.createElement('canvas');
  canvas.width = 2400;
  canvas.height = 1800;
  const ctx = canvas.getContext('2d');
  const img = ctx.createImageData(canvas.width, canvas.height);
  for (let i = 0; i < img.data.length; i += 4) {
    img.data[i] = Math.random() * 256;
    img.data[i + 1] = Math.random() * 256;
    img.data[i + 2] = Math.random() * 256;
    img.data[i + 3] = 255;
  }
  ctx.putImageData(img, 0, 0);
  return canvas.toDataURL('image/jpeg', 1.0);
}

/**
 * @typedef {Object} FakeOptions
 * @property {HTMLIFrameElement} frame         iframe holding the fixture page (the "tab")
 * @property {string} tabUrl                   tab.url reported by tabs.get
 * @property {string|((tab: {url: string}) => string)} [hrefOverride]  replaces location.href in
 *   injected-script results (a function gets the target tab: (t) => t.url follows navigations)
 * @property {string} [contentTypeOverride]    replaces document.contentType in extractPage results
 * @property {(state: object) => string} [capture]  custom captureVisibleTab result
 * @property {(url: string) => ('ok'|'html'|'fail'|'hang')} [downloadMode]
 *   'html' = the server answers with an HTML page (Chrome reports text/html)
 * @property {boolean} [emitBeforeResolve]     fire the completion event before download() resolves
 * @property {(callIndex: number, state: object) => boolean} [tabActive]  tab.active per tabs.get call
 * @property {(callIndex: number, state: object) => string} [tabUrlFor]  tab.url per tabs.get call
 * @property {Array<{id: number, windowId?: number, url: string}>} [extraTabs]  more tabs (same iframe)
 * @property {(reloadCount: number, tabId: number) => (string|null)} [reloadFixture]  fixture shown after
 *   a reload (null = the same page again)
 * @property {(frame: HTMLIFrameElement, reloadCount: number, tabId: number) => (void|Promise<void>)} [afterReload]
 *   change the reloaded page before "complete" is reported
 * @property {(url: string, navCount: number, tabId: number) => (string|null)} [navigateFixture]  fixture
 *   shown after tabs.update({url}) (null = the same page again)
 * @property {(frame: HTMLIFrameElement, url: string, navCount: number, tab: object) => (void|Promise<void>)} [afterNavigate]
 *   change the page (or the tab, e.g. a redirect of tab.url) before "complete" is reported
 * @property {string[]} [granted]              host permission origins already granted
 * @property {boolean} [grantOnRequest]        permissions.request answer (default true)
 * @property {string} [version]                running manifest version (default 1.3.3; state.version, mutable)
 * @property {string} [diskVersion]            version of manifest.json in the "extension folder" that
 *   runtime.getURL('manifest.json') serves (default: the running one; state.diskVersion, mutable)
 * @property {boolean} [strictCapture]         captureVisibleTab checks Chrome's rule: <all_urls> granted
 *   or an activeTab grant of the tab (state.activeTabGrants), else it throws Chrome's error
 * @property {boolean} [inactive]              tab 7 starts behind another tab of its window (tabs.update
 *   {active: true} brings it to the front; without `tabActive`, tabs.get reports the tab's own flag)
 * @property {boolean} [windowFocused]         window 3 starts focused (default true); windows.update focuses it
 * @property {string} [windowState]            window 3's state (default 'normal'; 'minimized' until focused)
 */

/**
 * Build a fake chrome namespace plus an inspectable state object.
 * @param {FakeOptions} options
 */
export function createFakeChrome(options) {
  const { frame } = options;
  const state = {
    downloads: [],
    captures: [],
    removed: [],
    cancelled: [],
    erased: [],
    cancelDoneAt: null,
    items: new Map(),
    scriptCalls: 0,
    /** Names of the functions run with executeScript, in call order. */
    scriptFuncs: [],
    /** onDeterminingFilename suggestions: {id, filename, conflictAction}. */
    suggested: [],
    tabGets: 0,
    scriptError: null,
    nextId: 1,
    /** tabs.reload calls: {id, at}. */
    reloads: [],
    /** tabs.update calls with a url (navigations): {id, url, at}. */
    navigations: [],
    /** alarms.create calls in order: {name, info, at}. */
    alarmLog: [],
    alarms: new Map(),
    /** permissions.request calls (origins arrays). */
    permissionRequests: [],
    granted: new Set(options.granted || []),
    /** runtime.getManifest().version, and the version manifest.json "on disk" has (self-update). */
    version: options.version || '1.3.3',
    diskVersion: options.diskVersion ?? (options.version || '1.3.3'),
    /** 1.4: istek/istekler.json in the "extension folder" (null = no file; mutable). */
    requestFile: options.requestFile ?? null,
    /** runtime.reload() calls (epoch ms). */
    runtimeReloads: [],
    /** Tabs with an activeTab grant (the user clicked the extension's icon there); strictCapture only. */
    activeTabGrants: new Set(),
    /** tabs.update(id, {active: true}) calls, and windows.update calls: {id, props, at}. */
    activations: [],
    windowUpdates: [],
    /** Window 3 (the fixture tab's window). */
    window: { id: 3, focused: options.windowFocused !== false, state: options.windowState || 'normal' },
  };
  const tab = { id: 7, windowId: 3, url: options.tabUrl, status: 'complete', active: !options.inactive };
  /** @type {Map<number, {id: number, windowId: number, url: string, status: string}>} */
  const tabMap = new Map([[tab.id, tab]]);
  for (const t of options.extraTabs || []) tabMap.set(t.id, { windowId: 3, status: 'complete', ...t });
  const downloadsChanged = createEmitter();
  const downloadsDetermining = createEmitter();
  const storageChanged = createEmitter();
  const tabsUpdated = createEmitter();
  const tabsRemoved = createEmitter();
  const tabsReplaced = createEmitter();
  const alarmFired = createEmitter();
  const permissionsAdded = createEmitter();
  const permissionsRemoved = createEmitter();
  const defaultMode = (url) => {
    if (url.startsWith('data:')) return 'ok';
    if (url.includes('notpdf') || url.includes('notimage')) return 'html';
    if (url.includes('hang')) return 'hang';
    if (url.includes('fail')) return 'fail';
    return 'ok';
  };
  const modeFor = options.downloadMode || defaultMode;
  /** Response MIME type Chrome would report: from the data URL, else by URL (fixtures name it). */
  const mimeFor = (url, mode) => {
    if (url.startsWith('data:')) return url.slice(5, url.search(/[;,]/));
    if (mode === 'html') return 'text/html';
    if (/mimepng/i.test(url)) return 'image/png';
    if (/mimewebp/i.test(url)) return 'image/webp';
    const ext = (url.split(/[?#]/)[0].match(/\.([a-z0-9]+)$/i) || [])[1]?.toLowerCase();
    return { png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', webp: 'image/webp', gif: 'image/gif' }[ext]
      || 'application/pdf';
  };
  /** Load a fixture into the iframe (or reload the current one) and wait for it. */
  const loadFrame = (name) => new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`fixture timeout: ${name || 'reload'}`)), 10000);
    frame.onload = () => {
      clearTimeout(timer);
      resolve();
    };
    if (name) frame.src = `fixtures/${name}?t=${Date.now()}`;
    else frame.contentWindow.location.reload();
  });
  const tabView = (t) => ({ ...t, title: t.title ?? String(frame.contentDocument?.title || '') });

  const api = {
    runtime: {
      id: 'kelepir-test',
      getManifest: () => ({ version: state.version }),
      /** manifest.json "on disk" as a data URL (fetch needs no server); other paths are only named. */
      getURL: (path) => {
        const p = String(path || '').replace(/^\/+/, '');
        if (p === 'istek/istekler.json' && state.requestFile !== null && state.requestFile !== undefined) {
          // 1.4: the request file "in the extension folder" (an object as JSON, a string as is)
          const body = typeof state.requestFile === 'string' ? state.requestFile : JSON.stringify(state.requestFile);
          return `data:application/json,${encodeURIComponent(body)}`;
        }
        if (p !== 'manifest.json') return `chrome-extension://kelepir-test/${p}`;
        const body = typeof state.diskVersion === 'string' ? JSON.stringify({ manifest_version: 3, version: state.diskVersion }) : '{"version":';
        return `data:application/json,${encodeURIComponent(body)}`;
      },
      reload: () => {
        state.runtimeReloads.push(Date.now());
      },
      getPlatformInfo: async () => ({ os: 'win' }),
      onConnect: createEmitter(),
      onInstalled: createEmitter(),
      onStartup: createEmitter(),
      onMessage: createEmitter(),
    },
    tabs: {
      onUpdated: tabsUpdated,
      onRemoved: tabsRemoved,
      onReplaced: tabsReplaced,
      async get(id) {
        state.tabGets += 1;
        const t = tabMap.get(id);
        if (!t) throw new Error(`No tab with id: ${id}.`);
        const active = options.tabActive ? options.tabActive(state.tabGets, state) : t.active !== false;
        const url = id === tab.id && options.tabUrlFor ? options.tabUrlFor(state.tabGets, state) : t.url;
        return { ...tabView(t), url, active };
      },
      async query() {
        return [...tabMap.values()].map((t) => ({ ...tabView(t), active: t.id === tab.id }));
      },
      async update(id, props = {}) {
        const t = tabMap.get(id);
        if (!t) throw new Error(`No tab with id: ${id}.`);
        if (props.active === true) {
          state.activations.push({ id, at: Date.now() });
          for (const other of tabMap.values()) if (other.windowId === t.windowId) other.active = other.id === id;
        }
        if (typeof props.url === 'string') {
          state.navigations.push({ id, url: props.url, at: Date.now() });
          const count = state.navigations.length;
          t.url = props.url;
          setTimeout(async () => {
            t.status = 'loading';
            tabsUpdated.emit(id, { status: 'loading', url: props.url }, tabView(t));
            try {
              await loadFrame(options.navigateFixture ? options.navigateFixture(props.url, count, id) : null);
              if (options.afterNavigate) await options.afterNavigate(frame, props.url, count, t);
            } finally {
              t.status = 'complete';
              tabsUpdated.emit(id, { status: 'complete' }, tabView(t));
            }
          }, 1);
        }
        return { ...tabView(t), ...props };
      },
      async reload(id) {
        const t = tabMap.get(id);
        if (!t) throw new Error(`No tab with id: ${id}.`);
        state.reloads.push({ id, at: Date.now() });
        const count = state.reloads.length;
        setTimeout(async () => {
          t.status = 'loading';
          tabsUpdated.emit(id, { status: 'loading' }, tabView(t));
          try {
            await loadFrame(options.reloadFixture ? options.reloadFixture(count, id) : null);
            if (options.afterReload) await options.afterReload(frame, count, id);
          } finally {
            t.status = 'complete';
            tabsUpdated.emit(id, { status: 'complete' }, tabView(t));
          }
        }, 1);
      },
      async captureVisibleTab(windowId, captureOptions) {
        if (options.strictCapture && !state.granted.has('<all_urls>') && !state.activeTabGrants.has(tab.id)) {
          // Chrome's own check: the sites' host permission is not enough (tab 7 is the one in front).
          throw new Error("Either the '<all_urls>' or 'activeTab' permission is required.");
        }
        state.captures.push({ at: Date.now(), windowId, options: captureOptions, scrollY: frame.contentWindow.scrollY });
        if (options.capture) return options.capture(state);
        return makeJpeg(`shot ${state.captures.length} y=${Math.round(frame.contentWindow.scrollY)}`);
      },
    },
    windows: {
      async get(id) {
        return id === state.window.id ? { ...state.window } : { id, focused: false, state: 'normal' };
      },
      async update(id, props = {}) {
        state.windowUpdates.push({ id, props: { ...props }, at: Date.now() });
        if (id === state.window.id && props.focused === true) {
          state.window.focused = true;
          if (state.window.state === 'minimized') state.window.state = 'normal';
        }
        return { id, ...props };
      },
    },
    scripting: {
      async executeScript({ target, func, args }) {
        state.scriptCalls += 1;
        state.scriptFuncs.push(func.name);
        if (state.scriptError) throw new Error(state.scriptError);
        if (!tabMap.has(target.tabId)) throw new Error(`No tab with id: ${target.tabId}.`);
        const source = `(${func.toString()})(...${JSON.stringify(args || [])})`;
        // Chrome waits for a function that returns a promise (1.6: page-sections.js openSections).
        let result = await frame.contentWindow.eval(source);
        result = JSON.parse(JSON.stringify(result ?? null));
        if (result && typeof result === 'object' && typeof result.href === 'string') {
          const override = options.hrefOverride;
          if (typeof override === 'function') result.href = override(tabMap.get(target.tabId));
          else if (override) result.href = override;
          if (options.contentTypeOverride) result.contentType = options.contentTypeOverride;
        }
        return [{ frameId: 0, documentId: 'fake-doc', result }];
      },
    },
    downloads: {
      onChanged: downloadsChanged,
      onDeterminingFilename: downloadsDetermining,
      async download(opts) {
        const id = state.nextId;
        state.nextId += 1;
        const mode = modeFor(opts.url);
        const isData = opts.url.startsWith('data:');
        const mime = mimeFor(opts.url, mode);
        const item = {
          id,
          url: opts.url,
          filename: `C:\\Users\\test\\Downloads\\${opts.filename.replaceAll('/', '\\')}`,
          state: 'in_progress',
          mime,
          fileSize: isData ? dataUrlByteSize(opts.url) : 12345,
          exists: true,
          startedAt: Date.now(),
          completedAt: null,
          byExtensionId: 'kelepir-test',
        };
        state.items.set(id, item);
        state.downloads.push({ id, ...opts, at: Date.now() });
        // Chrome asks the determiners once the response headers (and MIME type) are known; this
        // happens here before download() resolves, the harder case for the caller.
        if (mode !== 'hang' && mode !== 'fail') {
          downloadsDetermining.emit({ ...item }, (suggestion) => {
            if (!suggestion || !suggestion.filename) return;
            state.suggested.push({ id, filename: suggestion.filename, conflictAction: suggestion.conflictAction });
            item.filename = `C:\\Users\\test\\Downloads\\${suggestion.filename.replaceAll('/', '\\')}`;
          });
        }
        const complete = () => {
          item.state = mode === 'fail' ? 'interrupted' : 'complete';
          item.completedAt = Date.now();
          const delta = { id, state: { previous: 'in_progress', current: item.state } };
          if (mode === 'fail') delta.error = { current: 'NETWORK_FAILED' };
          downloadsChanged.emit(delta);
        };
        if (mode !== 'hang') {
          if (options.emitBeforeResolve) complete();
          else setTimeout(complete, 5);
        }
        return id;
      },
      async search({ id }) {
        const item = state.items.get(id);
        return item ? [{ ...item }] : [];
      },
      async cancel(id) {
        state.cancelled.push(id);
        await new Promise((r) => setTimeout(r, 40)); // the browser answers a moment later
        const item = state.items.get(id);
        if (item && item.state === 'in_progress') {
          item.state = 'interrupted';
          item.completedAt = Date.now();
          downloadsChanged.emit({
            id, state: { previous: 'in_progress', current: 'interrupted' }, error: { current: 'USER_CANCELED' },
          });
        }
        state.cancelDoneAt = Date.now();
      },
      async removeFile(id) {
        state.removed.push(id);
        const item = state.items.get(id);
        if (item) item.exists = false;
      },
      async erase({ id }) {
        state.erased.push(id);
        return [id];
      },
      show() {},
      showDefaultFolder() {},
    },
    storage: {
      local: createArea(storageChanged, 'local'),
      session: createArea(storageChanged, 'session'),
      onChanged: storageChanged,
    },
    action: {
      async setBadgeText() {},
      async setBadgeBackgroundColor() {},
    },
    alarms: {
      onAlarm: alarmFired,
      async create(name, info = {}) {
        const at = Date.now();
        const scheduledTime = Number.isFinite(info.when) ? info.when : at + (Number(info.delayInMinutes) || 0) * 60_000;
        const alarm = { name, scheduledTime, periodInMinutes: info.periodInMinutes };
        state.alarms.set(name, alarm);
        state.alarmLog.push({ name, info: { ...info }, at });
      },
      async get(name) {
        return state.alarms.has(name) ? { ...state.alarms.get(name) } : undefined;
      },
      async getAll() {
        return [...state.alarms.values()].map((a) => ({ ...a }));
      },
      async clear(name) {
        return state.alarms.delete(name);
      },
      async clearAll() {
        state.alarms.clear();
        return true;
      },
    },
    permissions: {
      onRemoved: permissionsRemoved,
      onAdded: permissionsAdded,
      async contains({ origins = [] } = {}) {
        // <all_urls> covers every http(s) site pattern, as in Chrome.
        const all = state.granted.has('<all_urls>');
        return origins.every((o) => state.granted.has(o) || (all && /^(?:\*|https?):\/\//.test(o)));
      },
      async request({ origins = [] } = {}) {
        state.permissionRequests.push([...origins]);
        if (options.grantOnRequest === false) return false;
        const added = origins.filter((o) => !state.granted.has(o));
        for (const o of added) state.granted.add(o);
        if (added.length) setTimeout(() => permissionsAdded.emit({ origins: added }), 0); // Chrome reports new grants
        return true;
      },
      async remove({ origins = [] } = {}) {
        for (const o of origins) state.granted.delete(o);
        permissionsRemoved.emit({ origins });
        return true;
      },
    },
  };

  /** Fire an alarm the way Chrome does (listeners get the alarm object). */
  const fireAlarm = (name) => {
    const alarm = state.alarms.get(name) || { name, scheduledTime: Date.now() };
    alarmFired.emit({ ...alarm });
  };
  /** Close a tab: it disappears and tabs.onRemoved fires. */
  const closeTab = (id, info = { windowId: 3, isWindowClosing: false }) => {
    tabMap.delete(id);
    tabsRemoved.emit(id, info);
  };
  return { api, state, tab, tabMap, fireAlarm, closeTab };
}

/**
 * Fake runtime.Port pair end as seen by the worker.
 * @param {{name?: string, onPost?: (msg: object, port: object) => void}} [opts]
 */
export function createFakePort({ name = 'kelepir-capture', onPost } = {}) {
  const port = {
    name,
    sender: { id: 'kelepir-test' },
    messages: [],
    disconnected: false,
    onMessage: createEmitter(),
    onDisconnect: createEmitter(),
    postMessage(msg) {
      if (port.disconnected) throw new Error('Attempting to use a disconnected port object');
      port.messages.push(msg);
      onPost?.(msg, port);
    },
    disconnect() {
      port.disconnected = true;
    },
    /** Simulate the popup closing. */
    closeFromPopup() {
      port.disconnected = true;
      port.onDisconnect.emit(port);
    },
  };
  return port;
}
