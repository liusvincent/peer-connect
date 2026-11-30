import {
  Navigate,
  useLocation,
  useNavigate,
  useParams,
} from "react-router-dom";
import { useState, useEffect } from "react";

import { useRoom } from "../hooks/useRoom";
import { useLocalMedia } from "../hooks/useLocalMedia";

import VideoPreview from "../components/VideoPreview";

export default function Lobby() {
  const navigate = useNavigate();
  const location = useLocation();
  const { roomId } = useParams();
  const { joinRoom, status: roomStatus } = useRoom();
  const localMedia = useLocalMedia();
  const { start: startLocalMedia } = localMedia;

  const targetRoomId = roomId ?? "";
  const state = location.state as { userName?: unknown } | null;
  const userName =
    typeof state?.userName === "string" ? state.userName.trim() : "";

  const [lobbyError, setLobbyError] = useState<string | null>(null);

  useEffect(() => {
    void startLocalMedia().catch(() => {});
  }, [startLocalMedia]);

  if (!targetRoomId || !userName) {
    return <Navigate to="/" replace />;
  }

  async function handleJoinRoom(): Promise<void> {
    setLobbyError(null);
    try {
      const room = await joinRoom(targetRoomId, userName);
      navigate(`/room/${encodeURIComponent(room.id)}`);
    } catch (err) {
      if (isAbortError(err)) return;

      console.error("[Room] Could not join room", err);
      setLobbyError("Could not join the room.");
    }
  }

  const displayedError = lobbyError ?? localMedia.error;
  const mediaRequestFinished =
    localMedia.status === "ready" || localMedia.status === "error";
  const canJoin = mediaRequestFinished && roomStatus === "idle";

  function closeErrorDialog(): void {
    setLobbyError(null);
    localMedia.clearError();
  }

  return (
    <main className="flex h-svh w-full flex-col items-center justify-center gap-8 overflow-hidden px-4 py-6 text-white lg:flex-row lg:gap-16 lg:px-8">
      <div className="w-full max-w-4xl min-w-0 lg:w-auto lg:flex-1">
        <VideoPreview />
      </div>

      <div className="flex shrink-0 flex-col items-center justify-center gap-3">
        <h2 className="text-2xl text-[#e8eaed]">
          Ready to Join?
        </h2>
        <button
          type="button"
          className="w-25 rounded-full bg-[#8ab4d6] px-6 py-3 font-medium text-[#163a59] outline-none transition-colors hover:bg-[#79a6cc] hover:brightness-100 disabled:bg-[#3c4043] disabled:text-[#9aa0a6]"
          onClick={handleJoinRoom}
          disabled={!canJoin}
        >
          {roomStatus === "joining"
            ? "Joining..."
            : localMedia.status === "error"
              ? "Join without media"
              : "Join"}
        </button>
      </div>

      {displayedError && (
        <div className="fixed bottom-4 left-4 max-w-sm rounded-lg bg-[#303134] px-4 py-3 text-sm text-white shadow-lg">
          <div className="flex items-center gap-4">
            <p>{displayedError}</p>

            <button
              onClick={() => {
                closeErrorDialog();
                if (!lobbyError) {
                  void startLocalMedia().catch(() => {});
                }
              }}
              className="ml-auto font-medium text-blue-300 hover:text-blue-200"
            >
              {lobbyError ? "Dismiss" : "Retry"}
            </button>
            
          </div>
        </div>
      )}
    </main>
  );
}

function isAbortError(err: unknown): boolean {
  return err instanceof DOMException && err.name === "AbortError";
}
