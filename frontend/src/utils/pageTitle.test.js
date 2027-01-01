import { describe, expect, it } from 'vitest';
import { pageTitle } from './pageTitle';

const ORIGINAL = '原本的標題';
const numbers = (fields) => ({ adding: 0, running: 0, queued: 0, failed: 0, unseen: 0, ...fields });

describe('瀏覽器分頁的標題（#422 決定 58）', () => {
  it.each([
    ['同時轉好幾個', { running: 4, queued: 16 }, '轉錄中 4・還有 16 個 - Mimiji'],
    ['沒有排隊的', { running: 1 }, '轉錄中 1 - Mimiji'],
    ['只有排隊的', { queued: 3 }, '還有 3 個 - Mimiji'],
    ['還沒都結束時，不寫轉好的和失敗的', { running: 1, queued: 2, failed: 2, unseen: 5 }, '轉錄中 1・還有 2 個 - Mimiji'],
    ['都結束了，有轉好了還沒看過的', { unseen: 5 }, '轉好了 - Mimiji'],
    ['都結束了，有還沒處理的失敗', { failed: 2 }, '失敗 2 - Mimiji'],
    ['兩種都有', { failed: 2, unseen: 5 }, '轉好了・失敗 2 - Mimiji'],
    ['沒有要說的', {}, ORIGINAL],
    ['選了檔案還沒開始', { adding: 2 }, ORIGINAL],
  ])('%s', (_, fields, title) => {
    expect(pageTitle(numbers(fields), false, ORIGINAL)).toBe(title);
  });

  it('連不上時只寫連不上，不管數字是多少', () => {
    expect(pageTitle(numbers({ running: 1, queued: 3 }), true, ORIGINAL)).toBe('連不上 Mimiji');
  });
});
