import { lastStarted, segmentSpans, segmentsAt } from './playhead.js';

/**
 * 校正頁停在哪裡（#425）：離開時記下來，之後再開時原樣給回去；也可以寫在網址裡（utils/correction.js 的 correctionPath）。
 *
 * @typedef {{ segKey: string, seconds?: number, following?: boolean }} CorrectionPosition
 *   segKey 是目前這個片段（有框、快捷鍵作用的那個）；seconds 是播放到第幾秒，沒有給時從那個片段的開頭；following 是
 *   離開時正跟著播放，看的是正在唸的片段，不是目前這個片段。光看前兩項分不出來：邊聽邊看時框可能還留在很前面
 */

/**
 * 位置寫在網址裡的樣子，接在校正頁的網址後面：?segment=<片段鍵>&t=<秒數>；離開時正跟著播放的多一個 follow=1。
 *
 * @param {CorrectionPosition} position
 */
export function positionQuery({ segKey, seconds, following }) {
  const query = new URLSearchParams({ segment: segKey });
  if (seconds !== undefined) query.set('t', String(seconds));
  if (following) query.set('follow', '1');
  return `?${query}`;
}

/**
 * 讀網址裡的位置；沒有寫片段時是 null。片段在不在這個任務裡、秒數能不能用，由 startingPoint 看。
 *
 * @param {URLSearchParams} query
 * @returns {CorrectionPosition | null}
 */
export function positionFromQuery(query) {
  const segKey = query.get('segment');
  if (!segKey) return null;
  const t = query.get('t')?.trim();
  return { segKey, seconds: t ? Number(t) : undefined, following: query.get('follow') === '1' };
}

/**
 * 給的秒數能不能用：是數字、不是負的，也不比音檔長。網址誰都能改，而播放位置設成 NaN 時瀏覽器會丟例外。
 *
 * 瀏覽器讀到的長度和伺服器記的可能差一點，播到最後才離開的也要回得去，所以多讓一秒，超過的瀏覽器會停在結尾。伺服器沒有記
 * 長度時不比。
 *
 * @param {number | undefined} seconds
 * @param {number | null | undefined} duration
 */
function usable(seconds, duration) {
  return Number.isFinite(seconds) && seconds >= 0 && (!duration || seconds <= duration + 1);
}

/**
 * 校正頁打開時從哪裡開始：目前這個片段（segKey）、播放位置（seconds）、列表要先捲到的片段在 segments 裡的位置（shown，
 * 不必捲時是 null），以及要不要跟著播放（following）。沒有給位置，或這個任務沒有給的片段時，從第一個片段、音檔的開頭
 * 開始。
 *
 * 離開時正跟著播放的，停在正在唸的片段；其他的停在給的片段，它正在唸（或剛唸完、下一個還沒開口）才接著跟播放。
 *
 * @param {import('./segmentCorrections').Segment[]} segments
 * @param {CorrectionPosition | null | undefined} startAt
 * @param {number | null | undefined} duration 音檔長度（秒）
 */
export function startingPoint(segments, startAt, duration) {
  const given = segments.findIndex((s) => s.seg_key === startAt?.segKey);
  if (given < 0) return { segKey: segments[0]?.seg_key ?? null, seconds: 0, shown: null, following: true };
  const seconds = usable(startAt.seconds, duration) ? startAt.seconds : segments[given].start;
  const spans = segmentSpans(segments, duration);
  const spoken = lastStarted(spans, seconds);
  if (startAt.following) return { segKey: startAt.segKey, seconds, shown: spoken < 0 ? given : spoken, following: true };
  const speaking = given === spoken || segmentsAt(spans, seconds).includes(given);
  return { segKey: startAt.segKey, seconds, shown: given, following: speaking };
}
