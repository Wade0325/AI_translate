import { useCallback, useEffect, useState } from 'react';
import { api } from '@/services/api';

/** 還在排隊或整理時，隔多久再問一次（毫秒）。 */
const POLL_MS = 3000;

/** 還在排隊或整理：狀態會自己往下走。 */
const isUnfinished = (meeting) => meeting.status === 'waiting' || meeting.status === 'organizing';

/**
 * 一場會議（#443）：讀一次；還在排隊或整理時定時再問，直到停下來。問到一半連不上時留著上一次的內容，照樣再問。
 *
 * @param {string} meetingId
 */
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
        .catch(() => ({ ...meeting })) // 換一個新的物件，才會再等一次
        .then((next) => current && setState({ meeting: next, error: null }));
    }, POLL_MS);
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [meeting]);

  /** 再整理一次。 */
  const organize = useCallback(async () => {
    setState({ meeting: await api.meetings.organize(meetingId), error: null });
  }, [meetingId]);

  return { ...state, organize };
}
