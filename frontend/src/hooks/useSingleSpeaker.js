import { useState } from 'react';
import { message } from 'antd';
import { api } from '../services/api';
import { saveFailureMessage } from '../utils/segmentCorrections';

/**
 * @param {string} taskUuid
 * @param {boolean} initial
 * @param {'auto' | number | null} [initialCount]
 */
export function useSingleSpeaker(taskUuid, initial, initialCount = null) {
  const [singleSpeaker, setSingleSpeaker] = useState(initial);
  const [speakerCount, setSpeakerCount] = useState(initialCount);
  const [switching, setSwitching] = useState(false);

  /** @param {boolean} single */
  const switchTo = async (single) => {
    if (switching || single === singleSpeaker) return;
    setSingleSpeaker(single);
    setSwitching(true);
    try {
      const settings = await api.transcripts.updateSettings(taskUuid, { single_speaker: single });
      setSingleSpeaker(settings.single_speaker);
      setSpeakerCount(settings.speaker_count ?? null);
    } catch (error) {
      setSingleSpeaker(!single);
      message.error(`沒有切換：${saveFailureMessage(error)}`);
    } finally {
      setSwitching(false);
    }
  };

  return { singleSpeaker, speakerCount, switching, switchTo };
}
