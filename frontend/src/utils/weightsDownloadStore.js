/**
 * 預設模型的模型權重下載（後端 GET /setting/local-models/status 與 POST /setting/local-models/download），整個 app
 * 共用一份（#425）：伺服器上同時只有一個下載，在哪一頁按的都是它，每一頁看到的進度也一樣。進度怎麼寫見 weightsDownload.js。
 *
 * 有人在看才問：每多一處用到就問一次最新的狀態，下載中每隔幾秒再問一次；看的人都走了就停下，也不留狀態，下次打開時從頭問。
 * 不碰 React 與網路：怎麼問（load）、怎麼開始下載（start）與計時器由呼叫端傳進來，hooks/useWeightsDownload.js 接到
 * 畫面上。
 */

/** 下載中，每隔多久再問一次進度。 */
const POLL_MS = 2000;

/**
 * @typedef {{
 *   status: import('../services/api').LocalModelsStatus | null,
 *   starting: boolean,
 *   startError: string | null,
 * }} WeightsDownload
 *   status 是最近一次問到的狀態，還沒問到、第一次就問不到時是 null；starting 是按了下載、還在等伺服器開始；startError 是
 *   不能開始的原因（例如磁碟空間不足），再按一次就清掉。下載到一半失敗的原因在 status.download.error
 */

/** @type {WeightsDownload} */
const UNKNOWN = { status: null, starting: false, startError: null };

/**
 * @param {{
 *   load: () => Promise<import('../services/api').LocalModelsStatus>,
 *   start: () => Promise<unknown>,
 *   schedule?: typeof setTimeout,
 *   cancel?: typeof clearTimeout,
 * }} deps
 */
export function createWeightsDownloadStore({ load, start, schedule = setTimeout, cancel = clearTimeout }) {
  let state = UNKNOWN;
  let timer = null;
  // 第幾次問的、已經採用到第幾次問的：先問的比較慢回來時，不蓋掉後問的
  let asked = 0;
  let answered = 0;
  /** @type {Set<() => void>} */
  const listeners = new Set();

  /** @param {Partial<WeightsDownload>} fields */
  const update = (fields) => {
    if (!listeners.size) return; // 看的人都走了之後才有結果：不留
    state = { ...state, ...fields };
    listeners.forEach((listener) => listener());
  };

  async function refresh() {
    asked += 1;
    const turn = asked;
    try {
      const status = await load();
      if (turn > answered) {
        answered = turn;
        update({ status });
      }
    } catch {
      // 一時問不到：留著上次的狀態，下載中照樣再問
    }
    cancel(timer);
    if (state.status?.download?.state === 'downloading') timer = schedule(refresh, POLL_MS);
  }

  return {
    getSnapshot: () => state,
    /** @param {() => void} listener */
    subscribe(listener) {
      listeners.add(listener);
      refresh();
      return () => {
        listeners.delete(listener);
        if (listeners.size) return;
        cancel(timer);
        state = UNKNOWN;
      };
    },
    /** 開始下載；沒下載完的接著下載，已經在下載時不會再開一個（由伺服器擋）。 */
    async download() {
      update({ starting: true, startError: null });
      try {
        await start();
        await refresh();
      } catch (error) {
        update({ startError: error.message });
      } finally {
        update({ starting: false });
      }
    },
  };
}
