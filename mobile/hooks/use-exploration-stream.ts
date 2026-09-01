import { useEffect, useRef, useState } from 'react';

import { EXPLORATION_STREAM_URL } from '@/constants/api';
import type { ExplorationStatus, SnapshotMessage, StatusMessage, StreamMessage } from '@/types/exploration';

const INITIAL_STATUS: StatusMessage = {
  type: 'status',
  status: 'idle',
  running: false,
  iteration: 0,
  error: null,
};

function isStreamMessage(value: unknown): value is StreamMessage {
  if (!value || typeof value !== 'object') {
    return false;
  }
  const candidate = value as { type?: unknown };
  return candidate.type === 'status' || candidate.type === 'snapshot';
}

function statusFromSnapshot(snapshot: SnapshotMessage): StatusMessage {
  return {
    type: 'status',
    status: snapshot.status,
    running: snapshot.status === 'connecting' || snapshot.status === 'running',
    iteration: snapshot.iteration,
    error: snapshot.status === 'error' ? snapshot.message : null,
  };
}

export function useExplorationStream() {
  const [connected, setConnected] = useState(false);
  const [status, setStatus] = useState<StatusMessage>(INITIAL_STATUS);
  const [snapshot, setSnapshot] = useState<SnapshotMessage | null>(null);
  const reconnectAttemptRef = useRef(0);
  const reconnectTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const socketRef = useRef<WebSocket | null>(null);

  useEffect(() => {
    let disposed = false;

    function clearReconnectTimer() {
      if (reconnectTimerRef.current) {
        clearTimeout(reconnectTimerRef.current);
        reconnectTimerRef.current = null;
      }
    }

    function scheduleReconnect() {
      if (disposed) {
        return;
      }
      const delay = Math.min(5000, 500 * 2 ** reconnectAttemptRef.current);
      reconnectAttemptRef.current += 1;
      clearReconnectTimer();
      reconnectTimerRef.current = setTimeout(connect, delay);
    }

    function connect() {
      clearReconnectTimer();
      console.log(`[exploration-stream] Connecting ${EXPLORATION_STREAM_URL}`);
      const socket = new WebSocket(EXPLORATION_STREAM_URL);
      socketRef.current = socket;

      socket.onopen = () => {
        console.log('[exploration-stream] Connected');
        reconnectAttemptRef.current = 0;
        setConnected(true);
      };

      socket.onmessage = (event) => {
        try {
          const parsed = JSON.parse(String(event.data));
          if (!isStreamMessage(parsed)) {
            return;
          }
          if (parsed.type === 'status') {
            setStatus(parsed);
            return;
          }
          setSnapshot(parsed);
          setStatus(statusFromSnapshot(parsed));
        } catch (error) {
          console.error('[exploration-stream] Invalid message', error);
        }
      };

      socket.onerror = (event) => {
        console.error('[exploration-stream] WebSocket error', event);
        setConnected(false);
      };

      socket.onclose = (event) => {
        console.log(`[exploration-stream] Closed code=${event.code} reason=${event.reason}`);
        setConnected(false);
        if (socketRef.current === socket) {
          socketRef.current = null;
        }
        scheduleReconnect();
      };
    }

    connect();

    return () => {
      disposed = true;
      clearReconnectTimer();
      socketRef.current?.close();
      socketRef.current = null;
    };
  }, []);

  const effectiveStatus: ExplorationStatus = status.status;

  return {
    connected,
    snapshot,
    status: effectiveStatus,
    statusMessage: status,
  };
}
