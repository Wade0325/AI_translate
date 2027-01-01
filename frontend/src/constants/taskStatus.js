export const TASK_STATUS = Object.freeze({
  QUEUED: 'QUEUED',
  PROCESSING: 'PROCESSING',
  COMPLETED: 'COMPLETED',
  FAILED: 'FAILED',
  CANCELLED: 'CANCELLED',
  BATCH_SUBMITTED: 'BATCH_SUBMITTED',
  BATCH_COMPLETED: 'BATCH_COMPLETED',
});

export const ENDED = new Set([TASK_STATUS.COMPLETED, TASK_STATUS.FAILED, TASK_STATUS.CANCELLED]);

export const STATUS_META = {
  [TASK_STATUS.COMPLETED]: { color: 'green', label: '完成' },
  [TASK_STATUS.FAILED]: { color: 'red', label: '失敗' },
  [TASK_STATUS.QUEUED]: { color: 'default', label: '排隊中' },
  [TASK_STATUS.PROCESSING]: { color: 'blue', label: '處理中' },
  [TASK_STATUS.CANCELLED]: { color: 'default', label: '已取消' },
};
