import { useEffect, useState } from 'react';
import { useTranscription } from '../context/TranscriptionContext';
import { handedOver, stillSending, tabNumbers } from '../utils/tabNumbers';
import { setSending, useCurrentTasks } from './useCurrentTasks';

const NONE = new Set();

export function useTabNumbers() {
  const { fileList } = useTranscription();
  const { tasks, unreachable } = useCurrentTasks();
  const [known, setKnown] = useState(NONE);
  const handed = handedOver(known, fileList, tasks);
  if (handed !== known) setKnown(handed);

  const sending = stillSending(fileList, handed);
  useEffect(() => setSending(sending > 0), [sending]);

  return { numbers: tabNumbers(fileList, sending, tasks), unreachable };
}
