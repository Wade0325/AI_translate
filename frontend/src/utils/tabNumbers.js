import { ENDED } from '../constants/taskStatus';

/**
 * @typedef {import('../services/api').CurrentTasks} CurrentTasks
 * @typedef {import('../services/api').CurrentBatch} CurrentBatch
 * @typedef {{ adding: number, running: number, queued: number, failed: number, unseen: number }} TabNumbers
 * @typedef {{ uid: string, status: string, sessionId?: string | null, task_uuid?: string | null }} BrowserFile
 */

const unfinished = (files) => files.filter((file) => !ENDED.has(file.status_code));

/** @param {CurrentBatch} batch is_alive 是 null 時，Docker 模式問不出來，不算停住 */
export const hasStopped = (batch) => batch.is_alive === false;

const SENT = new Set(['processing', 'batch_pending']);
/** @param {BrowserFile} file 同一個檔案可以重新轉錄，uid 不變，sessionId 每次不同 */
const attemptOf = (file) => `${file.sessionId} ${file.uid}`;

/**
 * @param {BrowserFile} file
 * @param {CurrentTasks} tasks
 */
const isListed = (file, { processing, queued, failed, batches }) => (
  [...processing, ...queued, ...failed].some((task) => task.task_uuid === file.task_uuid)
  || batches.some((batch) => unfinished(batch.files).some((inBatch) => inBatch.file_uid === file.uid))
);

/**
 * 不再由瀏覽器算的那幾次：伺服器的清單出現過，或已經結束。
 *
 * @param {Set<string>} known
 * @param {BrowserFile[]} files
 * @param {CurrentTasks | null} tasks
 */
export function handedOver(known, files, tasks) {
  const added = files.filter((file) => file.sessionId && !known.has(attemptOf(file))
    && (!SENT.has(file.status) || (tasks && isListed(file, tasks))));
  return added.length ? new Set([...known, ...added.map(attemptOf)]) : known;
}

/**
 * @param {BrowserFile[]} files
 * @param {Set<string>} known
 */
export const stillSending = (files, known) => (
  files.filter((file) => file.sessionId && SENT.has(file.status) && !known.has(attemptOf(file))).length
);

/**
 * @param {BrowserFile[]} files
 * @param {number} sending
 * @param {CurrentTasks | null} tasks
 * @returns {TabNumbers}
 */
export function tabNumbers(files, sending, tasks) {
  const adding = files.filter((file) => file.status === 'waiting' || (file.status === 'error' && !file.task_uuid)).length;
  if (!tasks) return { adding, running: 0, queued: sending, failed: 0, unseen: 0 };
  const stopped = tasks.batches.filter(hasStopped);
  const inBatches = tasks.batches.filter((batch) => !hasStopped(batch)).flatMap((batch) => unfinished(batch.files));
  return {
    adding,
    running: tasks.processing.length + inBatches.length,
    queued: tasks.queued.length + sending,
    failed: tasks.failed.length + stopped.length,
    unseen: tasks.unseen_completed,
  };
}
