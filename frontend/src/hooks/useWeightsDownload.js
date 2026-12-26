import { useSyncExternalStore } from 'react';
import { api } from '../services/api';
import { createWeightsDownloadStore } from '../utils/weightsDownloadStore';

const store = createWeightsDownloadStore({
  load: () => api.localModels.status(),
  start: () => api.localModels.download(),
});

export function useWeightsDownload() {
  const state = useSyncExternalStore(store.subscribe, store.getSnapshot);
  return { ...state, download: store.download };
}
