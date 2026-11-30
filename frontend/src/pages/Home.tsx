import { useNavigate } from "react-router-dom";
import { useState } from "react";
import { Video } from "lucide-react";
import JoinRoomForm from "../components/JoinRoomForm";
import { useRoom } from "../hooks/useRoom";
import { useWebTransport } from "../hooks/useWebTransport";

export default function Home() {
  const navigate = useNavigate();
  const { createRoom, status: roomStatus } = useRoom();
  const transport = useWebTransport();

  const [error, setError] = useState<string | null>(null);

  async function handleJoin(roomId: string, userName: string): Promise<void> {
    setError(null);

    navigate(`/lobby/${encodeURIComponent(roomId)}`, {
      state: { userName },
    });
  };

  async function handleCreate(userName: string): Promise<void> {
    setError(null);

    try {
      const room = await createRoom(userName);
      navigate(`/room/${encodeURIComponent(room.id)}`);
    } catch (error) {
      console.error("[Room] Could not create room", error);
      setError("Could not create the room.");
    }
  };

  return (
    <main className="relative flex min-h-screen flex-col gap-4 p-6 xl:block">
      <div
        className="flex items-center gap-2 self-start rounded-full bg-[#b8a7d9] px-3 py-1.5 text-sm text-[#3f2b63] xl:absolute xl:top-9 xl:left-6"
        aria-label="Peer Connect"
      >
        <Video size={16} aria-hidden="true" />
        <span className="font-medium">Peer Connect</span>
      </div>

      <JoinRoomForm
        onJoin={handleJoin}
        onCreate={handleCreate}
        roomStatus={roomStatus}
      />
      
      {(error || transport.connectionError) && (
        <div className="fixed bottom-12 left-4 max-w-sm bg-gray-900 px-4 py-3 text-sm text-white shadow-lg">
          <div className="flex items-center gap-4">
            <p>{error ?? transport.connectionError}</p>

            <button
              onClick={() => {
                setError(null);
                transport.clearConnectionError();
              }}
              className="ml-auto font-medium text-blue-300 hover:text-blue-200"
            >
              Dismiss
            </button>
          </div>
        </div>
      )}
    </main>
  );
}
