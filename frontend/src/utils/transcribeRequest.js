const blankToNull = (text) => (typeof text === 'string' && text.trim() ? text : null);

export const followsGlobalPrompt = (file) => blankToNull(file.prompt) === null;

export const filePrompt = (file, globalPrompt) =>
  (followsGlobalPrompt(file) ? globalPrompt : file.prompt);

export const forRetranscription = (file) => ({
  ...file,
  status: 'waiting',
  percent: 0,
  tokens_used: 0,
  cost: 0,
  result: null,
  statusText: '等待處理',
  sessionId: null,
  task_uuid: null,
  error: null,
  failure: null,
  tailLossFrom: null,
  resultSpeakerCount: undefined,
  selectedSpeakerCount: undefined,
  sentPrompt: undefined,
});

export const requestDefaults = ({ language, speakerCount, processingMode, globalPrompt }) => ({
  sourceLang: language,
  speakerCount,
  serviceTier: processingMode === 'flex' ? 'flex' : null,
  prompt: globalPrompt,
});

export const globalSettingsPatch = (globalConfig) => ({
  language: globalConfig.language,
  speakerCount: globalConfig.speakerCount,
  prompt: undefined,
  hasOverride: false,
});

export function promptToSend(file, globalPrompt, supports) {
  if (!supports.prompt) return null;
  return blankToNull(filePrompt(file, globalPrompt));
}

const fileTimes = (file, recordedAt) => {
  const modified = file.originFileObj?.lastModified;
  return {
    recorded_at: recordedAt ?? null,
    file_modified_at: modified ? new Date(modified).toISOString() : null,
  };
};

export function buildSinglePayload({
  serverFilename, recordedAt, file, provider, model, defaults, supports, sessionId, device = null,
}) {
  return {
    filename: serverFilename,
    original_filename: file.name,
    provider,
    model,
    source_lang: file.language || defaults.sourceLang,
    prompt: promptToSend(file, defaults.prompt, supports),
    user_supplied_text: supports.userText ? (file.userSuppliedText || null) : null,
    speaker_count: file.speakerCount ?? defaults.speakerCount,
    service_tier: defaults.serviceTier,
    session_id: sessionId,
    device,
    ...fileTimes(file, recordedAt),
  };
}

export function buildBatchPayload({ files, provider, model, defaults, supports, sessionId }) {
  return {
    files: files.map((f) => ({
      filename: f.serverFilename,
      original_filename: f.name,
      file_uid: f.uid,
      source_lang: f.language || defaults.sourceLang,
      prompt: promptToSend(f, defaults.prompt, supports),
      speaker_count: f.speakerCount ?? defaults.speakerCount,
      ...fileTimes(f, f.recordedAt),
    })),
    provider,
    model,
    source_lang: defaults.sourceLang,
    speaker_count: defaults.speakerCount,
    session_id: sessionId,
  };
}
