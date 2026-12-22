import { describe, expect, it } from 'vitest';
import {
  allowedProcessingMode,
  alternativeProvider,
  billedPerToken,
  checksTranscribingMachine,
  disabledReasonsFor,
  missingApiKey,
  modelSupports,
  modelForProvider,
  modelOptions,
  processingModeNote,
  providerOptions,
  providerTestRequest,
  requiresApiKey,
  resolveSelection,
  uploadNotice,
  userTextNote,
  withModel,
  withProvider,
} from './providerList.js';

// 後端 GET /providers 回的形狀，只留測試用得到的欄位
const PROVIDERS = [
  {
    provider: 'google',
    label: 'Gemini',
    requires_api_key: true,
    checks_transcribing_machine: false,
    upload_notice: { text: '音檔會上傳到 Google。', terms_url: 'https://ai.google.dev/gemini-api/terms' },
    models: [
      { model: 'gemini-3.5-flash', label: 'gemini-3.5-flash', capabilities: {} },
      { model: 'gemini-2.5-pro', label: 'gemini-2.5-pro', capabilities: {} },
    ],
  },
  {
    provider: 'local',
    label: '本機',
    requires_api_key: false,
    checks_transcribing_machine: true,
    upload_notice: null,
    models: [
      { model: 'moss-align', label: 'MOSS-Transcribe-Diarize', capabilities: {} },
      { model: 'vibevoice-qwen3-asr', label: 'VibeVoice + Qwen3-ASR（舊版）', capabilities: {} },
    ],
  },
];

describe('modelForProvider：選了供應商之後用哪個模型', () => {
  it('想用的模型（例如轉錄頁上次選的模型）屬於這個供應商就用它', () => {
    expect(modelForProvider(PROVIDERS, 'google', 'gemini-2.5-pro')).toBe('gemini-2.5-pro');
  });

  it('存的是別的供應商的模型時，退回這個供應商的預設模型', () => {
    expect(modelForProvider(PROVIDERS, 'google', 'moss-align')).toBe('gemini-3.5-flash');
  });

  it('存的是已經不在清單上的舊模型時，退回預設模型', () => {
    expect(modelForProvider(PROVIDERS, 'local', 'gemini-1.5-pro')).toBe('moss-align');
  });

  it('沒存過模型時用預設模型', () => {
    expect(modelForProvider(PROVIDERS, 'local', null)).toBe('moss-align');
  });

  it('清單還沒載入時沒有模型可選', () => {
    expect(modelForProvider(null, 'google', 'gemini-2.5-pro')).toBeNull();
  });
});

describe('requiresApiKey：要不要使用者的 API 金鑰（送出前檢查金鑰、有沒有「編輯 API」與金鑰欄位都照它）', () => {
  it('照端點說的：Gemini 要，本機不用', () => {
    expect([requiresApiKey(PROVIDERS, 'google'), requiresApiKey(PROVIDERS, 'local')])
      .toEqual([true, false]);
  });
});

describe('uploadNotice：選了會把音檔送出本機的供應商時，告訴使用者的事（#231 Q6）', () => {
  it('照端點說的：Gemini 有告知與條款連結，本機沒有', () => {
    expect([uploadNotice(PROVIDERS, 'google'), uploadNotice(PROVIDERS, 'local')]).toEqual([
      { text: '音檔會上傳到 Google。', termsUrl: 'https://ai.google.dev/gemini-api/terms' },
      null,
    ]);
  });

  it('清單還沒載入或查不到供應商時不顯示', () => {
    expect([uploadNotice(null, 'google'), uploadNotice(PROVIDERS, 'nope')]).toEqual([null, null]);
  });
});

describe('在這台電腦上轉錄的供應商（#11）', () => {
  it('照端點說的：本機要先問這台電腦能不能轉錄，Gemini 不用', () => {
    expect([checksTranscribingMachine(PROVIDERS, 'local'), checksTranscribingMachine(PROVIDERS, 'google')])
      .toEqual([true, false]);
  });

  it('清單還沒載入或查不到供應商時不問', () => {
    expect([checksTranscribingMachine(null, 'local'), checksTranscribingMachine(PROVIDERS, 'nope')])
      .toEqual([false, false]);
  });

  it('跑不了本機時，建議改用清單上第一個不在這台電腦上轉錄的供應商', () => {
    const localFirst = [PROVIDERS[1], PROVIDERS[0]];
    expect(alternativeProvider(localFirst)).toEqual({ value: 'google', label: 'Gemini' });
  });

  it('沒有別的供應商可以改用時是 null', () => {
    expect([alternativeProvider([PROVIDERS[1]]), alternativeProvider(null)]).toEqual([null, null]);
  });
});

describe('missingApiKey：按 Start 時缺不缺金鑰', () => {
  it('只有要金鑰的供應商才檢查：Gemini 沒存金鑰才算缺，本機不用存', () => {
    const saved = { apiKeys: ['AIza********ABCD'] };
    expect([
      missingApiKey(PROVIDERS, 'google', { apiKeys: [] }),
      missingApiKey(PROVIDERS, 'google', saved),
      missingApiKey(PROVIDERS, 'local', null),
    ]).toEqual([true, false, false]);
  });
});

describe('providerTestRequest：按「測試」送出的請求', () => {
  it('不用金鑰的供應商不帶金鑰，也不必先存過設定', () => {
    expect(providerTestRequest(PROVIDERS, 'local', null, 'moss-align'))
      .toEqual({ provider: 'local', apiKeys: [], model: 'moss-align' });
  });

  it('要金鑰的供應商帶設定頁存的金鑰（遮罩值，後端換回實際金鑰），空白的不帶', () => {
    const saved = { apiKeys: ['AIza********ABCD', ''] };

    expect(providerTestRequest(PROVIDERS, 'google', saved, 'gemini-2.5-pro')).toEqual({
      provider: 'google', apiKeys: ['AIza********ABCD'], model: 'gemini-2.5-pro',
    });
  });

  it('轉錄頁的「測試 API」帶裝置選單上選的裝置（#406），設定頁沒有裝置選單、不帶', () => {
    expect(providerTestRequest(PROVIDERS, 'local', null, 'moss-align', 'cpu'))
      .toEqual({ provider: 'local', apiKeys: [], model: 'moss-align', device: 'cpu' });
    expect(providerTestRequest(PROVIDERS, 'local', null, 'moss-align', null))
      .toEqual({ provider: 'local', apiKeys: [], model: 'moss-align' });
  });

  it('測轉錄頁模型選單上選的模型，不測資料庫裡舊版存的模型', () => {
    const saved = { apiKeys: [], model: 'moss-align' };

    expect(providerTestRequest(PROVIDERS, 'local', saved, 'vibevoice-qwen3-asr').model)
      .toBe('vibevoice-qwen3-asr');
  });

  it('沒指定模型時（設定頁的 Test Connection）測這個供應商的預設模型，也不看資料庫裡存的模型', () => {
    const saved = { apiKeys: [], model: 'vibevoice-qwen3-asr' };

    expect(providerTestRequest(PROVIDERS, 'local', saved, null).model).toBe('moss-align');
  });
});

describe('轉錄頁選的供應商與模型', () => {
  const NOTHING_CHOSEN = { provider: null, model: null };

  it('還沒選時用清單上的第一個供應商與它的預設模型', () => {
    expect(resolveSelection(PROVIDERS, NOTHING_CHOSEN))
      .toEqual({ provider: 'google', model: 'gemini-3.5-flash' });
  });

  it('選了模型就用它', () => {
    expect(resolveSelection(PROVIDERS, withModel(NOTHING_CHOSEN, 'gemini-2.5-pro')))
      .toEqual({ provider: 'google', model: 'gemini-2.5-pro' });
  });

  it('換供應商時，模型回到這個供應商的預設模型', () => {
    const chosen = withModel(NOTHING_CHOSEN, 'gemini-2.5-pro');
    expect(resolveSelection(PROVIDERS, withProvider(chosen, 'local')))
      .toEqual({ provider: 'local', model: 'moss-align' });
  });

  it('換供應商時，兩邊都有同名的模型也一樣回到預設：一個模型由供應商與模型一起識別', () => {
    const model = (id) => ({ model: id, label: id, capabilities: {} });
    const sameModelOnBoth = [
      { provider: 'local', label: '本機', models: [model('local-default'), model('shared')] },
      { provider: 'cloud', label: '雲端', models: [model('cloud-default'), model('shared')] },
    ];
    const chosen = withModel(withProvider(NOTHING_CHOSEN, 'local'), 'shared');

    expect(resolveSelection(sameModelOnBoth, withProvider(chosen, 'cloud')))
      .toEqual({ provider: 'cloud', model: 'cloud-default' });
  });

  it('清單還沒載入時什麼都沒選', () => {
    expect(resolveSelection(null, NOTHING_CHOSEN)).toEqual({ provider: null, model: null });
  });

  it('上次選的供應商已經不在清單上時，和還沒選一樣用第一個供應商與它的預設模型', () => {
    expect(resolveSelection(PROVIDERS, { provider: 'openai', model: 'whisper-1' }))
      .toEqual({ provider: 'google', model: 'gemini-3.5-flash' });
  });

  it('清單還沒載入時，上次選的供應商也先不算，載入後才照清單確認', () => {
    expect(resolveSelection(null, { provider: 'local', model: 'moss-align' }))
      .toEqual({ provider: null, model: null });
  });
});

describe('選單的選項', () => {
  it('供應商與模型都照清單的順序，顯示畫面上的名稱', () => {
    expect([providerOptions(PROVIDERS), modelOptions(PROVIDERS, 'local')]).toEqual([
      [{ value: 'google', label: 'Gemini' }, { value: 'local', label: '本機' }],
      [
        { value: 'moss-align', label: 'MOSS-Transcribe-Diarize' },
        { value: 'vibevoice-qwen3-asr', label: 'VibeVoice + Qwen3-ASR（舊版）' },
      ],
    ]);
  });
});

describe('處理模式依模型能力（#162）', () => {
  const GEMINI = { supports_batch: true, supports_flex: true };
  const LOCAL = { supports_batch: false, supports_flex: false };

  it('模型能力標明不支援的處理模式，modelSupports 就是 false；還沒載入時當成支援', () => {
    expect([modelSupports(GEMINI), modelSupports(LOCAL), modelSupports(null)]
      .map(({ flex, batch }) => ({ flex, batch }))).toEqual([
      { flex: true, batch: true },
      { flex: false, batch: false },
      { flex: true, batch: true },
    ]);
  });

  it('所選的模型支援時照使用者選的處理模式', () => {
    expect(['standard', 'flex', 'batch'].map((mode) => allowedProcessingMode(mode, modelSupports(GEMINI))))
      .toEqual(['standard', 'flex', 'batch']);
  });

  it('換到不支援的模型時，Flex 與批次都退回標準', () => {
    expect(['standard', 'flex', 'batch'].map((mode) => allowedProcessingMode(mode, modelSupports(LOCAL))))
      .toEqual(['standard', 'standard', 'standard']);
  });

  it('只退回不支援的那一個', () => {
    const flexOnly = modelSupports({ supports_batch: false, supports_flex: true });

    expect(['flex', 'batch'].map((mode) => allowedProcessingMode(mode, flexOnly)))
      .toEqual(['flex', 'standard']);
  });

  it('選單下方說明哪些處理模式不能用；都能用時沒有說明', () => {
    expect([
      processingModeNote(modelSupports(LOCAL)),
      processingModeNote(modelSupports({ supports_batch: false, supports_flex: true })),
      processingModeNote(modelSupports({ supports_batch: true, supports_flex: false })),
      processingModeNote(modelSupports(GEMINI)),
    ]).toEqual([
      '所選的模型不支援 Flex 與批次，只能用標準',
      '所選的模型不支援批次',
      '所選的模型不支援 Flex',
      null,
    ]);
  });
});

describe('去靜音依模型能力（#95）', () => {
  it('模型能力說不去靜音的就是 false；還沒載入時當成會去靜音', () => {
    expect([
      modelSupports({ remove_silence: true }).removeSilence,
      modelSupports({ remove_silence: false }).removeSilence,
      modelSupports(null).removeSilence,
    ]).toEqual([true, false, true]);
  });
});

describe('費用估算依模型能力（#18）', () => {
  it('按 token 計費的模型才估算費用；免費的不估；還沒載入時照樣估算，寧可多提醒可能的費用', () => {
    expect([
      billedPerToken({ pricing: 'per_token' }),
      billedPerToken({ pricing: 'free' }),
      billedPerToken(null),
    ]).toEqual([true, false, true]);
  });
});

describe('使用者文稿：只有單檔任務帶（#66）', () => {
  const TAKES_USER_TEXT = modelSupports({ accepts_user_text: true, supports_batch: true });

  it('所選的模型吃使用者文稿、處理模式是標準或 Flex 時會帶上，沒有原因', () => {
    expect(['standard', 'flex'].map((mode) => disabledReasonsFor(TAKES_USER_TEXT, mode).userText))
      .toEqual([null, null]);
  });

  it('批次不帶使用者文稿，原因寫明要改用標準或 Flex', () => {
    expect(disabledReasonsFor(TAKES_USER_TEXT, 'batch').userText)
      .toBe('批次不支援使用者文稿，送出時不會帶上；要補時間戳請改用標準或 Flex');
  });

  it('所選的模型不吃使用者文稿時，不論處理模式都寫模型不支援', () => {
    const local = modelSupports({ accepts_user_text: false, supports_batch: false });
    expect(['standard', 'batch'].map((mode) => disabledReasonsFor(local, mode).userText)).toEqual([
      '所選的模型不支援使用者文稿，送出時不會帶上',
      '所選的模型不支援使用者文稿，送出時不會帶上',
    ]);
  });

  it('提示詞的原因不受處理模式影響', () => {
    expect(disabledReasonsFor(TAKES_USER_TEXT, 'batch').prompt).toBeNull();
  });

  it('附加的視窗寫出整段一次送出的長度上限，從模型能力的單次長度算', () => {
    expect(userTextNote({ single_pass_seconds: 900, remove_silence: true })).toBe(
      '模型只替這份文稿補上時間戳，不重新轉錄；提示詞範本不會用到，補充說明照樣送出。'
      + '音檔整段一次送出，去掉靜音之後要在 15 分鐘以內；更長的請先把音檔和文稿切短。');
    expect(userTextNote({ single_pass_seconds: 1000, remove_silence: false }))
      .toContain('音檔整段一次送出，要在 16.7 分鐘以內；');
  });

  it('不分段（單次長度 0）或還不知道模型能力時，不寫長度', () => {
    const note = '模型只替這份文稿補上時間戳，不重新轉錄；提示詞範本不會用到，補充說明照樣送出。';
    expect([userTextNote({ single_pass_seconds: 0 }), userTextNote(null)]).toEqual([note, note]);
  });
});
