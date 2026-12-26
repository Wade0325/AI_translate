/**
 * 統一的後端 API 客戶端：集中 baseURL 與錯誤格式，endpoint 變更時只改此檔。
 *
 * 回應的型別照後端寫：backend/app/schemas/schemas.py，那裡沒有的照 backend/app/api/ 各端點回的內容。欄位的意思看後端，
 * 這裡只補看名稱看不出來的。
 */

/**
 * 上傳與供應商
 *
 * @typedef {{ filename: string, recorded_at: string | null }} UploadedFile
 *   filename 是存在伺服器上的檔名，送出任務時帶它；recorded_at 是錄音時間
 * @typedef {{ formats: { extension: string, label: string, kind: 'audio' | 'video' }[], max_bytes: number }} UploadLimits
 * @typedef {{ single_pass_seconds: number, queue: string, can_terminate: boolean, split_retry_on_failure: boolean,
 *   continuation: boolean, align_speakers_across_chunks: boolean, converge_to_speaker_count: boolean,
 *   accepts_prompt: boolean, accepts_user_text: boolean, supports_batch: boolean, supports_flex: boolean,
 *   pricing: 'per_token' | 'free', remove_silence: boolean }} ModelCapabilities 模型能力
 * @typedef {{ provider: string, label: string, requires_api_key: boolean, checks_transcribing_machine: boolean,
 *   upload_notice: { text: string, terms_url: string } | null,
 *   models: { model: string, label: string, capabilities: ModelCapabilities }[] }} Provider 供應商與它的模型
 */

/**
 * 任務紀錄、用量與批次
 *
 * @typedef {{ task_uuid: string, request_timestamp: string | null, completed_at: string | null, status: string | null,
 *   original_filename: string | null, audio_duration_seconds: number | null, model_used: string | null,
 *   source_language: string | null, total_tokens: number | null, cost: number | null, error_code: string | null,
 *   error_message: string | null, is_batch: boolean | null, session_id: string | null, file_uid: string | null,
 *   service_tier_used: string | null, tail_loss_from_seconds: number | null, correctable: boolean,
 *   has_corrections: boolean }} TaskRecord 一筆任務紀錄，不帶轉錄結果
 * @typedef {{ items: TaskRecord[], total: number, page: number, page_size: number, total_pages: number }} TaskRecordPage
 * @typedef {{ total_tasks: number, completed_tasks: number, failed_tasks: number, success_rate: number,
 *   total_cost: number, total_tokens: number, total_audio_duration_seconds: number,
 *   avg_processing_time_seconds: number }} HistoryStats
 * @typedef {{ daily: { date: string, tokens: number, cost: number, files: number }[],
 *   by_model: { model: string, tokens: number, cost: number, files: number }[],
 *   pricing: { model: string, input_text: number, input_audio: number, output_text: number }[] }} Usage
 *   pricing 是每百萬 token 多少美元
 * @typedef {{ batch_id: string, status: string, file_count: number, is_alive: boolean | null, created_at: string | null,
 *   elapsed_seconds: number | null, files: { file_uid: string, original_filename: string }[],
 *   session_id: string | null, recoverable: boolean }} BatchTask 任務頁上的一批
 * @typedef {{ batch_id: string, files: { file_uid: string, original_filename: string, status: 'COMPLETED' | 'FAILED',
 *   result: Record<string, any> | null }[] }} RecoveredBatch
 */

/**
 * 會議
 *
 * @typedef {{ task_uuid: string, seg_key: string, start: number | null, end: number | null, speaker: string | null,
 *   text: string }} MinutesCitation 一個出處；start 是 null 時找不到那個片段了，end 是 null 時播到檔案結束
 * @typedef {{ id: number, text: string, matter: string | null, assignee: string | null, due: string | null,
 *   citations: MinutesCitation[] }} MinutesItem 會議紀錄的一項；assignee 與 due 只有待辦事項有
 * @typedef {{ summary: MinutesItem[], decisions: MinutesItem[], action_items: MinutesItem[], open_items: MinutesItem[],
 *   discussion_points: MinutesItem[] }} Minutes 會議紀錄的五段
 * @typedef {{ task_uuid: string, audio_available: boolean }} MeetingFile
 * @typedef {{ id: string, title: string, held_at: string, duration_seconds: number | null,
 *   status: 'waiting' | 'organizing' | 'completed' | 'failed' | 'language_model_not_open', error_code: string | null,
 *   files: MeetingFile[], participants: string[], minutes: Minutes | null }} Meeting
 */

/**
 * 校正頁
 *
 * @typedef {import('../utils/segmentCorrections').Segment} Segment
 * @typedef {import('../utils/speakers').SpeakerNames} SpeakerNames
 * @typedef {import('../utils/reviewStates').ReviewState} ReviewState
 * @typedef {'auto' | number | null} SpeakerCount 任務記下的說話者人數；做出人數之前的任務是 null
 * @typedef {{ task_uuid: string, status: string | null, original_filename: string | null,
 *   audio_duration_seconds: number | null, audio_available: boolean, correctable: boolean,
 *   uncorrectable_reason: string | null, single_speaker: boolean, speaker_count: SpeakerCount, next_speaker: string,
 *   speaker_names: SpeakerNames, segment_count: number, segments: Segment[] }} Transcript 一個任務的轉錄結果
 */

/**
 * 去靜音與切點預覽（開發者工具）
 *
 * @typedef {{ success: boolean, task_id: string, original_filename: string, artifact_dir: string | null,
 *   speech_extraction: { success: boolean, error?: string, speech_ratio?: number, speech_duration_seconds?: number,
 *     total_duration_seconds?: number, segment_count?: number, would_use_speech_only?: boolean,
 *     segments?: { start: number, end: number }[], segments_truncated?: boolean } | null,
 *   split: { success: boolean, error?: string, split_point_seconds?: number, part1_duration_seconds?: number,
 *     part2_duration_seconds?: number } | null,
 *   error: string | null }} SplitPreview
 */

/**
 * 本機、資料與設定
 *
 * @typedef {{ id: string, kind: 'gpu' | 'cpu', label: string, available: boolean, unavailable_reason: string | null,
 *   vram_notice: string | null }} Device 裝置選單的一列
 * @typedef {{ standalone: boolean, devices: Device[], default_device: string | null, local_problem: string | null,
 *   hf_home: string, default_model: string, required_size_gb: number, optional_size_gb: number,
 *   models: { repo_id: string, downloaded: boolean, required: boolean, used_by: string[], license: string,
 *     model_card_url: string }[],
 *   all_downloaded: boolean, optional_downloaded: boolean,
 *   download: { state: 'idle' | 'downloading' | 'completed' | 'failed', target: string | null, repo_index: number,
 *     repo_count: number, current_repo: string | null, downloaded_bytes: number | null, total_bytes: number | null,
 *     error: string | null } }} LocalModelsStatus
 *   裝置、模型權重與下載進度。all_downloaded 只看預設模型要的模型權重
 * @typedef {{ checked: boolean, ready: boolean | null, reason: string | null, message: string | null,
 *   devices: Device[], default_device: string | null }} LocalReadiness 能不能用這個模型在本機轉錄
 * @typedef {{ data_folder: string | null, retained_audio: { enabled: boolean, retention_days: number, folder: string,
 *   file_count: number, total_bytes: number } }} LocalData
 * @typedef {{ provider: string, apiKeys: string[], model: string | null, prompt: string | null }} ProviderConfig
 *   設定頁存的供應商設定；apiKeys 讀回來時只有遮罩過的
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
  /**
   * @param {number} status HTTP 狀態碼
   * @param {string} [message] 後端寫給使用者看的訊息；沒有時寫狀態碼
   * @param {any} [payload] 回應的內容；不是 JSON 時是 null
   */
  constructor(status, message, payload) {
    super(message || `Request failed with status ${status}`);
    this.name = 'ApiError';
    this.status = status;
    this.payload = payload;
  }
}

/**
 * 不是成功的狀態碼時丟 ApiError；連不上時丟 fetch 的例外。
 *
 * @param {string} path 接在 baseURL 後面的路徑
 * @param {Omit<RequestInit, 'body' | 'headers'> & { body?: unknown, headers?: Record<string, string> }} [options]
 *   body 是 FormData 時照原樣送，其他的轉成 JSON
 * @returns {Promise<any>} JSON 的內容，或純文字；204 是 null
 */
async function request(path, { method = 'GET', body, headers, ...rest } = {}) {
  /** @type {RequestInit & { headers: Record<string, string> }} */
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
  /**
   * @param {FormData} formData
   * @returns {Promise<UploadedFile>}
   */
  upload(formData) {
    return request('/upload', { method: 'POST', body: formData });
  },
  /**
   * 上傳收的格式與大小上限（utils/uploadLimits.js）
   *
   * @returns {Promise<UploadLimits>}
   */
  uploadLimits() {
    return request('/upload/limits');
  },
  transcription: {
    /**
     * @param {string} fileUid
     * @returns {Promise<{ file_uid: string, cancelled: boolean, reason?: 'not-started' | 'finished' }>}
     *   沒有取消時帶原因（utils/cancelOutcome.js）
     */
    cancel(fileUid) {
      return request(`/transcription/${fileUid}/cancel`, { method: 'POST' });
    },
  },
  /**
   * 供應商、它們的模型與每個模型的模型能力
   *
   * @returns {Promise<Provider[]>}
   */
  providers() {
    return request('/providers');
  },
  /**
   * app 的版本號；免安裝版是發布的 tag，從原始碼執行時是 dev
   *
   * @returns {Promise<{ version: string }>}
   */
  version() {
    return request('/version');
  },
  /**
   * 設定頁「複製診斷資訊」，回報問題時貼進 GitHub Issue；不含檔名、金鑰、路徑與轉錄內容
   *
   * @returns {Promise<{ text: string }>}
   */
  diagnostics() {
    return request('/diagnostics');
  },
  history: {
    /**
     * @param {{ page?: number, pageSize?: number, keyword?: string, status?: string, mode?: string }} [query]
     *   mode 是 batch（批次）或 regular（不是批次）；沒給時都列
     * @returns {Promise<TaskRecordPage>}
     */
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
    /** @returns {Promise<HistoryStats>} */
    stats() {
      return request('/history/stats');
    },
    /**
     * Billing 頁與轉錄頁費用估算的用量彙總：每日、各模型、計費表
     *
     * @param {{ days?: number }} [query]
     * @returns {Promise<Usage>}
     */
    usage({ days = 180 } = {}) {
      return request(`/history/usage?days=${days}`);
    },
    /**
     * 單一任務的任務紀錄（不帶轉錄結果）；查不到時丟 404 的 ApiError
     *
     * @param {string} taskUuid
     * @returns {Promise<TaskRecord>}
     */
    get(taskUuid) {
      return request(`/history/${taskUuid}`);
    },
    /**
     * @param {string} taskUuid
     * @returns {Promise<{ success: boolean, message: string }>}
     */
    delete(taskUuid) {
      return request(`/history/${taskUuid}`, { method: 'DELETE' });
    },
    /**
     * 以一種輸出格式下載轉錄結果（fmt: lrc | srt | vtt | txt），回傳純文字內容。version 是 corrected
     * （校正後版本）或 original（原始轉錄）；沒給時後端給校正後版本（#346）
     *
     * @param {string} taskUuid
     * @param {string} fmt
     * @param {{ version?: import('../utils/transcriptVersions').TranscriptVersion }} [query]
     * @returns {Promise<string>}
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
    /**
     * @param {{ hours?: number }} [query]
     * @returns {Promise<TaskRecord[]>}
     */
    activeSingle({ hours = 6 } = {}) {
      return request(`/history/active?hours=${hours}`);
    },
  },
  /** 校正頁讀的轉錄結果（#347）與寫入的校正（#348） */
  transcripts: {
    /**
     * 片段（含逐字時間）、保留音檔在不在，以及能不能校正（不能時帶原因 uncorrectable_reason）；
     * 找不到任務時丟 404 的 ApiError
     *
     * @param {string} taskUuid
     * @returns {Promise<Transcript>}
     */
    get(taskUuid) {
      return request(`/transcripts/${taskUuid}`);
    },
    /**
     * 保留音檔的網址，給 <audio> 播放；支援 Range，播放器可以拖曳
     *
     * @param {string} taskUuid
     */
    audioUrl(taskUuid) {
      return `${BASE_URL}/transcripts/${taskUuid}/audio`;
    },
    /**
     * 改一個片段（#341）：body 帶 text、speaker、review_state 其中一個或多個，沒帶的不改；text 是空字串就是刪掉
     * 這個片段。回片段的新內容，與這次記下的校正紀錄的操作編號（沒有記任何一筆時是 null）
     *
     * @param {string} taskUuid
     * @param {string} segKey
     * @param {{ text?: string, speaker?: string | null, review_state?: string | null }} body
     * @returns {Promise<{ operation_id: string | null, segment: Segment }>}
     */
    correctSegment(taskUuid, segKey, body) {
      return request(`/transcripts/${taskUuid}/segments/${encodeURIComponent(segKey)}`, { method: 'PATCH', body });
    },
    /**
     * 全部取代（#356）：把校正後版本裡每一處 find 換成 replacement（英文不分大小寫，不支援正規表示式），刪掉的片段
     * 不改。回實際改到的片段數與處數，以及那些片段的新內容；一個片段都沒有改到時 operation_id 是 null
     *
     * @param {string} taskUuid
     * @param {string} find
     * @param {string} replacement
     * @returns {Promise<{ operation_id: string | null, changed_segments: number, occurrences: number,
     *   segments: Segment[] }>}
     */
    replaceAll(taskUuid, find, replacement) {
      return request(`/transcripts/${taskUuid}/replace-all`, { method: 'POST', body: { find, replacement } });
    },
    /**
     * 復原一次操作（#341）：segments 是那次操作改到的片段的新內容，speaker_names 是復原之後這個任務的說話者名稱（#359）
     *
     * @param {string} taskUuid
     * @param {string} operationId
     * @returns {Promise<{ restored: number, skipped: number, operation_id: string | null, segments: Segment[],
     *   speaker_names: SpeakerNames }>}
     */
    undo(taskUuid, operationId) {
      return request(`/transcripts/${taskUuid}/operations/${operationId}/undo`, { method: 'POST' });
    },
    /**
     * 一次改很多個片段的確認狀態（#349）：現在的確認狀態是 onlyIf 的片段改成 reviewState（null 是沒有確認狀態），
     * 在同一個交易裡做完；segKeys 不給時看這個任務的全部片段。不是校正，不留校正紀錄。回實際改到的片段（依片段的順序）
     *
     * @param {string} taskUuid
     * @param {{ reviewState: ReviewState | null, onlyIf: ReviewState | null, segKeys?: string[] }} change
     * @returns {Promise<{ changed: number, seg_keys: string[] }>}
     */
    changeReviewStates(taskUuid, { reviewState, onlyIf, segKeys }) {
      const body = { review_state: reviewState, only_if: onlyIf, ...(segKeys ? { seg_keys: segKeys } : {}) };
      return request(`/transcripts/${taskUuid}/review-states`, { method: 'PATCH', body });
    },
    /**
     * 把這位說話者全部換成另一位（#354）：fromSpeaker 是 null 時換的是沒有說話者的片段。回整批復原用的操作編號
     * （一個片段都沒改到時是 null）、改到幾個片段，與它們的新內容
     *
     * @param {string} taskUuid
     * @param {string | null} fromSpeaker
     * @param {string} toSpeaker
     * @returns {Promise<{ operation_id: string | null, changed: number, segments: Segment[] }>}
     */
    reassignSpeaker(taskUuid, fromSpeaker, toSpeaker) {
      return request(`/transcripts/${taskUuid}/speakers/reassign`, {
        method: 'POST',
        body: { from_speaker: fromSpeaker, to_speaker: toSpeaker },
      });
    },
    /**
     * 替一個說話者編號設定或清掉說話者名稱（#359）：name 是空字串時清掉。算一次校正，可以復原。回操作編號（名稱沒變時是
     * null）與這個任務現在的說話者名稱。另一位說話者已經用了這個名稱時丟 409 的 ApiError，訊息寫明是哪一位
     *
     * @param {string} taskUuid
     * @param {string} speaker
     * @param {string} name
     * @returns {Promise<{ operation_id: string | null, speaker: string, name: string | null,
     *   speaker_names: SpeakerNames }>}
     */
    setSpeakerName(taskUuid, speaker, name) {
      return request(`/transcripts/${taskUuid}/speakers/${encodeURIComponent(speaker)}/name`, {
        method: 'PUT',
        body: { name },
      });
    },
    /**
     * 改任務的設定（#354）：{ single_speaker } 切換整份當成同一位說話者。不算校正。回改完之後的設定
     *
     * @param {string} taskUuid
     * @param {{ single_speaker: boolean }} settings
     * @returns {Promise<{ single_speaker: boolean, speaker_count: SpeakerCount }>}
     */
    updateSettings(taskUuid, settings) {
      return request(`/transcripts/${taskUuid}`, { method: 'PATCH', body: settings });
    },
    /**
     * 一個片段的歷程（#355）：文字與說話者的每一筆校正紀錄，舊的在前，每一筆帶著操作編號與那次操作改到幾個片段
     *
     * @param {string} taskUuid
     * @param {string} segKey
     * @returns {Promise<import('../utils/correctionHistory').SegmentCorrectionRecords>}
     */
    correctionRecords(taskUuid, segKey) {
      return request(`/transcripts/${taskUuid}/segments/${encodeURIComponent(segKey)}/correction-records`);
    },
  },
  batch: {
    /** @returns {Promise<BatchTask[]>} */
    tasks() {
      return request('/batch/tasks');
    },
    /**
     * @param {string} batchId
     * @param {{ api_keys?: string }} [body]
     * @returns {Promise<RecoveredBatch>}
     */
    recover(batchId, body = {}) {
      return request(`/batch/${batchId}/recover`, { method: 'POST', body });
    },
    /**
     * @param {string} batchId
     * @returns {Promise<{ success: boolean }>}
     */
    dismiss(batchId) {
      return request(`/batch/${batchId}/dismiss`, { method: 'POST' });
    },
  },
  vad: {
    /**
     * 去靜音與切點預覽（開發者工具）有沒有開
     *
     * @returns {Promise<{ enabled: boolean }>}
     */
    enabled() {
      return request('/vad/enabled');
    },
    /**
     * @param {{ filename: string, originalFilename?: string, includeSplit?: boolean }} file
     * @returns {Promise<SplitPreview>}
     */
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
    /**
     * 免安裝模式的本機模型權重狀態（GPU、各 repo 下載進度）
     *
     * @returns {Promise<LocalModelsStatus>}
     */
    status() {
      return request('/setting/local-models/status');
    },
    /**
     * 轉錄頁選本機時先問的事（#11）：現在能不能用這個模型轉錄，不能時的原因與 reason，以及顯卡
     * 記憶體的提示；Docker 模式回 checked: false。內容怎麼呈現見 utils/localReadiness.js
     *
     * @param {string} model
     * @returns {Promise<LocalReadiness>}
     */
    readiness(model) {
      return request(`/setting/local-models/readiness?model=${encodeURIComponent(model)}`);
    },
    /**
     * 這台電腦是不是正在用電池（#410）；轉錄頁選 CPU 時問，見 hooks/useOnBattery.js
     *
     * @returns {Promise<{ on_battery: boolean }>}
     */
    power() {
      return request('/setting/local-models/power');
    },
    /**
     * 啟動（或續傳）權重下載；model 省略＝預設模型所需，'all'＝含選用模型
     *
     * @param {string} [model]
     * @returns {Promise<{ started: boolean, reason?: 'already-downloading' | 'already-downloaded', repos?: string[] }>}
     */
    download(model) {
      const query = model ? `?model=${encodeURIComponent(model)}` : '';
      return request(`/setting/local-models/download${query}`, { method: 'POST' });
    },
  },
  /** 會議（#443）：會議的功能沒有開時都是 404 的 ApiError */
  meetings: {
    /**
     * @param {string} meetingId
     * @returns {Promise<Meeting>}
     */
    get(meetingId) {
      return request(`/meetings/${encodeURIComponent(meetingId)}`);
    },
    /**
     * 再整理一次；已經在排隊或整理時不多做
     *
     * @param {string} meetingId
     * @returns {Promise<Meeting>}
     */
    organize(meetingId) {
      return request(`/meetings/${encodeURIComponent(meetingId)}/organize`, { method: 'POST' });
    },
  },
  /** 設定頁「資料與隱私」：資料放在哪、保留音檔的設定與用量（#231 Q1、Q7） */
  localData: {
    /** @returns {Promise<LocalData>} */
    get() {
      return request('/local-data');
    },
    /**
     * 立即刪除全部保留音檔；failed 是刪不掉的（例如正被開著）
     *
     * @returns {Promise<{ deleted: number, failed: number }>}
     */
    deleteRetainedAudio() {
      return request('/local-data/retained-audio', { method: 'DELETE' });
    },
  },
  settings: {
    /**
     * @param {string} provider
     * @returns {Promise<ProviderConfig | null>} 還沒存過時是 null
     */
    getProvider(provider) {
      return request(`/setting/models/${provider}`);
    },
    /**
     * @param {ProviderConfig & { model: string }} payload
     * @returns {Promise<{ success: boolean }>}
     */
    saveProvider(payload) {
      return request('/setting/models', { method: 'POST', body: payload });
    },
    /**
     * @param {{ provider: string, apiKeys: string[], model: string, device?: string }} payload
     * @returns {Promise<{ success: boolean, message: string }>}
     */
    testProvider(payload) {
      return request('/setting/test', { method: 'POST', body: payload });
    },
    /** @returns {Promise<{ template: string, lang_map: Record<string, string> }>} */
    defaultPrompt() {
      return request('/setting/default-prompt');
    },
  },
};

export const WS_URLS = {
  /** @param {string} id */
  transcription: (id) => `${DEFAULT_WS_BASE}/${id}`,
  /**
   * 連線中斷之後接回這個檔案已經送出的單檔任務（#280）：連上就先收到任務現在的狀態
   *
   * @param {string} id
   * @param {string} taskUuid
   */
  reattach: (id, taskUuid) => `${DEFAULT_WS_BASE}/${id}/tasks/${taskUuid}`,
  /** @param {string} id */
  batch: (id) => `${DEFAULT_WS_BATCH_BASE}/${id}`,
  /**
   * 連線中斷之後用畫面自己產生的 batch_id 接回這一批（#286）：連上就先收到批次現在的狀態
   *
   * @param {string} id
   */
  batchReattach: (id) => `${DEFAULT_WS_BATCH_BASE}/${id}/reattach`,
};
