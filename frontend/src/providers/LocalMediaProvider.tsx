import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";

import {
  LocalMediaContext,
  type LocalMediaStatus,
} from "../contexts/LocalMediaContext";

export function LocalMediaProvider({ children }: { children: ReactNode }) {
  const [stream, setStream] = useState<MediaStream | null>(null);
  const [status, setStatus] = useState<LocalMediaStatus>("idle");
  const [error, setError] = useState<string | null>(null);
  const [cameraEnabled, setCameraEnabledState] = useState<boolean>(false);
  const [micEnabled, setMicEnabledState] = useState<boolean>(false);

  const streamRef = useRef<MediaStream | null>(null);
  const requestChainRef = useRef<Promise<void>>(Promise.resolve());
  // Invalidates getUserMedia calls that resolve after stop or unmount.
  const generationRef = useRef(0);

  const handleTrackEnded = useCallback((endedTrack: MediaStreamTrack): void => {
    const currentStream = streamRef.current;

    if (currentStream?.getTrackById(endedTrack.id) !== endedTrack) {
      return;
    }

    const liveTracks = currentStream
      .getTracks()
      .filter((track) => track.readyState === "live");
    const nextStream =
      liveTracks.length > 0 ? new MediaStream(liveTracks) : null;

    streamRef.current = nextStream;
    setStream(nextStream);
    setCameraEnabledState(
      nextStream?.getVideoTracks().some((track) => track.enabled) ?? false,
    );
    setMicEnabledState(
      nextStream?.getAudioTracks().some((track) => track.enabled) ?? false,
    );
    setStatus(nextStream ? "ready" : "error");
    setError(
      endedTrack.kind === "video"
        ? "The camera stopped unexpectedly."
        : "The microphone stopped unexpectedly.",
    );
  }, []);

  useEffect(() => {
    return () => {
      generationRef.current += 1;
      stopTracks(streamRef.current);
      streamRef.current = null;
    };
  }, []);

  const requestMedia = useCallback(function requestMedia(
    requested: { audio: boolean; video: boolean },
  ): Promise<MediaStream> {
    const generation = generationRef.current;

    const request = requestChainRef.current.then(async () => {
      if (generationRef.current !== generation) {
        throw cancelledMediaRequest();
      }

      const currentStream = streamRef.current;
      const needsAudio =
        requested.audio && !hasLiveTrack(currentStream, "audio");
      const needsVideo =
        requested.video && !hasLiveTrack(currentStream, "video");

      if (!needsAudio && !needsVideo && currentStream) {
        return currentStream;
      }

      setStatus("requesting");
      setError(null);

      try {
        const acquiredStream = await navigator.mediaDevices.getUserMedia({
          audio: needsAudio,
          video: needsVideo,
        });

        if (generationRef.current !== generation) {
          stopTracks(acquiredStream);
          throw cancelledMediaRequest();
        }

        for (const track of acquiredStream.getTracks()) {
          track.addEventListener(
            "ended",
            () => handleTrackEnded(track),
            { once: true },
          );
        }

        const existingTracks = streamRef.current?.getTracks().filter(
          (track) => track.readyState === "live",
        ) ?? [];
        const nextStream = new MediaStream([
          ...existingTracks,
          ...acquiredStream.getTracks(),
        ]);

        streamRef.current = nextStream;
        setStream(nextStream);
        setCameraEnabledState(
          nextStream.getVideoTracks().some((track) => track.enabled),
        );
        setMicEnabledState(
          nextStream.getAudioTracks().some((track) => track.enabled),
        );
        setStatus("ready");

        return nextStream;
      } catch (err) {
        if (generationRef.current === generation) {
          const hasUsableMedia =
            streamRef.current?.getTracks().some(
              (track) => track.readyState === "live",
            ) ?? false;

          setStatus(hasUsableMedia ? "ready" : "error");
          setError(getErrorMessage(err));
        }

        throw err;
      }
    });

    requestChainRef.current = request.then(
      () => undefined,
      () => undefined,
    );

    return request;
  }, [handleTrackEnded]);

  const start = useCallback(
    (): Promise<MediaStream> => requestMedia({ audio: true, video: true }),
    [requestMedia],
  );

  const startCamera = useCallback(
    (): Promise<MediaStream> => requestMedia({ audio: false, video: true }),
    [requestMedia],
  );

  const startMicrophone = useCallback(
    (): Promise<MediaStream> => requestMedia({ audio: true, video: false }),
    [requestMedia],
  );

  const stop = useCallback((): void => {
    generationRef.current += 1;

    stopTracks(streamRef.current);
    streamRef.current = null;

    setStream(null);
    setStatus("idle");
    setError(null);
    setCameraEnabledState(false);
    setMicEnabledState(false);
  }, []);

  const setCameraEnabled = useCallback((enabled: boolean): void => {
    const tracks = streamRef.current?.getVideoTracks() ?? [];

    for (const track of tracks) {
      track.enabled = enabled;
    }

    setCameraEnabledState(enabled && tracks.length > 0);
  }, []);

  const setMicEnabled = useCallback((enabled: boolean): void => {
    const tracks = streamRef.current?.getAudioTracks() ?? [];

    for (const track of tracks) {
      track.enabled = enabled;
    }

    setMicEnabledState(enabled && tracks.length > 0);
  }, []);

  const clearError = useCallback((): void => {
    setError(null);
  }, []);

  return (
    <LocalMediaContext.Provider
      value={{
        stream,
        status,
        error,
        cameraEnabled,
        micEnabled,
        start,
        startCamera,
        startMicrophone,
        stop,
        setCameraEnabled,
        setMicEnabled,
        clearError,
      }}
    >
      {children}
    </LocalMediaContext.Provider>
  );
}

function stopTracks(stream: MediaStream | null): void {
  for (const track of stream?.getTracks() ?? []) {
    track.stop();
  }
}

function hasLiveTrack(
  stream: MediaStream | null,
  kind: "audio" | "video",
): boolean {
  return stream
    ?.getTracks()
    .some((track) => track.kind === kind && track.readyState === "live") ??
    false;
}

function cancelledMediaRequest(): DOMException {
  return new DOMException("Media request was cancelled", "AbortError");
}

function getErrorMessage(err: unknown): string {
  if (err instanceof DOMException) {
    switch (err.name) {
      case "NotAllowedError":
        return "Camera or microphone permission was denied.";

      case "NotFoundError":
        return "No camera or microphone was found.";

      case "NotReadableError":
        return "The camera or microphone could not be accessed.";
    }
  }

  return err instanceof Error
    ? err.message
    : "Could not access the camera and microphone.";
}
