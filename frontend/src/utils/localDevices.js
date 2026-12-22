/**
 * 轉錄頁的「裝置」選單（#406）：選本機時，模型旁邊列出這台電腦的顯卡與 CPU，使用者替這個任務選用哪一個
 * （GLOSSARY「裝置」）。清單與偵測的預設來自就緒檢查（後端 GET /setting/local-models/readiness 的 devices 與
 * default_device），換裝置不必重問。
 *
 * 使用者沒改過時，每次照偵測的結果預選；改過才記住（utils/lastSelection.js），記住的裝置跑不了（停用、或已經不在
 * 這台電腦上）時改回偵測的結果（#402 Q17）。所以記住的是「使用者選的」，沒改過是 null，偵測出的預設不存：驅動修好
 * 之後，沒改過的人下次自動回到顯卡。和供應商、模型的 resolveSelection（utils/providerList.js）同一個形狀。
 *
 * Docker 模式不顯示選單（#402 Q14）：就緒檢查回 checked: false，這裡就沒有裝置，送出的請求不帶裝置。
 */

/** 選單上的裝置 [{ id, kind, label, available, unavailable_reason, vram_notice }]；沒有查、還沒問到時是空陣列。 */
const devicesOf = (readiness) => (readiness?.checked ? readiness.devices ?? [] : []);

/**
 * 實際用的裝置識別（例如 'cpu'）：chosen 是使用者選過的（沒改過是 null），用得了就用它，否則用偵測的結果。
 * 顯卡和 CPU 都用不了、沒有查或還沒問到時是 null。
 */
export function resolveDevice(readiness, chosen) {
  const usable = devicesOf(readiness).find((device) => device.id === chosen && device.available);
  return usable ? usable.id : (readiness?.checked ? readiness.default_device ?? null : null);
}

/** 選單的選項 [{ value, label, disabled }]，照後端的順序（能用的顯卡 → CPU → 停用的）；用不了的停用並寫原因（Q23）。 */
export const deviceOptions = (readiness) =>
  devicesOf(readiness).map((device) => ({
    value: device.id,
    label: device.available ? device.label : `${device.label}（${device.unavailable_reason}）`,
    disabled: !device.available,
  }));

/** 這個裝置的顯卡記憶體提示（只提示、不擋，#11 Q2）；CPU、記憶體夠或沒有這個裝置時是 null。 */
export const deviceNotice = (readiness, deviceId) =>
  devicesOf(readiness).find((device) => device.id === deviceId)?.vram_notice ?? null;
