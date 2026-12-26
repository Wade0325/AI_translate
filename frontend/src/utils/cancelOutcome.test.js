import { describe, expect, it } from 'vitest';
import { PAGES } from '../constants/pages.js';
import { cancelFile } from './cancelOutcome.js';

// 假的後端 API：取消端點回 cancelled；任務紀錄與轉錄結果只回給的那些，其他的像後端一樣丟錯（404）
function fakeApi({ cancelled, records = [], transcripts = {} }) {
  const notFound = () => {
    throw new Error('找不到此任務紀錄');
  };
  return {
    transcription: { cancel: async () => cancelled },
    history: {
      get: async (taskUuid) => records.find((r) => r.task_uuid === taskUuid) ?? notFound(),
      downloadTranscript: async (taskUuid, fmt) => transcripts[taskUuid]?.[fmt] ?? notFound(),
    },
  };
}

// 取消端點沒有取消時的回應：只留測試用得到的欄位
const notCancelled = (reason) => ({ cancelled: false, reason });

// 還在上傳、還沒收到任何狀態訊息的檔案卡
const uploading = { name: 'a.wav', status: 'processing', statusText: '取消中' };

// 停在處理中的檔案卡：這次送出的任務已經廣播過狀態，檔案記下了它的 task_uuid，結果卻沒送到畫面
// （例如 WebSocket 斷了）
const stuck = { ...uploading, task_uuid: 'task-2', model: 'gemini-3.5-flash' };

// 任務紀錄（GET /history/{task_uuid}）：只留用得到的欄位
const recordOf = (status, fields = {}) => ({ task_uuid: 'task-2', status, ...fields });

// 按取消之後，檔案卡變成什麼樣子；card 是回應回來時的檔案卡，沒給就是按取消時的那一張。照舊等後端宣告時是 null
async function afterCancel(file, api, card = file) {
  const { notice, apply } = await cancelFile(file, api);
  return { notice, card: apply ? apply(card) : null };
}

describe('按取消之後', () => {
  it('取消了：說取消了哪個檔案的任務，檔案卡馬上改成已取消，不等後端宣告', async () => {
    expect(await afterCancel(stuck, fakeApi({ cancelled: { cancelled: true } }))).toEqual({
      notice: { type: 'info', content: '已取消任務：a.wav' },
      card: { ...stuck, status: 'cancelled', percent: 100, statusText: '已取消' },
    });
  });

  it('取消了、檔案卡還沒有任務 id（還沒收到過這次送出的狀態訊息）：檔案卡等後端宣告已取消', async () => {
    expect(await afterCancel(uploading, fakeApi({ cancelled: { cancelled: true } }))).toEqual({
      notice: { type: 'info', content: '已取消任務：a.wav' },
      card: null,
    });
  });

  it('回應回來時檔案卡已經重新送出（是另一個任務，或還沒有任務 id）：不動它', async () => {
    const completed = fakeApi({ cancelled: notCancelled('finished'), records: [recordOf('COMPLETED')] });
    for (const api of [fakeApi({ cancelled: { cancelled: true } }), completed]) {
      for (const task_uuid of ['task-3', null]) {
        const resubmitted = { ...stuck, task_uuid, statusText: '轉錄中' };

        expect((await afterCancel(stuck, api, resubmitted)).card).toEqual(resubmitted);
      }
    }
  });

  it('任務已經結束（完成或失敗，或正在收尾）：說來不及取消，不叫使用者再等', async () => {
    expect(await afterCancel(uploading, fakeApi({ cancelled: notCancelled('finished') }))).toEqual({
      notice: { type: 'info', content: '任務已經結束，無法取消。' },
      card: { ...uploading, statusText: '處理中' },
    });
  });

  it('任務還沒提交到佇列（可能還在上傳）：請使用者稍後再按一次', async () => {
    expect(await afterCancel(uploading, fakeApi({ cancelled: notCancelled('not-started') }))).toEqual({
      notice: { type: 'warning', content: '任務尚未提交到佇列（可能還在上傳），請稍後再試。' },
      card: { ...uploading, statusText: '處理中' },
    });
  });

  it('沒有取消、原因又認不得（沒帶、後端多了新的原因，或回應沒有內容）：只說沒有取消，不猜原因', async () => {
    for (const response of [notCancelled(undefined), notCancelled('busy'), null]) {
      expect(await afterCancel(uploading, fakeApi({ cancelled: response }))).toEqual({
        notice: { type: 'warning', content: '任務沒有取消。' },
        card: { ...uploading, statusText: '處理中' },
      });
    }
  });
});

describe('檔案卡停在處理中、任務其實已經結束時按取消：照任務紀錄顯示真正的結果（#186）', () => {
  it('任務已經完成：檔案卡改成完成，取回轉錄結果，檔案卡可以預覽與下載；可能掉尾的起點照樣顯示', async () => {
    const api = fakeApi({
      cancelled: notCancelled('not-started'),
      records: [recordOf('COMPLETED', {
        total_tokens: 1200,
        cost: 0.0034,
        audio_duration_seconds: 61.5,
        model_used: 'gemini-3.5-flash',
        source_language: 'zh-TW',
        tail_loss_from_seconds: 30.2,
      })],
      transcripts: { 'task-2': { lrc: '[00:00.00]你好', srt: '1\n00:00:00,000 --> 00:00:01,000\n你好', vtt: 'WEBVTT', txt: '你好' } },
    });

    expect(await afterCancel(stuck, api)).toEqual({
      notice: { type: 'info', content: '任務已經完成，無法取消：a.wav' },
      card: {
        ...stuck,
        status: 'completed',
        percent: 100,
        statusText: '完成',
        result: { lrc: '[00:00.00]你好', srt: '1\n00:00:00,000 --> 00:00:01,000\n你好', vtt: 'WEBVTT', txt: '你好' },
        tokens_used: 1200,
        cost: 0.0034,
        audioDurationSec: 61.5,
        model: 'gemini-3.5-flash',
        sourceLanguage: 'zh-TW',
        tailLossFrom: 30.2,
      },
    });
  });

  it('任務已經完成、有的輸出格式產生不出內容（後端回 404）：那一種當成空的，和完成時的廣播一樣', async () => {
    const api = fakeApi({
      cancelled: notCancelled('not-started'),
      records: [recordOf('COMPLETED')],
      transcripts: { 'task-2': { lrc: '[00:00.00]你好', srt: '1', txt: '你好' } },
    });

    const { card } = await afterCancel(stuck, api);

    expect(card.result).toEqual({ lrc: '[00:00.00]你好', srt: '1', vtt: '', txt: '你好' });
  });

  it('任務已經完成、轉錄結果卻取不回來：檔案卡照樣改成完成，請使用者到 History 頁面下載', async () => {
    const api = fakeApi({ cancelled: notCancelled('not-started'), records: [recordOf('COMPLETED')] });

    const { card } = await afterCancel(stuck, api);

    expect(card).toMatchObject({
      status: 'completed',
      statusText: `完成，到 ${PAGES.history.name} 下載`,
      result: null,
    });
  });

  it('任務已經失敗：檔案卡改成失敗，照紀錄的錯誤碼與細節顯示原因，不叫使用者稍後再試', async () => {
    const api = fakeApi({
      cancelled: notCancelled('not-started'),
      records: [recordOf('FAILED', { error_code: 'LOCAL_OUT_OF_MEMORY', error_message: 'CUDA out of memory' })],
    });

    expect(await afterCancel(stuck, api)).toEqual({
      notice: { type: 'info', content: '任務已經失敗，無法取消：a.wav' },
      card: {
        ...stuck,
        status: 'error',
        percent: 100,
        statusText: '任務失敗: CUDA out of memory',
        error: '任務失敗: CUDA out of memory',
        failure: { code: 'LOCAL_OUT_OF_MEMORY', detail: 'CUDA out of memory' },
      },
    });
  });

  it('任務已經取消（上次按取消成功了，已取消的廣播卻沒送到畫面）：檔案卡改成已取消', async () => {
    const api = fakeApi({ cancelled: notCancelled('not-started'), records: [recordOf('CANCELLED')] });

    expect(await afterCancel(stuck, api)).toEqual({
      notice: { type: 'info', content: '任務已經取消：a.wav' },
      card: { ...stuck, status: 'cancelled', percent: 100, statusText: '已取消' },
    });
  });

  it('任務已經記下結果、正在收尾（取消端點回 finished）：一樣照任務紀錄改檔案卡', async () => {
    const api = fakeApi({ cancelled: notCancelled('finished'), records: [recordOf('FAILED')] });

    expect((await afterCancel(stuck, api)).card).toMatchObject({ status: 'error' });
  });

  it('任務紀錄還在處理中，或查不到（例如已經在 History 頁面刪掉）：照取消端點的原因說，檔案卡不動', async () => {
    for (const records of [[recordOf('PROCESSING')], []]) {
      const api = fakeApi({ cancelled: notCancelled('not-started'), records });

      expect(await afterCancel(stuck, api)).toEqual({
        notice: { type: 'warning', content: '任務尚未提交到佇列（可能還在上傳），請稍後再試。' },
        card: { ...stuck, statusText: '處理中' },
      });
    }
  });
});
