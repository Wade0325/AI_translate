import { lastStarted, segmentSpans, segmentsAt } from './playhead.js';

/**
 * 校正頁停在哪裡（#425）：離開時記下來，之後再開時原樣給回去；也可以寫在網址裡（utils/correction.js 的 correctionPath）。
 *
 * @typedef {'now' | 'next'} Follow 離開時正跟著播放。now 是列表停在正在唸的片段；next 是停在目前這個片段，唸到下一個片段才
 *   跟過去：正在改字、剛改完，或正在唸的片段被篩選掉時是這樣
 * @typedef {{ segKey: string, seconds?: number, follow?: Follow }} CorrectionPosition
 *   segKey 是目前這個片段（有框、快捷鍵作用的那個）；seconds 是播放到第幾秒，沒有給時從那個片段的開頭；follow 沒有寫就是
 *   沒有跟著播放，列表停在目前這個片段。光看前兩項分不出來：邊聽邊看時，目前這個片段可能還留在很前面
 */

/**
 * 位置寫在網址裡的樣子，接在校正頁的網址後面：?segment=<片段鍵>&t=<秒數>；離開時正跟著播放的多一個 follow=<now 或 next>。
 *
 * @param {CorrectionPosition} position
 */
export function positionQuery({ segKey, seconds, follow }) {
  const query = new URLSearchParams({ segment: segKey });
  if (seconds !== undefined) query.set('t', String(seconds));
  if (follow) query.set('follow', follow);
  return `?${query}`;
}

/**
 * 讀網址裡的位置；沒有寫片段時是 null。follow 寫了別的字時當成沒有寫；片段在不在這個任務裡、秒數能不能用，由
 * startingPoint 看。
 *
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
 * 不必捲時是 null），以及怎麼跟著播放（follow）。沒有給位置，或這個任務沒有給的片段時，從第一個片段、音檔的開頭開始，
 * 跟著播放。
 *
 * 沒有說要跟著播放時，給的片段正在唸（或剛唸完、下一個還沒開口）就接著跟。
 *
 * @param {import('./segmentCorrections').Segment[]} segments
 * @param {CorrectionPosition | null | undefined} startAt
 * @param {number | null | undefined} duration 音檔長度（秒）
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
