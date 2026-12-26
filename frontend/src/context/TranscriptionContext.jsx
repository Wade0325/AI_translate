// @ts-nocheck
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { message } from 'antd';
import { useModelManager } from '../components/ModelManager';
import { useTranscriptionSocket } from '../hooks/useTranscriptionSocket';
import { useUploadQueue } from '../hooks/useUploadQueue';
import { useDownloadBundle } from '../hooks/useDownloadBundle';
import { PROVIDER_LIST_FAILED, useProviderList } from '../hooks/useProviderList';
import { useLocalReadiness } from '../hooks/useLocalReadiness';
import {
  allowedProcessingMode,
  billedPerToken,
  checksTranscribingMachine,
  disabledReasonsFor,
  findModelCapabilities,
  missingApiKey,
  modelSupports,
  providerLabel,
  resolveSelection,
  userTextNote,
  withModel,
  withProvider,
} from '../utils/providerList';
import { resolveDevice } from '../utils/localDevices';
import {
  loadLastDevice,
  loadLastLanguage,
  loadLastSelection,
  loadLastSpeakerCount,
  saveLastDevice,
  saveLastLanguage,
  saveLastSelection,
  saveLastSpeakerCount,
} from '../utils/lastSelection';
import { forRetranscription, requestDefaults } from '../utils/transcribeRequest';
import { cancelFile } from '../utils/cancelOutcome';
import { api } from '../services/api';
import { PAGES, START_LABEL } from '../constants/pages';

const TranscriptionContext = createContext(null);

export const useTranscription = () => {
  const ctx = useContext(TranscriptionContext);
  if (!ctx) {
    throw new Error('useTranscription must be used within TranscriptionProvider');
  }
  return ctx;
};

export const TranscriptionProvider = ({ children }) => {
  const [fileList, setFileList] = useState([]);
  const [sourceLang, setChosenSourceLang] = useState(loadLastLanguage);
  const setSourceLang = useCallback((next) => {
    setChosenSourceLang(next);
    saveLastLanguage(next);
  }, []);
  const [isProcessing, setIsProcessing] = useState(false);
  const [chosenProcessingMode, setChosenProcessingMode] = useState('standard');
  const [speakerCount, setChosenSpeakerCount] = useState(loadLastSpeakerCount);
  const setSpeakerCount = useCallback((next) => {
    setChosenSpeakerCount(next);
    saveLastSpeakerCount(next);
  }, []);
  const [globalPrompt, setGlobalPrompt] = useState('');

  const { getProviderConfig } = useModelManager();

  const {
    providerList,
    failed: providerListFailed,
    reload: reloadProviderList,
  } = useProviderList();
  const [selection, setSelection] = useState(loadLastSelection);
  const { provider, model } = resolveSelection(providerList, selection);
  useEffect(() => {
    saveLastSelection(selection);
  }, [selection]);

  const selectProvider = useCallback((nextProvider) => {
    setSelection((current) => withProvider(current, nextProvider));
  }, []);
  const setModel = useCallback((nextModel) => {
    setSelection((current) => withModel(current, nextModel));
  }, []);

  const local = checksTranscribingMachine(providerList, provider);
  const [localReadiness, checkLocalReadiness] = useLocalReadiness(local ? model : null);
  const [chosenDevice, setChosenDevice] = useState(loadLastDevice);
  const chooseDevice = useCallback((next) => {
    setChosenDevice(next);
    saveLastDevice(next);
  }, []);
  const device = local ? resolveDevice(localReadiness, chosenDevice) : null;

  const capabilities = findModelCapabilities(providerList, provider, model);
  const supports = useMemo(() => modelSupports(capabilities), [capabilities]);
  const estimatesCost = billedPerToken(capabilities);

  const processingMode = allowedProcessingMode(chosenProcessingMode, supports);
  if (processingMode !== chosenProcessingMode) setChosenProcessingMode(processingMode);
  const useBatchMode = processingMode === 'batch';
  const reasons = useMemo(() => disabledReasonsFor(supports, processingMode), [supports, processingMode]);

  const [isPreviewModalVisible, setIsPreviewModalVisible] = useState(false);
  const [previewContent, setPreviewContent] = useState('');
  const [previewTitle, setPreviewTitle] = useState('');

  const socketManager = useTranscriptionSocket();
  const { downloadFile, downloadAllFiles } = useDownloadBundle(fileList);
  const { startRegular, startBatch } = useUploadQueue({
    fileList,
    setFileList,
    socketManager,
    onBatchSubmitted: () => {
      setIsProcessing(false);
      hasStartedProcessing.current = false;
    },
  });

  const hasBatchPending = fileList.some((f) => f.status === 'batch_pending');
  useEffect(() => {
    if (!hasBatchPending) return;
    const poll = async () => {
      try {
        const tasks = await api.batch.tasks();
        const bySession = new Map(tasks.map((t) => [t.session_id, t]));
        setFileList((current) => {
          const next = current.map((f) => {
            if (f.status !== 'batch_pending' || !f.sessionId) return f;
            const task = bySession.get(f.sessionId);
            if (!task || task.status === 'RETRIEVED') {
              return { ...f, status: 'completed', statusText: `完成，到 ${PAGES.history.name} 下載` };
            }
            if (task.status === 'COMPLETED') {
              return { ...f, statusText: `完成，到 ${PAGES.tasks.name} 取回` };
            }
            return f;
          });
          const changed = next.some((f, i) => f !== current[i]);
          return changed ? next : current;
        });
      } catch {
        // 輪詢失敗時靜默忽略
      }
    };
    poll();
    const id = setInterval(poll, 30000);
    return () => clearInterval(id);
  }, [hasBatchPending]);

  const hasStartedProcessing = useRef(false);
  useEffect(() => {
    const stillProcessing = fileList.some((f) => f.status === 'processing');
    if (stillProcessing) {
      hasStartedProcessing.current = true;
    }
    if (isProcessing && hasStartedProcessing.current && !stillProcessing) {
      setIsProcessing(false);
      hasStartedProcessing.current = false;

      const completed = fileList.filter((f) => f.status === 'completed').length;
      const failed = fileList.filter((f) => f.status === 'error').length;
      const cancelled = fileList.filter((f) => f.status === 'cancelled').length;

      if (failed > 0 && completed === 0) {
        message.error(`${failed} 個任務失敗`);
      } else if (failed > 0) {
        message.warning(`完成 ${completed} 個，${failed} 個失敗`);
      } else if (completed === 0 && cancelled > 0) {
        message.info(`${cancelled} 個任務已取消`);
      } else {
        message.success(`${completed} 個任務已完成`);
      }
    }
  }, [fileList, isProcessing]);

  const handleOpenPreview = useCallback((record) => {
    setPreviewTitle(`預覽內容: ${record.name}`);
    setPreviewContent(record.result?.txt || '沒有可預覽的文字內容。');
    setIsPreviewModalVisible(true);
  }, []);

  const handleClosePreview = useCallback(() => {
    setIsPreviewModalVisible(false);
    setPreviewContent('');
    setPreviewTitle('');
  }, []);

  const handleReprocess = useCallback((uidToReprocess) => {
    const target = fileList.find((f) => f.uid === uidToReprocess);
    if (target) {
      message.info(`"${target.name}" 已放回清單，按 ${START_LABEL} 會另開新任務。`);
    }
    setFileList((current) =>
      current.map((file) => (file.uid === uidToReprocess ? forRetranscription(file) : file))
    );
  }, [fileList]);

  const clearAllFiles = useCallback(() => {
    socketManager.closeAll(1000);
    setFileList([]);
    message.success('已清除所有任務');
  }, [socketManager]);

  const cancelTranscription = useCallback(async (uid) => {
    const target = fileList.find((f) => f.uid === uid);
    if (!target || target.status !== 'processing') return;

    setFileList((current) =>
      current.map((f) => (f.uid === uid ? { ...f, statusText: '取消中' } : f))
    );
    try {
      const { notice, apply } = await cancelFile(target, api);
      message.open(notice);
      if (apply) {
        setFileList((current) =>
          current.map((f) => (f.uid === uid && f.status === 'processing' ? apply(f) : f))
        );
      }
    } catch (err) {
      message.error(`取消失敗: ${err.message}`);
      setFileList((current) =>
        current.map((f) =>
          f.uid === uid && f.status === 'processing'
            ? { ...f, statusText: '處理中' }
            : f
        )
      );
    }
  }, [fileList]);

  const handleStartTranscription = useCallback(async () => {
    if (!provider || !model) {
      message.error(providerListFailed ? PROVIDER_LIST_FAILED : '供應商清單還在載入，請稍後再試');
      return;
    }

    const config = await getProviderConfig(provider);
    if (missingApiKey(providerList, provider, config)) {
      message.error(`請先在${PAGES.settings.zhName}頁為 ${providerLabel(providerList, provider)} 設定 API 金鑰。`);
      return;
    }

    const defaults = requestDefaults({ language: sourceLang, speakerCount, processingMode, globalPrompt });

    setIsProcessing(true);

    const runner = useBatchMode ? startBatch : startRegular;
    const result = await runner({ provider, model, defaults, supports, device });

    if (result?.skipped) {
      setIsProcessing(false);
      message.warning('沒有等待處理的新檔案！');
    }
  }, [
    provider,
    model,
    providerList,
    providerListFailed,
    getProviderConfig,
    sourceLang,
    speakerCount,
    globalPrompt,
    processingMode,
    useBatchMode,
    supports,
    device,
    startBatch,
    startRegular,
  ]);

  const value = {
    fileList,
    setFileList,
    sourceLang,
    setSourceLang,
    providerList,
    providerListFailed,
    reloadProviderList,
    provider,
    selectProvider,
    model,
    setModel,
    localReadiness,
    checkLocalReadiness,
    device,
    chooseDevice,
    supports,
    estimatesCost,
    disabledReasons: reasons,
    userTextNote: userTextNote(capabilities),
    isProcessing,
    processingMode,
    setProcessingMode: setChosenProcessingMode,
    speakerCount,
    setSpeakerCount,
    globalPrompt,
    setGlobalPrompt,
    handleStartTranscription,
    downloadFile,
    downloadAllFiles,
    clearAllFiles,
    handleReprocess,
    cancelTranscription,
    isPreviewModalVisible,
    previewContent,
    previewTitle,
    handleOpenPreview,
    handleClosePreview,
  };

  return (
    <TranscriptionContext.Provider value={value}>
      {children}
    </TranscriptionContext.Provider>
  );
};
