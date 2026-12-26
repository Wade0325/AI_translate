import { lastStarted, segmentSpans, segmentsAt } from './playhead.js';

/**
 * @typedef {'now' | 'next'} Follow
 * @typedef {{ segKey: string, seconds?: number, follow?: Follow }} CorrectionPosition
 */

/** @param {CorrectionPosition} position */
export function positionQuery({ segKey, seconds, follow }) {
  const query = new URLSearchParams({ segment: segKey });
  if (seconds !== undefined) query.set('t', String(seconds));
  if (follow) query.set('follow', follow);
  return `?${query}`;
}

/**
 * @param {URLSearchParams} query
 * @returns {CorrectionPosition | null}
 */
export function positionFromQuery(query) {
  const segKey = query.get('segment');
  if (!segKey) return null;
  const t = query.get('t')?.trim();
  const follow = query.get('follow');
  return {
    segKey,
    seconds: t ? Number(t) : undefined,
    follow: follow === 'now' || follow === 'next' ? follow : undefined,
  };
}

/**
 * 播放位置設成 NaN 時瀏覽器會丟例外。
 * 瀏覽器讀到的長度和伺服器記的可能差一點，所以多讓一秒，超過的瀏覽器會停在結尾。
 *
 * @param {number | undefined} seconds
 * @param {number | null | undefined} duration
 */
function usable(seconds, duration) {
  return Number.isFinite(seconds) && seconds >= 0 && (!duration || seconds <= duration + 1);
}

/**
 * @param {import('./segmentCorrections').Segment[]} segments
 * @param {CorrectionPosition | null | undefined} startAt
 * @param {number | null | undefined} duration
 * @returns {{ segKey: string | null, seconds: number, shown: number | null, follow: Follow | undefined }}
 */
export function startingPoint(segments, startAt, duration) {
  const givenIndex = segments.findIndex((s) => s.seg_key === startAt?.segKey);
  if (givenIndex < 0) return { segKey: segments[0]?.seg_key ?? null, seconds: 0, shown: null, follow: 'now' };
  const { segKey, follow } = startAt;
  const seconds = usable(startAt.seconds, duration) ? startAt.seconds : segments[givenIndex].start;
  const spans = segmentSpans(segments, duration);
  const spokenIndex = lastStarted(spans, seconds);
  if (follow === 'now') return { segKey, seconds, shown: spokenIndex < 0 ? givenIndex : spokenIndex, follow };
  const isSpoken = givenIndex === spokenIndex || segmentsAt(spans, seconds).includes(givenIndex);
  return { segKey, seconds, shown: givenIndex, follow: isSpoken ? 'now' : follow };
}
