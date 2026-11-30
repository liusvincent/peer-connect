import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  connectWebTransport,
  disconnectWebTransport,
  listenToServerEvent,
  sendWebTransportRequest,
} from "./webtransport";

class ControlledReader {
  private readonly values: Uint8Array[] = [];
  private pending:
    | ((result: ReadableStreamReadResult<Uint8Array>) => void)
    | null = null;
  private done = false;

  read(): Promise<ReadableStreamReadResult<Uint8Array>> {
    const value = this.values.shift();
    if (value) return Promise.resolve({ value, done: false });
    if (this.done) return Promise.resolve({ value: undefined, done: true });

    return new Promise((resolve) => {
      this.pending = resolve;
    });
  }

  push(text: string): void {
    const value = new TextEncoder().encode(text);
    if (this.pending) {
      const resolve = this.pending;
      this.pending = null;
      resolve({ value, done: false });
      return;
    }
    this.values.push(value);
  }

  cancel(): Promise<void> {
    this.done = true;
    this.pending?.({ value: undefined, done: true });
    this.pending = null;
    return Promise.resolve();
  }

  releaseLock(): void {}
}

class CapturingWriter {
  readonly values: Uint8Array[] = [];
  closed = false;

  write(value: Uint8Array): Promise<void> {
    this.values.push(value);
    return Promise.resolve();
  }

  close(): Promise<void> {
    this.closed = true;
    return Promise.resolve();
  }

  releaseLock(): void {}
}

class FakeWebTransport {
  static instances: FakeWebTransport[] = [];
  static createReady: () => Promise<void> = () => Promise.resolve();

  readonly url: string;
  readonly options: WebTransportOptions;
  readonly reader = new ControlledReader();
  readonly writer = new CapturingWriter();
  readonly ready = FakeWebTransport.createReady();
  readonly createBidirectionalStream = vi.fn(async () => ({
    readable: {
      getReader: () => this.reader,
    },
    writable: {
      getWriter: () => this.writer,
    },
  }));
  readonly close = vi.fn();

  constructor(url: string, options: WebTransportOptions) {
    this.url = url;
    this.options = options;
    FakeWebTransport.instances.push(this);
  }
}

function currentTransport(): FakeWebTransport {
  const transport = FakeWebTransport.instances.at(-1);
  if (!transport) throw new Error("No fake WebTransport was created");
  return transport;
}

describe("WebTransport service", () => {
  beforeEach(() => {
    FakeWebTransport.instances = [];
    FakeWebTransport.createReady = () => Promise.resolve();
    vi.stubGlobal("WebTransport", FakeWebTransport);
  });

  afterEach(async () => {
    await disconnectWebTransport();
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("opens the configured URL with its SHA-256 certificate hash", async () => {
    await connectWebTransport(vi.fn());

    const transport = currentTransport();
    const hashes = transport.options.serverCertificateHashes;

    expect(transport.url).toBe("https://localhost:4433/wt");
    expect(hashes).toHaveLength(1);
    expect(hashes?.[0].algorithm).toBe("sha-256");
    expect(hashes?.[0].value.byteLength).toBe(32);
    expect(transport.createBidirectionalStream).toHaveBeenCalledOnce();
  });

  it("reassembles fragmented responses and matches their request IDs", async () => {
    await connectWebTransport(vi.fn());
    const transport = currentTransport();

    const response = sendWebTransportRequest({
      request_id: "join-1",
      type: "join-room",
      room_id: "room-1",
    });

    const encodedRequest = new TextDecoder().decode(transport.writer.values[0]);
    expect(JSON.parse(encodedRequest)).toEqual({
      request_id: "join-1",
      type: "join-room",
      room_id: "room-1",
    });

    transport.reader.push(
      '{"request_id":"join-1","type":"joined-room","room":',
    );
    transport.reader.push(
      '{"id":"room-1","participants":{}}}\n',
    );

    await expect(response).resolves.toMatchObject({
      type: "joined-room",
      room: { id: "room-1" },
    });
  });

  it("rejects pending requests when the transport disconnects", async () => {
    const onClose = vi.fn();
    await connectWebTransport(onClose);

    const response = sendWebTransportRequest({
      request_id: "leave-1",
      type: "leave-room",
    });
    const expectation = expect(response).rejects.toThrow(
      "WebTransport disconnected",
    );

    await disconnectWebTransport(new Error("connection lost"));

    await expectation;
    expect(currentTransport().writer.closed).toBe(true);
    expect(currentTransport().close).toHaveBeenCalledOnce();
    expect(currentTransport().close).toHaveBeenCalledWith({
      closeCode: 0,
      reason: "client disconnected",
    });
    expect(onClose).toHaveBeenCalledOnce();
  });

  it("reports a stream that closes unexpectedly", async () => {
    const onClose = vi.fn();
    await connectWebTransport(onClose);

    await currentTransport().reader.cancel();

    await vi.waitFor(() => {
      expect(onClose).toHaveBeenCalledWith(
        expect.objectContaining({
          message: "WebTransport stream closed unexpectedly",
        }),
      );
    });
  });

  it("closes an incomplete transport when connection setup times out", async () => {
    vi.useFakeTimers();
    FakeWebTransport.createReady = () => new Promise<void>(() => {});

    const connection = connectWebTransport(vi.fn());
    const expectation = expect(connection).rejects.toThrow(
      "Establish WebTransport Connection Failed",
    );

    await vi.advanceTimersByTimeAsync(30_000);
    await expectation;

    expect(currentTransport().close).toHaveBeenCalledOnce();
  });

  it("rejects a request when the server response times out", async () => {
    await connectWebTransport(vi.fn());
    vi.useFakeTimers();

    const response = sendWebTransportRequest({
      request_id: "create-room-1",
      type: "create-room",
    });
    const expectation = expect(response).rejects.toThrow(
      "Server response timed out",
    );

    await vi.advanceTimersByTimeAsync(30_000);
    await expectation;
  });

  it("isolates event listener failures", async () => {
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
    await connectWebTransport(vi.fn());
    const first = vi.fn(() => {
      throw new Error("listener failed");
    });
    const second = vi.fn();
    const unsubscribeFirst = listenToServerEvent(first);
    const unsubscribeSecond = listenToServerEvent(second);

    currentTransport().reader.push(
      '{"event_id":"event-1","type":"room-updated","room":{"id":"room-1","participants":{}}}\n',
    );

    await vi.waitFor(() => {
      expect(first).toHaveBeenCalledOnce();
      expect(second).toHaveBeenCalledOnce();
    });
    expect(consoleError).toHaveBeenCalledWith(
      "[WebTransport] Event listener failed for room-updated",
      expect.any(Error),
    );

    unsubscribeFirst();
    unsubscribeSecond();
  });

  it("ignores messages without a valid protocol envelope", async () => {
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
    await connectWebTransport(vi.fn());
    const listener = vi.fn();
    const unsubscribe = listenToServerEvent(listener);

    currentTransport().reader.push(
      '{"type":"room-updated","room":{"id":"room-1","participants":{}}}\n',
    );
    currentTransport().reader.push(
      '{"event_id":"event-1","type":"room-updated","room":{"id":"room-1","participants":{}}}\n',
    );

    await vi.waitFor(() => {
      expect(listener).toHaveBeenCalledOnce();
    });
    expect(consoleError).toHaveBeenCalledWith(
      "[WebTransport] Invalid server message envelope",
    );

    unsubscribe();
  });
});
