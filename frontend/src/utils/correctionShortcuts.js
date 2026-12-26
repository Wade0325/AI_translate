import { REWIND_SECONDS, isTypingTarget } from './segmentCorrections';

/**
 * @typedef {'toggle-playback' | 'previous' | 'next' | 'rewind' | 'forward' | 'edit' | 'verify' | 'flag' | 'replay'}
 *   ShortcutAction
 * @typedef {'text' | 'popup' | 'slider' | 'pressable' | null} KeyOwner
 * @typedef {{ key: string, code?: string, ctrlKey: boolean, altKey: boolean, metaKey: boolean, repeat: boolean }}
 *   ShortcutEvent
 */

/** @type {Record<string, ShortcutAction>} */
const KEY_ACTIONS = {
  ' ': 'toggle-playback',
  ArrowUp: 'previous',
  ArrowDown: 'next',
  ArrowLeft: 'rewind',
  ArrowRight: 'forward',
  Enter: 'edit',
  v: 'verify',
  f: 'flag',
  r: 'replay',
};

const REPEATABLE = new Set(['previous', 'next', 'rewind', 'forward']);

const ARROWS = new Set(['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight']);

/**
 * 鍵盤配置打不出英文字母時（例如俄文），照鍵的位置（KeyV → v）；打得出英文字母的配置（例如 Dvorak）照打出來的字認。
 *
 * @param {ShortcutEvent} event
 */
function letterOf(event) {
  if (/^[a-z]$/i.test(event.key)) return event.key.toLowerCase();
  if (event.key.length === 1) return /^Key([A-Z])$/.exec(event.code ?? '')?.[1].toLowerCase() ?? event.key;
  return event.key;
}

/**
 * @param {ShortcutEvent} event
 * @param {KeyOwner} owner
 * @returns {ShortcutAction | null}
 */
export function shortcutAction(event, owner) {
  if (owner === 'text' || owner === 'popup') return null;
  if (event.ctrlKey || event.altKey || event.metaKey) return null;
  const key = letterOf(event);
  const action = KEY_ACTIONS[key];
  if (!action) return null;
  if (event.repeat && !REPEATABLE.has(action)) return null;
  if (owner === 'pressable' && (key === ' ' || key === 'Enter')) return null;
  if (owner === 'slider' && ARROWS.has(key)) return null;
  return action;
}

const POPUP = '[role="dialog"], [role="alertdialog"], [role="menu"], [role="listbox"], .ant-popover, [role="search"]';
const SLIDER = '[role="slider"]';
const PRESSABLE = 'button, a[href], summary, [role="button"], [role="link"], [role="menuitem"], [role="tab"], '
  + '[role="checkbox"], [role="radio"], [role="switch"], [role="option"]';

/**
 * @param {EventTarget | null} target
 * @returns {KeyOwner}
 */
export function keyOwner(target) {
  const element = /** @type {Element | null} */ (target);
  if (isTypingTarget(/** @type {HTMLElement | null} */ (element))) return 'text';
  if (typeof element?.closest !== 'function') return null;
  if (element.closest(POPUP)) return 'popup';
  if (element.closest(SLIDER)) return 'slider';
  if (element.closest(PRESSABLE)) return 'pressable';
  return null;
}

/** @type {{ title: string, items: { keys: string[], label: string, actions?: ShortcutAction[] }[] }[]} */
export const SHORTCUT_GROUPS = [
  {
    title: '不在打字時',
    items: [
      { keys: ['空白鍵'], label: '播放或暫停', actions: ['toggle-playback'] },
      { keys: ['↑', '↓'], label: '換到上一個、下一個片段', actions: ['previous', 'next'] },
      { keys: ['←', '→'], label: `倒退、前進 ${REWIND_SECONDS} 秒`, actions: ['rewind', 'forward'] },
      { keys: ['Enter'], label: '開始改目前這個片段的文字', actions: ['edit'] },
      { keys: ['V'], label: '標成已確認，換到下一個片段；再按一次是取消', actions: ['verify'] },
      { keys: ['F'], label: '標成待查，換到下一個片段；再按一次是取消', actions: ['flag'] },
      { keys: ['R'], label: '從頭重播目前這個片段', actions: ['replay'] },
    ],
  },
  {
    title: '打字時',
    items: [
      { keys: ['Enter'], label: '存檔' },
      { keys: ['Esc'], label: '放棄' },
      { keys: ['Tab'], label: '播放或暫停' },
      { keys: ['Shift+Tab'], label: `倒退 ${REWIND_SECONDS} 秒` },
    ],
  },
];
