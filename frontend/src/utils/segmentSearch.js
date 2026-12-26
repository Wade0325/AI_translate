import { normalizedText } from './segmentCorrections';

/**
 * @typedef {{ start: number, end: number }} TextRange
 * @typedef {{ index: number, segKey: string, ranges: TextRange[] }} SegmentMatch
 * @typedef {{ seg_key: string, text?: string | null, deleted?: boolean }} SearchableSegment
 * @typedef {'next' | 'previous' | 'close'} FindAction
 */

/** 英文字母換成小寫（半形的 A–Z 換成 a–z，全形的 Ａ–Ｚ 換成 ａ–ｚ），其他字不動（字數不變）。 */
function folded(text) {
  return text.replace(/[A-ZＡ-Ｚ]/g, (char) => String.fromCharCode(char.charCodeAt(0) + 0x20));
}

/**
 * @param {string} text
 * @param {string} query
 * @returns {TextRange[]}
 */
export function findOccurrences(text, query) {
  if (!query || !text) return [];
  const haystack = folded(text);
  const needle = folded(query);
  const found = [];
  let at = haystack.indexOf(needle);
  while (at >= 0) {
    found.push({ start: at, end: at + needle.length });
    at = haystack.indexOf(needle, at + needle.length);
  }
  return found;
}

/**
 * @param {string} text
 * @param {string} query
 * @param {string} replacement
 */
export function replaceOccurrences(text, query, replacement) {
  const found = findOccurrences(text, query);
  let result = '';
  let pos = 0;
  for (const { start, end } of found) {
    result += text.slice(pos, start) + replacement;
    pos = end;
  }
  return { text: found.length ? result + text.slice(pos) : text, count: found.length };
}

/**
 * @param {SearchableSegment[]} segments
 * @param {string} query
 * @returns {SegmentMatch[]}
 */
export function searchSegments(segments, query) {
  if (!query) return [];
  const matches = [];
  segments.forEach((segment, index) => {
    if (segment.deleted) return;
    const ranges = findOccurrences(segment.text ?? '', query);
    if (ranges.length) matches.push({ index, segKey: segment.seg_key, ranges });
  });
  return matches;
}

/**
 * @param {SearchableSegment[]} segments
 * @param {string} query
 * @param {string} replacement
 * @returns {{ changedSegments: number, occurrences: number, emptied: number,
 *   changes: { segKey: string, text: string, occurrences: number }[] }}
 */
export function replacementPlan(segments, query, replacement) {
  const changes = [];
  for (const { index, segKey, ranges } of searchSegments(segments, query)) {
    const current = segments[index].text ?? '';
    const text = normalizedText(replaceOccurrences(current, query, replacement).text);
    if (text !== normalizedText(current)) changes.push({ segKey, text, occurrences: ranges.length });
  }
  return {
    changedSegments: changes.length,
    occurrences: changes.reduce((sum, change) => sum + change.occurrences, 0),
    emptied: changes.filter((change) => !change.text).length,
    changes,
  };
}

/**
 * @param {number} current
 * @param {number} total
 * @param {'next' | 'previous'} direction
 */
export function stepMatch(current, total, direction) {
  if (total <= 0) return -1;
  if (current < 0 || current >= total) return direction === 'next' ? 0 : total - 1;
  return direction === 'next' ? (current + 1) % total : (current - 1 + total) % total;
}

/**
 * @param {string} text
 * @param {TextRange[]} ranges
 * @param {number} [offset]
 * @returns {{ text: string, match: boolean }[]}
 */
export function splitByMatches(text, ranges, offset = 0) {
  const parts = [];
  let pos = 0;
  for (const range of ranges) {
    const start = Math.max(range.start - offset, pos);
    const end = Math.min(range.end - offset, text.length);
    if (end <= start) continue;
    if (start > pos) parts.push({ text: text.slice(pos, start), match: false });
    parts.push({ text: text.slice(start, end), match: true });
    pos = end;
  }
  if (pos < text.length) parts.push({ text: text.slice(pos), match: false });
  return parts;
}

/** @param {{ key: string, ctrlKey: boolean, metaKey: boolean, altKey: boolean, shiftKey: boolean }} event */
export function isFindShortcut(event) {
  return (event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === 'f';
}

/**
 * @param {{ key: string, shiftKey: boolean, isComposing: boolean, keyCode: number }} event
 * @returns {FindAction | null}
 */
export function findKeyAction(event) {
  if (event.isComposing || event.keyCode === 229) return null;
  if (event.key === 'Enter') return event.shiftKey ? 'previous' : 'next';
  if (event.key === 'Escape') return 'close';
  return null;
}

/** @param {{ changedSegments: number, occurrences: number, emptied: number }} plan */
export function replaceConfirmText({ changedSegments, occurrences, emptied }) {
  const base = `會改到 ${changedSegments} 個片段，一共 ${occurrences} 處。`;
  return emptied ? `${base}其中 ${emptied} 個片段會變成空的，等於刪掉（可以還原）。` : base;
}
