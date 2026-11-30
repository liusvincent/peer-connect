import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useMatch } from "react-router-dom";

import { useWebTransport } from "../hooks/useWebTransport";
import {
  RoomContext,
  type MediaStateUpdate,
  type RoomStatus,
} from "../contexts/RoomContext";

import type { Room } from "../types/models";
import type { ClientRequest, ServerEvent } from "../protocols";

type RoomEntryKind = "creating" | "joining";

type PendingRoomOperation =
  | {
      kind: "creating";
      operationKey: string;
      promise: Promise<Room>;
    }
  | {
      kind: "joining";
      operationKey: string;
      controller: AbortController;
      promise: Promise<Room>;
    }
  | {
      kind: "leaving";
      promise: Promise<void>;
    };

export function RoomProvider({ children }: { children: ReactNode }) {
  const transport = useWebTransport();
  const {
    disconnect: disconnectTransport,
    listen: listenToTransport,
    request: requestTransport,
  } = transport;
  const roomRoute = useMatch("/room/:roomId");
  const lobbyRoute = useMatch("/lobby/:roomId");
  const currentRoomId = roomRoute?.params.roomId ?? null;
  const currentLobbyId = lobbyRoute?.params.roomId ?? null;

  const [room, setRoom] = useState<Room | null>(null);
  const [status, setStatus] = useState<RoomStatus>("idle");
  // Enforces single-flight behavior before a status update can re-render the UI.
  const pendingOperationRef = useRef<PendingRoomOperation | null>(null);
  const previousRoomIdRef = useRef(currentRoomId);
  const previousLobbyIdRef = useRef(currentLobbyId);

  const activeRoom = transport.status === "disconnected" ? null : room;
  const activeStatus =
    transport.status === "disconnected" && status === "joined"
      ? "idle"
      : status;

  useEffect(() => {
    return listenToTransport((event: ServerEvent) => {
      if (event.type === "room-updated") {
        setRoom(event.room);
      }
    });
  }, [listenToTransport]);

  function startRoomEntry(
    kind: RoomEntryKind,
    operationKey: string,
    operation: () => Promise<Room>,
  ): Promise<Room> {
    const pending = pendingOperationRef.current;

    if (
      pending &&
      pending.kind !== "leaving" &&
      pending.kind === kind &&
      pending.operationKey === operationKey
    ) {
      return pending.promise;
    }

    if (pending) {
      return Promise.reject(
        new Error(`Cannot start ${kind} while ${pending.kind}`),
      );
    }

    if (transport.status !== "disconnected") {
      return Promise.reject(new Error("You are already in a room session"));
    }

    setStatus(kind);
    const controller = kind === "joining" ? new AbortController() : undefined;

    const promise = operation()
      .then((joinedRoom) => {
        controller?.signal.throwIfAborted();

        if (pendingOperationRef.current?.promise === promise) {
          setRoom(joinedRoom);
          setStatus("joined");
        }

        return joinedRoom;
      })
      .catch(async (error: unknown) => {
        if (pendingOperationRef.current?.promise === promise) {
          setStatus("idle");
        }

        if (controller?.signal.aborted) {
          // A connection may have completed while the route was changing.
          await disconnectTransport();
          throw controller.signal.reason;
        }

        throw error;
      })
      .finally(() => {
        if (pendingOperationRef.current?.promise === promise) {
          pendingOperationRef.current = null;
        }
      });

    pendingOperationRef.current = controller
      ? { kind: "joining", operationKey, controller, promise }
      : { kind: "creating", operationKey, promise };
    return promise;
  }

  function createRoom(userName: string): Promise<Room> {
    return startRoomEntry("creating", JSON.stringify([userName]), async () => {
      await transport.connect(userName);

      const message = {
        request_id: crypto.randomUUID(),
        type: "create-room",
      } satisfies ClientRequest;

      try {
        const response = await transport.request(message);
        return response.room;
      } catch (err) {
        await transport.disconnect();
        throw err;
      }
    });
  }

  function joinRoom(roomId: string, userName: string): Promise<Room> {
    const operationKey = JSON.stringify([roomId, userName]);

    return startRoomEntry("joining", operationKey, async () => {
      await transport.connect(userName);

      const message = {
        request_id: crypto.randomUUID(),
        type: "join-room",
        room_id: roomId,
      } satisfies ClientRequest;

      try {
        const response = await transport.request(message);
        return response.room;
      } catch (err) {
        await transport.disconnect();
        throw err;
      }
    });
  }

  const leaveRoom = useCallback(function leaveRoom(): Promise<void> {
    const pending = pendingOperationRef.current;

    if (pending?.kind === "leaving") {
      return pending.promise;
    }

    if (pending) {
      return Promise.reject(
        new Error(`Cannot leave while ${pending.kind}`),
      );
    }

    if (!room) {
      return Promise.reject(new Error("Not currently in a room"));
    }

    setStatus("leaving");

    const promise = (async () => {
      const message = {
        request_id: crypto.randomUUID(),
        type: "leave-room",
      } satisfies ClientRequest;

      try {
        await requestTransport(message);
      } finally {
        setRoom(null);
        await disconnectTransport();
      }
    })().finally(() => {
      if (pendingOperationRef.current?.promise === promise) {
        pendingOperationRef.current = null;
        setStatus("idle");
      }
    });

    pendingOperationRef.current = { kind: "leaving", promise };
    return promise;
  }, [disconnectTransport, requestTransport, room]);

  const updateMediaState = useCallback(async (
    update: MediaStateUpdate,
  ): Promise<void> => {
    if (status !== "joined") {
      throw new Error("Not currently in a room");
    }

    const message = {
      request_id: crypto.randomUUID(),
      type: "update-media-state",
      ...(update.cameraEnabled === undefined
        ? {}
        : { camera_enabled: update.cameraEnabled }),
      ...(update.microphoneEnabled === undefined
        ? {}
        : { microphone_enabled: update.microphoneEnabled }),
    } satisfies ClientRequest;

    await requestTransport(message);
  }, [requestTransport, status]);

  useEffect(() => {
    const previousLobbyId = previousLobbyIdRef.current;
    previousLobbyIdRef.current = currentLobbyId;

    const leftLobbyRoute =
      previousLobbyId !== null && previousLobbyId !== currentLobbyId;

    const pending = pendingOperationRef.current;

    if (!leftLobbyRoute || pending?.kind !== "joining") {
      return;
    }

    pending.controller.abort();

    void disconnectTransport().catch((err) => {
      console.error("[Room] Could not cancel room entry", err);
    });
  }, [currentLobbyId, disconnectTransport]);

  useEffect(() => {
    const previousRoomId = previousRoomIdRef.current;
    previousRoomIdRef.current = currentRoomId;

    const leftRoomRoute =
      previousRoomId !== null && previousRoomId !== currentRoomId;

    if (!leftRoomRoute || !activeRoom || activeStatus !== "joined") {
      return;
    }

    void leaveRoom().catch((err) => {
      console.error("[Room] Could not leave during navigation", err);
    });
  }, [activeRoom, activeStatus, currentRoomId, leaveRoom]);

  return (
    <RoomContext.Provider
      value={{
        room: activeRoom,
        status: activeStatus,
        createRoom,
        joinRoom,
        leaveRoom,
        updateMediaState,
      }}
    >
      {children}
    </RoomContext.Provider>
  );
}
