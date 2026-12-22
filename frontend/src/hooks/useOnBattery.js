import { useEffect, useState } from 'react';
import { api } from '../services/api';

/**
 * 分頁看得到時每隔幾秒問一次電源狀態。每個請求都會在啟動器的黑色視窗印一行，用 CPU 轉錄常常要跑好幾個小時，不問太勤。
 */
export const POWER_CHECK_SECONDS = 10;

/**
 * 這台電腦正在用電池（後端 GET /setting/local-models/power 讀 Windows 的電源狀態；使用者的瀏覽器可能是 Firefox，沒有
 * 電池的 API）。轉錄頁選 CPU 時用：正在用電池就建議接上電源，接上之後提示自己消失，不必重新整理（#410、#402 Q11）。
 *
 * enabled 時先問一次，之後分頁看得到就每 POWER_CHECK_SECONDS 秒問一次；分頁看不到時不問，切回分頁時馬上問。enabled 是
 * false、還沒問到、問不到時是 false（不知道的不提示）。
 */
export function useOnBattery(enabled) {
  const [onBattery, setOnBattery] = useState(false);

  useEffect(() => {
    if (!enabled) return undefined;
    let current = true;
    let timer;
    const check = () => {
      clearTimeout(timer);
      if (document.hidden) return; // 看不到時停下，切回分頁時（visibilitychange）馬上問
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
      // 下次選 CPU 時從「不知道」開始，不先顯示上一次的結果
      setOnBattery(false);
    };
  }, [enabled]);

  return enabled && onBattery;
}
