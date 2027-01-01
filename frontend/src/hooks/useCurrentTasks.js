import { useEffect, useSyncExternalStore } from 'react';
import { api } from '../services/api';
import { createCurrentTasksStore } from '../utils/currentTasksStore';
import { tabNumbers } from '../utils/tabNumbers';

const visibility = {
  hidden: () => document.hidden,
  onChange(listener) {
    document.addEventListener('visibilitychange', listener);
    return () => document.removeEventListener('visibilitychange', listener);
  },
};

const store = createCurrentTasksStore({ load: (signal) => api.tasks.current({ signal }), visibility });

export const { setSending } = store;

export function useCurrentTasks() {
  return useSyncExternalStore(store.subscribe, store.getSnapshot);
}

function serverNumbers() {
  const { tasks, unreachable } = store.getSnapshot();
  return unreachable ? null : Object.values(tabNumbers([], 0, tasks)).join();
}

/** 伺服器的數字變了、連不上、又連上了，回傳的都不一樣 */
export function useServerNumbers() {
  return useSyncExternalStore(store.subscribe, serverNumbers);
}

const isShown = () => !visibility.hidden();

export function useShown() {
  return useSyncExternalStore(visibility.onChange, isShown);
}

/** @param {() => Promise<boolean>} read 讀清單，回傳讀到了沒 */
export function useSeen(read) {
  useEffect(() => {
    let busy = false;
    let stale = false;
    let left = false;
    async function markThenRead() {
      busy = true;
      stale = false;
      if (isShown()) {
        const seen = await api.tasks.seen().then((marked) => marked.seen, () => 0);
        if (seen) store.ask();
      }
      if (!left) stale = !(await read());
      busy = false;
    }
    markThenRead();
    const stop = store.subscribe(() => {
      const { tasks, unreachable } = store.getSnapshot();
      if (unreachable) stale = true;
      else if (stale || (!busy && isShown() && tasks.unseen_completed)) markThenRead();
    });
    return () => {
      left = true;
      stop();
    };
  }, [read]);
}
