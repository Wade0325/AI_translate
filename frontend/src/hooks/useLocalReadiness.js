import { useCallback, useRef, useState } from 'react';
import { api } from '../services/api';

export function useLocalReadiness(model) {
  const [answer, setAnswer] = useState({ model: null, readiness: null });
  const latest = useRef(0);

  const check = useCallback(() => {
    if (!model) return;
    latest.current += 1;
    const asked = latest.current;
    const settle = (readiness) => {
      if (latest.current === asked) setAnswer({ model, readiness });
    };
    api.localModels.readiness(model).then(settle, () => settle(null));
  }, [model]);

  return [model && answer.model === model ? answer.readiness : null, check];
}
