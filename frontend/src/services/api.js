/**
 * @typedef {{ filename: string, recorded_at: string | null }} UploadedFile
 * @typedef {{ formats: { extension: string, label: string, kind: 'audio' | 'video' }[], max_bytes: number }} UploadLimits
 * @typedef {{ single_pass_seconds: number, queue: string, can_terminate: boolean, split_retry_on_failure: boolean,
 *   continuation: boolean, align_speakers_across_chunks: boolean, converge_to_speaker_count: boolean,
 *   accepts_prompt: boolean, accepts_user_text: boolean, supports_batch: boolean, supports_flex: boolean,
 *   pricing: 'per_token' | 'free', remove_silence: boolean }} ModelCapabilities
 * @typedef {{ provider: string, label: string, requires_api_key: boolean, checks_transcribing_machine: boolean,
 *   upload_notice: { text: string, terms_url: string } | null,
 *   models: { model: string, label: string, capabilities: ModelCapabilities }[] }} Provider
 */

/**
 * @typedef {{ task_uuid: string, request_timestamp: string | null, completed_at: string | null, status: string | null,
 *   original_filename: string | null, audio_duration_seconds: number | null, model_used: string | null,
 *   source_language: string | null, total_tokens: number | null, cost: number | null, error_code: string | null,
 *   error_message: string | null, is_batch: boolean | null, session_id: string | null, file_uid: string | null,
 *   service_tier_used: string | null, tail_loss_from_seconds: number | null, correctable: boolean,
 *   has_corrections: boolean }} TaskRecord
 * @typedef {{ items: TaskRecord[], total: number, page: number, page_size: number, total_pages: number }} TaskRecordPage
 * @typedef {{ total_tasks: number, completed_tasks: number, failed_tasks: number, success_rate: number,
 *   total_cost: number, total_tokens: number, total_audio_duration_seconds: number,
 *   avg_processing_time_seconds: number }} HistoryStats
 * @typedef {{ daily: { date: string, tokens: number, cost: number, files: number }[],
 *   by_model: { model: string, tokens: number, cost: number, files: number }[],
 *   pricing: { model: string, input_text: number, input_audio: number, output_text: number }[] }} Usage
 * @typedef {{ batch_id: string, status: string, file_count: number, is_alive: boolean | null, created_at: string | null,
 *   elapsed_seconds: number | null, files: { file_uid: string, original_filename: string }[],
 *   session_id: string | null, recoverable: boolean }} BatchTask
 * @typedef {{ batch_id: string, files: { file_uid: string, original_filename: string, status: 'COMPLETED' | 'FAILED',
 *   result: Record<string, any> | null }[] }} RecoveredBatch
 * @typedef {{ task_uuid: string, file_uid: string | null, batch_id: string | null, status_code: string,
 *   status_text: string, progress_notice: string | null, progress_seconds: number | null,
 *   progress_total_seconds: number | null, error_code: string | null, error_message: string | null,
 *   original_filename: string | null, provider: string | null, model_used: string | null,
 *   request_timestamp: string | null, completed_at: string | null }} CurrentTask
 * @typedef {{ batch_id: string, status_code: string, status_text: string, is_alive: boolean | null,
 *   recoverable: boolean, created_at: string | null, files: { task_uuid: string, file_uid: string,
 *   original_filename: string, status_code: string }[] }} CurrentBatch
 * @typedef {{ processing: CurrentTask[], queued: CurrentTask[], failed: CurrentTask[], batches: CurrentBatch[],
 *   unseen_completed: number }} CurrentTasks
 */

/**
 * @typedef {{ task_uuid: string, seg_key: string, start: number | null, end: number | null, speaker: string | null,
 *   text: string }} MinutesCitation
 * @typedef {{ id: number, text: string, matter: string | null, assignee: string | null, due: string | null,
 *   citations: MinutesCitation[] }} MinutesItem
 * @typedef {{ summary: MinutesItem[], decisions: MinutesItem[], action_items: MinutesItem[], open_items: MinutesItem[],
 *   discussion_points: MinutesItem[] }} Minutes
 * @typedef {{ task_uuid: string, audio_available: boolean }} MeetingFile
 * @typedef {{ id: string, title: string, held_at: string, duration_seconds: number | null,
 *   status: 'transcribing' | 'transcription_failed' | 'waiting_for_files' | 'waiting' | 'language_model_not_open'
 *     | 'organizing' | 'failed' | 'cancelled' | 'completed',
 *   error_code: string | null, files: MeetingFile[], participants: string[], minutes: Minutes | null }} Meeting
 * @typedef {{ retained_audio: number, transcripts: number, corrected_segments: number, minutes: boolean,
 *   minutes_items: number }} Deletion
 */

/**
 * @typedef {import('../utils/segmentCorrections').Segment} Segment
 * @typedef {import('../utils/speakers').SpeakerNames} SpeakerNames
 * @typedef {import('../utils/reviewStates').ReviewState} ReviewState
 * @typedef {'auto' | number | null} SpeakerCount
 * @typedef {{ task_uuid: string, status: string | null, original_filename: string | null,
 *   audio_duration_seconds: number | null, audio_available: boolean, correctable: boolean,
 *   uncorrectable_reason: string | null, single_speaker: boolean, speaker_count: SpeakerCount, next_speaker: string,
 *   speaker_names: SpeakerNames, segment_count: number, segments: Segment[] }} Transcript
 */

/**
 * @typedef {{ success: boolean, task_id: string, original_filename: string, artifact_dir: string | null,
 *   speech_extraction: { success: boolean, error?: string, speech_ratio?: number, speech_duration_seconds?: number,
 *     total_duration_seconds?: number, segment_count?: number, would_use_speech_only?: boolean,
 *     segments?: { start: number, end: number }[], segments_truncated?: boolean } | null,
 *   split: { success: boolean, error?: string, split_point_seconds?: number, part1_duration_seconds?: number,
 *     part2_duration_seconds?: number } | null,
 *   error: string | null }} SplitPreview
 */

/**
 * @typedef {{ id: string, kind: 'gpu' | 'cpu', label: string, available: boolean, unavailable_reason: string | null,
 *   vram_notice: string | null }} Device
 * @typedef {{ standalone: boolean, devices: Device[], default_device: string | null, local_problem: string | null,
 *   hf_home: string, default_model: string, required_size_gb: number, optional_size_gb: number,
 *   models: { repo_id: string, downloaded: boolean, required: boolean, used_by: string[], license: string,
 *     model_card_url: string }[],
 *   all_downloaded: boolean, optional_downloaded: boolean,
 *   download: { state: 'idle' | 'downloading' | 'completed' | 'failed', target: string | null, repo_index: number,
 *     repo_count: number, current_repo: string | null, downloaded_bytes: number | null, total_bytes: number | null,
 *     error: string | null } }} LocalModelsStatus
 * @typedef {{ checked: boolean, ready: boolean | null, reason: string | null, message: string | null,
 *   devices: Device[], default_device: string | null }} LocalReadiness
 * @typedef {{ data_folder: string | null, retained_audio: { enabled: boolean, retention_days: number, folder: string,
 *   file_count: number, total_bytes: number },
 *   meeting_audio: { file_count: number, total_bytes: number } | null }} LocalData
 * @typedef {{ provider: string, apiKeys: string[], model: string | null, prompt: string | null }} ProviderConfig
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
   * @param {number} status
   * @param {string} [message]
   * @param {any} [payload]
   */
  constructor(status, message, payload) {
    super(message || `Request failed with status ${status}`);
    this.name = 'ApiError';
    this.status = status;
    this.payload = payload;
  }
}

/**
 * @param {string} path
 * @param {Omit<RequestInit, 'body' | 'headers'> & { body?: unknown, headers?: Record<string, string> }} [options]
 * @returns {Promise<any>}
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
  /** @returns {Promise<UploadLimits>} */
  uploadLimits() {
    return request('/upload/limits');
  },
  transcription: {
    /**
     * @param {string} fileUid
     * @returns {Promise<{ file_uid: string, cancelled: boolean, reason?: 'not-started' | 'finished' }>}
     */
    cancel(fileUid) {
      return request(`/transcription/${fileUid}/cancel`, { method: 'POST' });
    },
  },
  tasks: {
    /**
     * @param {{ signal?: AbortSignal }} [options]
     * @returns {Promise<CurrentTasks>}
     */
    current({ signal } = {}) {
      return request('/tasks', { signal });
    },
    /** @returns {Promise<{ seen: number }>} */
    seen() {
      return request('/tasks/seen', { method: 'POST' });
    },
  },
  /** @returns {Promise<Provider[]>} */
  providers() {
    return request('/providers');
  },
  /** @returns {Promise<{ version: string }>} */
  version() {
    return request('/version');
  },
  /** @returns {Promise<{ text: string }>} */
  diagnostics() {
    return request('/diagnostics');
  },
  history: {
    /**
     * @param {{ page?: number, pageSize?: number, keyword?: string, status?: string, mode?: string }} [query]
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
     * @param {{ days?: number }} [query]
     * @returns {Promise<Usage>}
     */
    usage({ days = 180 } = {}) {
      return request(`/history/usage?days=${days}`);
    },
    /**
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
  transcripts: {
    /**
     * @param {string} taskUuid
     * @returns {Promise<Transcript>}
     */
    get(taskUuid) {
      return request(`/transcripts/${taskUuid}`);
    },
    /** @param {string} taskUuid */
    audioUrl(taskUuid) {
      return `${BASE_URL}/transcripts/${taskUuid}/audio`;
    },
    /**
     * @param {string} taskUuid
     * @param {string} segKey
     * @param {{ text?: string, speaker?: string | null, review_state?: string | null }} body
     * @returns {Promise<{ operation_id: string | null, segment: Segment }>}
     */
    correctSegment(taskUuid, segKey, body) {
      return request(`/transcripts/${taskUuid}/segments/${encodeURIComponent(segKey)}`, { method: 'PATCH', body });
    },
    /**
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
     * @param {string} taskUuid
     * @param {string} operationId
     * @returns {Promise<{ restored: number, skipped: number, operation_id: string | null, segments: Segment[],
     *   speaker_names: SpeakerNames }>}
     */
    undo(taskUuid, operationId) {
      return request(`/transcripts/${taskUuid}/operations/${operationId}/undo`, { method: 'POST' });
    },
    /**
     * @param {string} taskUuid
     * @param {{ reviewState: ReviewState | null, onlyIf: ReviewState | null, segKeys?: string[] }} change
     * @returns {Promise<{ changed: number, seg_keys: string[] }>}
     */
    changeReviewStates(taskUuid, { reviewState, onlyIf, segKeys }) {
      const body = { review_state: reviewState, only_if: onlyIf, ...(segKeys ? { seg_keys: segKeys } : {}) };
      return request(`/transcripts/${taskUuid}/review-states`, { method: 'PATCH', body });
    },
    /**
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
     * @param {string} taskUuid
     * @param {{ single_speaker: boolean }} settings
     * @returns {Promise<{ single_speaker: boolean, speaker_count: SpeakerCount }>}
     */
    updateSettings(taskUuid, settings) {
      return request(`/transcripts/${taskUuid}`, { method: 'PATCH', body: settings });
    },
    /**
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
    /** @returns {Promise<{ enabled: boolean }>} */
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
    /** @returns {Promise<LocalModelsStatus>} */
    status() {
      return request('/setting/local-models/status');
    },
    /**
     * @param {string} model
     * @returns {Promise<LocalReadiness>}
     */
    readiness(model) {
      return request(`/setting/local-models/readiness?model=${encodeURIComponent(model)}`);
    },
    /** @returns {Promise<{ on_battery: boolean }>} */
    power() {
      return request('/setting/local-models/power');
    },
    /**
     * @param {string} [model]
     * @returns {Promise<{ started: boolean, reason?: 'already-downloading' | 'already-downloaded', repos?: string[] }>}
     */
    download(model) {
      const query = model ? `?model=${encodeURIComponent(model)}` : '';
      return request(`/setting/local-models/download${query}`, { method: 'POST' });
    },
  },
  meetings: {
    /**
     * @param {string} meetingId
     * @returns {Promise<Meeting>}
     */
    get(meetingId) {
      return request(`/meetings/${encodeURIComponent(meetingId)}`);
    },
    /**
     * @param {string} meetingId
     * @returns {Promise<Meeting>}
     */
    organize(meetingId) {
      return request(`/meetings/${encodeURIComponent(meetingId)}/organize`, { method: 'POST' });
    },
    /**
     * @param {string} meetingId
     * @returns {Promise<Meeting>}
     */
    cancel(meetingId) {
      return request(`/meetings/${encodeURIComponent(meetingId)}/cancel`, { method: 'POST' });
    },
    /**
     * @param {string} meetingId
     * @returns {Promise<Deletion>}
     */
    deletion(meetingId) {
      return request(`/meetings/${encodeURIComponent(meetingId)}/deletion`);
    },
    /**
     * @param {string} meetingId
     * @returns {Promise<{ success: boolean }>}
     */
    delete(meetingId) {
      return request(`/meetings/${encodeURIComponent(meetingId)}`, { method: 'DELETE' });
    },
    /**
     * @param {string} meetingId
     * @returns {Promise<Meeting>}
     */
    deleteAudio(meetingId) {
      return request(`/meetings/${encodeURIComponent(meetingId)}/audio`, { method: 'DELETE' });
    },
    /**
     * @param {string} meetingId
     * @returns {Promise<{ success: boolean }>}
     */
    unmark(meetingId) {
      return request(`/meetings/${encodeURIComponent(meetingId)}/unmark`, { method: 'POST' });
    },
  },
  localData: {
    /** @returns {Promise<LocalData>} */
    get() {
      return request('/local-data');
    },
    /** @returns {Promise<{ deleted: number, failed: number }>} */
    deleteRetainedAudio() {
      return request('/local-data/retained-audio', { method: 'DELETE' });
    },
  },
  settings: {
    /**
     * @param {string} provider
     * @returns {Promise<ProviderConfig | null>}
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
   * @param {string} id
   * @param {string} taskUuid
   */
  reattach: (id, taskUuid) => `${DEFAULT_WS_BASE}/${id}/tasks/${taskUuid}`,
  /** @param {string} id */
  batch: (id) => `${DEFAULT_WS_BATCH_BASE}/${id}`,
  /** @param {string} id */
  batchReattach: (id) => `${DEFAULT_WS_BATCH_BASE}/${id}/reattach`,
};
