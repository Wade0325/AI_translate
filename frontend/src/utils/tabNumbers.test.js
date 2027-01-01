import { describe, expect, it } from 'vitest';
import { handedOver, stillSending, tabNumbers } from './tabNumbers';

const task = (task_uuid, fields = {}) => ({ task_uuid, file_uid: `file-of-${task_uuid}`, ...fields });
const batch = (is_alive, statuses) => ({
  batch_id: 'batch-1', is_alive,
  files: statuses.map((status_code, i) => ({ task_uuid: `in-batch-${i}`, file_uid: `batch-file-${i}`, status_code })),
});
const answer = (fields = {}) => ({ processing: [], queued: [], failed: [], batches: [], unseen_completed: 0, ...fields });

describe('伺服器的清單算出來的數字（#429 的第三則留言）', () => {
  it('正在轉的、排隊的、還沒處理的失敗、轉好了還沒看過的', () => {
    const tasks = answer({
      processing: [task('a')], queued: [task('b'), task('c'), task('d')], failed: [task('e'), task('f')], unseen_completed: 4,
    });

    expect(tabNumbers([], 0, tasks)).toEqual({ adding: 0, running: 1, queued: 3, failed: 2, unseen: 4 });
  });

  it('批次裡還沒結束的檔案算在轉錄中', () => {
    const tasks = answer({
      processing: [task('a')], batches: [batch(true, ['PROCESSING', 'PROCESSING', 'COMPLETED', 'CANCELLED'])],
    });

    expect(tabNumbers([], 0, tasks)).toMatchObject({ running: 3, queued: 0, failed: 0 });
  });

  it('批次裡失敗的檔案兩邊都有，只算一次失敗', () => {
    const tasks = answer({
      failed: [task('in-batch-1', { batch_id: 'batch-1' })], batches: [batch(true, ['PROCESSING', 'FAILED'])],
    });

    expect(tabNumbers([], 0, tasks)).toMatchObject({ running: 1, failed: 1 });
  });

  it('中斷的批次整批算一個失敗，裡面的檔案不算在轉', () => {
    const tasks = answer({ failed: [task('a')], batches: [batch(false, ['PROCESSING', 'PROCESSING'])] });

    expect(tabNumbers([], 0, tasks)).toMatchObject({ running: 0, failed: 2 });
  });

  it('Docker 模式問不出批次還在不在，當成還在跑', () => {
    expect(tabNumbers([], 0, answer({ batches: [batch(null, ['PROCESSING'])] }))).toMatchObject({ running: 1, failed: 0 });
  });

  it('伺服器還沒回答時都是 0', () => {
    expect(tabNumbers([], 0, null)).toEqual({ adding: 0, running: 0, queued: 0, failed: 0, unseen: 0 });
  });
});

const file = (uid, status, fields = {}) => ({ uid, status, sessionId: null, task_uuid: null, ...fields });
const NONE = new Set();

describe('這個瀏覽器裡的檔案（#422 決定 2）', () => {
  it('加入檔案是還沒開始的，加上沒送到伺服器就失敗的', () => {
    const files = [
      file('a', 'waiting'), file('b', 'waiting'), file('c', 'error', { sessionId: 's1' }),
      file('d', 'error', { sessionId: 's1', task_uuid: 'task-d' }), file('e', 'processing', { sessionId: 's1' }),
      file('f', 'completed', { sessionId: 's1', task_uuid: 'task-f' }), file('g', 'cancelled', { sessionId: 's1', task_uuid: 'task-g' }),
    ];

    expect(tabNumbers(files, 0, answer()).adding).toBe(3);
  });

  it('正在上傳的算在排隊中', () => {
    expect(tabNumbers([], 2, answer({ queued: [task('a')] })).queued).toBe(3);
  });

  it('正在上傳、送出了還沒看到的都還算，伺服器的清單出現它之後就不再算，轉好、清單上又沒有了也不算', () => {
    const uploading = [file('a', 'processing', { sessionId: 's1' })];
    const sent = [file('a', 'processing', { sessionId: 's1', task_uuid: 'task-a' })];
    let known = handedOver(NONE, uploading, answer());
    expect(stillSending(uploading, known)).toBe(1);
    known = handedOver(known, sent, answer());
    expect(stillSending(sent, known)).toBe(1);

    known = handedOver(known, sent, answer({ queued: [task('task-a')] }));
    expect(stillSending(sent, known)).toBe(0);

    known = handedOver(known, sent, answer({ unseen_completed: 1 }));
    expect(stillSending(sent, known)).toBe(0);
  });

  it('同一個檔案重新轉錄，是另一次：舊的失敗還在清單上，新的照樣算', () => {
    const first = [file('a', 'processing', { sessionId: 's1', task_uuid: 'task-1' })];
    const again = [file('a', 'processing', { sessionId: 's2' })];
    const failed = answer({ failed: [task('task-1', { file_uid: 'a' })] });
    let known = handedOver(NONE, first, failed);
    expect(stillSending(first, known)).toBe(0);

    known = handedOver(known, again, failed);

    expect(stillSending(again, known)).toBe(1);
  });

  it('批次的檔案等批次出現在清單上；同一個檔案上一批的失敗不算出現', () => {
    const files = [file('batch-file-0', 'processing', { sessionId: 's2' }), file('batch-file-1', 'batch_pending', { sessionId: 's2' })];
    const before = handedOver(NONE, files, answer({ batches: [batch(true, ['FAILED', 'COMPLETED'])] }));
    expect(stillSending(files, before)).toBe(2);

    const after = handedOver(before, files, answer({ batches: [batch(true, ['PROCESSING', 'PROCESSING'])] }));

    expect(stillSending(files, after)).toBe(0);
  });

  it('切點預覽把檔案暫時標成處理中，不算：沒有送出過的，和上傳被拒之後再預覽的', () => {
    const refused = [file('a', 'error', { sessionId: 's1' }), file('b', 'waiting')];
    const previewing = [file('a', 'processing', { sessionId: 's1' }), file('b', 'processing')];
    const known = handedOver(NONE, refused, answer());

    expect(stillSending(previewing, handedOver(known, previewing, answer()))).toBe(0);
  });

  it('沒有新的就還是同一份，不會一直重畫', () => {
    const files = [file('a', 'processing', { sessionId: 's1' })];

    expect(handedOver(NONE, files, answer())).toBe(NONE);
    expect(handedOver(NONE, files, null)).toBe(NONE);
  });
});
