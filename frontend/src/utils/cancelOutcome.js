/**
 * 按取消之後：取消端點（POST /transcription/{file_uid}/cancel）的回應對應到要顯示的提示（antd
 * message.open 的設定 { type, content }），以及檔案卡要怎麼改。不碰 React；後端 API 由呼叫端傳入
 * （services/api.js 的 api），測試換成假的。
 *
 *   { file_uid, cancelled: true }
 *   { file_uid, cancelled: false, reason: 'not-started' | 'finished' }
 *
 * 端點的回應只在這個檔案讀：tests/integration/test_provider_seam.py 對照端點，確認端點回的每一種
 * 原因這裡都認得。沒有取消時，後端用 reason 說明原因（#126），兩種要分開講，使用者才知道要不要
 * 再按一次（#161）：
 *   - not-started：後端查不到任務的登記。多半是任務還沒提交到佇列（可能還在上傳），稍後再按就能
 *     取消；任務結束、登記已經清掉時也是這個原因。
 *   - finished：任務已經結束（完成或失敗），或已經記下結果、正在收尾，來不及取消。
 *
 * 檔案卡停在處理中、任務其實已經結束時（例如 WebSocket 在宣告結果前斷了），兩種原因都可能回，
 * 稍後再按也一樣（#186）。所以沒有取消時先查這次送出的任務紀錄（GET /history/{task_uuid}）：
 * 任務已經完成、失敗或取消，就把檔案卡改成那個結果；查不到或還在處理中，才照原因說。
 */

import { downloadFormats } from '../constants/downloadFormats';
import { PAGES } from '../constants/pages';
import { TASK_STATUS } from '../constants/taskStatus';
import { applyFileResult } from './fileResult';

/**
 * 取消一個處理中的檔案，回傳 { notice, apply }：notice 是要顯示的提示；apply 把還在處理中的檔案卡
 * 改成下一個 state，取消了時是 null（檔案卡等後端宣告已取消）。取消請求本身失敗時丟出例外。
 */
export async function cancelFile(file, api) {
  const response = await api.transcription.cancel(file.uid);
  if (response?.cancelled === true) {
    return { notice: { type: 'info', content: `已取消任務：${file.name}` }, apply: null };
  }
  // 不論原因，任務紀錄說任務已經結束，就照紀錄說：使用者才不會照提示一直再按（#186）
  const ended = await endedTask(file, api);
  if (ended) {
    return { notice: ended.notice, apply: (f) => applyFileResult(f, ended.message) };
  }
  return {
    notice: notCancelledNotice(response?.reason),
    apply: (f) => ({ ...f, statusText: '處理中...' }),
  };
}

/**
 * 這次送出的任務如果已經結束，回傳 { notice, message }：message 是照任務紀錄補上的狀態訊息，和結束時
 * WebSocket 廣播的一樣。還沒結束或查不到時是 null。
 *
 * 檔案的 task_uuid 來自狀態訊息（fileResult.js 的 applyFileResult），這次送出之後還沒收到過就沒有。紀錄的
 * session_id 要是這次送出的：取消之後馬上重新轉錄時，上一個任務可能還沒停下來，它遲到的進度會把自己的
 * task_uuid 寫上檔案卡，不能拿它的結果回答（新的音檔可能還在上傳）。
 */
async function endedTask(file, api) {
  if (!file.task_uuid) return null;
  let record;
  try {
    record = await api.history.get(file.task_uuid);
  } catch {
    // 查不到紀錄（例如已經在 History 頁面刪掉）或連不上：照取消端點的原因說
    return null;
  }
  if (record.session_id !== file.sessionId) return null;
  // 狀態文字和結束時的廣播（backend/app/tasks/lifecycle.py）同一個寫法
  const message = { task_uuid: file.task_uuid, status_code: record.status };
  switch (record.status) {
    case TASK_STATUS.COMPLETED: {
      const transcripts = await downloadTranscripts(file.task_uuid, api);
      return {
        notice: { type: 'info', content: `任務已經完成，無法取消：${file.name}` },
        message: {
          ...message,
          // 取不回轉錄結果時檔案卡沒有東西可以預覽、下載；批次完成時也是請使用者到 History 頁面下載
          status_text: transcripts ? '任務完成' : `任務完成，結果請到 ${PAGES.history.name} 頁面下載`,
          result: {
            transcripts,
            tokens_used: record.total_tokens,
            cost: record.cost,
            audio_duration_seconds: record.audio_duration_seconds,
            model: record.model_used,
            source_language: record.source_language,
            tail_loss_from_seconds: record.tail_loss_from_seconds,
          },
        },
      };
    }
    case TASK_STATUS.FAILED:
      return {
        notice: { type: 'info', content: `任務已經失敗，無法取消：${file.name}` },
        message: {
          ...message,
          status_text: record.error_message ? `任務失敗: ${record.error_message}` : '任務失敗',
          error_code: record.error_code,
          error_message: record.error_message,
        },
      };
    case TASK_STATUS.CANCELLED:
      return {
        notice: { type: 'info', content: `任務已經取消：${file.name}` },
        message: { ...message, status_text: '任務已取消' },
      };
    default:
      return null;
  }
}

/**
 * 完成的任務的轉錄結果，四種輸出格式各下載一次：任務紀錄不帶轉錄結果。回傳的形狀和完成時廣播的
 * result.transcripts 一樣；產生不出內容的格式後端回 404，和廣播一樣當成空字串。一種都取不回來時是 null。
 */
async function downloadTranscripts(taskUuid, api) {
  const downloads = await Promise.allSettled(
    downloadFormats.map(({ key }) => api.history.downloadTranscript(taskUuid, key)),
  );
  if (downloads.every((d) => d.status === 'rejected')) return null;
  return Object.fromEntries(
    downloadFormats.map(({ key }, i) => [key, downloads[i].status === 'fulfilled' ? downloads[i].value : '']),
  );
}

function notCancelledNotice(reason) {
  switch (reason) {
    case 'not-started':
      return { type: 'warning', content: '任務尚未提交到佇列（可能還在上傳），請稍後再試。' };
    case 'finished':
      return { type: 'info', content: '任務已經結束，無法取消。' };
    default:
      // 認不得的原因不猜是哪一種，也不叫使用者再按：說錯原因正是 #161 要修的問題
      return { type: 'warning', content: '任務沒有取消。' };
  }
}
