/**
 * Fake Kelepir Radar app for the 1.5 app-link tests ("fake fetch server"): a fetch() replacement that
 * answers the app's routes (ping, capture, istekler; 1.5.1 whitelist) on APP_ORIGIN like kelepir.ui.api_gozcu does (X-Kelepir-Token,
 * multipart parsed from the real wire format, 201 / 401 / 404 / 409) and hands every other URL to
 * the real fetch (the test server's fixture pictures on 127.0.0.1). `rewrite(url)` may change the
 * answer for a fixture picture (another Content-Type, an HTTP error). Nothing here reaches a real
 * host: APP_ORIGIN is never resolved.
 */
export const APP_ORIGIN = 'http://kelepir-app.test:8765';
export const APP_TOKEN = 'test-pairing-code-0123456789abcdef';
export const APP_LINK_OK = Object.freeze({ url: APP_ORIGIN, token: APP_TOKEN });

/**
 * @param {{token?: string, hours?: {start: string, end: string}, requests?: object|null, whitelist?: object|null, down?: boolean,
 *   captureStatus?: number|null, rewrite?: (url: string) => ({status?: number, type?: string}|null)}} [options]
 */
export function createFakeApp(options = {}) {
  const app = {
    token: options.token ?? APP_TOKEN,
    hours: options.hours ?? { start: '08:00', end: '22:00' },
    requests: options.requests ?? null,
    /** 1.5.1: the model list answer {format, rev, whitelist} (null = an app without the route: 404, no rev in the ping). */
    whitelist: options.whitelist ?? null,
    down: Boolean(options.down),
    /** Answer every capture POST with this status (null = store it, 201; 409 = a duplicate). */
    captureStatus: options.captureStatus ?? null,
    /** {path, method, token} of every call to the app. */
    calls: [],
    /** POSTed captures: {names (form order), files: [{name, type, size, blob}], meta}. */
    captures: [],
    /** Fixture URLs read through this fetch (photos, PDFs). */
    fetched: [],
    fetch: null,
  };
  const json = (status, data) => new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } });
  app.fetch = async (input, init = {}) => {
    const url = typeof input === 'string' ? input : input.url;
    if (!url.startsWith(APP_ORIGIN)) {
      app.fetched.push({ url, credentials: init.credentials });
      const change = options.rewrite ? options.rewrite(url) : null;
      if (change && change.status && change.status >= 400) return new Response('nope', { status: change.status });
      const res = await fetch(input, init);
      if (!change || !change.type) return res;
      return new Response(await res.blob(), { status: res.status, headers: { 'Content-Type': change.type } });
    }
    const path = new URL(url).pathname;
    const headers = new Headers(init.headers || {});
    app.calls.push({ path, method: init.method || 'GET', token: headers.get('X-Kelepir-Token') });
    if (app.down) throw new TypeError('Failed to fetch');
    if (headers.get('X-Kelepir-Token') !== app.token) {
      return json(401, { detail: 'Eşleşme kodu yanlış. Uygulamadaki kodu eklentiye yeniden girin.' });
    }
    if (path === '/api/gozcu/ping') {
      return json(200, {
        app: 'kelepir-radar', version: '1.1.0', mode: 'local', platforms: ['sahibinden', 'arabam'], active_hours: app.hours,
        days: ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'], ...(app.whitelist ? { whitelist_rev: app.whitelist.rev } : {}),
      });
    }
    if (path === '/api/gozcu/whitelist' && app.whitelist) return json(200, app.whitelist);
    if (path === '/api/gozcu/istekler') {
      return app.requests ? json(200, app.requests) : json(404, { detail: 'İstek dosyası yok.' });
    }
    if (path === '/api/gozcu/capture' && init.method === 'POST') {
      if (app.captureStatus && app.captureStatus !== 409) return json(app.captureStatus, { detail: 'Test: uygulama hatası.' });
      // Through the real multipart encoding, as the app receives it.
      const form = await new Response(init.body).formData();
      const files = [];
      for (const [, value] of form.entries()) files.push({ name: value.name, type: value.type, size: value.size, blob: value });
      const metaFile = files.find((f) => f.name === 'meta.json');
      const meta = metaFile ? JSON.parse(await metaFile.blob.text()) : null;
      if (app.captureStatus === 409) return json(409, { ok: true, duplicate: true, detail: 'Bu yakalama zaten alınmış.' });
      app.captures.push({ names: files.map((f) => f.name), files, meta });
      return json(201, { ok: true, capture_id: meta?.capture_id, files: files.length });
    }
    return json(404, { detail: 'Not Found' });
  };
  return app;
}
