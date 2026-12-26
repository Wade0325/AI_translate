import { useEffect, useState } from 'react';
import { api } from '../services/api';

let loading = null;

function load() {
  if (!loading) {
    loading = api.uploadLimits().catch((error) => {
      loading = null;
      throw error;
    });
  }
  return loading;
}

export function useUploadLimits() {
  const [limits, setLimits] = useState(null);

  useEffect(() => {
    let current = true;
    load()
      .then((loaded) => { if (current) setLimits(loaded); })
      .catch((error) => console.error('讀取上傳格式與大小失敗:', error));
    return () => { current = false; };
  }, []);

  return limits;
}
