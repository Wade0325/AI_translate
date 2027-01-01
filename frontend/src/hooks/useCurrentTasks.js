import { useEffect, useSyncExternalStore } from 'react';
import { api } from '../services/api';
import { createCurrentTasksStore } from '../utils/currentTasksStore';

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

const isShown = () => !visibility.hidden();

export function useShown() {
  return useSyncExternalStore(visibility.onChange, isShown);
}

/** @param {() => void} read */
export function useSeen(read) {
  useEffect(() => {
    let marking = false;
    let left = false;
    async function markThenRead() {
      if (isShown()) {
        marking = true;
        const seen = await api.tasks.seen().then((marked) => marked.seen, () => 0);
        marking = false;
        if (seen) store.ask();
      }
      if (!left) read();
    }
    markThenRead();
    const stop = store.subscribe(() => {
      if (isShown() && !marking && store.getSnapshot().tasks?.unseen_completed) markThenRead();
    });
    return () => {
      left = true;
      stop();
    };
  }, [read]);
}
