import { describe, expect, it } from 'vitest';
import { deletionNote } from './deletion.js';

const NOTHING = { retained_audio: 0, transcripts: 0, corrected_segments: 0, minutes: false, minutes_items: 0 };

describe('deletionNote：刪掉之前寫出會刪掉什麼（#446）', () => {
  it('一場會議', () => {
    const deletion = { ...NOTHING, retained_audio: 1, transcripts: 1, corrected_segments: 12, minutes: true };

    expect(deletionNote(deletion)).toBe('會刪掉 1 個錄音、1 份逐字稿、12 句校正、會議紀錄，無法復原。');
  });

  it('沒有的不寫', () => {
    expect(deletionNote({ ...NOTHING, transcripts: 2 })).toBe('會刪掉 2 份逐字稿，無法復原。');
  });

  it('會議還有別的檔案時，寫出會議紀錄裡只根據它的有幾項', () => {
    const deletion = { ...NOTHING, retained_audio: 1, transcripts: 1, minutes_items: 3 };

    expect(deletionNote(deletion)).toBe('會刪掉 1 個錄音、1 份逐字稿、會議紀錄裡只根據它的 3 項，無法復原。');
  });

  it('沒有轉錄好、也沒有留錄音的', () => {
    expect(deletionNote(NOTHING)).toBe('無法復原。');
  });
});
