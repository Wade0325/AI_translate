import { useEffect, useRef, useState } from 'react';
import { isAnotherVersion } from '../utils/pageVersion';

/** 正在跑的這一頁載入的檔案（網址）。 */
const loadedFiles = () => [
  ...[...document.scripts].map((script) => script.src),
  ...[...document.querySelectorAll('link')].map((link) => link.href),
];

/**
 * 伺服器現在是不是另一個版本。問不到（伺服器關著）時當成不是，下次再問。
 *
 * no-store：不拿瀏覽器存著的首頁來比。那可能還是 v0.1.0 的，比起來永遠不同，提示按了也不會消失。
 */
async function askServer() {
  try {
    const response = await fetch('/', { cache: 'no-store' });
    return isAnotherVersion(await response.text(), loadedFiles());
  } catch {
    return false;
  }
}

/**
 * 伺服器換了版本，這一頁還是原本那一版的畫面（#379）：要不要提示使用者重新整理。
 *
 * 這三個時候各問伺服器一次，不定時問（每個請求都會在啟動器的黑色視窗印一行）：
 *   - 打開頁面：按上一頁、還原上次的分頁時，瀏覽器直接用它存著的舊頁面，不問伺服器
 *   - 切回這個分頁：分頁一直開著，中間換了版本
 *   - 視窗重新得到焦點：同上，只是分頁一直看得見
 */
export function useVersionChanged() {
  const [changed, setChanged] = useState(false);
  const asking = useRef(false);

  useEffect(() => {
    const ask = async () => {
      // 前一次還沒回答就不再問：切回分頁時，看得見與得到焦點的事件連著來
      if (document.hidden || asking.current) return;
      asking.current = true;
      setChanged(await askServer());
      asking.current = false;
    };
    ask();
    document.addEventListener('visibilitychange', ask);
    window.addEventListener('focus', ask);
    return () => {
      document.removeEventListener('visibilitychange', ask);
      window.removeEventListener('focus', ask);
    };
  }, []);

  return changed;
}
