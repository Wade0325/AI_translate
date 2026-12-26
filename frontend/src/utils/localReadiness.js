import { deviceNotice } from './localDevices.js';

const NOTHING = { blockedReason: null, nextStep: null, warning: null };

export function readinessView(readiness, device = null) {
  if (!readiness?.checked) return NOTHING;
  const warning = deviceNotice(readiness, device);
  if (readiness.ready) return { ...NOTHING, warning };
  return {
    blockedReason: readiness.message ?? '本機現在不能轉錄',
    nextStep: readiness.reason === 'missing_weights' ? 'settings' : 'switch',
    warning,
  };
}
