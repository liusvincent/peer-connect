import { Navigate, useNavigate } from "react-router-dom";
import { useEffect, useEffectEvent, useRef, useState } from "react";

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
  const [controlError, setControlError] = useState<string | null>(null);
  const { setCameraEnabled, setMicEnabled } = localMedia;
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
          setCameraEnabled(false);
          setMicEnabled(false);
          setControlError("Could not share your media state. Please try again.");
          console.error("[Room] Could not sync initial media state", err);
        });
      },
      (err) => {
        if (!(err instanceof DOMException && err.name === "AbortError")) {
          console.error("[WebRTC] Could not start call", err);
        }
      },
    );

    return () => {
      stopCallMedia();
    }
  }, [
    roomId,
    setCameraEnabled,
    setMicEnabled,
    startCallMedia,
    stopCallMedia,
    userId,
  ]);

  useEffect(() => {
    const previous = previousTrackAvailabilityRef.current;
    previousTrackAvailabilityRef.current = {
      camera: hasCameraTrack,
      microphone: hasMicrophoneTrack,
    };

    if (previous.camera && !hasCameraTrack) {
      void updateMediaState({ cameraEnabled: false }).catch((err) => {
        setControlError("Could not update your camera state.");
        console.error("[Room] Could not report ended camera track", err);
      });
    }

    if (previous.microphone && !hasMicrophoneTrack) {
      void updateMediaState({ microphoneEnabled: false }).catch((err) => {
        setControlError("Could not update your microphone state.");
        console.error("[Room] Could not report ended microphone track", err);
      });
    }
  }, [hasCameraTrack, hasMicrophoneTrack, updateMediaState]);

  if (!room || !transport.user) {
    return <Navigate to="/" replace />;
  }

  async function handleCamera(): Promise<void> {
    setControlError(null);

    if (hasCameraTrack) {
      const previousEnabled = localMedia.cameraEnabled;
      const enabled = !localMedia.cameraEnabled;
      localMedia.setCameraEnabled(enabled);

      try {
        await updateMediaState({ cameraEnabled: enabled });
      } catch (err) {
        localMedia.setCameraEnabled(previousEnabled);
        setControlError("Could not update your camera. Please try again.");
        console.error("[Room] Could not update camera state", err);
      }
      return;
    }

    try {
      await callMedia.publishLocalMedia("video");
    } catch (err) {
      console.error("[WebRTC] Could not publish camera media", err);
      return;
    }

    try {
      await updateMediaState({ cameraEnabled: true });
    } catch (err) {
      localMedia.setCameraEnabled(false);
      setControlError("Could not update your camera. Please try again.");
      console.error("[Room] Could not report published camera", err);
    }
  }

  async function handleMic(): Promise<void> {
    setControlError(null);

    if (hasMicrophoneTrack) {
      const previousEnabled = localMedia.micEnabled;
      const enabled = !localMedia.micEnabled;
      localMedia.setMicEnabled(enabled);

      try {
        await updateMediaState({ microphoneEnabled: enabled });
      } catch (err) {
        localMedia.setMicEnabled(previousEnabled);
        setControlError("Could not update your microphone. Please try again.");
        console.error("[Room] Could not update microphone state", err);
      }
      return;
    }

    try {
      await callMedia.publishLocalMedia("audio");
    } catch (err) {
      console.error("[WebRTC] Could not publish microphone media", err);
      return;
    }

    try {
      await updateMediaState({ microphoneEnabled: true });
    } catch (err) {
      localMedia.setMicEnabled(false);
      setControlError("Could not update your microphone. Please try again.");
      console.error("[Room] Could not report published microphone", err);
    }
  }

  async function handleLeaveRoom(): Promise<void> {
    try {
      await leaveRoom();
    } catch (err) {
      console.error("[Room] Could not leave cleanly", err);
    } finally {
      navigate(`/`, { replace: true });
    }
  }

  return (
    <main className="flex h-svh w-full flex-col overflow-hidden bg-[#131314] text-white">
      <header className="flex shrink-0 items-center justify-between px-5 py-3">
        <div>
          <p className="text-sm text-gray-400">
            Room: {room.id}
          </p>
        </div>

        <div className="rounded-full bg-[#303134] px-4 py-2 text-sm text-gray-300">
          {callMedia.status}
        </div>
      </header>

      <section className="flex min-h-0 flex-1 items-center justify-center overflow-hidden px-4 py-2">
        <VideoGrid />
      </section>

      <div className="shrink-0 p-3">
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

      {(controlError || localMedia.error || callMedia.error) && (
        <div className="fixed bottom-12 left-4 max-w-sm bg-gray-900 px-4 py-3 text-sm text-white shadow-lg">
          {controlError ?? callMedia.error ??
            `${localMedia.error} That device is not being shared.`}
        </div>
      )}
    </main>
  );
}

function isLiveTrack(track: MediaStreamTrack): boolean {
  return track.readyState === "live";
}
