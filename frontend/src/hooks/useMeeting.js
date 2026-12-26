import { useCallback, useEffect, useState } from 'react';
import { ApiError, api } from '@/services/api';

const POLL_MS = 3000;

export const isUnfinished = (meeting) => meeting.status === 'waiting' || meeting.status === 'organizing';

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

  const organize = useCallback(async () => {
    try {
      setState({ meeting: await api.meetings.organize(meetingId), error: null });
    } catch (error) {
      if (!isMissing(error)) throw error;
      setState({ meeting: null, error });
    }
  }, [meetingId]);

  return { ...state, organize };
}
