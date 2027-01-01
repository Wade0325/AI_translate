import { describe, expect, it } from 'vitest';
import { applyFileResult } from './fileResult.js';

const running = { uid: 'f1', name: 'meeting.wav', status: 'processing', statusText: '準備音檔中', task_uuid: 'task-1' };
const shown = (status_text, progress_seconds, progress_total_seconds) => applyFileResult(running, {
  status_code: 'PROCESSING', task_uuid: 'task-1', status_text, progress_seconds, progress_total_seconds,
}).statusText;

describe('整個檔案的百分比（progress_seconds、progress_total_seconds）', () => {
  it.each([
    ['轉錄中', 2235, '轉錄中 62%'],
    ['轉錄中 3/20 分鐘', 2235, '轉錄中 62%'],
    ['轉錄中 0/20 分鐘', 2267.9, '轉錄中 62%'],
    ['轉錄中', 0, '轉錄中 0%'],
    ['轉錄中 19/20 分鐘', 3599.9, '轉錄中 99%'],
    ['轉錄中 19/20 分鐘', 3600, '轉錄中 100%'],
  ])('正在轉錄、有數字：「%s」轉到 %s 秒，共 3600 秒，寫「%s」', (text, seconds, expected) => {
    expect(shown(text, seconds, 3600)).toBe(expected);
  });

  it.each(['準備音檔中', '強制對齊中 3/40', '從 00:06 接續轉錄', '分段轉錄中'])('別的階段照原本的字：%s', (text) => {
    expect(shown(text, 2235, 3600)).toBe(text);
  });

  it.each([null, undefined])('沒有數字（%s）：照原本的字', (none) => {
    expect(shown('轉錄中', none, none)).toBe('轉錄中');
    expect(shown('轉錄中 3/20 分鐘', none, none)).toBe('轉錄中 3/20 分鐘');
  });
});
