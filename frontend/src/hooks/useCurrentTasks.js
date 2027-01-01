import { useSyncExternalStore } from 'react';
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
