import { createContext } from "react";
import type { Room } from "../types/models"

type RoomContextValue = {
  room: Room | null;

  createRoom: (userName: string) => Promise<Room>;
  joinRoom: (roomId: string, userName: string) => Promise<Room>;
  leaveRoom: () => Promise<void>;
};

export const RoomContext = createContext<RoomContextValue | undefined>(
  undefined,
);
