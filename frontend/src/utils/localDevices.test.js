import { describe, expect, it } from 'vitest';
import { deviceNotice, deviceOptions, resolveDevice } from './localDevices.js';

const GPU = {
  id: 'GPU-c4a26d6e', kind: 'gpu', label: '顯卡｜NVIDIA GeForce RTX 4080 SUPER（16 GB）',
  available: true, unavailable_reason: null, vram_notice: null,
};
const CPU = {
  id: 'cpu', kind: 'cpu', label: 'CPU｜Intel Core i7-12700K',
  available: true, unavailable_reason: null, vram_notice: null,
};
const CPU_WITHOUT_MEMORY = {
  ...CPU, available: false, unavailable_reason: '記憶體不夠：需要約 16 GB，這台電腦有 8 GB',
};

// 後端 GET /setting/local-models/readiness 回的形狀（只留裝置選單用到的欄位）
const readiness = (devices, defaultDevice) => ({ checked: true, devices, default_device: defaultDevice });
const DESKTOP = readiness([GPU, CPU], GPU.id);

describe('裝置選單選哪一個（#406、#402 Q17）', () => {
  it('使用者沒改過時，照偵測的結果預選', () => {
    expect(resolveDevice(DESKTOP, null)).toBe(GPU.id);
    expect(resolveDevice(readiness([CPU], 'cpu'), null)).toBe('cpu');
  });

  it('改過的照使用者選的', () => {
    expect(resolveDevice(DESKTOP, 'cpu')).toBe('cpu');
  });

  it('記住的裝置停用了，改回偵測的結果', () => {
    expect(resolveDevice(readiness([GPU, CPU_WITHOUT_MEMORY], GPU.id), 'cpu')).toBe(GPU.id);
  });

  it('記住的裝置不在這台電腦上了（例如換了顯卡），改回偵測的結果', () => {
    // 驅動修好之後，沒改過的人自動回到顯卡；改過、選的卻已經不在的也是
    expect(resolveDevice(readiness([CPU], 'cpu'), 'GPU-c4a26d6e')).toBe('cpu');
  });

  it('顯卡和 CPU 都用不了時沒有裝置', () => {
    expect(resolveDevice(readiness([CPU_WITHOUT_MEMORY], null), 'cpu')).toBeNull();
  });

  it('就緒檢查還沒回來（或問不到）時送使用者記住的裝置，沒改選過就不帶（#407）', () => {
    // 還沒問到就按 Start：在有顯卡的電腦上選過 CPU 的人，不會被放到顯卡上。記住的用不了時，後端讓任務失敗並寫原因
    expect(resolveDevice(null, 'cpu')).toBe('cpu');
    expect(resolveDevice(null, null)).toBeNull();
    expect(deviceOptions(null)).toEqual([]);
  });

  it('Docker 模式沒有查：沒有裝置，選單也沒有選項', () => {
    const docker = { checked: false, devices: [], default_device: null };

    expect(resolveDevice(docker, 'cpu')).toBeNull();
    expect(deviceOptions(docker)).toEqual([]);
  });
});

describe('裝置選單的選項（Q23）', () => {
  it('照後端的順序列出，用不了的停用並寫原因', () => {
    expect(deviceOptions(readiness([GPU, CPU_WITHOUT_MEMORY], GPU.id))).toEqual([
      { value: GPU.id, label: '顯卡｜NVIDIA GeForce RTX 4080 SUPER（16 GB）', disabled: false },
      { value: 'cpu', label: 'CPU｜Intel Core i7-12700K（記憶體不夠：需要約 16 GB，這台電腦有 8 GB）',
        disabled: true },
    ]);
  });

  it('顯卡記憶體的提示跟著所選的那張顯卡，選 CPU 時沒有', () => {
    const small = { ...GPU, vram_notice: '顯卡記憶體 8 GB 沒有測過' };
    const answer = readiness([small, CPU], small.id);

    expect(deviceNotice(answer, small.id)).toBe('顯卡記憶體 8 GB 沒有測過');
    expect(deviceNotice(answer, 'cpu')).toBeNull();
    expect(deviceNotice(answer, null)).toBeNull();
  });
});
