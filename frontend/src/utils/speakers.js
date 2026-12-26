import { textCorrected } from './segmentCorrections';

/**
 * @typedef {import('./segmentCorrections').Segment} Segment
 * @typedef {{ speaker: string, isNew: boolean }} SpeakerChoice
 * @typedef {Record<string, string>} SpeakerNames
 */

export const NO_SPEAKER_LABEL = '未指定';

/** 去掉前後的空白之後算；backend/app/api/transcripts.py 的 SPEAKER_NAME_MAX_LENGTH */
export const SPEAKER_NAME_MAX_LENGTH = 30;

/** @param {string | null | undefined} speaker */
function speakerNumber(speaker) {
  const match = /^S(\d+)$/.exec(speaker ?? '');
  return match ? Number(match[1]) : null;
}

function compareSpeakers(a, b) {
  const [x, y] = [speakerNumber(a), speakerNumber(b)];
  if (x !== null && y !== null) return x - y;
  if (x !== null) return -1;
  if (y !== null) return 1;
  return a.localeCompare(b);
}

/**
 * @param {Segment[]} segments
 * @returns {[string | null, number][]}
 */
export function speakerCounts(segments) {
  const counts = new Map();
  for (const segment of segments) {
    const speaker = segment.speaker || null;
    counts.set(speaker, (counts.get(speaker) ?? 0) + 1);
  }
  return [...counts].sort(([a], [b]) => {
    if (a === null || b === null) return a === null ? 1 : -1;
    return compareSpeakers(a, b);
  });
}

/**
 * @param {string[]} speakers
 * @param {string | null} current
 * @param {string} nextSpeaker
 * @returns {SpeakerChoice[]}
 */
export function speakerChoices(speakers, current, nextSpeaker) {
  return [
    ...speakers.filter((s) => s !== current).map((speaker) => ({ speaker, isNew: false })),
    { speaker: nextSpeaker, isNew: true },
  ];
}

/**
 * @param {string} next
 * @param {Segment[]} segments
 */
export function nextSpeakerAfter(next, segments) {
  const numbers = segments.map((s) => speakerNumber(s.speaker)).filter((n) => n !== null);
  const after = numbers.length ? Math.max(...numbers) + 1 : 0;
  return `S${Math.max(speakerNumber(next) ?? 0, after)}`;
}

/**
 * @param {Segment} segment
 * @param {import('./segmentCorrections').SaveState | undefined} save
 * @returns {string | null}
 */
export function shownSpeaker(segment, save) {
  if (save && save.status !== 'saved' && 'speaker' in save.request) return save.request.speaker ?? null;
  return segment.speaker ?? null;
}

/**
 * @param {Segment} segment
 * @param {boolean} singleSpeaker
 */
export function showsAsCorrected(segment, singleSpeaker) {
  return singleSpeaker ? textCorrected(segment) : segment.corrected;
}

/**
 * @param {number} changed
 * @param {string} toSpeaker
 * @param {SpeakerNames} [names]
 */
export function reassignMessage(changed, toSpeaker, names = {}) {
  return sentence('已把', changed, '個片段換成', speakerText(toSpeaker, names));
}

/** @param {...(string | number)} parts */
export function sentence(...parts) {
  return parts.map(String).reduce((out, part) => {
    if (!out || !part) return out + part;
    return /[A-Za-z0-9]$/.test(out) || /^[A-Za-z0-9]/.test(part) ? `${out} ${part}` : out + part;
  }, '');
}

/**
 * @param {string | null} speaker
 * @param {SpeakerNames} names
 */
export function speakerText(speaker, names) {
  if (!speaker) return NO_SPEAKER_LABEL;
  return names[speaker] || speaker;
}

/**
 * @param {SpeakerChoice} choice
 * @param {SpeakerNames} names
 */
export function choiceLabel(choice, names) {
  if (choice.isNew) return `新的說話者（${choice.speaker}）`;
  const name = names[choice.speaker];
  return name ? `${name}（${choice.speaker}）` : choice.speaker;
}

/**
 * @param {string} draft
 * @returns {string | null}
 */
export function speakerNameProblem(draft) {
  const name = draft.trim();
  if (Array.from(name).length > SPEAKER_NAME_MAX_LENGTH) return `名稱最多 ${SPEAKER_NAME_MAX_LENGTH} 個字`;
  if (/[[\]]/.test(name)) return '名稱不能有方括號（[ 或 ]）';
  const key = name.normalize('NFKC');
  if (/^s[0-9]+$/i.test(key)) return '名稱不能寫成 S 加數字，會和說話者編號分不出來';
  if (/^[0-9]+:[0-9]+(?:[.:][0-9]+)?$/.test(key)) return '名稱不能寫成時間（例如 00:05.00），LRC 會把它當成時間戳';
  return null;
}

/**
 * @param {string} speaker
 * @param {string | null} name
 */
export function renameMessage(speaker, name) {
  return name ? `已把 ${speaker} 叫做「${name}」` : `${speaker} 已改回顯示說話者編號`;
}
