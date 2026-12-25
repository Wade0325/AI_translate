// @ts-nocheck
import { describe, expect, it } from 'vitest';
import {
  buildBatchPayload,
  buildSinglePayload,
  followsGlobalPrompt,
  forRetranscription,
  globalSettingsPatch,
  promptToSend,
  requestDefaults,
} from './transcribeRequest.js';

// 轉錄頁按 Start 時的設定：全域預設（含全域提示詞）與所選的模型支援的輸入
const DEFAULTS = { sourceLang: 'ja-JP', speakerCount: 'auto', serviceTier: null, prompt: '人名照寫：佐藤' };
const TAKES_PROMPT = { prompt: true, userText: true, batch: true };
const NO_PROMPT = { prompt: false, userText: false, batch: false };

// 剛加進來、沒動過每檔設定的檔案
const untouched = (overrides = {}) => ({ uid: 'f1', name: 'a.wav', ...overrides });

function singlePayload({ file = untouched(), defaults = DEFAULTS, supports = TAKES_PROMPT } = {}) {
  return buildSinglePayload({
    serverFilename: 'srv-a.wav', file, provider: 'google', model: 'gemini-2.5-flash',
    defaults, supports, sessionId: 's1',
  });
}

const singlePrompt = (options) => singlePayload(options).prompt;

describe('單檔任務帶的裝置（#406）', () => {
  it('沒有裝置（不是本機、Docker 模式、還沒問到）時帶 null，後端照偵測的結果', () => {
    expect(singlePayload().device).toBeNull();
  });
});

// 送出的提示詞是補充說明：後端把它接在設定頁存的提示詞範本後面，範本由後端從設定讀（#144）
describe('單檔任務送出的提示詞（補充說明）', () => {
  it('沒有自己設定提示詞的檔案，帶全域提示詞（不必先按 Apply to All）', () => {
    expect(singlePrompt()).toBe('人名照寫：佐藤');
  });

  it('自己設定了提示詞的檔案，帶自己的', () => {
    expect(singlePrompt({ file: untouched({ prompt: '這個檔案是關西腔' }) })).toBe('這個檔案是關西腔');
  });

  it('自己的提示詞清空（只剩空白也算）就回到跟著全域：帶全域提示詞', () => {
    for (const cleared of ['', ' \n']) {
      expect(singlePrompt({ file: untouched({ prompt: cleared }) })).toBe('人名照寫：佐藤');
    }
  });

  it('全域與自己的都沒填時不帶（只有空白也算沒填）：後端只送提示詞範本', () => {
    for (const globalPrompt of ['', ' \n']) {
      expect(singlePrompt({ defaults: { ...DEFAULTS, prompt: globalPrompt } })).toBeNull();
    }
  });

  it('所選的模型不吃提示詞時一律不帶（#108）', () => {
    expect(singlePrompt({ supports: NO_PROMPT })).toBeNull();
    expect(singlePrompt({ supports: NO_PROMPT, file: untouched({ prompt: '這個檔案是關西腔' }) })).toBeNull();
  });
});

describe('批次送出的提示詞（補充說明）', () => {
  // 已經上傳、拿到伺服器檔名的檔案
  const uploaded = (overrides) => ({ name: 'a.wav', serverFilename: 'srv-a.wav', ...overrides });
  const batch = ({ files, defaults = DEFAULTS, supports = TAKES_PROMPT } = {}) => buildBatchPayload({
    files: files ?? [uploaded({ uid: 'f1' }), uploaded({ uid: 'f2', prompt: '這個檔案是關西腔' })],
    provider: 'google', model: 'gemini-2.5-flash', defaults, supports, sessionId: 's1',
  });

  it('每個檔案帶自己的提示詞，沒有就帶全域的', () => {
    expect(batch().files.map((f) => f.prompt)).toEqual(['人名照寫：佐藤', '這個檔案是關西腔']);
  });

  it('清空自己提示詞的檔案和單檔一樣跟著全域', () => {
    const payload = batch({
      files: [uploaded({ uid: 'f1', prompt: '' }), uploaded({ uid: 'f2', prompt: '這個檔案是關西腔' })],
    });
    expect(payload.files.map((f) => f.prompt)).toEqual(['人名照寫：佐藤', '這個檔案是關西腔']);
  });

  it('批次層級不帶提示詞：每個檔案已經帶了自己的補充說明，範本由後端讀', () => {
    // 後端拿批次層級的值補沒帶提示詞的檔案（batch_core 的 file.prompt or 批次層級）；不帶就只送範本
    const payload = batch({ defaults: { ...DEFAULTS, prompt: '' } });
    expect([payload.files.map((f) => f.prompt), 'prompt' in payload])
      .toEqual([[null, '這個檔案是關西腔'], false]);
  });

  it('所選的模型不吃提示詞時，檔案都不帶（#108）', () => {
    const payload = batch({ supports: { ...NO_PROMPT, batch: true } });
    expect([payload.files.map((f) => f.prompt), 'prompt' in payload]).toEqual([[null, null], false]);
  });

  it('不帶使用者文稿：批次不支援，檔案卡標成不會帶上（#66）', () => {
    const payload = batch({ files: [uploaded({ uid: 'f1', userSuppliedText: 'おはよう。' })] });
    expect(['user_supplied_text' in payload, 'user_supplied_text' in payload.files[0]]).toEqual([false, false]);
  });
});

describe('檔案卡顯示的提示詞', () => {
  it('跟著全域：沒有自己的提示詞（沒填過，或清空、只剩空白），套用全域設定之後也是', () => {
    const globalConfig = { language: 'ja-JP', speakerCount: 'auto' };
    expect([
      followsGlobalPrompt(untouched()),
      followsGlobalPrompt(untouched({ prompt: '這個檔案是關西腔' })),
      followsGlobalPrompt(untouched({ prompt: '' })),
      followsGlobalPrompt(untouched({ prompt: '  ' })),
      followsGlobalPrompt({ ...untouched({ prompt: '這個檔案是關西腔' }), ...globalSettingsPatch(globalConfig) }),
    ]).toEqual([true, false, true, true, true]);
  });

  it('和送出的一樣：顯示這個檔案的補充說明（自己的，沒有就是全域的）', () => {
    expect([
      promptToSend(untouched(), '人名照寫：佐藤', TAKES_PROMPT),
      promptToSend(untouched({ prompt: '這個檔案是關西腔' }), '人名照寫：佐藤', TAKES_PROMPT),
    ]).toEqual(['人名照寫：佐藤', '這個檔案是關西腔']);
  });

  it('全域與自己的都沒填時不顯示：提示詞範本每次都送，不是這個檔案的設定', () => {
    expect(promptToSend(untouched(), ' ', TAKES_PROMPT)).toBeNull();
  });
});

describe('重新轉錄', () => {
  it('上一次送了自己的提示詞，清空之後重新轉錄：卡片與送出的都是全域提示詞', () => {
    const sent = {
      ...untouched({ prompt: '這個檔案是關西腔' }),
      status: 'completed', sentPrompt: '這個檔案是關西腔', result: { txt: '上一次的結果' },
    };

    const again = forRetranscription({ ...sent, prompt: '' });

    expect([
      again.status,
      again.result,
      followsGlobalPrompt(again),
      promptToSend(again, '人名照寫：佐藤', TAKES_PROMPT),
      singlePrompt({ file: again }),
    ]).toEqual(['waiting', null, true, '人名照寫：佐藤', '人名照寫：佐藤']);
  });

  it('每檔設定的說話者人數照舊，上一次結果的人數清掉', () => {
    const done = {
      ...untouched({ speakerCount: 3 }),
      status: 'completed', result: { txt: '上一次的結果' }, resultSpeakerCount: 2, selectedSpeakerCount: 3,
    };

    const again = forRetranscription(done);

    expect([again.speakerCount, again.resultSpeakerCount, again.selectedSpeakerCount, singlePayload({ file: again }).speaker_count])
      .toEqual([3, undefined, undefined, 3]);
  });
});

describe('按 Start 時的全域預設', () => {
  const onPage = { language: 'ja-JP', speakerCount: 3, processingMode: 'standard', globalPrompt: '人名照寫：佐藤' };

  it('全域提示詞會進到送出的內容：沒有自己提示詞的檔案帶它', () => {
    const payload = singlePayload({ defaults: requestDefaults(onPage) });
    expect([payload.prompt, payload.source_lang, payload.speaker_count])
      .toEqual(['人名照寫：佐藤', 'ja-JP', 3]);
  });

  it('只有 Flex 帶 service_tier', () => {
    expect(['standard', 'flex', 'batch'].map((mode) => requestDefaults({ ...onPage, processingMode: mode }).serviceTier))
      .toEqual([null, 'flex', null]);
  });
});

describe('套用全域設定（Apply to All、Reset to global）', () => {
  it('套用之後，檔案跟著全域提示詞走：之後改的全域提示詞也會送出；語言與說話者人數照套用當下的全域值', () => {
    const globalConfig = {
      language: 'zh-TW', speakerCount: 4,
      prompt: '套用當下的全域提示詞',
    };
    const file = {
      ...untouched({ prompt: '這個檔案是關西腔', language: 'en-US', speakerCount: 1, hasOverride: true }),
      ...globalSettingsPatch(globalConfig),
    };

    const payload = singlePayload({ file, defaults: { ...DEFAULTS, prompt: '後來改過的全域提示詞' } });
    expect([payload.prompt, payload.source_lang, payload.speaker_count])
      .toEqual(['後來改過的全域提示詞', 'zh-TW', 4]);
  });
});

describe('單檔任務送出的使用者文稿（#66）', () => {
  it('所選的模型吃使用者文稿時照寫的帶上，沒附加時是 null', () => {
    expect([
      singlePayload({ file: untouched({ userSuppliedText: 'おはよう。\nこんにちは。' }) }).user_supplied_text,
      singlePayload().user_supplied_text,
    ]).toEqual(['おはよう。\nこんにちは。', null]);
  });

  it('所選的模型不吃使用者文稿時不帶', () => {
    expect(singlePayload({ file: untouched({ userSuppliedText: 'おはよう。' }), supports: NO_PROMPT })
      .user_supplied_text).toBeNull();
  });
});

describe('單檔任務送出的內容', () => {
  it('帶所選的供應商與模型，沒設定的欄位用全域預設；沒有提示詞範本的欄位（範本由後端讀）', () => {
    expect(buildSinglePayload({
      serverFilename: 'srv-a.wav', file: untouched(), provider: 'local', model: 'moss-align',
      defaults: DEFAULTS, supports: NO_PROMPT, sessionId: 's1', device: 'cpu',
    })).toEqual({
      filename: 'srv-a.wav',
      original_filename: 'a.wav',
      provider: 'local',
      model: 'moss-align',
      source_lang: 'ja-JP',
      prompt: null,
      user_supplied_text: null,
      speaker_count: 'auto',
      service_tier: null,
      session_id: 's1',
      // 裝置選單上顯示的裝置（#406）
      device: 'cpu',
      recorded_at: null,
      file_modified_at: null,
    });
  });
});

// 錄音時間由上傳端點從檔案讀出來、原樣帶回去；檔案修改時間是瀏覽器給的。合不合理由後端判斷（#441）
describe('檔案的錄音時間與修改時間', () => {
  const modified = (...date) => ({ originFileObj: new File([''], 'a.wav', { lastModified: Date.UTC(...date) }) });

  it('單檔任務各帶一個', () => {
    const payload = buildSinglePayload({
      serverFilename: 'srv-a.wav', recordedAt: '2025-03-14T10:00:00', file: untouched(modified(2025, 2, 20, 8, 15, 30, 250)),
      provider: 'google', model: 'gemini-2.5-flash', defaults: DEFAULTS, supports: TAKES_PROMPT, sessionId: 's1',
    });
    expect([payload.recorded_at, payload.file_modified_at]).toEqual(['2025-03-14T10:00:00', '2025-03-20T08:15:30.250Z']);
  });

  it('批次的每個檔案各帶各的；檔案沒有記錄音時間時帶 null', () => {
    const { files } = buildBatchPayload({
      files: [
        { uid: 'f1', name: 'a.wav', serverFilename: 'srv-a.wav', recordedAt: '2025-03-14T10:00:00', ...modified(2025, 2, 20) },
        { uid: 'f2', name: 'b.wav', serverFilename: 'srv-b.wav', recordedAt: null, ...modified(2025, 2, 21) },
      ],
      provider: 'google', model: 'gemini-2.5-flash', defaults: DEFAULTS, supports: TAKES_PROMPT, sessionId: 's1',
    });
    expect(files.map((f) => [f.recorded_at, f.file_modified_at])).toEqual([
      ['2025-03-14T10:00:00', '2025-03-20T00:00:00.000Z'],
      [null, '2025-03-21T00:00:00.000Z'],
    ]);
  });
});

describe('送出的說話者人數（#352）', () => {
  it('每檔設定的人數優先，沒設定的用全域的；選 1 人也照送', () => {
    expect([
      singlePayload({ file: untouched({ speakerCount: 1 }) }).speaker_count,
      singlePayload({ file: untouched({ speakerCount: 5 }), defaults: { ...DEFAULTS, speakerCount: 2 } }).speaker_count,
      singlePayload({ defaults: { ...DEFAULTS, speakerCount: 2 } }).speaker_count,
      singlePayload().speaker_count,
    ]).toEqual([1, 5, 2, 'auto']);
  });

  it('批次：每個檔案帶自己的人數，批次層級帶全域的', () => {
    const payload = buildBatchPayload({
      files: [
        { ...untouched({ uid: 'f1', speakerCount: 1 }), serverFilename: 'srv-a.wav' },
        { ...untouched({ uid: 'f2', name: 'b.wav' }), serverFilename: 'srv-b.wav' },
      ],
      provider: 'google', model: 'gemini-2.5-flash',
      defaults: { ...DEFAULTS, speakerCount: 3 }, supports: TAKES_PROMPT, sessionId: 's1',
    });
    expect([payload.speaker_count, payload.files.map((f) => f.speaker_count)]).toEqual([3, [1, 3]]);
    expect(payload).not.toHaveProperty('multi_speaker');
    expect(payload.files[0]).not.toHaveProperty('multi_speaker');
  });
});
