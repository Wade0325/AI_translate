export const AUTO_DETECT = { value: 'auto', label: 'Auto Detect' };

export const DEFAULT_LANGUAGE = AUTO_DETECT.value;

export const OFFICIAL_LANGUAGES = [
  { value: 'ja', label: 'Japanese' },
  { value: 'zh-TW', label: 'Chinese (Traditional)' },
];

export const UNVERIFIED_LANGUAGES = [
  { value: 'en', label: 'English' },
  { value: 'ko', label: 'Korean' },
  { value: 'fr', label: 'French' },
  { value: 'de', label: 'German' },
  { value: 'es', label: 'Spanish' },
  { value: 'pt', label: 'Portuguese' },
  { value: 'it', label: 'Italian' },
  { value: 'nl', label: 'Dutch' },
  { value: 'ru', label: 'Russian' },
  { value: 'ar', label: 'Arabic' },
  { value: 'hi', label: 'Hindi' },
  { value: 'th', label: 'Thai' },
  { value: 'vi', label: 'Vietnamese' },
  { value: 'id', label: 'Indonesian' },
];

export const UNVERIFIED_MARK = '未驗證';

export const languages = [
  AUTO_DETECT,
  { label: '官方支援', options: OFFICIAL_LANGUAGES },
  { label: UNVERIFIED_MARK, options: UNVERIFIED_LANGUAGES },
];

const MENU_OPTIONS = [AUTO_DETECT, ...OFFICIAL_LANGUAGES, ...UNVERIFIED_LANGUAGES];

/** @param {unknown} value */
export function isMenuLanguage(value) {
  return MENU_OPTIONS.some((option) => option.value === value);
}

/** @param {string} value */
export function isUnverifiedLanguage(value) {
  return UNVERIFIED_LANGUAGES.some((option) => option.value === value);
}

/** @param {string} value */
export function formatLang(value) {
  const option = MENU_OPTIONS.find((o) => o.value === value);
  if (!option) return value;
  return isUnverifiedLanguage(value) ? `${option.label}（${UNVERIFIED_MARK}）` : option.label;
}
