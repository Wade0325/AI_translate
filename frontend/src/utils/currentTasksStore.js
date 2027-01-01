import { hasStopped } from './tabNumbers';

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

/** @param {CurrentTasks} tasks */
const hasUnfinished = ({ processing, queued, batches }) => (
  processing.length + queued.length > 0
  // 恢復中的批次，裡面的檔案可能都先記成失敗了
  || !batches.every(hasStopped)
);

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
    const wait = waitMs(visibility.hidden(), sending || (state.tasks && hasUnfinished(state.tasks)));
    timer = wait === null ? null : schedule(ask, wait);
  }

  const notify = () => listeners.forEach((listener) => listener());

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
    notify();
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
    isSending: () => sending,
    /** @param {boolean} next 這個瀏覽器有檔案還在上傳 */
    setSending(next) {
      if (sending === next) return;
      sending = next;
      notify();
      planNext();
    },
  };
}
