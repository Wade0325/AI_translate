import { PAGES } from '../constants/pages';
import { renameExtension, uniqueFileNames } from './download';
import { localDateKey } from './formatters';
import { CORRECTED } from './transcriptVersions';

/**
 * @typedef {{ name: string, task_uuid?: string }} CompletedFile
 * @typedef {'no-task' | 'empty' | 'deleted' | 'not-completed' | 'failed'} MissingReason
 * @typedef {{ file: CompletedFile, content?: string, missing?: MissingReason }} Fetched
 * @typedef {{ type: 'success' | 'warning', content: string }} Notice
 * @typedef {{ fileName: string, content: string }} Download
 */

const MISSING_TEXT = {
  empty: (format) => `沒有 ${format.toUpperCase()} 內容`,
  'no-task': () => `的轉錄結果請到 ${PAGES.history.name} 頁面下載`,
  'not-completed': () => `沒有轉錄完成，原因請到 ${PAGES.history.name} 頁面看`,
  deleted: () => `的任務紀錄已經在 ${PAGES.history.name} 刪掉了，下載不到轉錄結果`,
  failed: () => '下載失敗，請稍後再試',
};

const MAX_LISTED_NAMES = 3;

/**
 * @param {CompletedFile[]} files
 * @param {string} format
 * @param {{ history: { get: Function, downloadTranscript: Function } }} api
 * @returns {Promise<Fetched[]>}
 */
export function fetchTranscripts(files, format, api) {
  return Promise.all(files.map((file) => fetchOne(file, format, api)));
}

/**
 * @param {CompletedFile} file
 * @param {string} format
 * @param {{ history: { get: Function, downloadTranscript: Function } }} api
 * @returns {Promise<Fetched>}
 */
async function fetchOne(file, format, api) {
  if (!file.task_uuid) return { file, missing: 'no-task' };
  try {
    const content = await api.history.downloadTranscript(file.task_uuid, format, { version: CORRECTED });
    return content ? { file, content } : { file, missing: 'empty' };
  } catch (error) {
    if (error?.status === 400) return { file, missing: 'not-completed' };
    if (error?.status !== 404) return { file, missing: 'failed' };
    return { file, missing: await notFoundReason(file.task_uuid, api) };
  }
}

/**
 * @param {string} taskUuid
 * @param {{ history: { get: Function } }} api
 * @returns {Promise<MissingReason>}
 */
async function notFoundReason(taskUuid, api) {
  try {
    await api.history.get(taskUuid);
    return 'empty';
  } catch (error) {
    return error?.status === 404 ? 'deleted' : 'failed';
  }
}

function subjectOf(names) {
  const listed = names.slice(0, MAX_LISTED_NAMES).join('、');
  return names.length > MAX_LISTED_NAMES ? `${listed} 等 ${names.length} 個檔案` : `${listed} `;
}

function describeMissing(fetched, format) {
  return Object.entries(MISSING_TEXT)
    .map(([reason, text]) => [fetched.filter((f) => f.missing === reason).map((f) => f.file.name), text])
    .filter(([names]) => names.length > 0)
    .map(([names, text]) => `${subjectOf(names)}${text(format)}`)
    .join('；');
}

/**
 * @param {Fetched} fetched
 * @param {string} format
 * @returns {{ download: Download | null, notice: Notice | null }}
 */
export function planFileDownload(fetched, format) {
  if (fetched.missing) {
    return { download: null, notice: { type: 'warning', content: describeMissing([fetched], format) } };
  }
  return { download: { fileName: renameExtension(fetched.file.name, format), content: fetched.content }, notice: null };
}

/**
 * @param {Fetched[]} fetched
 * @param {string} format
 * @param {Date} [now]
 * @returns {{ entries: Download[], zipFileName: string, notice: Notice }}
 */
export function planZipDownload(fetched, format, now = new Date()) {
  const label = format.toUpperCase();
  const packable = fetched.filter((f) => !f.missing);
  const names = uniqueFileNames(packable.map((f) => f.file.name), format);
  const entries = packable.map((f, i) => ({ fileName: names[i], content: f.content }));
  const zipFileName = `transcripts_${label}_${localDateKey(now)}.zip`;

  const missing = fetched.length > packable.length ? describeMissing(fetched, format) : '';
  if (entries.length === 0) {
    return { entries, zipFileName, notice: { type: 'warning', content: `沒有可以下載的 ${label} 內容：${missing}` } };
  }
  const packed = `已下載 ${entries.length} 個 ${label} 檔的壓縮包`;
  const notice = missing
    ? { type: /** @type {const} */ ('warning'), content: `${packed}；${missing}` }
    : { type: /** @type {const} */ ('success'), content: packed };
  return { entries, zipFileName, notice };
}
