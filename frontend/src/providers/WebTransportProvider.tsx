import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";

import {
  WebTransportContext,
  type WebTransportStatus,
  type WebTransportUser,
} from "../contexts/WebTransportContext";

import {
  connectWebTransport,
  disconnectWebTransport,
  sendWebTransportRequest,
  sendMessage,
  listenToServerEvent,
} from "../services/webtransport";

import type {
  ResponseFor,
  ClientRequest,
  ClientEvent,
  ServerEvent,
  IceServerInfo,
} from "../protocols";

export function WebTransportProvider({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<WebTransportStatus>("disconnected");
  const [user, setUser] = useState<WebTransportUser | null>(null);
  const [iceServers, setIceServers] = useState<RTCIceServer[]>([]);
  const [connectionError, setConnectionError] = useState<string | null>(null);

  const connectedRef = useRef(false);
  const connectionPromiseRef = useRef<Promise<void> | null>(null);

  const handleClose = useCallback((err?: unknown): void => {
    const wasConnected = connectedRef.current;

    if (err) {
      console.error("[WebTransport] Connection closed with error", err);

      if (wasConnected) {
        setConnectionError("Connection lost. Please try again.");
      }
    }

    connectedRef.current = false;

    setUser(null);
    setIceServers([]);
    setStatus("disconnected");
  }, []);

  const connect = useCallback(async (userName: string): Promise<void> => {
    if (connectedRef.current) return;

    if (connectionPromiseRef.current) {
      return connectionPromiseRef.current;
    }

    setStatus("connecting");
    setConnectionError(null);

    const connectionPromise = (async () => {
      await connectWebTransport(handleClose);

      try {
        const message = {
          request_id: crypto.randomUUID(),
          type: "create-user",
          user_name: userName,
        } satisfies ClientRequest;

        const response = await sendWebTransportRequest(message);

        connectedRef.current = true;

        setUser({ id: response.id, name: userName });
        setIceServers(response.ice_servers.map(toRTCIceServer));
        setStatus("connected");
      } catch (err) {
        await disconnectWebTransport(err);
        throw err;
      }
    })();

    connectionPromiseRef.current = connectionPromise;

    try {
      return await connectionPromise;
    } finally {
      if (connectionPromiseRef.current === connectionPromise) {
        connectionPromiseRef.current = null;
      }
    }
  }, [handleClose]);

  const disconnect = useCallback(async (): Promise<void> => {
    if (!connectedRef.current && !connectionPromiseRef.current) {
      return;
    }

    setStatus("disconnecting");
    await disconnectWebTransport();
  }, []);

  const clearConnectionError = useCallback((): void => {
    setConnectionError(null);
  }, []);

  const request = useCallback(
    async <T extends ClientRequest>(
      message: T,
    ): Promise<ResponseFor<T["type"]>> => {
      if (!connectedRef.current) {
        return Promise.reject(new Error("WebTransport is not connected"));
      }
      return sendWebTransportRequest(message);
    },
    [],
  );

  const sendEvent = useCallback(
    async <T extends ClientEvent>(message: T): Promise<void> => {
      if (!connectedRef.current) {
        return Promise.reject(new Error("WebTransport is not connected"));
      }
      await sendMessage(message);
    },
    [],
  );

  const listen = useCallback(function listen(
    listener: (event: ServerEvent) => void | Promise<void>,
  ): () => void {
    return listenToServerEvent(listener);
  }, []);

  useEffect(() => {
    function handlePageHide(): void {
      void disconnectWebTransport();
    }

    window.addEventListener("pagehide", handlePageHide);

    return () => {
      window.removeEventListener("pagehide", handlePageHide);
      void disconnectWebTransport();
    };
  }, []);

  return (
    <WebTransportContext.Provider
      value={{
        status,
        user,
        iceServers,
        connectionError,
        connect,
        disconnect,
        clearConnectionError,
        request,
        sendEvent,
        listen,
      }}
    >
      {children}
    </WebTransportContext.Provider>
  );
}

function toRTCIceServer(server: IceServerInfo): RTCIceServer {
  return {
    urls: server.urls,
    ...(server.username ? { username: server.username } : {}),
    ...(server.credential ? { credential: server.credential } : {}),
  };
}
