import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import {
  MemoryRouter,
  useNavigate,
} from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ServerEvent } from "../protocols";
import { useRoom } from "../hooks/useRoom";
import { deferred } from "../test/deferred";
import { RoomProvider } from "./RoomProvider";

const transport = vi.hoisted(() => ({
  status: "disconnected",
  connect: vi.fn(),
  disconnect: vi.fn(),
  request: vi.fn(),
  listen: vi.fn(),
}));

vi.mock("../hooks/useWebTransport", () => ({
  useWebTransport: () => transport,
}));

let transportListener!: (event: ServerEvent) => void | Promise<void>;

function renderProvider(initialEntry: string) {
  function Wrapper({ children }: { children: ReactNode }) {
    return (
      <MemoryRouter initialEntries={[initialEntry]}>
        <RoomProvider>{children}</RoomProvider>
      </MemoryRouter>
    );
  }

  return renderHook(
    () => ({ room: useRoom(), navigate: useNavigate() }),
    { wrapper: Wrapper },
  );
}

describe("RoomProvider", () => {
  beforeEach(() => {
    transport.status = "disconnected";
    transport.connect.mockReset().mockImplementation(async () => {
      transport.status = "connected";
    });
    transport.disconnect.mockReset().mockImplementation(async () => {
      transport.status = "disconnected";
    });
    transport.request.mockReset();
    transport.listen.mockReset().mockImplementation((listener) => {
      transportListener = listener;
      return vi.fn();
    });
  });

  it("shares duplicate room-entry operations", async () => {
    const answer = deferred<{
      type: "joined-room";
      request_id: string;
      room: { id: string; participants: Record<string, never> };
    }>();
    transport.request.mockReturnValue(answer.promise);
    const { result } = renderProvider("/lobby/room-1");

    let first!: Promise<unknown>;
    let second!: Promise<unknown>;
    act(() => {
      first = result.current.room.joinRoom("room-1", "Vincent");
      second = result.current.room.joinRoom("room-1", "Vincent");
    });

    await waitFor(() => {
      expect(transport.connect).toHaveBeenCalledOnce();
      expect(transport.request).toHaveBeenCalledOnce();
    });

    answer.resolve({
      type: "joined-room",
      request_id: "join-1",
      room: { id: "room-1", participants: {} },
    });

    await act(async () => {
      await Promise.all([first, second]);
    });

    expect(result.current.room.status).toBe("joined");
    expect(result.current.room.room?.id).toBe("room-1");
  });

  it("disconnects when room creation fails", async () => {
    transport.request.mockRejectedValue(new Error("room creation failed"));
    const { result } = renderProvider("/");

    await act(async () => {
      await expect(
        result.current.room.createRoom("Vincent"),
      ).rejects.toThrow("room creation failed");
    });

    expect(transport.connect).toHaveBeenCalledWith("Vincent");
    expect(transport.request).toHaveBeenCalledWith(
      expect.objectContaining({ type: "create-room" }),
    );
    expect(transport.disconnect).toHaveBeenCalledOnce();
    expect(result.current.room.status).toBe("idle");
    expect(result.current.room.room).toBeNull();
  });

  it("cancels an unfinished join when the lobby route is left", async () => {
    const answer = deferred<never>();
    transport.request.mockReturnValue(answer.promise);
    transport.disconnect.mockImplementation(async () => {
      answer.reject(new Error("transport disconnected"));
    });
    const { result } = renderProvider("/lobby/room-1");

    let joining!: Promise<unknown>;
    act(() => {
      joining = result.current.room.joinRoom("room-1", "Vincent");
    });
    const expectation = expect(joining).rejects.toMatchObject({
      name: "AbortError",
    });

    await waitFor(() => expect(transport.request).toHaveBeenCalledOnce());
    act(() => result.current.navigate("/"));

    await act(async () => {
      await expectation;
    });
    expect(transport.disconnect).toHaveBeenCalled();
    expect(result.current.room.status).toBe("idle");
  });

  it("applies room updates and leaves when navigating away from an active room", async () => {
    transport.request.mockImplementation(async (message: { type: string }) => {
      if (message.type === "join-room") {
        return {
          type: "joined-room",
          request_id: "join-1",
          room: { id: "room-1", participants: {} },
        };
      }
      return {
        type: "left-room",
        request_id: "leave-1",
        room_id: "room-1",
      };
    });
    const { result } = renderProvider("/lobby/room-1");

    await act(async () => {
      await result.current.room.joinRoom("room-1", "Vincent");
    });
    act(() => result.current.navigate("/room/room-1"));

    await act(async () => {
      transportListener({
        type: "room-updated",
        event_id: "event-1",
        room: {
          id: "room-1",
          participants: {
            "participant-1": {
              id: "participant-1",
              name: "Vincent",
              camera_enabled: true,
              microphone_enabled: false,
            },
          },
        },
      });
    });
    expect(
      result.current.room.room?.participants["participant-1"]?.name,
    ).toBe("Vincent");

    act(() => result.current.navigate("/"));

    await waitFor(() => {
      expect(transport.request).toHaveBeenCalledWith(
        expect.objectContaining({ type: "leave-room" }),
      );
      expect(transport.disconnect).toHaveBeenCalled();
    });
    expect(result.current.room.room).toBeNull();
  });

  it("sends participant media state through the room protocol", async () => {
    transport.request.mockImplementation(async (message: { type: string }) => {
      if (message.type === "join-room") {
        return {
          type: "joined-room",
          request_id: "join-1",
          room: { id: "room-1", participants: {} },
        };
      }
      return {
        type: "media-state-updated",
        request_id: "media-1",
      };
    });
    const { result } = renderProvider("/lobby/room-1");

    await act(async () => {
      await result.current.room.joinRoom("room-1", "Vincent");
    });
    await act(async () => {
      await result.current.room.updateMediaState({
        microphoneEnabled: false,
      });
    });

    expect(transport.request).toHaveBeenLastCalledWith(
      expect.objectContaining({
        type: "update-media-state",
        microphone_enabled: false,
      }),
    );
    expect(
      transport.request.mock.calls.at(-1)?.[0],
    ).not.toHaveProperty("camera_enabled");
  });
});
