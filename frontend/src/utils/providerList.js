const findProvider = (providerList, provider) =>
  providerList?.find((p) => p.provider === provider) ?? null;

const providerModels = (providerList, provider) =>
  findProvider(providerList, provider)?.models ?? [];

export const providerLabel = (providerList, provider) =>
  findProvider(providerList, provider)?.label ?? provider;

export const providerOptions = (providerList) =>
  (providerList ?? []).map((p) => ({ value: p.provider, label: p.label }));

export const modelOptions = (providerList, provider) =>
  providerModels(providerList, provider).map((m) => ({ value: m.model, label: m.label }));

export function modelForProvider(providerList, provider, preferredModel) {
  const models = providerModels(providerList, provider);
  return (models.find((m) => m.model === preferredModel) ?? models[0])?.model ?? null;
}

export function resolveSelection(providerList, selection) {
  const chosen = findProvider(providerList, selection.provider)?.provider;
  const provider = chosen ?? providerList?.[0]?.provider ?? null;
  return { provider, model: modelForProvider(providerList, provider, selection.model) };
}

export const withProvider = (selection, provider) => ({ ...selection, provider, model: null });

export const withModel = (selection, model) => ({ ...selection, model });

export const requiresApiKey = (providerList, provider) =>
  findProvider(providerList, provider)?.requires_api_key === true;

export const checksTranscribingMachine = (providerList, provider) =>
  findProvider(providerList, provider)?.checks_transcribing_machine === true;

export function alternativeProvider(providerList) {
  const found = (providerList ?? []).find((p) => p.checks_transcribing_machine !== true);
  return found ? { value: found.provider, label: found.label } : null;
}

export function uploadNotice(providerList, provider) {
  const notice = findProvider(providerList, provider)?.upload_notice;
  return notice ? { text: notice.text, termsUrl: notice.terms_url } : null;
}

export const missingApiKey = (providerList, provider, providerConfig) =>
  requiresApiKey(providerList, provider) && !providerConfig?.apiKeys?.[0];

export function providerTestRequest(providerList, provider, providerConfig, model, device = null) {
  const apiKeys = requiresApiKey(providerList, provider)
    ? (providerConfig?.apiKeys ?? []).filter((key) => key)
    : [];
  const request = { provider, apiKeys, model: modelForProvider(providerList, provider, model) };
  return device ? { ...request, device } : request;
}

export function findModelCapabilities(providerList, provider, model) {
  return providerModels(providerList, provider).find((m) => m.model === model)?.capabilities ?? null;
}

export function modelSupports(capabilities) {
  return {
    prompt: capabilities?.accepts_prompt ?? true,
    userText: capabilities?.accepts_user_text ?? true,
    batch: capabilities?.supports_batch ?? true,
    flex: capabilities?.supports_flex ?? true,
    removeSilence: capabilities?.remove_silence ?? true,
  };
}

export const billedPerToken = (capabilities) => (capabilities?.pricing ?? 'per_token') === 'per_token';

export function disabledReasonsFor(supports, processingMode) {
  let userText = null;
  if (!supports.userText) userText = '所選的模型不支援使用者文稿，送出時不會帶上';
  else if (processingMode === 'batch') userText = '批次不支援使用者文稿，送出時不會帶上；要補時間戳請改用標準或 Flex';
  return {
    prompt: supports.prompt ? null : '所選的模型不支援提示詞，送出時不會帶上',
    userText,
  };
}

export function userTextNote(capabilities) {
  const note = '模型只替這份文稿補上時間戳，不重新轉錄；提示詞範本不會用到，補充說明照樣送出。';
  const seconds = capabilities?.single_pass_seconds ?? 0;
  if (!(seconds > 0)) return note;
  const minutes = String(Math.round((seconds / 60) * 10) / 10);
  const afterSilenceRemoval = (capabilities?.remove_silence ?? true) ? '去掉靜音之後' : '';
  return `${note}音檔整段一次送出，${afterSilenceRemoval}要在 ${minutes} 分鐘以內；更長的請先把音檔和文稿切短。`;
}

export function allowedProcessingMode(mode, supports) {
  return mode === 'standard' || supports[mode] ? mode : 'standard';
}

export function processingModeNote(supports) {
  if (!supports.flex && !supports.batch) return '所選的模型不支援 Flex 與批次，只能用標準';
  if (!supports.flex) return '所選的模型不支援 Flex';
  if (!supports.batch) return '所選的模型不支援批次';
  return null;
}

export function providerPromptDisabledReason(providerList, provider) {
  const models = findProvider(providerList, provider)?.models;
  if (!models || models.some((m) => m.capabilities.accepts_prompt)) return null;
  return '這個供應商的模型都不支援提示詞，提示詞範本不會用到';
}
