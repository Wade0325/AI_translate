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

export const { isSending, setSending } = store;

export function useCurrentTasks() {
  return useSyncExternalStore(store.subscribe, store.getSnapshot);
}

const COMPARED = ['processing', 'queued', 'failed', 'batches', 'files', 'task_uuid', 'batch_id', 'status_code', 'is_alive'];
const statuses = () => JSON.stringify(store.getSnapshot().tasks, COMPARED);

function changeKey() {
  const { tasks, unreachable } = store.getSnapshot();
  return unreachable ? null : `${isSending()} ${tasks?.unseen_completed} ${statuses()}`;
}

export function useCurrentTasksChangeKey() {
  return useSyncExternalStore(store.subscribe, changeKey);
}

const isShown = () => !visibility.hidden();

export function useShown() {
  return useSyncExternalStore(visibility.onChange, isShown);
}

/** @param {() => Promise<boolean>} read 讀清單，回傳讀到了沒 */
export function useMarkSeenThenRead(read) {
  useEffect(() => {
    let marking = false;
    let stale = false;
    let left = false;
    let known;
    async function markThenRead() {
      stale = false;
      if (isShown()) {
        marking = true;
        const seen = await api.tasks.seen().then((marked) => marked.seen, () => 0);
        marking = false;
        if (seen) store.ask();
      }
      if (left) return;
      known = statuses();
      if (!(await read())) stale = true;
    }
    markThenRead();
    const stopListening = store.subscribe(() => {
      const { tasks, unreachable } = store.getSnapshot();
      const changed = statuses() !== known || (isShown() && tasks?.unseen_completed);
      if (unreachable) stale = true;
      else if (stale || (changed && !marking)) markThenRead();
    });
    const stopWatching = visibility.onChange(() => {
      if (isShown()) stale = true;
    });
    return () => {
      left = true;
      stopListening();
      stopWatching();
    };
  }, [read]);
}
