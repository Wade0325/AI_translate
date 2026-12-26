import { PAGES } from '../constants/pages';

export const CONNECTION = Object.freeze({
  LOST: 'lost',
  UNREACHABLE: 'unreachable',
});

const COPY = Object.freeze({
  [CONNECTION.LOST]: {
    label: '重新連線中',
    reason: '和伺服器的連線中斷了',
    nextStep: '連線中斷不會停止任務，不必重新轉錄。重新連上之後，這裡會接著顯示進度與結果。',
    links: [],
  },
  [CONNECTION.UNREACHABLE]: {
    label: '連不上伺服器',
    reason: '連不上伺服器，Mimiji 可能已經關閉',
    nextStep: '請重新開啟 Mimiji（免安裝版是 Mimiji.exe；關掉它的黑色視窗就會停止）。'
      + `重新開啟之後，這裡會自動接回任務；也可以到${PAGES.tasks.zhName}頁或${PAGES.history.zhName}查看。`,
    links: [
      { label: `${PAGES.tasks.zhName}頁`, to: PAGES.tasks.path },
      { label: PAGES.history.zhName, to: PAGES.history.path },
    ],
  },
});

export function connectionLost(file, connection) {
  return { ...file, connection };
}

export function connectionRestored(file) {
  // eslint-disable-next-line no-unused-vars -- 拿掉連線中斷的記號
  const { connection, ...rest } = file;
  return rest;
}

export function describeConnection(connection) {
  return COPY[connection] ?? null;
}
