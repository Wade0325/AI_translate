const POLL_MS = 2000;

/**
 * @typedef {{
 *   status: import('../services/api').LocalModelsStatus | null,
 *   starting: boolean,
 *   startError: string | null,
 * }} WeightsDownload
 */

/** @type {WeightsDownload} */
const UNKNOWN = { status: null, starting: false, startError: null };

/**
 * @param {{
 *   load: () => Promise<import('../services/api').LocalModelsStatus>,
 *   start: () => Promise<unknown>,
 *   schedule?: typeof setTimeout,
 *   cancel?: typeof clearTimeout,
 * }} deps
 */
export function createWeightsDownloadStore({ load, start, schedule = setTimeout, cancel = clearTimeout }) {
  let state = UNKNOWN;
  let timer = null;
  let asked = 0;
  let answered = 0;
  /** @type {Set<() => void>} */
  const listeners = new Set();

  /** @param {Partial<WeightsDownload>} fields */
  const update = (fields) => {
    if (!listeners.size) return;
    state = { ...state, ...fields };
    listeners.forEach((listener) => listener());
  };

  async function refresh() {
    asked += 1;
    const turn = asked;
    try {
      const status = await load();
      if (turn > answered) {
        answered = turn;
        update({ status });
      }
    } catch {
      // 一時問不到：留著上次的狀態，下載中照樣再問
    }
    cancel(timer);
    if (state.status?.download?.state === 'downloading') timer = schedule(refresh, POLL_MS);
  }

  return {
    getSnapshot: () => state,
    /** @param {() => void} listener */
    subscribe(listener) {
      listeners.add(listener);
      refresh();
      return () => {
        listeners.delete(listener);
        if (listeners.size) return;
        cancel(timer);
        state = UNKNOWN;
      };
    },
    async download() {
      update({ starting: true, startError: null });
      try {
        await start();
        await refresh();
      } catch (error) {
        update({ startError: error.message });
      } finally {
        update({ starting: false });
      }
    },
  };
}
