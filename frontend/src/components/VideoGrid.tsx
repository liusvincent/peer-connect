import { useCallMedia } from "../hooks/useCallMedia";
import { useLocalMedia } from "../hooks/useLocalMedia"
import { useWebTransport } from "../hooks/useWebTransport"
import { useRoom } from "../hooks/useRoom"

import VideoTile from "./VideoTile";

export default function VideoGrid() {
  const callMedia = useCallMedia();
  const localMedia = useLocalMedia();
  const { room } = useRoom();
  const transport = useWebTransport();
  const remoteStreams = new Map(
    callMedia.remoteMedia.map(({ participantId, stream }) => [
      participantId,
      stream,
    ]),
  );
  const remoteParticipants = Object.values(room?.participants ?? {}).filter(
    (participant) => participant.id !== transport.user?.id,
  );
  const participantCount = remoteParticipants.length + 1;
  const tileWidth = getTileWidth(participantCount);
  const localName = transport.user ? `${transport.user.name} (You)` : "You";

  return (
    <section className="flex max-h-full w-full max-w-7xl flex-wrap items-center justify-center gap-3 p-3">
      <div className={tileWidth}>
        <VideoTile
          stream={localMedia.stream}
          name={localName}
          cameraEnabled={localMedia.cameraEnabled}
          micEnabled={localMedia.micEnabled}
          muted
        />
      </div>

      {remoteParticipants.map((participant) => {
        const stream = remoteStreams.get(participant.id) ?? null;
        const hasLiveVideo =
          stream
            ?.getVideoTracks()
            .some((track) => track.readyState === "live") ?? false;

        return (
          <div key={participant.id} className={tileWidth}>
            <VideoTile
              stream={stream}
              name={participant.name}
              cameraEnabled={participant.camera_enabled && hasLiveVideo}
              micEnabled={participant.microphone_enabled}
            />
          </div>
        );
      })}
    </section>
  );
}

function getTileWidth(participantCount: number): string {
  if (participantCount === 1) {
    return "w-full max-w-5xl";
  }

  if (participantCount <= 4) {
    return "w-[calc(50%-0.375rem)]";
  }

  if (participantCount <= 6) {
    return "w-[calc(33.333%-0.5rem)]";
  }

  return "w-[calc(25%-0.5625rem)]";
}
