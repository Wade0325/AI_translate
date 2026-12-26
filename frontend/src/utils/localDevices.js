const devicesOf = (readiness) => (readiness?.checked ? readiness.devices ?? [] : []);

export function resolveDevice(readiness, chosen) {
  if (readiness == null) return chosen ?? null;
  const usable = devicesOf(readiness).find((device) => device.id === chosen && device.available);
  return usable ? usable.id : (readiness.checked ? readiness.default_device ?? null : null);
}

export const deviceLabel = (device) =>
  (device.available ? device.label : `${device.label}（${device.unavailable_reason}）`);

export const deviceOptions = (readiness) =>
  devicesOf(readiness).map((device) => ({
    value: device.id,
    label: deviceLabel(device),
    disabled: !device.available,
  }));

export const deviceNotice = (readiness, deviceId) =>
  devicesOf(readiness).find((device) => device.id === deviceId)?.vram_notice ?? null;

const ON_BATTERY = '正在用電池：CPU 轉錄很耗電，也會變慢，建議接上電源。';

export const usesCpu = (readiness, deviceId) =>
  devicesOf(readiness).find((device) => device.id === deviceId)?.kind === 'cpu';

export function cpuNotice(readiness, deviceId, onBattery) {
  if (!usesCpu(readiness, deviceId)) return null;
  const hasUsableGpu = devicesOf(readiness).some((device) => device.kind === 'gpu' && device.available);
  const slower = hasUsableGpu
    ? 'CPU 比顯卡慢很多。'
    : '這台電腦沒有可用的 NVIDIA 顯卡，本機會用 CPU 轉錄，比顯卡慢很多。';
  return onBattery ? [slower, ON_BATTERY] : [slower];
}
