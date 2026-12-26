import { useEffect, useLayoutEffect, useRef } from 'react';
import { keyOwner, shortcutAction } from '../utils/correctionShortcuts';

/**
 * @param {(action: import('../utils/correctionShortcuts').ShortcutAction) => void} onShortcut
 * @param {boolean} enabled
 */
export function useCorrectionShortcuts(onShortcut, enabled) {
  const latest = useRef(onShortcut);
  useLayoutEffect(() => {
    latest.current = onShortcut;
  });

  useEffect(() => {
    if (!enabled) return undefined;
    const onKeyDown = (event) => {
      if (event.defaultPrevented) return;
      const action = shortcutAction(event, keyOwner(event.target));
      if (!action) return;
      event.preventDefault();
      latest.current(action);
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [enabled]);
}
