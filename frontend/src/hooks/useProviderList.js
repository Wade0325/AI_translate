import { useSyncExternalStore } from 'react';
import { api } from '../services/api';
import { createProviderListStore } from '../utils/providerListStore';

export const PROVIDER_LIST_FAILED = '讀取供應商清單失敗，正在自動重試';

const store = createProviderListStore({ load: () => api.providers() });

export function useProviderList() {
  const state = useSyncExternalStore(store.subscribe, store.getSnapshot);
  return { ...state, reload: store.reload };
}
