// @ts-nocheck
/**
 * 統一的後端 API 客戶端：集中 baseURL 與錯誤格式，endpoint 變更時只改此檔。
 */

const BASE_URL = import.meta.env.VITE_API_BASE_URL || '/api/v1';

const wsProtocol =
  typeof window !== 'undefined' && window.location.protocol === 'https:'
    ? 'wss:'
    : 'ws:';
const wsHost = typeof window !== 'undefined' ? window.location.host : '';

const DEFAULT_WS_BASE =
  import.meta.env.VITE_WS_BASE_URL || `${wsProtocol}//${wsHost}/api/v1/ws`;
const DEFAULT_WS_BATCH_BASE =
  import.meta.env.VITE_WS_BATCH_URL ||
  `${wsProtocol}//${wsHost}/api/v1/batch/ws`;

export class ApiError extends Error {
  constructor(status, message, payload) {
    super(message || `Request failed with status ${status}`);
    this.name = 'ApiError';
    this.status = status;
    this.payload = payload;
  }
}

async function request(path, { method = 'GET', body, headers, ...rest } = {}) {
  const init = {
    method,
    headers: { ...(headers || {}) },
    ...rest,
  };

  if (body instanceof FormData) {
    init.body = body;
  } else if (body !== undefined && body !== null) {
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(body);
  }

  const res = await fetch(`${BASE_URL}${path}`, init);

  if (!res.ok) {
    let payload = null;
    try {
      payload = await res.json();
    } catch {
      /* response body may not be JSON */
    }
    const message = payload?.detail || payload?.message || res.statusText;
    throw new ApiError(res.status, message, payload);
  }

  if (res.status === 204) return null;
  const ct = res.headers.get('content-type') || '';
  return ct.includes('application/json') ? res.json() : res.text();
}

export const api = {
  upload(formData) {
    return request('/upload', { method: 'POST', body: formData });
  },
  /** 上傳收的格式與大小上限：{ formats: [{ extension, label, kind }], max_bytes }（utils/uploadLimits.js） */
  uploadLimits() {
    return request('/upload/limits');
  },
  transcription: {
    cancel(fileUid) {
      return request(`/transcription/${fileUid}/cancel`, { method: 'POST' });
    },
  },
  /** 供應商、它們的模型與每個模型的模型能力 */
  providers() {
    return request('/providers');
  },
  /** app 的版本號：{ version }；免安裝版是發布的 tag，從原始碼執行時是 dev */
  version() {
    return request('/version');
  },
  /** 設定頁「複製診斷資訊」：{ text }，回報問題時貼進 GitHub Issue；不含檔名、金鑰、路徑與轉錄內容 */
  diagnostics() {
    return request('/diagnostics');
  },
  history: {
    list({ page = 1, pageSize = 10, keyword, status, mode } = {}) {
      const params = new URLSearchParams({
        page: String(page),
        page_size: String(pageSize),
      });
      if (keyword) params.append('keyword', keyword);
      if (status) params.append('status', status);
      if (mode === 'batch') params.append('is_batch', 'true');
      else if (mode === 'regular') params.append('is_batch', 'false');
      return request(`/history?${params.toString()}`);
    },
    stats() {
      return request('/history/stats');
    },
    /** Billing 頁與轉錄頁費用估算的用量彙總：每日、各模型、計費表 */
    usage({ days = 180 } = {}) {
      return request(`/history/usage?days=${days}`);
    },
    /** 單一任務的任務紀錄（不帶轉錄結果）；查不到時丟 404 的 ApiError */
    get(taskUuid) {
      return request(`/history/${taskUuid}`);
    },
    delete(taskUuid) {
      return request(`/history/${taskUuid}`, { method: 'DELETE' });
    },
    /**
     * 以一種輸出格式下載轉錄結果（fmt: lrc | srt | vtt | txt），回傳純文字內容。version 是 corrected
     * （校正後版本）或 original（原始轉錄）；沒給時後端給校正後版本（#346）
     */
    async downloadTranscript(taskUuid, fmt, { version } = {}) {
      const query = version ? `?${new URLSearchParams({ version })}` : '';
      const res = await fetch(`${BASE_URL}/history/${taskUuid}/download/${fmt}${query}`);
      if (!res.ok) {
        let payload = null;
        try {
          payload = await res.json();
        } catch {
          /* ignore */
        }
        const message = payload?.detail || res.statusText;
        throw new ApiError(res.status, message, payload);
      }
      return res.text();
    },
    activeSingle({ hours = 6 } = {}) {
      return request(`/history/active?hours=${hours}`);
    },
  },
  /** 校正頁讀的轉錄結果（#347）與寫入的校正（#348） */
  transcripts: {
    /**
     * 片段（含逐字時間）、保留音檔在不在，以及能不能校正（不能時帶原因 uncorrectable_reason）；
     * 找不到任務時丟 404 的 ApiError
     */
    get(taskUuid) {
      return request(`/transcripts/${taskUuid}`);
    },
    /** 保留音檔的網址，給 <audio> 播放；支援 Range，播放器可以拖曳 */
    audioUrl(taskUuid) {
      return `${BASE_URL}/transcripts/${taskUuid}/audio`;
    },
    /**
     * 改一個片段（#341）：body 帶 text、speaker、review_state 其中一個或多個，沒帶的不改；text 是空字串就是刪掉
     * 這個片段。回 { operation_id, segment }：片段的新內容，與這次記下的校正紀錄的操作編號（沒有記任何一筆時是 null）
     */
    correctSegment(taskUuid, segKey, body) {
      return request(`/transcripts/${taskUuid}/segments/${encodeURIComponent(segKey)}`, { method: 'PATCH', body });
    },
    /**
     * 全部取代（#356）：把校正後版本裡每一處 find 換成 replacement（英文不分大小寫，不支援正規表示式），刪掉的片段
     * 不改。回 { operation_id, changed_segments, occurrences, segments }：實際改到的片段數與處數，以及那些片段的新內容；
     * 一個片段都沒有改到時 operation_id 是 null
     */
    replaceAll(taskUuid, find, replacement) {
      return request(`/transcripts/${taskUuid}/replace-all`, { method: 'POST', body: { find, replacement } });
    },
    /**
     * 復原一次操作（#341）：回 { restored, skipped, operation_id, segments, speaker_names }，segments 是那次操作改到的
     * 片段的新內容，speaker_names 是復原之後這個任務的說話者名稱（#359）
     */
    undo(taskUuid, operationId) {
      return request(`/transcripts/${taskUuid}/operations/${operationId}/undo`, { method: 'POST' });
    },
    /**
     * 一次改很多個片段的確認狀態（#349）：現在的確認狀態是 onlyIf 的片段改成 reviewState（null 是沒有確認狀態），
     * 在同一個交易裡做完；segKeys 不給時看這個任務的全部片段。不是校正，不留校正紀錄。回
     * { changed, seg_keys }：實際改到的片段（依片段的順序）
     *
     * @param {string} taskUuid
     * @param {{ reviewState: string | null, onlyIf: string | null, segKeys?: string[] }} change
     */
    changeReviewStates(taskUuid, { reviewState, onlyIf, segKeys }) {
      const body = { review_state: reviewState, only_if: onlyIf, ...(segKeys ? { seg_keys: segKeys } : {}) };
      return request(`/transcripts/${taskUuid}/review-states`, { method: 'PATCH', body });
    },
    /**
     * 把這位說話者全部換成另一位（#354）：fromSpeaker 是 null 時換的是沒有說話者的片段。回
     * { operation_id, changed, segments }：整批復原用的操作編號（一個片段都沒改到時是 null）、改到幾個片段，與它們的新內容
     */
    reassignSpeaker(taskUuid, fromSpeaker, toSpeaker) {
      return request(`/transcripts/${taskUuid}/speakers/reassign`, {
        method: 'POST',
        body: { from_speaker: fromSpeaker, to_speaker: toSpeaker },
      });
    },
    /**
     * 替一個說話者編號設定或清掉說話者名稱（#359）：name 是空字串時清掉。算一次校正，可以復原。回
     * { operation_id, speaker, name, speaker_names }：操作編號（名稱沒變時是 null）與這個任務現在的說話者名稱。
     * 另一位說話者已經用了這個名稱時丟 409 的 ApiError，訊息寫明是哪一位
     */
    setSpeakerName(taskUuid, speaker, name) {
      return request(`/transcripts/${taskUuid}/speakers/${encodeURIComponent(speaker)}/name`, {
        method: 'PUT',
        body: { name },
      });
    },
    /** 改任務的設定（#354）：{ single_speaker } 切換整份當成同一位說話者。不算校正。回改完之後的設定 */
    updateSettings(taskUuid, settings) {
      return request(`/transcripts/${taskUuid}`, { method: 'PATCH', body: settings });
    },
    /**
     * 一個片段的歷程（#355）：{ seg_key, original_text, original_speaker, records }，records 是文字與說話者的每一筆
     * 校正紀錄，舊的在前，每一筆帶著操作編號與那次操作改到幾個片段（operation_segment_count）
     */
    correctionRecords(taskUuid, segKey) {
      return request(`/transcripts/${taskUuid}/segments/${encodeURIComponent(segKey)}/correction-records`);
    },
  },
  batch: {
    tasks() {
      return request('/batch/tasks');
    },
    recover(batchId, body = {}) {
      return request(`/batch/${batchId}/recover`, { method: 'POST', body });
    },
    dismiss(batchId) {
      return request(`/batch/${batchId}/dismiss`, { method: 'POST' });
    },
  },
  vad: {
    /** 去靜音與切點預覽（開發者工具）有沒有開：{ enabled } */
    enabled() {
      return request('/vad/enabled');
    },
    test({ filename, originalFilename, includeSplit = true }) {
      return request('/vad/test', {
        method: 'POST',
        body: {
          filename,
          original_filename: originalFilename,
          include_split: includeSplit,
        },
      });
    },
  },
  localModels: {
    /** 免安裝模式的本機模型權重狀態（GPU、各 repo 下載進度） */
    status() {
      return request('/setting/local-models/status');
    },
    /**
     * 轉錄頁選本機時先問的事（#11）：現在能不能用這個模型轉錄，不能時的原因與 reason，以及顯卡
     * 記憶體的提示；Docker 模式回 checked: false。內容怎麼呈現見 utils/localReadiness.js
     */
    readiness(model) {
      return request(`/setting/local-models/readiness?model=${encodeURIComponent(model)}`);
    },
    /** 這台電腦是不是正在用電池：{ on_battery }（#410）；轉錄頁選 CPU 時問，見 hooks/useOnBattery.js */
    power() {
      return request('/setting/local-models/power');
    },
    /** 啟動（或續傳）權重下載；model 省略＝預設模型所需，'all'＝含選用模型 */
    download(model) {
      const query = model ? `?model=${encodeURIComponent(model)}` : '';
      return request(`/setting/local-models/download${query}`, { method: 'POST' });
    },
  },
  /** 設定頁「資料與隱私」：資料放在哪、保留音檔的設定與用量（#231 Q1、Q7） */
  localData: {
    get() {
      return request('/local-data');
    },
    /** 立即刪除全部保留音檔：{ deleted, failed } */
    deleteRetainedAudio() {
      return request('/local-data/retained-audio', { method: 'DELETE' });
    },
  },
  settings: {
    getProvider(provider) {
      return request(`/setting/models/${provider}`);
    },
    saveProvider(payload) {
      return request('/setting/models', { method: 'POST', body: payload });
    },
    testProvider(payload) {
      return request('/setting/test', { method: 'POST', body: payload });
    },
    defaultPrompt() {
      return request('/setting/default-prompt');
    },
  },
};

export const WS_URLS = {
  transcription: (id) => `${DEFAULT_WS_BASE}/${id}`,
  /** 連線中斷之後接回這個檔案已經送出的單檔任務（#280）：連上就先收到任務現在的狀態 */
  reattach: (id, taskUuid) => `${DEFAULT_WS_BASE}/${id}/tasks/${taskUuid}`,
  batch: (id) => `${DEFAULT_WS_BATCH_BASE}/${id}`,
  /** 連線中斷之後用畫面自己產生的 batch_id 接回這一批（#286）：連上就先收到批次現在的狀態 */
  batchReattach: (id) => `${DEFAULT_WS_BATCH_BASE}/${id}/reattach`,
};
