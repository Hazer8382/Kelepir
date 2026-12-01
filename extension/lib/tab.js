/**
 * Small helpers around chrome.scripting / timers used by the capture code.
 */

/**
 * Promise that resolves after at least `ms` milliseconds (never early).
 * @param {number} ms
 * @returns {Promise<void>}
 */
export async function sleep(ms) {
  const until = Date.now() + Math.max(0, ms);
  while (Date.now() < until) {
    await new Promise((resolve) => setTimeout(resolve, Math.max(1, until - Date.now())));
  }
}

/**
 * Run a self-contained function in the tab's main frame and return its result.
 * @template T
 * @param {typeof chrome} api
 * @param {number} tabId
 * @param {(...args: any[]) => T} func
 * @param {any[]} [args]
 * @returns {Promise<T>}
 */
export async function runInTab(api, tabId, func, args = []) {
  const results = await api.scripting.executeScript({ target: { tabId }, func, args });
  const first = Array.isArray(results) ? results[0] : undefined;
  if (!first) throw new Error('script returned no result');
  if (first.error) throw new Error(String(first.error.message || first.error));
  return first.result;
}

/**
 * Error text for logs and meta.json.
 * @param {unknown} err
 * @returns {string}
 */
export function errorText(err) {
  if (err && typeof err === 'object' && 'message' in err) return String(err.message);
  return String(err);
}
