import { createContext } from "react";
import type { Room } from "../types/models";

export type RoomStatus =
  | "idle"
  | "creating"
  | "joining"
  | "joined"
  | "leaving";

type RoomContextValue = {
  room: Room | null;
  status: RoomStatus;

  createRoom: (userName: string) => Promise<Room>;
  joinRoom: (roomId: string, userName: string) => Promise<Room>;
  leaveRoom: () => Promise<void>;
  updateMediaState: (
    cameraEnabled: boolean,
    microphoneEnabled: boolean,
  ) => Promise<void>;
};

export const RoomContext = createContext<RoomContextValue | undefined>(
  undefined,
);
