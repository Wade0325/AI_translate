import { generatePath } from 'react-router-dom';
import { PAGES } from '../constants/pages';
import { ApiError } from '../services/api';
import { positionQuery } from './correctionPosition';

/**
 * @param {string} taskUuid
 * @param {import('./correctionPosition').CorrectionPosition | null} [position]
 */
export function correctionPath(taskUuid, position = null) {
  return generatePath(PAGES.correction.path, { taskUuid }) + (position ? positionQuery(position) : '');
}

export const PLAYBACK_RATES = [0.75, 1, 1.25, 1.5, 2];

const REASON_MESSAGES = {
  not_completed: '這個任務還沒完成，完成之後才能校正。',
  no_segments: '這個任務沒有可以逐段校正的片段：轉錄結果是空的，或是較早版本轉錄、只存了整份轉錄結果的任務。',
  with_translation: '這個任務是轉錄並翻譯，翻譯過的結果不能校正。',
};

const NOT_FOUND = `找不到這個任務，可能已經在 ${PAGES.history.name} 刪掉了。`;
const UNREADABLE = '讀不到這個任務，請確認 Mimiji 還在執行，再重新整理一次。';

/** @param {{ reason?: string | null, error?: unknown }} cause */
export function unavailableMessage({ reason, error }) {
  if (error) {
    if (error instanceof ApiError && (error.status === 404 || error.status === 400)) return NOT_FOUND;
    return UNREADABLE;
  }
  return REASON_MESSAGES[reason] ?? '這個任務不能校正。';
}
