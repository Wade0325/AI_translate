import { TASK_STATUS } from '../constants/taskStatus';
import { applyFileResult } from './fileResult';
import { connectionRestored } from './connectionLoss';

export function batchCardChange(data) {
  if (data.status_code === TASK_STATUS.BATCH_COMPLETED) return null;
  if (data.status_code === TASK_STATUS.BATCH_SUBMITTED) {
    return (file) => ({ ...connectionRestored(file), status: 'batch_pending', statusText: data.status_text });
  }
  if (data.file_uid) {
    return (file) => (file.uid === data.file_uid ? applyFileResult(file, data) : file);
  }
  if (data.status_code === TASK_STATUS.FAILED) {
    return (file) => applyFileResult(file, data);
  }
  return (file) => ({ ...connectionRestored(file), statusText: data.status_text });
}

const FILE_ENDED = new Set([TASK_STATUS.COMPLETED, TASK_STATUS.FAILED, TASK_STATUS.CANCELLED]);

export function batchWatch(uids) {
  const pending = new Set(uids);
  let submitted = false;
  return {
    heard(data) {
      if (data.status_code === TASK_STATUS.BATCH_SUBMITTED) {
        submitted = true;
      } else if (data.file_uid) {
        if (FILE_ENDED.has(data.status_code)) pending.delete(data.file_uid);
      } else if (data.status_code === TASK_STATUS.FAILED) {
        pending.clear();
      }
    },
    get waiting() {
      return !submitted && pending.size > 0;
    },
  };
}
