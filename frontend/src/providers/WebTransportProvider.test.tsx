import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useWebTransport } from "../hooks/useWebTransport";
import { deferred } from "../test/deferred";
import { WebTransportProvider } from "./WebTransportProvider";

const serviceMocks = vi.hoisted(() => ({
  connect: vi.fn(),
  disconnect: vi.fn(),
  request: vi.fn(),
  send: vi.fn(),
  listen: vi.fn(() => vi.fn()),
}));

vi.mock("../services/webtransport", () => ({
  connectWebTransport: serviceMocks.connect,
  disconnectWebTransport: serviceMocks.disconnect,
  sendWebTransportRequest: serviceMocks.request,
  sendMessage: serviceMocks.send,
  listenToServerEvent: serviceMocks.listen,
}));

function Wrapper({ children }: { children: ReactNode }) {
  return <WebTransportProvider>{children}</WebTransportProvider>;
}

describe("WebTransportProvider", () => {
  let closeHandler: ((error?: unknown) => void) | undefined;

  beforeEach(() => {
    serviceMocks.connect.mockReset();
    serviceMocks.disconnect.mockReset();
    serviceMocks.request.mockReset();
    serviceMocks.send.mockReset();
    serviceMocks.listen.mockReset().mockReturnValue(vi.fn());

    closeHandler = undefined;
    serviceMocks.connect.mockImplementation(async (handler) => {
      closeHandler = handler;
    });
    serviceMocks.disconnect.mockImplementation(async (error) => {
      closeHandler?.(error);
    });
  });

  it("shares connection setup and stores the user and ICE configuration", async () => {
    const answer = deferred<{
      request_id: string;
      type: "user-answer";
      id: string;
      ice_servers: Array<{
        urls: string[];
        username: string | null;
        credential: string | null;
      }>;
    }>();
    serviceMocks.request.mockReturnValue(answer.promise);

    const { result } = renderHook(() => useWebTransport(), {
      wrapper: Wrapper,
    });

    let first!: Promise<void>;
    let second!: Promise<void>;
    act(() => {
      first = result.current.connect("Vincent");
      second = result.current.connect("Vincent");
    });

    await waitFor(() => {
      expect(serviceMocks.connect).toHaveBeenCalledOnce();
      expect(serviceMocks.request).toHaveBeenCalledOnce();
    });

    answer.resolve({
      request_id: "user-1",
      type: "user-answer",
      id: "participant-1",
      ice_servers: [
        {
          urls: ["turn:turn.example.com"],
          username: "user",
          credential: "credential",
        },
      ],
    });

    await act(async () => {
      await Promise.all([first, second]);
    });

    expect(result.current.status).toBe("connected");
    expect(result.current.user).toEqual({ id: "participant-1", name: "Vincent" });
    expect(result.current.iceServers).toEqual([
      {
        urls: ["turn:turn.example.com"],
        username: "user",
        credential: "credential",
      },
    ]);
  });

  it("disconnects and restores state when user creation fails", async () => {
    serviceMocks.request.mockRejectedValue(new Error("server rejected user"));

    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
    const { result } = renderHook(() => useWebTransport(), {
      wrapper: Wrapper,
    });

    await act(async () => {
      await expect(result.current.connect("Vincent")).rejects.toThrow(
        "server rejected user",
      );
    });

    expect(serviceMocks.disconnect).toHaveBeenCalledOnce();
    expect(result.current.status).toBe("disconnected");
    expect(result.current.user).toBeNull();
    expect(consoleError).toHaveBeenCalled();
  });

  it("disconnects on page hide and removes the listener on unmount", () => {
    const view = renderHook(() => useWebTransport(), {
      wrapper: Wrapper,
    });

    window.dispatchEvent(new Event("pagehide"));
    expect(serviceMocks.disconnect).toHaveBeenCalledOnce();

    serviceMocks.disconnect.mockClear();
    view.unmount();
    expect(serviceMocks.disconnect).toHaveBeenCalledOnce();

    serviceMocks.disconnect.mockClear();
    window.dispatchEvent(new Event("pagehide"));
    expect(serviceMocks.disconnect).not.toHaveBeenCalled();
  });

  it("reports an unexpected disconnection after connecting", async () => {
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
    serviceMocks.request.mockResolvedValue({
      request_id: "user-1",
      type: "user-answer",
      id: "participant-1",
      ice_servers: [],
    });
    const { result } = renderHook(() => useWebTransport(), {
      wrapper: Wrapper,
    });

    await act(async () => {
      await result.current.connect("Vincent");
    });

    act(() => {
      closeHandler?.(new Error("connection lost"));
    });

    expect(result.current.status).toBe("disconnected");
    expect(result.current.connectionError).toBe(
      "Connection lost. Please try again.",
    );
    expect(consoleError).toHaveBeenCalledWith(
      "[WebTransport] Connection closed with error",
      expect.any(Error),
    );

    act(() => {
      result.current.clearConnectionError();
    });

    expect(result.current.connectionError).toBeNull();
  });
});
