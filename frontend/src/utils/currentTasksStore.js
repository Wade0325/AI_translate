import { tabNumbers } from './tabNumbers';

const TIMEOUT_MS = 10_000;

/**
 * @typedef {import('../services/api').CurrentTasks} CurrentTasks
 * @typedef {{ tasks: CurrentTasks | null, unreachable: boolean }} CurrentState
 */

/**
 * @param {boolean} hidden
 * @param {boolean} busy
 */
function waitMs(hidden, busy) {
  if (hidden) return busy ? 10_000 : null;
  return busy ? 1000 : 5000;
}

/**
 * @param {{
 *   load: (signal: AbortSignal) => Promise<CurrentTasks>,
 *   visibility: { hidden: () => boolean, onChange: (listener: () => void) => () => void },
 *   schedule?: (run: () => void, ms: number) => any,
 *   cancel?: (timer: any) => void,
 * }} deps
 */
export function createCurrentTasksStore({ load, visibility, schedule = setTimeout, cancel = clearTimeout }) {
  /** @type {CurrentState} */
  let state = { tasks: null, unreachable: false };
  let sending = false;
  /** @type {AbortController | null} */
  let asking = null;
  let timer = null;
  let stopWatching = null;
  /** @type {Set<() => void>} */
  const listeners = new Set();

  function planNext() {
    if (asking || !listeners.size) return;
    cancel(timer);
    const { running, queued } = tabNumbers([], 0, state.tasks);
    const wait = waitMs(visibility.hidden(), sending || running + queued > 0);
    timer = wait === null ? null : schedule(ask, wait);
  }

  function giveUp() {
    asking?.abort();
    asking = null;
    cancel(timer);
  }

  async function ask() {
    giveUp();
    const turn = new AbortController();
    asking = turn;
    timer = schedule(() => turn.abort(), TIMEOUT_MS);
    /** @type {Partial<CurrentState>} */
    let heard;
    try {
      heard = { tasks: await load(turn.signal), unreachable: false };
    } catch {
      heard = { unreachable: true };
    }
    if (asking !== turn) return;
    asking = null;
    state = { ...state, ...heard };
    listeners.forEach((listener) => listener());
    planNext();
  }

  return {
    getSnapshot: () => state,
    /** @param {() => void} listener */
    subscribe(listener) {
      listeners.add(listener);
      if (listeners.size === 1) {
        stopWatching = visibility.onChange(() => (visibility.hidden() ? planNext() : ask()));
        ask();
      }
      return () => {
        listeners.delete(listener);
        if (listeners.size) return;
        stopWatching();
        giveUp();
      };
    },
    ask,
    /** @param {boolean} next 這個瀏覽器有檔案還在上傳 */
    setSending(next) {
      if (sending === next) return;
      sending = next;
      planNext();
    },
  };
}
