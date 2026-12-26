export const AUTO_SPEAKERS = 'auto';
export const MAX_SPEAKERS = 8;

export const DEFAULT_SPEAKER_COUNT = AUTO_SPEAKERS;

export const speakerCountOptions = [
  { value: AUTO_SPEAKERS, label: 'Auto' },
  ...Array.from({ length: MAX_SPEAKERS }, (_, i) => ({ value: i + 1, label: String(i + 1) })),
];

/** 每列 32px（antd 的 optionHeight）。預設的 256px 放不下 9 列，選了 3 再打開時 1 會被捲到看不到的地方。 */
export const SPEAKER_MENU_HEIGHT = speakerCountOptions.length * 32;

/** @param {unknown} value */
export const isSpeakerCount = (value) =>
  value === AUTO_SPEAKERS || (Number.isInteger(value) && Number(value) >= 1 && Number(value) <= MAX_SPEAKERS);

/** @param {'auto' | number} value */
export const formatSpeakerCount = (value) => `Speakers: ${value === AUTO_SPEAKERS ? 'Auto' : value}`;

/**
 * 和後端算結果頁的人數同一個算法（backend/app/services/output_format.py 的 speakers_in_output）。
 *
 * @param {{ text?: string | null, speaker?: string | null, deleted?: boolean }[]} segments
 */
export function speakersInVersion(segments) {
  const shown = segments.filter((segment) => !segment.deleted && (segment.text ?? '').trim());
  if (!shown.length) return 0;
  return Math.max(new Set(shown.map((segment) => segment.speaker).filter(Boolean)).size, 1);
}

/**
 * @param {unknown} selected
 * @param {number | null | undefined} actual
 */
export function speakerCountMismatch(selected, actual) {
  if (!Number.isInteger(selected) || Number(selected) < 2) return null;
  if (!Number.isInteger(actual) || Number(actual) < 1) return null;
  if (actual === selected) return null;
  return `選了 ${selected} 人，結果有 ${actual} 位說話者`;
}
