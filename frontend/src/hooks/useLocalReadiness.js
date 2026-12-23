import { useCallback, useRef, useState } from 'react';
import { api } from '../services/api';

/**
 * 這台電腦能不能用這個本機的模型轉錄，以及裝置選單（後端 GET /setting/local-models/readiness，#11、#406）。
 *
 * 答案留在這裡（TranscriptionContext 包住所有頁面，換頁不會清掉），什麼時候問由轉錄頁決定：每次進到轉錄頁、換模型時
 * 呼叫 check。所以在設定頁下載完模型權重，回到轉錄頁就看得到；第一次問不到（伺服器還沒準備好）的，回來也會再問。
 *
 * 回傳 [readiness, check]：
 * - readiness：這個模型最近一次問到的答案；還沒問到、問不到時是 null，呈現方式見 utils/localReadiness.js。重問的期間
 *   沿用上一次的答案：畫面不閃，裝置選單與選好的裝置照舊。
 * - check：問一次，只採用最後一次問的答案；model 是 null（選的不是本機）時不問。換模型時是新的函式。
 */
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
