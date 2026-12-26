import { ERROR_ACTIONS, ERROR_CODES } from '../constants/errorCodes';

export function failureOf(data) {
  return { code: data?.error_code || null, detail: data?.error_message || '' };
}

export function describeFailure(failure) {
  const code = failure?.code || null;
  const detail = failure?.detail || '';
  const copy = code ? ERROR_CODES[code] : undefined;
  if (!copy) {
    return {
      code,
      reason: code || !detail ? '任務失敗' : detail,
      nextStep: null,
      action: null,
      detail: code && detail ? detail : null,
    };
  }
  return {
    code,
    reason: copy.reason,
    nextStep: copy.nextStep,
    action: copy.action ? ERROR_ACTIONS[copy.action] : null,
    detail: detail || null,
  };
}

export function uploadFailure(error) {
  return { code: 'UPLOAD_FAILED', detail: error?.name === 'ApiError' ? error.message || '' : '' };
}
