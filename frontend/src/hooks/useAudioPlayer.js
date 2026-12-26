import { useCallback, useEffect, useRef, useState } from 'react';

/**
 * 播放時每一格畫面讀一次目前的時間（timeupdate 一秒只有約 4 次，逐字標示會一頓一頓的）
 *
 * @param {number} [initialSeconds]
 */
export function useAudioPlayer(initialSeconds = 0) {
  const [startSeconds] = useState(initialSeconds);
  /** @type {import('react').RefObject<HTMLAudioElement | null>} */
  const audioRef = useRef(null);
  const [playing, setPlaying] = useState(false);
  const [time, setTime] = useState(startSeconds);
  const [duration, setDuration] = useState(/** @type {number | null} */ (null));
  const [rate, setRateState] = useState(1);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    // 音檔還沒讀到也可以先設，瀏覽器讀到之後從那裡開始
    if (audioRef.current && startSeconds > 0) audioRef.current.currentTime = startSeconds;
  }, [startSeconds]);

  useEffect(() => {
    if (!playing) return undefined;
    let frame = 0;
    const tick = () => {
      if (audioRef.current) setTime(audioRef.current.currentTime);
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [playing]);

  const readDuration = useCallback((event) => {
    const value = event.currentTarget.duration;
    if (Number.isFinite(value) && value > 0) setDuration(value);
  }, []);

  const audioProps = {
    onPlay: () => setPlaying(true),
    onPause: () => setPlaying(false),
    onEnded: () => setPlaying(false),
    onLoadedMetadata: readDuration,
    onDurationChange: readDuration,
    onTimeUpdate: (event) => setTime(event.currentTarget.currentTime),
    onError: () => {
      setPlaying(false);
      setFailed(true);
    },
  };

  const play = useCallback(() => {
    // 音檔讀不到時，<audio> 自己會再發 error 事件
    audioRef.current?.play().catch(() => {});
  }, []);

  const toggle = useCallback(() => {
    const audio = audioRef.current;
    if (!audio) return;
    if (audio.paused) play();
    else audio.pause();
  }, [play]);

  const seek = useCallback((t, { andPlay = false } = {}) => {
    const audio = audioRef.current;
    if (!audio) return;
    audio.currentTime = t;
    setTime(t);
    if (andPlay) play();
  }, [play]);

  const skip = useCallback((seconds) => {
    const audio = audioRef.current;
    if (!audio) return;
    const end = Number.isFinite(audio.duration) ? audio.duration : Infinity;
    const t = Math.min(Math.max(audio.currentTime + seconds, 0), end);
    audio.currentTime = t;
    setTime(t);
  }, []);

  const setRate = useCallback((value) => {
    const audio = audioRef.current;
    if (audio) {
      // 瀏覽器重新載入音檔時會把 playbackRate 換回預設值
      audio.defaultPlaybackRate = value;
      audio.playbackRate = value;
    }
    setRateState(value);
  }, []);

  return { audioRef, audioProps, playing, time, duration, rate, failed, toggle, seek, skip, setRate };
}
