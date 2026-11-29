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

  return (
    <section className="grid w-full grid-cols-1 gap-3 p-3 sm:grid-cols-[repeat(auto-fit,minmax(280px,1fr))]">
      <VideoTile
        stream={localMedia.stream}
        name={transport.user?.name ?? "You"}
        cameraEnabled={localMedia.cameraEnabled}
        micEnabled={localMedia.micEnabled}
        muted
        mirrored
      />

      {remoteParticipants.map((participant) => {
        const stream = remoteStreams.get(participant.id) ?? null;
        const hasLiveVideo =
          stream
            ?.getVideoTracks()
            .some((track) => track.readyState === "live") ?? false;

        return (
          <VideoTile
            key={participant.id}
            stream={stream}
            name={participant.name}
            cameraEnabled={participant.camera_enabled && hasLiveVideo}
            micEnabled={participant.microphone_enabled}
          />
        );
      })}
    </section>
  );
}
