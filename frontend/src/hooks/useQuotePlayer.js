import { useCallback, useRef, useState } from 'react';
import { api } from '@/services/api';

/**
 * 播放會議紀錄裡的一句原話（#443）：從那一句開始，播到它結束就停；一次只播一句。把 audioProps 展開到一個 <audio> 上。
 *
 * playing 是正在播的那一句的 key（畫面上的每一句各有一個），沒有在播是 null。
 */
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
    // 上一次讀不到的，同一個網址也要重新讀
    if (audio.getAttribute('src') !== url || audio.error) audio.setAttribute('src', url);
    end.current = quote.end;
    audio.currentTime = quote.start;
    setPlaying(key);
    audio.play().catch((error) => {
      // 換一句或停下時，上一次的 play() 會被打斷，不是播不出來
      if (error.name !== 'AbortError') setPlaying((now) => (now === key ? null : now));
    });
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

  return { audioProps, playing, play, stop };
}
