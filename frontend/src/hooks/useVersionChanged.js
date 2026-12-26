import { useEffect, useRef, useState } from 'react';
import { servesAnotherVersion } from '../utils/pageVersion';

const loadedFiles = () => [
  ...[...document.scripts].map((script) => script.src),
  ...[...document.querySelectorAll('link')].map((link) => link.href),
];

/** 按上一頁、還原上次的分頁時，瀏覽器直接用它存著的舊頁面，不問伺服器 */
export function useVersionChanged() {
  const [changed, setChanged] = useState(false);
  const asking = useRef(false);

  useEffect(() => {
    const ask = async () => {
      if (document.hidden || asking.current) return;
      asking.current = true;
      setChanged(await servesAnotherVersion(loadedFiles()));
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
