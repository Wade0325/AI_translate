import { lastStarted } from './playhead';

/**
 * @typedef {'verified' | 'flagged'} ReviewState
 * @typedef {{ seg_key: string, review_state?: string | null, corrected: boolean, deleted?: boolean,
 *   speaker_confidence?: number | null }} ReviewedSegment
 * @typedef {'all' | 'flagged' | 'unseen' | 'unsure'} ReviewFilter
 */

export const VERIFIED = 'verified';
export const FLAGGED = 'flagged';

/**
 * @param {ReviewedSegment} segment
 * @param {ReviewState} pressed
 * @returns {{ reviewState: ReviewState | null, advance: boolean }}
 */
export function reviewToggle(segment, pressed) {
  if (segment.review_state === pressed) return { reviewState: null, advance: false };
  return { reviewState: pressed, advance: true };
}

/** @param {ReviewedSegment} segment */
function countsTowardProgress(segment) {
  return segment.review_state === VERIFIED || segment.corrected;
}

/** @param {ReviewedSegment[]} segments */
export function reviewProgress(segments) {
  return { done: segments.filter(countsTowardProgress).length, total: segments.length };
}

/** @param {ReviewedSegment} segment */
export function isUnseen(segment) {
  return !segment.review_state && !segment.corrected;
}

/**
 * 0.999 是 2026-11-24 在 25 場公開的中文會議上量的（AliMeeting 6 場、AISHELL-4 19 場，#353 的 MOSS 輸出，
 * PR #388）：
 * 到 0.999 為止，多標的片段每 8～11 個就有 1 個確定標錯；再往上要多標 14～32 個才多 1 個。日文與其他內容沒有量。
 */
export const SPEAKER_UNSURE_BELOW = 0.999;

/** @param {ReviewedSegment} segment */
export function isSpeakerUnsure(segment) {
  const confidence = segment.speaker_confidence;
  return typeof confidence === 'number' && confidence < SPEAKER_UNSURE_BELOW;
}

/** @param {ReviewedSegment} segment */
export function needsSpeakerCheck(segment) {
  return isSpeakerUnsure(segment) && isUnseen(segment);
}

/** @param {ReviewedSegment[]} segments */
export function hasSpeakerConfidence(segments) {
  return segments.some((s) => typeof s.speaker_confidence === 'number');
}

/**
 * @param {ReviewedSegment} segment
 * @param {ReviewFilter} filter
 */
export function matchesFilter(segment, filter) {
  if (filter === 'flagged') return segment.review_state === FLAGGED;
  if (filter === 'unseen') return isUnseen(segment);
  if (filter === 'unsure') return needsSpeakerCheck(segment);
  return true;
}

/**
 * @param {ReviewedSegment[]} segments
 * @returns {Record<ReviewFilter, number>}
 */
export function filterCounts(segments) {
  return {
    all: segments.length,
    flagged: segments.filter((s) => matchesFilter(s, 'flagged')).length,
    unseen: segments.filter(isUnseen).length,
    unsure: segments.filter(needsSpeakerCheck).length,
  };
}

/**
 * @param {ReviewedSegment[]} segments
 * @param {ReviewFilter} filter
 * @param {Set<string>} kept
 * @returns {number[]}
 */
export function visibleIndexes(segments, filter, kept) {
  const visible = [];
  segments.forEach((segment, i) => {
    if (matchesFilter(segment, filter) || kept.has(segment.seg_key)) visible.push(i);
  });
  return visible;
}

/** @param {ReviewedSegment[]} segments */
export function keysWithoutReviewState(segments) {
  return segments.filter((s) => !s.review_state).map((s) => s.seg_key);
}

/**
 * @param {{ changed: number }} result
 * @param {number} marked
 * @returns {{ type: 'success' | 'warning', content: string }}
 */
export function bulkUndoMessage({ changed }, marked) {
  if (changed >= marked) return { type: 'success', content: '已復原' };
  if (!changed) return { type: 'warning', content: '這些片段在這之間都改了確認狀態，沒有動' };
  return { type: 'warning', content: `已復原；有 ${marked - changed} 個片段在這之間改了確認狀態，沒有動` };
}

/**
 * @param {number[]} visible
 * @param {number} current
 * @param {1 | -1} direction
 */
export function stepVisible(visible, current, direction) {
  if (!visible.length) return -1;
  if (direction > 0) return visible.find((i) => i > current) ?? (visible.includes(current) ? current : visible.at(-1));
  const before = visible.filter((i) => i < current);
  return before.length ? before[before.length - 1] : (visible.includes(current) ? current : visible[0]);
}

/**
 * @param {number[]} visible
 * @param {number} current
 */
export function nearestVisible(visible, current) {
  if (!visible.length) return -1;
  return visible.find((i) => i >= current) ?? visible.at(-1);
}

/**
 * @param {import('./playhead').Span[]} spans
 * @param {number} time
 * @param {number} current
 * @param {(index: number) => boolean} isVisible
 */
export function cursorAfterSeek(spans, time, current, isVisible) {
  const span = spans[current];
  if (span && span.start <= time && time < span.end) return current;
  const playing = lastStarted(spans, time);
  return playing >= 0 && isVisible(playing) ? playing : current;
}
