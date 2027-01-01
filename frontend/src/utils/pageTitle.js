/**
 * @param {import('./tabNumbers').TabNumbers} numbers
 * @param {boolean} unreachable
 * @param {string} original
 */
export function pageTitle({ running, queued, failed, unseen }, unreachable, original) {
  if (unreachable) return '連不上 Mimiji';
  const unfinished = [running && `轉錄中 ${running}`, queued && `還有 ${queued} 個`].filter(Boolean);
  const ended = [unseen && '轉好了', failed && `失敗 ${failed}`].filter(Boolean);
  const parts = unfinished.length ? unfinished : ended;
  return parts.length ? `${parts.join('・')} - Mimiji` : original;
}
