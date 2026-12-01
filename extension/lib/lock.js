/**
 * One-at-a-time queue shared by the manual capture and the Gözcü: a Gözcü reload never runs in
 * the middle of a capture (screenshots scroll the page, photo names are picked by URL) and the
 * Gözcü's own storage updates never interleave.
 */

/**
 * @typedef {Object} Lock
 * @property {string|null} holder   label of the job that runs now
 * @property {number} waiting       jobs queued behind it
 * @property {<T>(label: string, fn: () => Promise<T>, opts?: {front?: boolean}) => Promise<T>} run
 *   front (1.4): the job goes before the jobs already waiting (never before the one running)
 */

/**
 * @returns {Lock}
 */
export function createLock() {
  /** @type {Array<{label: string, fn: () => Promise<unknown>, resolve: (v: unknown) => void, reject: (e: unknown) => void}>} */
  const queue = [];
  let running = false;
  const lock = {
    holder: null,
    waiting: 0,
    run(label, fn, { front = false } = {}) {
      return new Promise((resolve, reject) => {
        const job = { label, fn, resolve, reject };
        if (front) queue.unshift(job);
        else queue.push(job);
        lock.waiting = queue.length;
        Promise.resolve().then(pump);
      });
    },
  };
  async function pump() {
    if (running || !queue.length) return;
    const job = queue.shift();
    running = true;
    lock.waiting = queue.length;
    lock.holder = job.label;
    try {
      job.resolve(await job.fn());
    } catch (err) {
      job.reject(err);
    } finally {
      lock.holder = null;
      running = false;
      Promise.resolve().then(pump);
    }
  }
  return lock;
}

/**
 * Keep the MV3 service worker awake while `fn` runs: any extension API call resets its idle timer.
 * @template T
 * @param {typeof chrome} api
 * @param {number} everyMs
 * @param {() => Promise<T>} fn
 * @returns {Promise<T>}
 */
export async function withKeepAlive(api, everyMs, fn) {
  const timer = setInterval(() => {
    Promise.resolve(api.runtime.getPlatformInfo?.()).catch(() => {});
  }, everyMs);
  try {
    return await fn();
  } finally {
    clearInterval(timer);
  }
}
