import { useCallback, useRef, useState } from 'react';
import { api } from '@/services/api';

export function useQuotePlayer() {
  /** @type {import('react').RefObject<HTMLAudioElement | null>} */
  const audioRef = useRef(null);
  const end = useRef(/** @type {number | null} */ (null));
  const [playing, setPlaying] = useState(/** @type {string | null} */ (null));

  const stop = useCallback(() => {
    audioRef.current?.pause();
    setPlaying(null);
  }, []);

  /**
   * @param {string} key
   * @param {import('@/services/api').MinutesCitation} quote
   */
  const play = useCallback((key, quote) => {
    const audio = audioRef.current;
    if (!audio) return;
    const url = api.transcripts.audioUrl(quote.task_uuid);
    if (audio.getAttribute('src') !== url || audio.error) audio.setAttribute('src', url);
    end.current = quote.end;
    audio.currentTime = quote.start;
    setPlaying(key);
    audio.play().catch((error) => {
      if (error.name !== 'AbortError') setPlaying((now) => (now === key ? null : now));
    });
  }, []);

  /** 只暫停的話瀏覽器還連著，伺服器就一直開著檔案，Windows 上刪不掉。 */
  const release = useCallback(() => {
    audioRef.current?.removeAttribute('src');
    audioRef.current?.load();
    setPlaying(null);
  }, []);

  const audioProps = {
    ref: audioRef,
    preload: 'none',
    onTimeUpdate: (event) => {
      if (end.current !== null && event.currentTarget.currentTime >= end.current) stop();
    },
    // 鍵盤的播放鍵、拔掉耳機也會暫停。事件晚一步才到，已經在播下一句時不算
    onPause: (event) => {
      if (event.currentTarget.paused) setPlaying(null);
    },
    onEnded: stop,
    onError: stop,
  };

  return { audioProps, playing, play, stop, release };
}
