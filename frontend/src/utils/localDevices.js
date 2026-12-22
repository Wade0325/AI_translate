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
 * 顯卡和 CPU 都用不了、或 Docker 模式沒有查時是 null。
 *
 * 就緒檢查還沒回來（或問不到，readiness 是 null）時照記住的送，沒改選過就不帶（#407）：還沒問到就按 Start 的人，
 * 不會被放到偵測的預設（例如選過 CPU 卻放到顯卡上）。記住的用不了時，後端讓任務失敗並寫原因。
 */
export function resolveDevice(readiness, chosen) {
  if (readiness == null) return chosen ?? null;
  const usable = devicesOf(readiness).find((device) => device.id === chosen && device.available);
  return usable ? usable.id : (readiness.checked ? readiness.default_device ?? null : null);
}

/** 一個裝置寫給使用者看的一行：用不了的接著寫原因（Q23）。轉錄頁的選單與設定頁的本機卡片都用它。 */
export const deviceLabel = (device) =>
  (device.available ? device.label : `${device.label}（${device.unavailable_reason}）`);

/** 選單的選項 [{ value, label, disabled }]，照後端的順序（能用的顯卡 → CPU → 停用的）；用不了的停用並寫原因（Q23）。 */
export const deviceOptions = (readiness) =>
  devicesOf(readiness).map((device) => ({
    value: device.id,
    label: deviceLabel(device),
    disabled: !device.available,
  }));

/** 這個裝置的顯卡記憶體提示（只提示、不擋，#11 Q2）；CPU、記憶體夠或沒有這個裝置時是 null。 */
export const deviceNotice = (readiness, deviceId) =>
  devicesOf(readiness).find((device) => device.id === deviceId)?.vram_notice ?? null;

/**
 * 選 CPU 時寫的速度參考值（#402 Q11）：固定的參考值，不猜這台電腦有多快。#404 的實測、單次長度與 #414 的筆電驗收
 * 之後可能會改，只寫在這裡。
 */
export const CPU_SPEED = '4 核的筆電大約要錄音長度的 1.5～2 倍時間';

/** 正在用電池時加的一句（#402 Q11）。 */
const ON_BATTERY = '正在用電池：CPU 轉錄很耗電，也會變慢，建議接上電源。';

/** 選單上實際用的裝置（resolveDevice 的結果）是 CPU。 */
export const usesCpu = (readiness, deviceId) =>
  devicesOf(readiness).find((device) => device.id === deviceId)?.kind === 'cpu';

/**
 * 選 CPU 時的說明（#410、#402 Q11、Q17）：要顯示的句子；選顯卡、沒有裝置選單時是 null。選單裡有能用的顯卡時（使用者
 * 自己改選 CPU）第一句寫 CPU 比顯卡慢很多；沒有時寫這台電腦沒有可用的 NVIDIA 顯卡。onBattery 是這台電腦正在用電池
 * （hooks/useOnBattery.js）。
 */
export function cpuNotice(readiness, deviceId, onBattery) {
  if (!usesCpu(readiness, deviceId)) return null;
  const hasUsableGpu = devicesOf(readiness).some((device) => device.kind === 'gpu' && device.available);
  const speed = hasUsableGpu
    ? `CPU 比顯卡慢很多：${CPU_SPEED}。`
    : `這台電腦沒有可用的 NVIDIA 顯卡，本機會用 CPU 轉錄，比顯卡慢很多：${CPU_SPEED}。`;
  return onBattery ? [speed, ON_BATTERY] : [speed];
}
