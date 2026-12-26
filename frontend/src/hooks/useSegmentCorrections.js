import { useCallback, useEffect, useLayoutEffect, useMemo, useReducer, useRef, useState } from 'react';
import { message } from 'antd';
import { api } from '../services/api';
import { bulkUndoMessage } from '../utils/correctionHistory';
import {
  deleteRequest,
  correctTextRequest,
  isUserDeleted,
  restoreRequest,
  saveFailureMessage,
  savesReducer,
  undoMessage,
  unsavedState,
} from '../utils/segmentCorrections';
import { nextSpeakerAfter, reassignMessage, renameMessage } from '../utils/speakers';

const SAVED_SHOWN_MS = 3000;
const UNDO_SHOWN_MS = 6000;

const SAVED_LABEL = '已存檔';

/** @typedef {{ id: string, label: string }} LastOperation */

/**
 * @param {string} taskUuid
 * @param {import('../utils/segmentCorrections').Segment[]} initialSegments
 * @param {string} [initialNextSpeaker]
 * @param {import('../utils/speakers').SpeakerNames} [initialSpeakerNames]
 */
export function useSegmentCorrections(taskUuid, initialSegments, initialNextSpeaker = 'S0', initialSpeakerNames = {}) {
  const [segments, setSegments] = useState(initialSegments);
  const [saves, dispatch] = useReducer(savesReducer, {});
  const [editing, setEditing] = useState(/** @type {import('../utils/segmentCorrections').Editing | null} */ (null));
  const [lastOperation, setLastOperation] = useState(/** @type {LastOperation | null} */ (null));
  const [nextSpeaker, setNextSpeaker] = useState(() => nextSpeakerAfter(initialNextSpeaker, initialSegments));
  const [speakerNames, setSpeakerNames] = useState(initialSpeakerNames);

  const latest = useRef({ segments, saves, editing, lastOperation, speakerNames });
  useLayoutEffect(() => {
    latest.current = { segments, saves, editing, lastOperation, speakerNames };
  });

  const latestDraft = useRef(/** @type {string | null} */ (null));

  const settleTimers = useRef(/** @type {Map<string, ReturnType<typeof setTimeout>>} */ (new Map()));
  // 還沒有回應的校正：全部取代等它們存完才送，伺服器取代的才是畫面上最新的內容，晚到的回應也不會蓋掉取代的結果
  const inflight = useRef(/** @type {Set<Promise<unknown>>} */ (new Set()));
  useEffect(() => {
    const timers = settleTimers.current;
    return () => timers.forEach(clearTimeout);
  }, []);

  useEffect(() => {
    if (!lastOperation) return undefined;
    const timer = setTimeout(() => setLastOperation(null), UNDO_SHOWN_MS);
    return () => clearTimeout(timer);
  }, [lastOperation]);

  const unsaved = useMemo(() => Object.values(saves).some((save) => save.status !== 'saved'), [saves]);
  useEffect(() => {
    if (!unsaved) return undefined;
    const warn = (event) => {
      event.preventDefault();
      event.returnValue = '';
    };
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [unsaved]);

  const actions = useMemo(() => {
    const segmentOf = (segKey) => latest.current.segments.find((s) => s.seg_key === segKey);

    /**
     * 確認狀態留著畫面上的：它只由 useReviewStates 換（#349），標了還在送的時候存好一次校正，
     * 回應裡的確認狀態可能是標之前的。
     */
    const applySegments = (updated) => {
      if (!updated.length) return;
      const byKey = new Map(updated.map((s) => [s.seg_key, s]));
      setSegments((current) => current.map((s) => {
        const next = byKey.get(s.seg_key);
        return next ? { ...next, review_state: s.review_state } : s;
      }));
      setNextSpeaker((next) => nextSpeakerAfter(next, updated));
    };

    const clearSettle = (segKey) => {
      clearTimeout(settleTimers.current.get(segKey));
      settleTimers.current.delete(segKey);
    };

    const send = async (segKey, request) => {
      clearSettle(segKey);
      dispatch({ type: 'start', segKey, request });
      setLastOperation(null);
      const pending = api.transcripts.correctSegment(taskUuid, segKey, request);
      inflight.current.add(pending);
      try {
        const { operation_id: operationId, segment } = await pending;
        applySegments([segment]);
        dispatch({ type: 'succeed', segKey });
        settleTimers.current.set(segKey, setTimeout(() => dispatch({ type: 'settle', segKey }), SAVED_SHOWN_MS));
        if (operationId) setLastOperation({ id: operationId, label: SAVED_LABEL });
      } catch (error) {
        dispatch({ type: 'fail', segKey, message: saveFailureMessage(error) });
      } finally {
        inflight.current.delete(pending);
      }
    };

    const dropEditingIn = (updated) => {
      const editingKey = latest.current.editing?.segKey;
      if (editingKey && updated.some((s) => s.seg_key === editingKey)) setEditing(null);
    };

    const saving = (segKey) => latest.current.saves[segKey]?.status === 'saving';

    const undoOperation = async (operationId, messageOf) => {
      setLastOperation(null);
      try {
        const result = await api.transcripts.undo(taskUuid, operationId);
        applySegments(result.segments);
        dropEditingIn(result.segments);
        if (result.speaker_names) setSpeakerNames(result.speaker_names);
        const { type, content } = messageOf(result);
        message[type](content);
        return result;
      } catch (error) {
        message.error(`沒有復原：${saveFailureMessage(error)}`);
        return null;
      }
    };

    const dropEditing = (segKey) => {
      if (latest.current.editing?.segKey === segKey) setEditing(null);
    };

    return {
      startEditing(segKey, selection = null) {
        const segment = segmentOf(segKey);
        if (!segment || saving(segKey) || isUserDeleted(segment)) return;
        latestDraft.current = null;
        setEditing({ segKey, selection });
      },

      keepDraft(draft) {
        latestDraft.current = draft;
      },

      finishEditing(segKey, draft) {
        if (latest.current.editing?.segKey !== segKey) return;
        setEditing(null);
        const segment = segmentOf(segKey);
        if (!segment) return;
        const request = correctTextRequest(segment, draft);
        if (request) send(segKey, request);
        else dispatch({ type: 'discard', segKey });
      },

      cancelEditing: dropEditing,

      remove(segKey) {
        if (saving(segKey)) return;
        dropEditing(segKey);
        send(segKey, deleteRequest());
      },

      restore(segKey) {
        const segment = segmentOf(segKey);
        if (!segment || saving(segKey)) return;
        send(segKey, restoreRequest(segment));
      },

      returnTo(segKey, request) {
        if (!request || !segmentOf(segKey) || saving(segKey)) return;
        dropEditing(segKey);
        send(segKey, request);
      },

      setSpeaker(segKey, speaker) {
        const segment = segmentOf(segKey);
        if (!segment || saving(segKey) || isUserDeleted(segment)) return;
        if ((segment.speaker ?? null) === speaker) return;
        send(segKey, { speaker });
      },

      async reassignSpeaker(fromSpeaker, toSpeaker) {
        await Promise.allSettled([...inflight.current]);
        setLastOperation(null);
        try {
          const result = await api.transcripts.reassignSpeaker(taskUuid, fromSpeaker, toSpeaker);
          applySegments(result.segments);
          if (result.operation_id) {
            setLastOperation({
              id: result.operation_id,
              label: reassignMessage(result.changed, toSpeaker, latest.current.speakerNames),
            });
          } else {
            message.info('沒有要換的片段');
          }
        } catch (error) {
          message.error(`沒有換：${saveFailureMessage(error)}`);
        }
      },

      /**
       * @param {string} speaker
       * @param {string} name
       * @returns {Promise<string | null>}
       */
      async renameSpeaker(speaker, name) {
        setLastOperation(null);
        try {
          const result = await api.transcripts.setSpeakerName(taskUuid, speaker, name);
          setSpeakerNames(result.speaker_names);
          if (result.operation_id) {
            setLastOperation({ id: result.operation_id, label: renameMessage(speaker, result.name) });
          }
          return null;
        } catch (error) {
          return saveFailureMessage(error);
        }
      },

      correctionRecords(segKey) {
        return api.transcripts.correctionRecords(taskUuid, segKey);
      },

      async undoBulk(operationId) {
        const result = await undoOperation(operationId, bulkUndoMessage);
        if (result?.operation_id) setLastOperation({ id: result.operation_id, label: SAVED_LABEL });
      },

      retry(segKey) {
        const save = latest.current.saves[segKey];
        if (save?.status === 'failed') send(segKey, save.request);
      },

      discard(segKey) {
        dispatch({ type: 'discard', segKey });
      },

      dismissUndo() {
        setLastOperation(null);
      },

      /**
       * @param {string} find
       * @param {string} replacement
       */
      async replaceAll(find, replacement) {
        await Promise.allSettled([...inflight.current]);
        setLastOperation(null);
        try {
          const result = await api.transcripts.replaceAll(taskUuid, find, replacement);
          applySegments(result.segments);
          dropEditingIn(result.segments);
          if (result.operation_id) {
            setLastOperation({
              id: result.operation_id,
              label: `已取代 ${result.changed_segments} 個片段，一共 ${result.occurrences} 處`,
            });
          } else {
            message.info('沒有片段需要改');
          }
          return result;
        } catch (error) {
          message.error(`沒有取代：${saveFailureMessage(error)}`);
          return null;
        }
      },

      async undo() {
        const operation = latest.current.lastOperation;
        if (operation) await undoOperation(operation.id, undoMessage);
      },
    };
  }, [taskUuid]);

  const setReviewStates = useCallback((segKeys, state) => {
    const keys = new Set(segKeys);
    if (!keys.size) return;
    setSegments((current) => current.map((s) => (
      keys.has(s.seg_key) && (s.review_state ?? null) !== state ? { ...s, review_state: state } : s
    )));
  }, []);

  const unsavedText = useCallback(() => {
    const now = latest.current;
    const segment = now.segments.find((s) => s.seg_key === now.editing?.segKey);
    const draft = latestDraft.current;
    const typed = segment && draft !== null && correctTextRequest(segment, draft) !== null;
    return unsavedState([...Object.values(now.saves).map((save) => save.status), typed ? 'typing' : null]);
  }, []);

  return { segments, saves, editing, lastOperation, nextSpeaker, speakerNames, actions, setReviewStates, unsavedText };
}
