import { describe, expect, it } from 'vitest';
import { cpuNotice, deviceNotice, deviceOptions, resolveDevice } from './localDevices.js';

const GPU = {
  id: 'GPU-c4a26d6e', kind: 'gpu', label: '顯卡｜NVIDIA GeForce RTX 4080 SUPER（16 GB）',
  available: true, unavailable_reason: null, vram_notice: null,
};
const CPU = {
  id: 'cpu', kind: 'cpu', label: 'CPU｜Intel Core i7-12700K',
  available: true, unavailable_reason: null, vram_notice: null,
};
const CPU_WITHOUT_MEMORY = {
  ...CPU, available: false, unavailable_reason: '記憶體不夠：需要約 16 GB，Windows 看得到的只有 7.8 GB',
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
      { value: 'cpu', label: 'CPU｜Intel Core i7-12700K（記憶體不夠：需要約 16 GB，Windows 看得到的只有 7.8 GB）',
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

describe('選 CPU 時的說明（#410、#402 Q11、Q17）', () => {
  it('沒有可用顯卡的電腦：寫出這台電腦沒有可用的 NVIDIA 顯卡、本機用 CPU，以及大約要多久', () => {
    expect(cpuNotice(readiness([CPU], 'cpu'), 'cpu', false)).toEqual([
      '這台電腦沒有可用的 NVIDIA 顯卡，本機會用 CPU 轉錄，比顯卡慢很多：4 核的筆電大約要錄音長度的 1.5～2 倍時間。',
    ]);
  });

  it('有能用的顯卡、改選 CPU：第一句改成 CPU 比顯卡慢很多', () => {
    expect(cpuNotice(DESKTOP, 'cpu', false)).toEqual([
      'CPU 比顯卡慢很多：4 核的筆電大約要錄音長度的 1.5～2 倍時間。',
    ]);
  });

  it('正在用電池時加一句建議接上電源；接上電源之後就沒有這句', () => {
    const laptop = readiness([CPU], 'cpu');

    expect(cpuNotice(laptop, 'cpu', true)).toEqual([
      '這台電腦沒有可用的 NVIDIA 顯卡，本機會用 CPU 轉錄，比顯卡慢很多：4 核的筆電大約要錄音長度的 1.5～2 倍時間。',
      '正在用電池：CPU 轉錄很耗電，也會變慢，建議接上電源。',
    ]);
    expect(cpuNotice(laptop, 'cpu', false)).toHaveLength(1);
  });

  it('選顯卡時不顯示，用電池也一樣', () => {
    expect(cpuNotice(DESKTOP, GPU.id, true)).toBeNull();
  });

  it('沒有裝置選單時不顯示：Docker 模式沒有查、還沒問到或問不到', () => {
    for (const answer of [null, { checked: false, devices: [], default_device: null }]) {
      expect(cpuNotice(answer, null, true)).toBeNull();
    }
  });
});
