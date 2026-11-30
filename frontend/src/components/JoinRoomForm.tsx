import { useState } from "react";
import type { RoomStatus } from "../contexts/RoomContext";

type JoinRoomFormProps = {
  onJoin: (roomCode: string, userName: string) => Promise<void>;
  onCreate: (userName: string) => Promise<void>;
  roomStatus: RoomStatus;
};

export default function JoinRoomForm({
  onJoin,
  onCreate,
  roomStatus,
}: JoinRoomFormProps) {
  const [roomCode, setRoomCode] = useState("");
  const [userName, setUserName] = useState("");

  const validName = userName.trim() !== "";
  const validRoomCode = roomCode.trim() !== "";
  const roomBusy = roomStatus !== "idle";

  return (
    <section className="mx-auto w-full max-w-[42rem]">
      <div className="flex gap-1.5">
        <div className="flex min-w-0 flex-1 items-center rounded-full bg-[#202124] px-1.5 py-1 text-[#e8eaed]">
          <input
            className="min-w-0 flex-1 rounded-full bg-transparent px-5 py-3 text-base text-[#e8eaed] outline-none placeholder:text-[#9aa0a6]"
            placeholder="Name"
            aria-label="Display name"
            onChange={(event) => setUserName(event.target.value)}
          />

          <div className="h-8 w-px shrink-0 bg-[#5f6368]" />

          <input
            className="min-w-0 flex-1 bg-transparent px-5 py-3 text-base text-[#e8eaed] outline-none placeholder:text-[#9aa0a6]"
            placeholder="Room code"
            aria-label="Room code"
            onChange={(event) => setRoomCode(event.target.value)}
          />

          <button
            type="button"
            className="
              inline-flex h-12 min-w-20 items-center justify-center rounded-full bg-[#8ab4d6] px-5 text-base font-medium text-[#163a59] outline-none
              transition-colors hover:bg-[#79a6cc] hover:brightness-100
              disabled:bg-[#3c4043] disabled:text-[#9aa0a6]
            "
            onClick={() => onJoin(roomCode.trim(), userName.trim())}
            disabled={!validRoomCode || !validName || roomBusy}
          >
            Join
          </button>
        </div>

        <button
          type="button"
          className="
            inline-flex h-12 min-w-20 shrink-0 self-center items-center justify-center rounded-full bg-[#c4eed0] px-5 text-base font-medium text-[#0f5223] outline-none
            transition-colors hover:bg-[#b7e4c4] hover:brightness-100
            disabled:bg-[#3c4043] disabled:text-[#9aa0a6]
          "
          onClick={() => onCreate(userName.trim())}
          disabled={!validName || roomBusy}
        >
          {roomStatus === "creating" ? "Creating..." : "New"}
        </button>
      </div>
    </section>
  );
}
