import { Navigate, useNavigate } from "react-router-dom";
import { useEffect, useEffectEvent, useRef } from "react";

import { useWebTransport } from "../hooks/useWebTransport";
import { useRoom } from "../hooks/useRoom";
import { useLocalMedia } from "../hooks/useLocalMedia";
import { useCallMedia } from "../hooks/useCallMedia";

import VideoGrid from "../components/VideoGrid";
import CallControl from "../components/CallControl"

export default function Room() {
  const navigate = useNavigate();
  const transport = useWebTransport();
  const {
    room,
    leaveRoom,
    updateMediaState,
    status: roomStatus,
  } = useRoom();
  const localMedia = useLocalMedia();
  const callMedia = useCallMedia();
  const roomId = room?.id;
  const userId = transport.user?.id;
  const { start: startCallMedia, stop: stopCallMedia } = callMedia;
  const hasCameraTrack =
    localMedia.stream?.getVideoTracks().some(isLiveTrack) ?? false;
  const hasMicrophoneTrack =
    localMedia.stream?.getAudioTracks().some(isLiveTrack) ?? false;
  const previousTrackAvailabilityRef = useRef({
    camera: hasCameraTrack,
    microphone: hasMicrophoneTrack,
  });
  const syncMediaState = useEffectEvent(() =>
    updateMediaState({
      cameraEnabled: localMedia.cameraEnabled,
      microphoneEnabled: localMedia.micEnabled,
    }),
  );

  useEffect(() => {
    if (!roomId || !userId) {
      return;
    }

    void startCallMedia().then(
      () => {
        void syncMediaState().catch((err) => {
          console.error("Could not sync initial media state", err);
        });
      },
      (err) => {
        if (!(err instanceof DOMException && err.name === "AbortError")) {
          console.error("Could not start the call", err);
        }
      },
    );

    return () => {
      stopCallMedia();
    }
  }, [roomId, startCallMedia, stopCallMedia, userId]);

  useEffect(() => {
    const previous = previousTrackAvailabilityRef.current;
    previousTrackAvailabilityRef.current = {
      camera: hasCameraTrack,
      microphone: hasMicrophoneTrack,
    };

    if (previous.camera && !hasCameraTrack) {
      void updateMediaState({ cameraEnabled: false }).catch((err) => {
        console.error("Could not report ended camera track", err);
      });
    }

    if (previous.microphone && !hasMicrophoneTrack) {
      void updateMediaState({ microphoneEnabled: false }).catch((err) => {
        console.error("Could not report ended microphone track", err);
      });
    }
  }, [hasCameraTrack, hasMicrophoneTrack, updateMediaState]);

  if (!room || !transport.user) {
    return <Navigate to="/" replace />;
  }

  async function handleCamera(): Promise<void> {
    if (hasCameraTrack) {
      const enabled = !localMedia.cameraEnabled;
      localMedia.setCameraEnabled(enabled);

      try {
        await updateMediaState({ cameraEnabled: enabled });
      } catch (err) {
        console.error("Could not update camera state", err);
      }
      return;
    }

    try {
      await callMedia.publishLocalMedia("video");
      await updateMediaState({ cameraEnabled: true });
    } catch (err) {
      console.error("Could not publish camera media", err);
    }
  }

  async function handleMic(): Promise<void> {
    if (hasMicrophoneTrack) {
      const enabled = !localMedia.micEnabled;
      localMedia.setMicEnabled(enabled);

      try {
        await updateMediaState({ microphoneEnabled: enabled });
      } catch (err) {
        console.error("Could not update microphone state", err);
      }
      return;
    }

    try {
      await callMedia.publishLocalMedia("audio");
      await updateMediaState({ microphoneEnabled: true });
    } catch (err) {
      console.error("Could not publish microphone media", err);
    }
  }

  async function handleLeaveRoom(): Promise<void> {
    try {
      await leaveRoom();
    } catch (err) {
      console.error("Could not leave the room cleanly", err);
    } finally {
      navigate(`/`, { replace: true });
    }
  }

  return (
    <main className="flex min-h-screen flex-col overflow-hidden bg-[#202124] pb-8 text-white">
      <header className="flex items-center justify-between px-5 py-3">
        <div>
          <p className="text-sm text-gray-400">
            Room: {room.id}
          </p>
        </div>

        <div className="rounded-full bg-[#303134] px-4 py-2 text-sm text-gray-300">
          {callMedia.status}
        </div>
      </header>

      <section className="flex min-h-0 flex-1 items-center justify-center overflow-auto px-4 py-2">
        <div className="w-full max-w-7xl">
          <VideoGrid />
        </div>
      </section>

      <div className="p-3">
        <CallControl
          cameraEnabled={localMedia.cameraEnabled}
          micEnabled={localMedia.micEnabled}
          onCamera={() => void handleCamera()}
          onMic={() => void handleMic()}
          onEnd={handleLeaveRoom}
          cameraDisabled={
            localMedia.status === "requesting" ||
            (!hasCameraTrack && callMedia.status !== "connected")
          }
          micDisabled={
            localMedia.status === "requesting" ||
            (!hasMicrophoneTrack && callMedia.status !== "connected")
          }
          endDisabled={roomStatus === "leaving"}
        />
      </div>

      {(localMedia.error || callMedia.error) && (
        <div className="fixed bottom-12 left-4 max-w-sm bg-gray-900 px-4 py-3 text-sm text-white shadow-lg">
          {callMedia.error ??
            `${localMedia.error} That device is not being shared.`}
        </div>
      )}
    </main>
  );
}

function isLiveTrack(track: MediaStreamTrack): boolean {
  return track.readyState === "live";
}
