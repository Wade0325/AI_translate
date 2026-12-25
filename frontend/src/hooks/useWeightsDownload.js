import { useSyncExternalStore } from 'react';
import { api } from '../services/api';
import { createWeightsDownloadStore } from '../utils/weightsDownloadStore';

// 整個 app 共用一份：在哪一頁按下載，每一頁看到的都是同一個進度
const store = createWeightsDownloadStore({
  load: () => api.localModels.status(),
  start: () => api.localModels.download(),
});

/**
 * 預設模型的模型權重下載：{ status, starting, startError, download }，見 utils/weightsDownloadStore.js。用到它的元件
 * 出現時問一次最新的狀態，下載中自己更新。
 */
export function useWeightsDownload() {
  const state = useSyncExternalStore(store.subscribe, store.getSnapshot);
  return { ...state, download: store.download };
}
