/**
 * @typedef {{ start: number, end?: number | null }} Timed
 * @typedef {{ start: number, end: number }} Span
 * @typedef {{ text?: string | null, start: number, end?: number | null }} Word
 */

function endOf(item) {
  return item.end != null && item.end > item.start ? item.end : null;
}

function firstAbove(sorted, value) {
  let lo = 0;
  let hi = sorted.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (sorted[mid] > value) hi = mid;
    else lo = mid + 1;
  }
  return lo;
}

/**
 * @param {Timed[]} segments
 * @param {number | null | undefined} duration
 * @returns {Span[]}
 */
export function segmentSpans(segments, duration) {
  const starts = segments.map((s) => s.start).sort((a, b) => a - b);
  const last = duration > 0 ? duration : Infinity;
  return segments.map((s) => {
    const end = endOf(s);
    if (end != null) return { start: s.start, end };
    const next = firstAbove(starts, s.start);
    return { start: s.start, end: next < starts.length ? starts[next] : Math.max(last, s.start) };
  });
}

const INDEX = new WeakMap();

function startOrder(spans) {
  let index = INDEX.get(spans);
  if (!index) {
    const order = spans.map((_, i) => i).sort((a, b) => spans[a].start - spans[b].start || a - b);
    const starts = order.map((i) => spans[i].start);
    const latestEnd = [];
    let latest = -Infinity;
    for (const i of order) {
      latest = Math.max(latest, spans[i].end);
      latestEnd.push(latest);
    }
    index = { order, starts, latestEnd };
    INDEX.set(spans, index);
  }
  return index;
}

/**
 * @param {Span[]} spans
 * @param {number} t
 * @returns {number[]}
 */
export function segmentsAt(spans, t) {
  const { order, starts, latestEnd } = startOrder(spans);
  const active = [];
  for (let k = firstAbove(starts, t) - 1; k >= 0 && latestEnd[k] > t; k -= 1) {
    if (spans[order[k]].end > t) active.push(order[k]);
  }
  return active.reverse();
}

/**
 * @param {Span[]} spans
 * @param {number} t
 */
export function lastStarted(spans, t) {
  const { order, starts } = startOrder(spans);
  const k = firstAbove(starts, t) - 1;
  return k >= 0 ? order[k] : -1;
}

/**
 * @param {Word[] | null | undefined} words
 * @param {number} t
 * @param {number} segmentEnd
 */
export function wordAt(words, t, segmentEnd) {
  if (!words?.length) return -1;
  let lo = 0;
  let hi = words.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (words[mid].start > t) hi = mid;
    else lo = mid + 1;
  }
  const i = lo - 1;
  if (i < 0) return -1;
  const end = endOf(words[i]) ?? (i + 1 < words.length ? words[i + 1].start : segmentEnd);
  return t < end ? i : -1;
}

/** 對齊器算成字的字元：字母（含假名與漢字）、數字與 '（backend/app/core/word_timings.py 的 aligner_words）。 */
const WORD_CHAR = /^[\p{L}\p{N}']$/u;
const SPACE = /^\s$/u;

/**
 * 對齊器斷字時丟掉標點與符號（「ABC-DEF」是一個字「ABCDEF」），所以一個字可以跨過中間的符號，但不能跨過空白
 *
 * @param {string | null | undefined} text
 * @param {Word[] | null | undefined} words
 * @returns {{ text: string, word: number | null }[] | null}
 */
export function wordPieces(text, words) {
  if (!text || !words?.length) return null;
  const chars = Array.from(text);
  const pieces = [];
  let pos = 0;
  const gap = (until) => {
    if (until > pos) pieces.push({ text: chars.slice(pos, until).join(''), word: null });
  };

  for (let w = 0; w < words.length; w += 1) {
    const wanted = Array.from(words[w].text ?? '');
    if (!wanted.length) return null;
    let from = -1;
    let at = pos;
    for (const char of wanted) {
      while (at < chars.length && chars[at] !== char) {
        if (WORD_CHAR.test(chars[at]) || (from >= 0 && SPACE.test(chars[at]))) return null;
        at += 1;
      }
      if (at === chars.length) return null;
      if (from < 0) from = at;
      at += 1;
    }
    gap(from);
    pieces.push({ text: chars.slice(from, at).join(''), word: w });
    pos = at;
  }

  if (chars.slice(pos).some((char) => WORD_CHAR.test(char))) return null;
  gap(chars.length);
  return pieces;
}
