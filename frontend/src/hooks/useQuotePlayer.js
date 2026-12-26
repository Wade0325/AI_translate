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
    if (audio.getAttribute('src') !== url) audio.setAttribute('src', url);
    end.current = quote.end;
    audio.currentTime = quote.start;
    setPlaying(key);
    // 換一句時，上一次的 play() 會被打斷；讀不到音檔時 <audio> 自己會再發 error 事件
    audio.play().catch(() => {});
  }, []);

  const audioProps = {
    ref: audioRef,
    preload: 'none',
    onTimeUpdate: (event) => {
      if (end.current !== null && event.currentTarget.currentTime >= end.current) stop();
    },
    onEnded: stop,
    onError: stop,
  };

  return { audioProps, playing, play, stop };
}
