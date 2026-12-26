import { formatClock } from './formatters';

const NEXT_STEP = '從這裡起有一段聲音沒有對應的轉錄結果，模型可能提早停止了輸出。請聽一下原音檔的這一段：'
  + '只是音樂或環境音就不必理會；有說話的話，可以把這一段剪成另一個檔案再轉錄。';

export function describeTailLoss(seconds) {
  if (seconds === null || seconds === undefined) return null;
  return { reason: `從 ${formatClock(seconds)} 起可能沒有轉錄到`, nextStep: NEXT_STEP };
}
