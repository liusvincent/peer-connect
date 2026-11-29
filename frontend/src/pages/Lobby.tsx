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

      console.error(err);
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
    <main className="flex min-h-screen items-center justify-center px-6 gap-20">
      <div className="w-[800px]">
        <VideoPreview />
      </div>

      <div className="flex flex-col items-center justify-center gap-3">
        <h2 className="text-2xl">
          Ready to Join?
        </h2>
        <button
          type="button"
          className="bg-blue-600 w-25 text-white rounded-full px-6 py-3 outline-none disabled:bg-gray-400"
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
        <div className="fixed bottom-12 left-4 max-w-sm bg-gray-900 px-4 py-3 text-sm text-white shadow-lg">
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
