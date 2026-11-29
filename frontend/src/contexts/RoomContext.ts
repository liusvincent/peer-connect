import { createContext } from "react";
import type { Room } from "../types/models";

export type RoomStatus =
  | "idle"
  | "creating"
  | "joining"
  | "joined"
  | "leaving";

export type MediaStateUpdate =
  | {
      cameraEnabled: boolean;
      microphoneEnabled?: boolean;
    }
  | {
      cameraEnabled?: boolean;
      microphoneEnabled: boolean;
    };

type RoomContextValue = {
  room: Room | null;
  status: RoomStatus;

  createRoom: (userName: string) => Promise<Room>;
  joinRoom: (roomId: string, userName: string) => Promise<Room>;
  leaveRoom: () => Promise<void>;
  updateMediaState: (update: MediaStateUpdate) => Promise<void>;
};

export const RoomContext = createContext<RoomContextValue | undefined>(
  undefined,
);
