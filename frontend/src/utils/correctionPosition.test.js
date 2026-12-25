import { describe, expect, it } from 'vitest';
import { positionFromQuery, startingPoint } from './correctionPosition.js';

/** 一個片段，只留算位置要看的欄位。 */
const segment = (key, start, end) => /** @type {import('./segmentCorrections.js').Segment} */ (
  /** @type {unknown} */ ({ seg_key: key, start, end, text: key })
);

/** 60 秒的錄音：b 和 c 的開頭重疊，d 和 e 同時開口，c 唸完到 d 之前有空檔。 */
const SEGMENTS = [
  segment('a', 2, 5),
  segment('b', 6, 12),
  segment('c', 11, 15),
  segment('d', 30, 34),
  segment('e', 30, 40),
];
const LENGTH = 60;

describe('startingPoint：沒有給位置時和平常一樣', () => {
  const usual = { segKey: 'a', seconds: 0, shown: null, follow: 'now' };

  it('從第一個片段、錄音的開頭開始，列表不捲', () => {
    expect(startingPoint(SEGMENTS, null, LENGTH)).toEqual(usual);
    expect(startingPoint(SEGMENTS, undefined, LENGTH)).toEqual(usual);
  });

  it('這個任務沒有那個片段時也是，給的秒數一起不看', () => {
    expect(startingPoint(SEGMENTS, { segKey: 'z', seconds: 12.5, follow: 'next' }, LENGTH)).toEqual(usual);
  });
});

describe('startingPoint：從給的片段開始', () => {
  it('從給的那一秒開始', () => {
    expect(startingPoint(SEGMENTS, { segKey: 'b', seconds: 7.25 }, LENGTH))
      .toEqual({ segKey: 'b', seconds: 7.25, shown: 1, follow: 'now' });
  });

  it('沒有給秒數時從那個片段的開頭', () => {
    expect(startingPoint(SEGMENTS, { segKey: 'c' }, LENGTH))
      .toEqual({ segKey: 'c', seconds: 11, shown: 2, follow: 'now' });
  });

  it.each([
    ['不是數字', NaN],
    ['無限大', Infinity],
    ['負的', -3],
    ['比錄音長', 999],
  ])('秒數%s時當成沒有給', (_, seconds) => {
    expect(startingPoint(SEGMENTS, { segKey: 'c', seconds }, LENGTH))
      .toEqual({ segKey: 'c', seconds: 11, shown: 2, follow: 'now' });
  });
});

describe('startingPoint：離開時有沒有跟著播放', () => {
  it('跟著播放時停在正在唸的片段；目前這個片段留在原本的地方', () => {
    // 邊聽邊看，沒有再點別的片段：框還在 a，已經唸到 d、e
    expect(startingPoint(SEGMENTS, { segKey: 'a', seconds: 35, follow: 'now' }, LENGTH))
      .toEqual({ segKey: 'a', seconds: 35, shown: 4, follow: 'now' });
  });

  it('正在改字時停在改的片段，唸到下一個片段才跟過去', () => {
    expect(startingPoint(SEGMENTS, { segKey: 'b', seconds: 35, follow: 'next' }, LENGTH))
      .toEqual({ segKey: 'b', seconds: 35, shown: 1, follow: 'next' });
    // 改的就是正在唸的片段：不必等
    expect(startingPoint(SEGMENTS, { segKey: 'b', seconds: 7, follow: 'next' }, LENGTH))
      .toEqual({ segKey: 'b', seconds: 7, shown: 1, follow: 'now' });
  });

  it('沒有跟著播放時停在目前這個片段，不跟著播放：播放停在別的地方', () => {
    // 播放停在 35 秒，用尋找跳到 b、點了它在改；或外面自己給的，沒有說要不要跟（例如從會議來看前後文）
    expect(startingPoint(SEGMENTS, { segKey: 'b', seconds: 35 }, LENGTH))
      .toEqual({ segKey: 'b', seconds: 35, shown: 1, follow: undefined });
  });

  it('還沒唸到第一個片段就離開：停在目前這個片段，照樣跟著播放', () => {
    expect(startingPoint(SEGMENTS, { segKey: 'c', seconds: 0.5, follow: 'now' }, LENGTH))
      .toEqual({ segKey: 'c', seconds: 0.5, shown: 2, follow: 'now' });
  });
});

describe('startingPoint：給的片段正在唸，就接著跟播放', () => {
  it.each([
    ['唸到一半，下一個片段已經開口（重疊）', { segKey: 'b', seconds: 11.5 }, 1],
    ['兩個片段同時開口，給的是前面那個', { segKey: 'd' }, 3],
    ['剛唸完，下一個片段還沒開口', { segKey: 'c', seconds: 20 }, 2],
  ])('%s', (_, startAt, shown) => {
    expect(startingPoint(SEGMENTS, startAt, LENGTH)).toMatchObject({ shown, follow: 'now' });
  });
});

describe('startingPoint：錄音的長度', () => {
  it('播到最後才離開的也回得去：瀏覽器讀到的長度可能比伺服器記的長一點', () => {
    expect(startingPoint(SEGMENTS, { segKey: 'e', seconds: 60.04 }, LENGTH)).toMatchObject({ seconds: 60.04 });
  });

  it('伺服器沒有記長度時，給的秒數照用', () => {
    expect(startingPoint(SEGMENTS, { segKey: 'e', seconds: 75 }, null)).toMatchObject({ seconds: 75, follow: 'now' });
  });
});

describe('網址帶的位置', () => {
  const read = (query) => positionFromQuery(new URLSearchParams(query));

  it('片段、秒數，以及離開時有沒有跟著播放', () => {
    expect(read('?segment=0.0012&t=93.5')).toEqual({ segKey: '0.0012', seconds: 93.5, follow: undefined });
    expect(read('?segment=0.0012&t=93.5&follow=now')).toEqual({ segKey: '0.0012', seconds: 93.5, follow: 'now' });
    expect(read('?segment=0.0012&t=93.5&follow=next')).toEqual({ segKey: '0.0012', seconds: 93.5, follow: 'next' });
  });

  it('follow 寫了別的字時當成沒有寫', () => {
    expect(read('?segment=0.0012&follow=1')).toEqual({ segKey: '0.0012', seconds: undefined, follow: undefined });
  });

  it('沒有寫片段就是沒有給位置', () => {
    expect(read('')).toBeNull();
    expect(read('?segment=')).toBeNull();
    expect(read('?t=93.5')).toBeNull();
  });

  it.each([
    ['沒有寫', '?segment=c'],
    ['空的', '?segment=c&t='],
    ['空白', '?segment=c&t=%20'],
    ['不是數字', '?segment=c&t=NaN'],
    ['夾著別的字', '?segment=c&t=12abc'],
    ['負的', '?segment=c&t=-3'],
    ['比錄音長', '?segment=c&t=999'],
  ])('秒數%s時從那個片段的開頭', (_, query) => {
    expect(startingPoint(SEGMENTS, read(query), LENGTH)).toEqual({ segKey: 'c', seconds: 11, shown: 2, follow: 'now' });
  });
});
