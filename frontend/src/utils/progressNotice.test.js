import { describe, expect, it } from 'vitest';
import { applyFileResult } from './fileResult.js';

// 本機用 CPU、每段開始前可用的記憶體不夠時（#409）：伺服器在那一段的每一則處理中廣播都帶著提示（progress_notice），
// 檔案卡寫在卡片下方，不會被下一則進度蓋掉
const NOTICE = '其他程式佔用了很多記憶體，轉錄可能很慢，關掉一些程式會快一點';
const running = { uid: 'f1', name: 'meeting.wav', status: 'processing', statusText: '本機模型：準備音訊...', task_uuid: 'task-1' };
const processing = (fields) => ({ status_code: 'PROCESSING', task_uuid: 'task-1', ...fields });

describe('處理中的提示（progress_notice）', () => {
  it('廣播帶著提示時，檔案卡記下它；狀態文字照樣是最新一則進度', () => {
    const card = applyFileResult(running, processing({
      status_text: '本機模型：MOSS 轉錄中 2/5 分鐘...', progress_notice: NOTICE,
    }));
    expect(card).toMatchObject({ statusText: '本機模型：MOSS 轉錄中 2/5 分鐘...', progressNotice: NOTICE });
  });

  it('伺服器說沒有了（下一段記憶體夠了，廣播帶 null）：拿掉', () => {
    const noticed = applyFileResult(running, processing({ status_text: '本機模型：強制對齊中 10/20...', progress_notice: NOTICE }));
    expect(applyFileResult(noticed, processing({ status_text: '音檔較長（9.0 分鐘），分段轉錄...', progress_notice: null })))
      .not.toHaveProperty('progressNotice');
  });

  it('訊息沒帶這個欄位（連線中斷後接回的第一則）：留著，不必等下一則進度', () => {
    const noticed = applyFileResult(running, processing({ status_text: '本機模型：MOSS 轉錄中 2/5 分鐘...', progress_notice: NOTICE }));
    expect(applyFileResult(noticed, processing({ status_text: '重新連上了，任務還在處理中...' })))
      .toMatchObject({ statusText: '重新連上了，任務還在處理中...', progressNotice: NOTICE });
  });

  it.each([
    ['完成', { status_code: 'COMPLETED', status_text: '任務完成', result: { transcripts: {} } }],
    ['失敗', { status_code: 'FAILED', status_text: '任務失敗: 記憶體不夠', error_code: 'LOCAL_NOT_ENOUGH_MEMORY' }],
    ['已取消', { status_code: 'CANCELLED', status_text: '任務已取消' }],
  ])('任務%s時拿掉：不留在結束的檔案卡上', (_, ended) => {
    const noticed = applyFileResult(running, processing({ status_text: '本機模型：MOSS 轉錄中 1/5 分鐘...', progress_notice: NOTICE }));
    expect(applyFileResult(noticed, { task_uuid: 'task-1', ...ended })).not.toHaveProperty('progressNotice');
  });
});
