import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { message } from 'antd';
import { api } from '../services/api';
import { saveFailureMessage } from '../utils/segmentCorrections';
import { VERIFIED, bulkUndoMessage, reviewToggle } from '../utils/reviewStates';

const BULK_UNDO_SHOWN_MS = 10000;

/**
 * @param {string} taskUuid
 * @param {(segKeys: string[], state: string | null) => void} setReviewStates
 */
export function useReviewStates(taskUuid, setReviewStates) {
  const [lastBulk, setLastBulk] = useState(/** @type {string[] | null} */ (null));
  const [bulkPending, setBulkPending] = useState(false);

  const latest = useRef(lastBulk);
  useLayoutEffect(() => {
    latest.current = lastBulk;
  });

  /** @type {import('react').RefObject<Map<string, { done: Promise<void>, id: number, saved: string | null }>>} */
  const inFlight = useRef(new Map());
  const nextId = useRef(0);
  const bulkDone = useRef(/** @type {Promise<unknown>} */ (Promise.resolve()));
  const markedDuringBulk = useRef(/** @type {Set<string> | null} */ (null));

  useEffect(() => {
    if (!lastBulk) return undefined;
    const timer = setTimeout(() => setLastBulk(null), BULK_UNDO_SHOWN_MS);
    return () => clearTimeout(timer);
  }, [lastBulk]);

  const actions = useMemo(() => {
    const mark = (segKey, reviewState, previous) => {
      setReviewStates([segKey], reviewState);
      markedDuringBulk.current?.add(segKey);
      let entry = inFlight.current.get(segKey);
      if (!entry) {
        entry = { done: Promise.resolve(), id: 0, saved: previous };
        inFlight.current.set(segKey, entry);
      }
      const current = entry;
      nextId.current += 1;
      const id = nextId.current;
      current.id = id;
      current.done = Promise.all([current.done, bulkDone.current])
        .then(() => api.transcripts.correctSegment(taskUuid, segKey, { review_state: reviewState }))
        .then(() => {
          current.saved = reviewState;
        }, (error) => {
          if (current.id === id) setReviewStates([segKey], current.saved);
          message.error(`沒有標上確認狀態：${saveFailureMessage(error)}`);
        })
        .finally(() => {
          if (current.id === id) inFlight.current.delete(segKey);
        });
    };

    const changeMany = async (change) => {
      const before = Promise.all([...inFlight.current.values()].map((entry) => entry.done));
      const marked = new Set();
      markedDuringBulk.current = marked;
      const request = before.then(() => api.transcripts.changeReviewStates(taskUuid, change));
      bulkDone.current = request.catch(() => {});
      try {
        const result = await request;
        return { result, apply: result.seg_keys.filter((segKey) => !marked.has(segKey)) };
      } finally {
        if (markedDuringBulk.current === marked) markedDuringBulk.current = null;
      }
    };

    return {
      /**
       * @param {import('../utils/reviewStates').ReviewedSegment} segment
       * @param {import('../utils/reviewStates').ReviewState} pressed
       */
      toggle(segment, pressed) {
        const { reviewState, advance } = reviewToggle(segment, pressed);
        mark(segment.seg_key, reviewState, segment.review_state ?? null);
        return advance;
      },

      async markRestVerified() {
        setBulkPending(true);
        try {
          const { result, apply } = await changeMany({ reviewState: VERIFIED, onlyIf: null });
          setReviewStates(apply, VERIFIED);
          if (result.changed) setLastBulk(result.seg_keys);
          else message.info('沒有還沒標確認狀態的片段');
        } catch (error) {
          message.error(`沒有標成已確認：${saveFailureMessage(error)}`);
        } finally {
          setBulkPending(false);
        }
      },

      async undoMarkRestVerified() {
        const segKeys = latest.current;
        if (!segKeys) return;
        setLastBulk(null);
        try {
          const { result, apply } = await changeMany({ reviewState: null, onlyIf: VERIFIED, segKeys });
          setReviewStates(apply, null);
          const { type, content } = bulkUndoMessage(result, segKeys.length);
          message[type](content);
        } catch (error) {
          message.error(`沒有復原：${saveFailureMessage(error)}`);
        }
      },
    };
  }, [taskUuid, setReviewStates]);

  return { lastBulk, bulkPending, actions };
}
