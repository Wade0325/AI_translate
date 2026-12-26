/**
 * 不讓 Recharts 自己挑刻度：它的間距可能是 3,500、350,000 這種數，刻度落在 10,500、1,050,000 時，
 * formatTokensTick 只顯示得出 11k、1.1M（#160）。
 */
import { formatTokensTick } from './formatters';

const MAX_INTERVALS = 5;
const MIN_INTERVALS = 3;
const NICE_MANTISSAS = [1, 2, 5];

function smallestNiceStep(max) {
  for (let magnitude = 1; ; magnitude *= 10) {
    for (const mantissa of NICE_MANTISSAS) {
      const step = mantissa * magnitude;
      if (Math.ceil(max / step) <= MAX_INTERVALS) return step;
    }
  }
}

export function tokenAxisTicks(maxTokens) {
  const max = Number.isFinite(maxTokens) ? maxTokens : 0;
  const step = smallestNiceStep(max);
  const intervals = Math.max(MIN_INTERVALS, Math.ceil(max / step));
  return Array.from({ length: intervals + 1 }, (_, i) => i * step);
}

export function tokenAxisProps(rows) {
  const ticks = tokenAxisTicks(Math.max(0, ...rows.map((row) => row.tokens)));
  return { ticks, domain: [0, ticks.at(-1)], tickFormatter: formatTokensTick };
}
