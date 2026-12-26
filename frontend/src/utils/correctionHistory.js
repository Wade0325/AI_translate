import { revertRequest } from './segmentCorrections';
import { NO_SPEAKER_LABEL } from './speakers';

/**
 * @typedef {{ id: number, field: 'text' | 'speaker', old_value: string | null, new_value: string | null,
 *   operation_id: string, created_at: string | null, operation_record_count: number,
 *   operation_segment_count: number }} CorrectionRecord
 * @typedef {{ seg_key: string, original_text: string, original_speaker: string | null,
 *   records: CorrectionRecord[] }} SegmentCorrectionRecords
 * @typedef {{ kind: 'record', key: string, field: 'text' | 'speaker', before: string | null,
 *   after: string | null, createdAt: string | null, operationId: string, bulk: boolean, segmentCount: number,
 *   current: boolean, request: import('./segmentCorrections').SegmentRequest | null }} RecordEntry
 * @typedef {{ kind: 'original', key: 'original', text: string, speaker: string | null, current: boolean,
 *   request: import('./segmentCorrections').SegmentRequest | null }} OriginalEntry
 * @typedef {RecordEntry | OriginalEntry} HistoryEntry
 */

const EMPTY = { text: '', speaker: null };

function valueOf(field, value) {
  return value ?? EMPTY[field];
}

/**
 * @param {SegmentCorrectionRecords} history
 * @param {import('./segmentCorrections').Segment} segment
 * @param {{ singleSpeaker?: boolean }} [options]
 * @returns {HistoryEntry[]}
 */
export function historyEntries(history, segment, { singleSpeaker = false } = {}) {
  const records = shownRecords(history, singleSpeaker);
  const newest = new Set();
  /** @type {HistoryEntry[]} */
  const entries = [...records].reverse().map((record) => {
    const current = !newest.has(record.field);
    newest.add(record.field);
    const after = valueOf(record.field, record.new_value);
    const same = valueOf(record.field, segment[record.field]) === after;
    return {
      kind: 'record',
      key: String(record.id),
      field: record.field,
      before: record.old_value,
      after: record.new_value,
      createdAt: record.created_at,
      operationId: record.operation_id,
      bulk: record.operation_segment_count > 1,
      segmentCount: record.operation_segment_count,
      current,
      request: same ? null : { [record.field]: after },
    };
  });
  const revert = revertRequest({ ...segment, original_text: history.original_text, original_speaker: history.original_speaker });
  entries.push({
    kind: 'original',
    key: 'original',
    text: valueOf('text', history.original_text),
    speaker: singleSpeaker ? null : valueOf('speaker', history.original_speaker),
    current: records.length === 0,
    request: singleSpeaker ? textOnly(revert) : revert,
  });
  return entries;
}

/**
 * @param {SegmentCorrectionRecords} history
 * @param {boolean} singleSpeaker
 */
export function shownRecords(history, singleSpeaker) {
  return singleSpeaker ? history.records.filter((record) => record.field === 'text') : history.records;
}

function textOnly(request) {
  return request && 'text' in request ? { text: request.text } : null;
}

/**
 * @param {'text' | 'speaker'} field
 * @param {string | null} value
 */
export function valueLabel(field, value) {
  if (field === 'speaker') return value || `（${NO_SPEAKER_LABEL}）`;
  return value || '（刪掉這個片段）';
}

/** @param {string | null | undefined} iso */
export function formatRecordTime(iso) {
  if (!iso) return '';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '';
  return date.toLocaleString('zh-TW', {
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit',
  });
}

/**
 * @param {{ restored: number, skipped: number }} result
 * @returns {{ type: 'success' | 'warning', content: string }}
 */
export function bulkUndoMessage({ restored, skipped }) {
  if (!skipped) return { type: 'success', content: `已整批復原 ${restored} 個片段` };
  if (!restored) return { type: 'warning', content: `沒有復原：這 ${skipped} 個片段在這之後都又改過` };
  return { type: 'warning', content: `已整批復原 ${restored} 個片段；略過 ${skipped} 個在這之後又改過的片段` };
}
