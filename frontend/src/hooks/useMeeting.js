import { useCallback, useEffect, useState } from 'react';
import { ApiError, api } from '@/services/api';

const POLL_MS = 3000;

const UNFINISHED = new Set(['transcribing', 'waiting_for_files', 'waiting', 'language_model_not_open', 'organizing']);

export const isUnfinished = (meeting) => UNFINISHED.has(meeting.status);

export const isMissing = (error) => error instanceof ApiError && (error.status === 404 || error.status === 422);

/** @param {string} meetingId */
export function useMeeting(meetingId) {
  const [state, setState] = useState(
    /** @type {{ meeting: import('@/services/api').Meeting | null, error: unknown }} */ ({ meeting: null, error: null }));

  useEffect(() => {
    let current = true;
    api.meetings.get(meetingId)
      .then((meeting) => current && setState({ meeting, error: null }))
      .catch((error) => current && setState({ meeting: null, error }));
    return () => {
      current = false;
    };
  }, [meetingId]);

  const { meeting } = state;
  useEffect(() => {
    if (!meeting || !isUnfinished(meeting)) return undefined;
    let current = true;
    const timer = setTimeout(() => {
      api.meetings.get(meeting.id)
        .then((next) => ({ meeting: next, error: null }))
        .catch((error) => (isMissing(error) ? { meeting: null, error } : { meeting: { ...meeting }, error: null }))
        .then((next) => current && setState(next));
    }, POLL_MS);
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [meeting]);

  const send = useCallback(async (request) => {
    try {
      setState({ meeting: await request(meetingId), error: null });
    } catch (error) {
      if (!isMissing(error)) throw error;
      setState({ meeting: null, error });
    }
  }, [meetingId]);
  const organize = useCallback(() => send(api.meetings.organize), [send]);
  const cancel = useCallback(() => send(api.meetings.cancel), [send]);
  const deleteAudio = useCallback(() => send(api.meetings.deleteAudio), [send]);

  return { ...state, organize, cancel, deleteAudio };
}
