import { DEFAULT_LANGUAGE, isMenuLanguage } from '../constants/languages.js';
import { DEFAULT_SPEAKER_COUNT, isSpeakerCount } from './speakerCount.js';

const SELECTION_KEY = 'ai_translate_last_selection';
const SPEAKER_COUNT_KEY = 'ai_translate_last_speaker_count';
const LANGUAGE_KEY = 'ai_translate_last_language';
const DEVICE_KEY = 'ai_translate_last_device';
const NOTHING_CHOSEN = { provider: null, model: null };

const nameOrNull = (value) => (typeof value === 'string' && value ? value : null);

function readSaved(key) {
  try {
    return JSON.parse(globalThis.localStorage?.getItem(key) ?? 'null') ?? undefined;
  } catch {
    return undefined;
  }
}

function writeSaved(key, value) {
  try {
    // eslint-disable-next-line no-restricted-syntax -- 只存供應商與模型的名稱（例如 local、moss-align）、說話者人數、語言代碼與裝置的識別（例如 cpu），不是金鑰
    globalThis.localStorage?.setItem(key, JSON.stringify(value));
  } catch {
    /* 容量滿了或被擋下：不影響這次轉錄 */
  }
}

export function loadLastSelection() {
  const saved = readSaved(SELECTION_KEY);
  if (saved === undefined) return NOTHING_CHOSEN;
  return { provider: nameOrNull(saved?.provider), model: nameOrNull(saved?.model) };
}

/** @param {{ provider: string | null, model: string | null }} selection */
export function saveLastSelection(selection) {
  writeSaved(SELECTION_KEY, { provider: selection.provider, model: selection.model });
}

export function loadLastSpeakerCount() {
  const saved = readSaved(SPEAKER_COUNT_KEY);
  return isSpeakerCount(saved) ? saved : DEFAULT_SPEAKER_COUNT;
}

/** @param {'auto' | number} speakerCount */
export function saveLastSpeakerCount(speakerCount) {
  writeSaved(SPEAKER_COUNT_KEY, speakerCount);
}

export function loadLastLanguage() {
  const saved = readSaved(LANGUAGE_KEY);
  return isMenuLanguage(saved) ? saved : DEFAULT_LANGUAGE;
}

/** @param {string} language */
export function saveLastLanguage(language) {
  writeSaved(LANGUAGE_KEY, language);
}

export function loadLastDevice() {
  return nameOrNull(readSaved(DEVICE_KEY));
}

/** @param {string} device */
export function saveLastDevice(device) {
  writeSaved(DEVICE_KEY, device);
}
