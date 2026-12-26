import { downloadFormats } from '../constants/downloadFormats';
import { PAGES } from '../constants/pages';
import { TASK_STATUS } from '../constants/taskStatus';
import { applyFileResult } from './fileResult';

export async function cancelFile(file, api) {
  const response = await api.transcription.cancel(file.uid);
  if (response?.cancelled === true) {
    return {
      notice: { type: 'info', content: `已取消任務：${file.name}` },
      apply: file.task_uuid ? endedCard(cancelledMessage(file.task_uuid)) : null,
    };
  }
  const ended = await endedTask(file, api);
  if (ended) {
    return { notice: ended.notice, apply: endedCard(ended.message) };
  }
  return {
    notice: notCancelledNotice(response?.reason),
    apply: (f) => ({ ...f, statusText: '處理中' }),
  };
}

async function endedTask(file, api) {
  if (!file.task_uuid) return null;
  let record;
  try {
    record = await api.history.get(file.task_uuid);
  } catch {
    return null;
  }
  const message = { task_uuid: file.task_uuid, status_code: record.status };
  switch (record.status) {
    case TASK_STATUS.COMPLETED: {
      const transcripts = await downloadTranscripts(file.task_uuid, api);
      return {
        notice: { type: 'info', content: `任務已經完成，無法取消：${file.name}` },
        message: {
          ...message,
          status_text: transcripts ? '完成' : `完成，到 ${PAGES.history.name} 下載`,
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
        message: cancelledMessage(file.task_uuid),
      };
    default:
      return null;
  }
}

const endedCard = (message) => (f) => (f.task_uuid === message.task_uuid ? applyFileResult(f, message) : f);

const cancelledMessage = (taskUuid) => (
  { task_uuid: taskUuid, status_code: TASK_STATUS.CANCELLED, status_text: '已取消' }
);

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
      return { type: 'warning', content: '任務沒有取消。' };
  }
}
