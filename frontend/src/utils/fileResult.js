import { TASK_STATUS } from '../constants/taskStatus';
import { failureOf } from './failure';
import { connectionRestored } from './connectionLoss';

const ENDED = [TASK_STATUS.COMPLETED, TASK_STATUS.FAILED, TASK_STATUS.CANCELLED];
const TRANSCRIBING = /^轉錄中( \d+\/\d+ 分鐘)?$/;

function statusTextOf({ status_text: text, progress_seconds: seconds, progress_total_seconds: total }) {
  if (!total || !TRANSCRIBING.test(text)) return text;
  return `轉錄中 ${Math.floor((100 * seconds) / total)}%`;
}

export function applyFileResult(file, data) {
  const { progressNotice, ...restored } = connectionRestored(file);
  const next = {
    ...restored,
    statusText: statusTextOf(data),
    task_uuid: data.task_uuid,
  };
  const notice = data.progress_notice === undefined ? progressNotice : data.progress_notice;
  if (notice && !ENDED.includes(data.status_code)) next.progressNotice = notice;
  if (data.status_code === TASK_STATUS.COMPLETED) {
    next.status = 'completed';
    next.percent = 100;
    next.result = data.result?.transcripts;
    next.tokens_used = data.result?.tokens_used;
    next.cost = data.result?.cost;
    next.audioDurationSec = data.result?.audio_duration_seconds;
    next.model = data.result?.model ?? file.model;
    next.sourceLanguage = data.result?.source_language;
    next.resultSpeakerCount = data.result?.speaker_count;
    next.selectedSpeakerCount = data.result?.selected_speaker_count;
    next.tailLossFrom = data.result?.tail_loss_from_seconds ?? null;
  } else if (data.status_code === TASK_STATUS.FAILED) {
    next.status = 'error';
    next.percent = 100;
    next.error = data.status_text;
    next.failure = data.error_code || data.error_message
      ? failureOf(data)
      : { code: null, detail: data.status_text || '' };
  } else if (data.status_code === TASK_STATUS.CANCELLED) {
    next.status = 'cancelled';
    next.percent = 100;
  }
  return next;
}
