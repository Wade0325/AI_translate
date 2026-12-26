// @ts-nocheck
import { useCallback, useEffect, useRef } from 'react';
import { message } from 'antd';
import { api, WS_URLS } from '../services/api';
import { registerTranscribeSession } from '../utils/transcribeSessions';
import { randomId } from '../utils/id';
import { buildBatchPayload, buildSinglePayload } from '../utils/transcribeRequest';
import { applyFileResult } from '../utils/fileResult';
import { uploadFailure } from '../utils/failure';
import { CONNECTION, connectionLost } from '../utils/connectionLoss';
import { batchCardChange, batchWatch } from '../utils/batchStatus';
import { TASK_STATUS } from '../constants/taskStatus';

const SUBMISSION_LOST = {
  status_code: TASK_STATUS.FAILED,
  status_text: '提交任務失敗：伺服器還沒回應，連線就中斷了。請重新轉錄',
  error_code: 'SUBMIT_FAILED',
  error_message: '伺服器還沒回應，連線就中斷了',
};

const ENDED = new Set([TASK_STATUS.COMPLETED, TASK_STATUS.FAILED, TASK_STATUS.CANCELLED]);

function parseStatus(event) {
  try {
    return JSON.parse(event.data);
  } catch {
    return null;
  }
}

const isAwaiting = (f, uids, sessionId) =>
  uids.includes(f.uid) && f.sessionId === sessionId && f.status === 'processing';

const isRestartable = (f) =>
  (f.status === 'waiting' || f.status === 'error' || f.status === 'cancelled') &&
  !!f.originFileObj;

export function useUploadQueue({ fileList, setFileList, socketManager, onBatchSubmitted }) {
  const fileListRef = useRef(fileList);
  useEffect(() => {
    fileListRef.current = fileList;
  }, [fileList]);

  const updateFile = useCallback((uid, patch) => {
    setFileList((current) =>
      current.map((f) => (f.uid === uid ? { ...f, ...patch } : f))
    );
  }, [setFileList]);

  const updateAwaiting = useCallback((uids, sessionId, change) => {
    setFileList((current) =>
      current.map((f) => (isAwaiting(f, uids, sessionId) ? change(f) : f))
    );
  }, [setFileList]);

  const stillAwaiting = useCallback(
    (uids, sessionId) => fileListRef.current.some((f) => isAwaiting(f, uids, sessionId)),
    []
  );

  const reattach = useCallback((uid, sessionId, taskUuid) => {
    updateAwaiting([uid], sessionId, (f) => connectionLost(f, CONNECTION.LOST));
    let answered = false;
    socketManager.openSocket(uid, WS_URLS.reattach(uid, taskUuid), {
      autoReconnect: true,
      maxReconnectAttempts: Infinity,
      onMessage: (event) => {
        const data = parseStatus(event);
        if (!data?.file_uid) return;
        answered = true;
        updateAwaiting([uid], sessionId, (f) => applyFileResult(f, data));
        if (ENDED.has(data.status_code)) socketManager.closeSocket(uid);
      },
      onClose: (event, { byClient }) => {
        if (byClient) return;
        if (!stillAwaiting([uid], sessionId)) {
          socketManager.closeSocket(uid);
          return;
        }
        const connection = answered ? CONNECTION.LOST : CONNECTION.UNREACHABLE;
        answered = false;
        updateAwaiting([uid], sessionId, (f) => connectionLost(f, connection));
      },
    });
  }, [socketManager, updateAwaiting, stillAwaiting]);

  const batchSubmitted = useCallback((batchId) => {
    message.success('批次已送出，可繼續其他操作。結果將自動更新或可稍後恢復。');
    onBatchSubmitted?.(batchId);
    socketManager.closeSocket(batchId, 1000);
  }, [socketManager, onBatchSubmitted]);

  const handleBatchStatus = useCallback((batchId, uids, sessionId, data) => {
    const change = batchCardChange(data);
    if (change) updateAwaiting(uids, sessionId, change);
    if (data.status_code === TASK_STATUS.BATCH_SUBMITTED) batchSubmitted(batchId);
  }, [updateAwaiting, batchSubmitted]);

  const reattachBatch = useCallback((batchId, uids, sessionId, watch) => {
    updateAwaiting(uids, sessionId, (f) => connectionLost(f, CONNECTION.LOST));
    let answered = false;
    socketManager.openSocket(batchId, WS_URLS.batchReattach(batchId), {
      autoReconnect: true,
      maxReconnectAttempts: Infinity,
      onMessage: (event) => {
        const data = parseStatus(event);
        if (!data) return;
        answered = true;
        watch.heard(data);
        handleBatchStatus(batchId, uids, sessionId, data);
        if (!watch.waiting) socketManager.closeSocket(batchId);
      },
      onClose: (event, { byClient }) => {
        if (byClient) return;
        if (!watch.waiting || !stillAwaiting(uids, sessionId)) {
          socketManager.closeSocket(batchId);
          return;
        }
        const connection = answered ? CONNECTION.LOST : CONNECTION.UNREACHABLE;
        answered = false;
        updateAwaiting(uids, sessionId, (f) => connectionLost(f, connection));
      },
    });
  }, [socketManager, updateAwaiting, stillAwaiting, handleBatchStatus]);

  const beginSession = useCallback((candidates, transcribeMode) => {
    const sessionId = randomId('session');
    registerTranscribeSession({
      sessionId,
      fileUids: candidates.map((f) => f.uid),
    });

    const candidateUids = new Set(candidates.map((f) => f.uid));
    setFileList((current) =>
      current.map((f) =>
        candidateUids.has(f.uid)
          ? {
              ...f,
              status: 'processing',
              statusText: '上傳中',
              failure: null,
              connection: null,
              task_uuid: null,
              sessionId,
              transcribeMode,
            }
          : f
      )
    );
    return sessionId;
  }, [setFileList]);

  const uploadFile = useCallback(async (file) => {
    const formData = new FormData();
    formData.append('file', file.originFileObj);
    const { filename, recorded_at: recordedAt } = await api.upload(formData);
    return { serverFilename: filename, recordedAt };
  }, []);

  const startRegular = useCallback(async ({ provider, model, defaults, supports, device = null }) => {
    const candidates = fileList.filter(isRestartable);
    if (candidates.length === 0) {
      return { skipped: true };
    }

    const sessionId = beginSession(candidates, 'single');

    const openTranscriptionSocket = (file, { serverFilename, recordedAt }) => {
      let opened = false;
      let answered = false;
      let taskUuid = null;
      socketManager.openSocket(file.uid, WS_URLS.transcription(file.uid), {
        onOpen: () => {
          opened = true;
          const payload = buildSinglePayload({
            serverFilename: serverFilename ?? file.name,
            recordedAt,
            file,
            provider,
            model,
            defaults,
            supports,
            sessionId,
            device,
          });
          updateFile(file.uid, {
            statusText: '提交中',
            serverFilename,
            sentPrompt: payload.prompt,
          });
          socketManager.sendMessage(file.uid, payload);
        },
        onMessage: (event) => {
          answered = true;
          const data = parseStatus(event);
          if (!data?.file_uid) return;
          taskUuid = data.task_uuid ?? taskUuid;
          if (!ENDED.has(data.status_code)) {
            updateAwaiting([file.uid], sessionId, (f) => applyFileResult(f, data));
            return;
          }
          setFileList((current) =>
            current.map((f) => (f.uid === file.uid && f.sessionId === sessionId ? applyFileResult(f, data) : f))
          );
          socketManager.closeSocket(file.uid);
        },
        onClose: (event, { byClient }) => {
          if (byClient) return;
          if (!answered) {
            updateAwaiting([file.uid], sessionId, (f) => applyFileResult(f, SUBMISSION_LOST));
            return;
          }
          if (taskUuid) reattach(file.uid, sessionId, taskUuid);
        },
        onError: () => {
          // 連上之後才出錯：接著一定會關閉，交給 onClose
          // Chromium 在連上之後斷線時不觸發 error，其他瀏覽器可能會
          if (opened) return;
          message.error(`檔案 ${file.name} 的連線發生錯誤。`);
          updateFile(file.uid, {
            status: 'error',
            percent: 100,
            error: '連線錯誤',
            statusText: '連線失敗',
          });
        },
      });
    };

    for (const file of candidates) {
      try {
        openTranscriptionSocket(file, await uploadFile(file));
      } catch (error) {
        console.error(`上傳檔案 ${file.name} 失敗:`, error);
        updateFile(file.uid, {
          status: 'error',
          statusText: '上傳失敗',
          percent: 100,
          failure: uploadFailure(error),
        });
      }
    }

    return { skipped: false };
  }, [fileList, setFileList, updateFile, socketManager, updateAwaiting, reattach, beginSession, uploadFile]);

  const startBatch = useCallback(async ({ provider, model, defaults, supports }) => {
    const candidates = fileList.filter(isRestartable);
    if (candidates.length === 0) {
      return { skipped: true, reason: 'no-files' };
    }

    const sessionId = beginSession(candidates, 'batch');

    const uploaded = [];
    for (const file of candidates) {
      try {
        const { serverFilename, recordedAt } = await uploadFile(file);
        uploaded.push({ ...file, serverFilename, recordedAt });
        updateFile(file.uid, {
          statusText: '已上傳',
          serverFilename,
        });
      } catch (error) {
        console.error(`上傳檔案 ${file.name} 失敗:`, error);
        updateFile(file.uid, {
          status: 'error',
          statusText: '上傳失敗',
          percent: 100,
          failure: uploadFailure(error),
        });
      }
    }

    if (uploaded.length === 0) {
      message.error('所有檔案上傳失敗，無法送出批次');
      return { skipped: true, reason: 'all-upload-failed' };
    }

    const batchId = randomId('batch');
    const uids = uploaded.map((f) => f.uid);
    const watch = batchWatch(uids);
    let opened = false;

    socketManager.openSocket(batchId, WS_URLS.batch(batchId), {
      onOpen: () => {
        opened = true;
        const payload = buildBatchPayload({
          files: uploaded,
          provider,
          model,
          defaults,
          supports,
          sessionId,
        });
        const sentPrompts = new Map(payload.files.map((f) => [f.file_uid, f.prompt]));
        setFileList((current) =>
          current.map((f) =>
            sentPrompts.has(f.uid)
              ? { ...f, statusText: '提交中', sentPrompt: sentPrompts.get(f.uid) }
              : f
          )
        );
        socketManager.sendMessage(batchId, payload);
      },
      onMessage: (event) => {
        const data = parseStatus(event);
        if (!data) return;
        watch.heard(data);
        handleBatchStatus(batchId, uids, sessionId, data);
      },
      onClose: (event, { byClient }) => {
        if (byClient || !opened) return;
        if (watch.waiting) reattachBatch(batchId, uids, sessionId, watch);
      },
      onError: () => {
        if (opened) return;
        message.error('批次連線發生錯誤');
        updateAwaiting(uids, sessionId, (f) => ({
          ...f, status: 'error', percent: 100, error: '批次連線錯誤', statusText: '連線失敗',
        }));
      },
    });

    return { skipped: false, batchId };
  }, [fileList, setFileList, updateFile, socketManager, handleBatchStatus, reattachBatch, updateAwaiting,
    beginSession, uploadFile]);

  return { startRegular, startBatch };
}
