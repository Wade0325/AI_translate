import { useEffect, useState } from 'react';
import { api } from '../services/api';

export const POWER_CHECK_SECONDS = 10;

/** 後端 GET /setting/local-models/power 讀 Windows 的電源狀態；使用者的瀏覽器可能是 Firefox，沒有電池的 API */
export function useOnBattery(enabled) {
  const [onBattery, setOnBattery] = useState(false);

  useEffect(() => {
    if (!enabled) return undefined;
    let current = true;
    let timer;
    const check = () => {
      clearTimeout(timer);
      if (document.hidden) return;
      api.localModels.power()
        .then((answer) => { if (current) setOnBattery(answer?.on_battery === true); })
        .catch(() => { if (current) setOnBattery(false); });
      timer = setTimeout(check, POWER_CHECK_SECONDS * 1000);
    };
    check();
    document.addEventListener('visibilitychange', check);
    return () => {
      current = false;
      clearTimeout(timer);
      document.removeEventListener('visibilitychange', check);
      setOnBattery(false);
    };
  }, [enabled]);

  return enabled && onBattery;
}
