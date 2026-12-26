import { useCallback, useEffect, useRef } from 'react';

const HEARTBEAT_INTERVAL_MS = 30_000;
const RECONNECT_MAX_ATTEMPTS = 5;
const RECONNECT_BASE_DELAY_MS = 1_000;
const RECONNECT_MAX_DELAY_MS = 30_000;

export function useTranscriptionSocket() {
  const slotsRef = useRef({});

  const _clearTimers = (slot) => {
    if (slot.hbTimer) {
      clearInterval(slot.hbTimer);
      slot.hbTimer = null;
    }
    if (slot.reconnectTimer) {
      clearTimeout(slot.reconnectTimer);
      slot.reconnectTimer = null;
    }
  };

  const closeSocket = useCallback((id, code = 1000) => {
    const slot = slotsRef.current[id];
    if (!slot) return;
    delete slotsRef.current[id];
    _clearTimers(slot);
    try {
      slot.socket.close(code);
    } catch {
      /* ignore */
    }
  }, []);

  const closeAll = useCallback((code = 1000) => {
    Object.keys(slotsRef.current).forEach((id) => closeSocket(id, code));
  }, [closeSocket]);

  /**
   * @param {string} id
   * @param {string} url
   * @param {object} handlers
   */
  const openSocket = useCallback((id, url, handlers = {}) => {
    const {
      onOpen,
      onMessage,
      onError,
      onClose,
      autoReconnect = false,
      maxReconnectAttempts = RECONNECT_MAX_ATTEMPTS,
    } = handlers;

    if (slotsRef.current[id]) {
      closeSocket(id);
    }

    const slot = {
      socket: null,
      attempts: 0,
      hbTimer: null,
      reconnectTimer: null,
      opts: { url, onOpen, onMessage, onError, onClose, autoReconnect },
    };
    slotsRef.current[id] = slot;

    const connect = () => {
      const ws = new WebSocket(url);
      slot.socket = ws;

      ws.onopen = (event) => {
        slot.attempts = 0;
        slot.hbTimer = setInterval(() => {
          if (ws.readyState === WebSocket.OPEN) {
            try {
              ws.send(JSON.stringify({ type: 'ping' }));
            } catch {
              /* ignore */
            }
          }
        }, HEARTBEAT_INTERVAL_MS);
        onOpen?.(event, ws);
      };

      ws.onmessage = (event) => {
        onMessage?.(event);
      };

      ws.onerror = (event) => {
        onError?.(event);
      };

      ws.onclose = (event) => {
        _clearTimers(slot);
        onClose?.(event, { byClient: slotsRef.current[id] !== slot });

        const stillRegistered = slotsRef.current[id] === slot;
        const shouldReconnect =
          autoReconnect &&
          stillRegistered &&
          event.code !== 1000 &&
          slot.attempts < maxReconnectAttempts;

        if (shouldReconnect) {
          const delay = Math.min(
            RECONNECT_BASE_DELAY_MS * Math.pow(2, slot.attempts),
            RECONNECT_MAX_DELAY_MS
          );
          slot.attempts += 1;
          slot.reconnectTimer = setTimeout(() => {
            if (slotsRef.current[id] === slot) {
              connect();
            }
          }, delay);
        } else if (stillRegistered) {
          delete slotsRef.current[id];
        }
      };
    };

    connect();
  }, [closeSocket]);

  const sendMessage = useCallback((id, payload) => {
    const slot = slotsRef.current[id];
    if (!slot || !slot.socket) return false;
    if (slot.socket.readyState !== WebSocket.OPEN) return false;
    const data = typeof payload === 'string' ? payload : JSON.stringify(payload);
    slot.socket.send(data);
    return true;
  }, []);

  useEffect(() => {
    return () => {
      Object.keys(slotsRef.current).forEach((id) => {
        const slot = slotsRef.current[id];
        if (!slot) return;
        _clearTimers(slot);
        try {
          slot.socket?.close(1000);
        } catch {
          /* ignore */
        }
      });
      slotsRef.current = {};
    };
  }, []);

  return { openSocket, closeSocket, closeAll, sendMessage };
}
