import { parseServerMessage } from "../protocols";
import {
  CONNECTION_SETUP_TIMEOUT_MS,
  withTimeout,
} from "../utils/withTimeout";

import type {
  ServerMessage,
  ClientMessage,
  ServerEvent,
  ServerResponse,
  ClientRequest,
  ResponseFor,
} from "../protocols";

const convertHexToBytes = (hex: string): Uint8Array =>
  Uint8Array.from({ length: hex.length / 2 }, (_, i) =>
    parseInt(hex.slice(i * 2, i * 2 + 2), 16),
  );

const WEBTRANSPORT_URL = import.meta.env.VITE_WEBTRANSPORT_URL;
const WEBTRANSPORT_CERTIFICATE_HASH =
  import.meta.env.VITE_WEBTRANSPORT_CERTIFICATE_HASH;

if (!WEBTRANSPORT_URL) {
  throw new Error("VITE_WEBTRANSPORT_URL is not configured");
}

if (!WEBTRANSPORT_CERTIFICATE_HASH) {
  throw new Error("VITE_WEBTRANSPORT_CERTIFICATE_HASH is not configured");
}

if (!/^[0-9a-fA-F]{64}$/.test(WEBTRANSPORT_CERTIFICATE_HASH)) {
  throw new Error(
    "VITE_WEBTRANSPORT_CERTIFICATE_HASH must be a 64-character SHA-256 hash",
  );
}

const certificateHash = convertHexToBytes(WEBTRANSPORT_CERTIFICATE_HASH);

let transport: WebTransport | null = null;
let writer: WritableStreamDefaultWriter<Uint8Array> | null = null;
let reader: ReadableStreamDefaultReader<Uint8Array> | null = null;

type CloseProviderHandler = (error?: unknown) => void;

let closeHandler: CloseProviderHandler | null = null;

export async function connectWebTransport(onClose: CloseProviderHandler): Promise<void> {
  if (transport && writer && reader) {
    return;
  }

  try {
    // clean up incomplete/stale connections
    await disconnectWebTransport();
    closeHandler = onClose;

    if (import.meta.env.DEV) {
      console.debug("[WebTransport] Connecting");
    }

    const currentTransport = new WebTransport(WEBTRANSPORT_URL, {
      serverCertificateHashes: [
        {
          algorithm: "sha-256",
          value: certificateHash.buffer as ArrayBuffer,
        },
      ],
    });
    transport = currentTransport;

    const stream = await withTimeout(
      (async () => {
        await currentTransport.ready;
        return currentTransport.createBidirectionalStream();
      })(),
      CONNECTION_SETUP_TIMEOUT_MS,
      "WebTransport connection timed out",
    );

    if (transport !== currentTransport) {
      currentTransport.close();
      throw new DOMException(
        "WebTransport connection was cancelled",
        "AbortError",
      );
    }

    writer = stream.writable.getWriter();
    reader = stream.readable.getReader();

    if (import.meta.env.DEV) {
      console.debug("[WebTransport] Connected");
    }

    void listenForMessage(reader);
  } catch (err) {
    await disconnectWebTransport().catch((cleanupErr: unknown) => {
      console.error("[WebTransport] Cleanup failed", cleanupErr);
    });
    throw new Error("Establish WebTransport Connection Failed", { cause: err });
  }
}

async function listenForMessage(
  currentReader: ReadableStreamDefaultReader<Uint8Array>,
): Promise<void> {
  let readBuffer = "";
  let closeError: unknown;
  const decoder = new TextDecoder();

  try {
    while (true) {
      const { value, done } = await currentReader.read();

      if (done) {
        closeError = new Error("WebTransport stream closed unexpectedly");
        break;
      }

      if (!value) continue;

      readBuffer += decoder.decode(value, { stream: true });

      let newlineIndex;

      while ((newlineIndex = readBuffer.indexOf("\n")) !== -1) {
        const rawMessage = readBuffer.slice(0, newlineIndex);
        readBuffer = readBuffer.slice(newlineIndex + 1);

        if (!rawMessage.trim()) continue;

        let parsedMessage: unknown;

        try {
          parsedMessage = JSON.parse(rawMessage);
        } catch (err) {
          console.error("[WebTransport] Invalid server JSON", err);
          continue;
        }

        if (!isServerMessageEnvelope(parsedMessage)) {
          console.error("[WebTransport] Invalid server message envelope");
          continue;
        }

        handleMessage(parsedMessage);
      }
    }
  } catch (err) {
    closeError = err;
  } finally {
    if (reader === currentReader) {
      await disconnectWebTransport(closeError);
    }
  }
}

function handleMessage(message: ServerMessage): void {
  if (message.type === "message-error") {
    console.error(`[WebTransport] Server rejected message: ${message.message}`);
    return;
  }

  if ("request_id" in message) {
    handleResponse(message);
    return;
  }

  if ("event_id" in message) {
    dispatchEvent(message);
  }
}

type ServerEventListener = (
  event: ServerEvent,
) => void | Promise<void>;

const serverEventListeners = new Set<ServerEventListener>();

export function listenToServerEvent(
  handler: ServerEventListener,
): () => void {
  serverEventListeners.add(handler);

  return () => {
    serverEventListeners.delete(handler);
  };
}

function dispatchEvent(event: ServerEvent): void {
  if (event.type === "event-error") {
    console.error(
      `[WebTransport] Server failed to process event ${event.event_id}: ${event.message}`,
    );
    return;
  }

  for (const listener of [...serverEventListeners]) {
    try {
      const task = listener(event);

      void Promise.resolve(task).catch((error: unknown) => {
        console.error(
          `[WebTransport] Event listener failed for ${event.type}`,
          error,
        );
      });
    } catch (error) {
      console.error(
        `[WebTransport] Event listener failed for ${event.type}`,
        error,
      );
    }
  }
}

type PendingRequest = {
  resolve: (message: ServerResponse) => void;
  reject: (error: Error) => void;
  timeout: ReturnType<typeof setTimeout>;
};

const pendingRequests = new Map<string, PendingRequest>();

function handleResponse(message: ServerResponse): void {
  if (!message.request_id) return;

  const pending = pendingRequests.get(message.request_id);
  if (!pending) return;

  removePendingRequest(message.request_id);

  if (message.type === "request-error") {
    pending.reject(new Error(message.message));
    return;
  }

  pending.resolve(message);
}

export async function sendWebTransportRequest<T extends ClientRequest>(
  message: T,
): Promise<ResponseFor<T["type"]>> {
  const responsePromise = waitForResponse(message.request_id);

  try {
    await sendMessage(message);
    const response = await responsePromise;
    return parseServerMessage<T["type"]>(message.type, response);
  } finally {
    removePendingRequest(message.request_id);
  }
}

async function waitForResponse(
  requestId: string,
  timeoutMs: number = 30_000,
): Promise<ServerResponse> {
  if (pendingRequests.has(requestId)) {
    return Promise.reject(new Error(`Duplicate request ID: ${requestId}`));
  }

  return new Promise((resolve, reject) => {
    const timeout = setTimeout(() => {
      pendingRequests.delete(requestId);
      reject(new Error("Server response timed out"));
    }, timeoutMs);

    pendingRequests.set(requestId, {
      resolve,
      reject,
      timeout,
    });
  });
}

export async function sendMessage(message: ClientMessage): Promise<void> {
  if (!writer) {
    throw new Error("WebTransport is not connected");
  }
  const encodedMessage = new TextEncoder().encode(
    `${JSON.stringify(message)}\n`,
  );
  await writer.write(encodedMessage);
}

function removePendingRequest(requestId: string): void {
  const pending = pendingRequests.get(requestId);
  if (!pending) return;

  clearTimeout(pending.timeout);
  pendingRequests.delete(requestId);
}

export async function disconnectWebTransport(err?: unknown): Promise<void> {
  const oldReader = reader;
  const oldWriter = writer;
  const oldTransport = transport;
  const oldCloseHandler = closeHandler;

  reader = null;
  writer = null;
  transport = null;
  closeHandler = null;

  rejectPendingRequests(new Error("WebTransport disconnected", { cause: err }));

  oldTransport?.close({
    closeCode: 0,
    reason: "client disconnected",
  });
  oldCloseHandler?.(err);

  await Promise.allSettled([oldReader?.cancel(), oldWriter?.close()]);

  oldReader?.releaseLock();
  oldWriter?.releaseLock();
}

function rejectPendingRequests(err: Error): void {
  for (const pending of pendingRequests.values()) {
    clearTimeout(pending.timeout);
    pending.reject(err);
  }

  pendingRequests.clear();
}

function isServerMessageEnvelope(value: unknown): value is ServerMessage {
  if (!isRecord(value) || typeof value.type !== "string") {
    return false;
  }

  switch (value.type) {
    case "webrtc-answer":
    case "user-answer":
    case "joined-room":
    case "left-room":
    case "media-state-updated":
      return typeof value.request_id === "string";

    case "request-error":
      return (
        typeof value.request_id === "string" &&
        typeof value.message === "string"
      );

    case "webrtc-offer-needed":
    case "room-updated":
      return typeof value.event_id === "string";

    case "event-error":
      return (
        typeof value.event_id === "string" &&
        typeof value.message === "string"
      );

    case "message-error":
      return typeof value.message === "string";

    default:
      return false;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}
