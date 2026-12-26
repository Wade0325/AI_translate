import { PAGES } from '../constants/pages';
import { ApiError } from '../services/api';

/**
 * @typedef {{ seg_key: string, start: number, end?: number | null, text: string, original_text: string,
 *   speaker?: string | null, original_speaker?: string | null, corrected: boolean, deleted: boolean,
 *   deleted_text?: string | null, has_correction_records: boolean, review_state?: string | null,
 *   speaker_confidence?: number | null,
 *   words?: { text?: string | null, start: number, end?: number | null }[] | null }} Segment
 * @typedef {{ text?: string, speaker?: string | null }} SegmentRequest
 * @typedef {{ status: 'saving', request: SegmentRequest }
 *   | { status: 'saved' }
 *   | { status: 'failed', request: SegmentRequest, message: string }} SaveState
 * @typedef {Record<string, SaveState>} Saves
 * @typedef {'failed' | 'typing' | 'saving'} Unsaved
 * @typedef {{ start: number, end: number }} TextSelection
 * @typedef {{ segKey: string, selection: TextSelection | null }} Editing
 * @typedef {'toggle-playback' | 'rewind'} PlaybackAction
 * @typedef {'save' | 'cancel' | PlaybackAction} EditingAction
 */

export const REWIND_SECONDS = 3;

/** 輸入法選字中：Safari 選完字那一下的 Enter 在 compositionend 之後才到，isComposing 已經是 false，keyCode 是 229。 */
function composing(event) {
  return event.isComposing || event.keyCode === 229;
}

/**
 * 不用 Ctrl+空白鍵控制播放，它是 Windows 中文輸入法的切換鍵。
 *
 * @param {{ key: string, shiftKey: boolean, ctrlKey: boolean, altKey: boolean, metaKey: boolean,
 *   isComposing: boolean, keyCode: number }} event
 * @returns {EditingAction | null}
 */
export function editingKeyAction(event) {
  if (composing(event)) return null;
  if (event.key === 'Enter') return 'save';
  if (event.key === 'Escape') return 'cancel';
  if (event.key === 'Tab' && !event.ctrlKey && !event.altKey && !event.metaKey) {
    return event.shiftKey ? 'rewind' : 'toggle-playback';
  }
  return null;
}

/** @param {{ tagName?: string, isContentEditable?: boolean } | null | undefined} target */
export function isTypingTarget(target) {
  if (!target) return false;
  return target.tagName === 'TEXTAREA' || target.tagName === 'INPUT' || target.isContentEditable === true;
}

/** @param {{ preventDefault: () => void }} event */
export function keepEditorFocus(event) {
  event.preventDefault();
}

// eslint-disable-next-line no-control-regex -- 垂直定位、換頁與分隔字元是 str.splitlines 當成換行的字元，和後端同一組
const LINE_BREAKS = /\s*[\n\r\x0b\x0c\x1c-\x1e\x85\u2028\u2029]+\s*/gu;

/** @param {string} text */
export function normalizedText(text) {
  return text.trim().replace(LINE_BREAKS, ' ');
}

/**
 * @param {Segment} segment
 * @param {string} draft
 * @returns {SegmentRequest | null}
 */
export function correctTextRequest(segment, draft) {
  const text = normalizedText(draft);
  return text === normalizedText(segment.text ?? '') ? null : { text };
}

export function deleteRequest() {
  return { text: '' };
}

/** @param {Segment} segment */
export function isUserDeleted(segment) {
  return segment.deleted && Boolean(segment.deleted_text);
}

/**
 * @param {Segment} segment
 * @returns {SegmentRequest}
 */
export function restoreRequest(segment) {
  return { text: segment.deleted_text || segment.original_text };
}

/** @param {Segment} segment */
export function textCorrected(segment) {
  return (segment.text ?? '') !== (segment.original_text ?? '');
}

/** @param {Segment} segment */
export function speakerCorrected(segment) {
  return (segment.speaker ?? null) !== (segment.original_speaker ?? null);
}

/**
 * @param {Segment} segment
 * @returns {SegmentRequest | null}
 */
export function revertRequest(segment) {
  /** @type {SegmentRequest} */
  const request = {};
  if (textCorrected(segment)) request.text = segment.original_text ?? '';
  if (speakerCorrected(segment)) request.speaker = segment.original_speaker ?? null;
  return Object.keys(request).length ? request : null;
}

/**
 * @param {Saves} saves
 * @param {{ type: 'start', segKey: string, request: SegmentRequest }
 *   | { type: 'succeed' | 'settle' | 'discard', segKey: string }
 *   | { type: 'fail', segKey: string, message: string }} action
 * @returns {Saves}
 */
export function savesReducer(saves, action) {
  const { segKey } = action;
  const current = saves[segKey];
  switch (action.type) {
    case 'start':
      return { ...saves, [segKey]: { status: 'saving', request: action.request } };
    case 'succeed':
      return { ...saves, [segKey]: { status: 'saved' } };
    case 'fail':
      return { ...saves, [segKey]: { status: 'failed', request: current?.status === 'saving' ? current.request : {}, message: action.message } };
    case 'settle':
      return current?.status === 'saved' ? without(saves, segKey) : saves;
    case 'discard':
      return current ? without(saves, segKey) : saves;
    default:
      return saves;
  }
}

function without(saves, segKey) {
  const rest = { ...saves };
  delete rest[segKey];
  return rest;
}

/** @type {Unsaved[]} */
const UNSAVED_STATES = ['failed', 'typing', 'saving'];

/** @param {(Unsaved | 'saved' | null)[]} states */
export function unsavedState(states) {
  return UNSAVED_STATES.find((state) => states.includes(state)) ?? null;
}

/**
 * @param {Segment} segment
 * @param {SaveState | undefined} save
 */
export function shownText(segment, save) {
  if (save && save.status !== 'saved' && typeof save.request.text === 'string') return save.request.text;
  return segment.text ?? '';
}

const UNREACHABLE = '連不上 Mimiji，確認它還在執行之後再重試';
const GONE = `找不到這個任務或片段，可能已經在 ${PAGES.history.name} 刪掉了`;

/** @param {unknown} error */
export function saveFailureMessage(error) {
  if (!(error instanceof ApiError) || error.status >= 500) return UNREACHABLE;
  if (error.status === 404) return GONE;
  return error.message || UNREACHABLE;
}

/**
 * @param {{ restored: number, skipped: number }} result
 * @returns {{ type: 'success' | 'warning', content: string }}
 */
export function undoMessage({ restored, skipped }) {
  if (!skipped) return { type: 'success', content: '已復原' };
  if (!restored) return { type: 'warning', content: '這次校正之後又改過，沒有復原' };
  return { type: 'warning', content: `已復原；有 ${skipped} 筆在這之後又改過，沒有復原` };
}
