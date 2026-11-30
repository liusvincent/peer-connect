import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";

import type { ClientRequest, ServerEvent } from "../protocols";

import { useWebTransport } from "../hooks/useWebTransport";
import { useLocalMedia } from "../hooks/useLocalMedia";
import type { MediaHint, MediaInfo } from "../types/models";

import {
  type CallMediaStatus,
  type RemoteParticipantMedia,
  type RemoteSubscription,
  CallMediaContext,
} from "../contexts/CallMediaContext";

import {
  type WebRTCSession,
  type RemoteTrackInfo,
  type ReceivingCapacity,
  createWebRTCSession,
} from "../services/webrtc";
import {
  CONNECTION_SETUP_TIMEOUT_MS,
  withTimeout,
} from "../utils/withTimeout";

export function CallMediaProvider({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<CallMediaStatus>("idle");
  const [error, setError] = useState<string | null>(null);
  const [remoteMedia, setRemoteMedia] = useState<RemoteParticipantMedia[]>([]);
  const [connectionState, setConnectionState] =
    useState<RTCPeerConnectionState | null>(null);

  const {
    iceServers,
    request: requestTransport,
    sendEvent: sendTransportEvent,
    listen: listenToTransport,
  } = useWebTransport();
  const {
    stream: localStream,
    status: localMediaStatus,
    start: startLocalMedia,
    startCamera,
    startMicrophone,
  } = useLocalMedia();

  const sessionRef = useRef<WebRTCSession | null>(null);
  const startPromiseRef = useRef<Promise<WebRTCSession> | null>(null);
  const localMediaRef = useRef({
    stream: localStream,
    status: localMediaStatus,
  });

  const subscriptionsByMidRef = useRef<Map<string, RemoteSubscription>>(
    new Map(),
  );
  const receiverTracksByMidRef = useRef<Map<string, MediaStreamTrack>>(
    new Map(),
  );

  const negotiationRef = useRef<Promise<void>>(Promise.resolve());

  useEffect(() => {
    localMediaRef.current = {
      stream: localStream,
      status: localMediaStatus,
    };
  }, [localMediaStatus, localStream]);

  const removeRemoteTrack = useCallback(function removeRemoteTrack(
    participantId: string,
    track: MediaStreamTrack,
  ): void {
    setRemoteMedia((current) =>
      current.flatMap((participant) => {
        if (participant.participantId !== participantId) {
          return [participant];
        }

        participant.stream.removeTrack(track);

        if (participant.stream.getTracks().length === 0) {
          return [];
        }

        return [{ ...participant }];
      }),
    );
  }, []);

  const closeSession = useCallback(function closeSession(
    session: WebRTCSession,
    errorMessage?: string,
  ): void {
    if (sessionRef.current !== session) {
      session.close();
      return;
    }

    sessionRef.current = null;
    startPromiseRef.current = null;
    negotiationRef.current = Promise.resolve();
    subscriptionsByMidRef.current.clear();
    receiverTracksByMidRef.current.clear();

    session.close();

    setConnectionState(null);
    setRemoteMedia([]);

    if (errorMessage) {
      setStatus("error");
      setError(errorMessage);
    } else {
      setStatus("idle");
    }
  }, []);

  const handleRemoteTrack = useCallback(function handleRemoteTrack(
    session: WebRTCSession,
    media: RemoteTrackInfo,
  ): void {
    if (sessionRef.current !== session || !media.mid) return;

    const mid = media.mid;
    const track = media.track;
    const previousTrack = receiverTracksByMidRef.current.get(mid);
    const subscription = subscriptionsByMidRef.current.get(mid);

    if (previousTrack && previousTrack !== track && subscription) {
      removeRemoteTrack(subscription.participantId, previousTrack);
    }

    receiverTracksByMidRef.current.set(mid, track);

    track.addEventListener(
      "ended",
      () => {
        if (
          sessionRef.current !== session ||
          receiverTracksByMidRef.current.get(mid) !== track
        ) {
          return;
        }

        receiverTracksByMidRef.current.delete(mid);
        const current = subscriptionsByMidRef.current.get(mid);

        if (current) {
          removeRemoteTrack(current.participantId, track);
        }
      },
      { once: true },
    );

    if (subscription) {
      setRemoteMedia((current) =>
        addTrackToParticipant(current, subscription.participantId, track),
      );
    }
  }, [removeRemoteTrack]);

  const startSession = useCallback(async (): Promise<WebRTCSession> => {
    const session = createWebRTCSession({
      iceServers,
      onRemoteTrack(media) {
        handleRemoteTrack(session, media);
      },
      onConnectionStateChange(state) {
        if (sessionRef.current !== session) return;

        setConnectionState(state);

        if (state === "connected") {
          setStatus("connected");
        } else if (state === "failed") {
          closeSession(session, "The call connection failed.");
        } else if (state === "closed") {
          closeSession(session);
        }
      },
      onIceCandidateError(error) {
        console.error("[WebRTC] Could not signal ICE candidate", error);
        closeSession(session, "The call connection failed.");
      },
    });

    sessionRef.current = session;

    function requireCurrentSession(): void {
      if (sessionRef.current !== session) {
        throw new DOMException(
          "WebRTC session is no longer active",
          "AbortError",
        );
      }
    }

    try {
      let initialLocalStream = localMediaRef.current.stream;

      if (!initialLocalStream && localMediaRef.current.status !== "error") {
        try {
          initialLocalStream = await startLocalMedia();
        } catch (err) {
          if (isAbortError(err)) throw err;
        }
      }

      requireCurrentSession();

      if (initialLocalStream) {
        await session.setLocalStream(initialLocalStream);
        requireCurrentSession();
      }

      session.ensureReceivingCapacity({ audio: 1, video: 1 });

      const offerSdp = await session.createOffer();
      requireCurrentSession();

      const message = {
        request_id: crypto.randomUUID(),
        type: "webrtc-offer",
        sdp: offerSdp,
      } satisfies ClientRequest;

      const answer = await requestTransport(message);
      requireCurrentSession();

      session.startIceCandidateSignaling((candidate) =>
        sendTransportEvent({
          type: "webrtc-ice-candidate",
          event_id: crypto.randomUUID(),
          candidate,
        }),
      );

      subscriptionsByMidRef.current = createSubscriptionMap(answer.media_info);

      await session.applyAnswer(answer.sdp);
      requireCurrentSession();

      await sendTransportEvent({
        type: "webrtc-ready",
        event_id: crypto.randomUUID(),
      });
      requireCurrentSession();

      await withTimeout(
        session.waitUntilConnected(),
        CONNECTION_SETUP_TIMEOUT_MS,
        "WebRTC connection timed out",
      );
      requireCurrentSession();

      return session;
    } catch (err) {
      closeSession(
        session,
        isTimeoutError(err)
          ? "The call connection timed out."
          : "Could not connect to the call.",
      );
      throw err;
    }
  }, [
    closeSession,
    handleRemoteTrack,
    iceServers,
    requestTransport,
    sendTransportEvent,
    startLocalMedia,
  ]);

  const start = useCallback(async (): Promise<WebRTCSession> => {
    if (startPromiseRef.current) {
      return startPromiseRef.current;
    }

    if (sessionRef.current) {
      return sessionRef.current;
    }

    setStatus("connecting");
    setError(null);

    const startPromise = startSession();
    startPromiseRef.current = startPromise;

    try {
      return await startPromise;
    } finally {
      if (startPromiseRef.current === startPromise) {
        startPromiseRef.current = null;
      }
    }
  }, [startSession]);

  const stop = useCallback((): void => {
    const session = sessionRef.current;

    if (session) {
      closeSession(session);
    }
  }, [closeSession]);

  const renegotiate = useCallback(async (
    session: WebRTCSession,
    requestId: string,
    mediaHint?: MediaHint[],
  ): Promise<void> => {
    if (sessionRef.current !== session) return;

    try {
      if (mediaHint) {
        session.ensureReceivingCapacity(receivingCapacity(mediaHint));
      }

      const offerSdp = await session.createOffer();

      if (sessionRef.current !== session) return;

      const message = {
        request_id: requestId,
        type: "webrtc-offer",
        sdp: offerSdp,
      } satisfies ClientRequest;

      const answer = await requestTransport(message);

      if (sessionRef.current !== session) return;

      const previousSubscriptions = subscriptionsByMidRef.current;
      const nextSubscriptions = createSubscriptionMap(answer.media_info);

      for (const [mid, previous] of previousSubscriptions) {
        const next = nextSubscriptions.get(mid);
        const track = receiverTracksByMidRef.current.get(mid);

        if (track && !sameSubscription(previous, next)) {
          removeRemoteTrack(previous.participantId, track);
        }
      }

      subscriptionsByMidRef.current = nextSubscriptions;

      await session.applyAnswer(answer.sdp);

      if (sessionRef.current !== session) return;

      for (const [mid, next] of nextSubscriptions) {
        const previous = previousSubscriptions.get(mid);
        const track = receiverTracksByMidRef.current.get(mid);

        if (track && !sameSubscription(previous, next)) {
          setRemoteMedia((current) =>
            addTrackToParticipant(current, next.participantId, track),
          );
        }
      }
    } catch (err) {
      closeSession(session, "The call connection failed.");
      throw err;
    }
  }, [closeSession, removeRemoteTrack, requestTransport]);

  const enqueueNegotiation = useCallback(function enqueueNegotiation(
    operation: () => Promise<void>,
  ): Promise<void> {
    const negotiation = negotiationRef.current.then(operation);

    negotiationRef.current = negotiation.then(
      () => undefined,
      () => undefined,
    );

    return negotiation;
  }, []);

  const handleWebRTCOfferNeeded = useCallback((event: ServerEvent): void => {
    if (event.type !== "webrtc-offer-needed") return;

    const session = sessionRef.current;
    if (!session) return;

    void enqueueNegotiation(() =>
      renegotiate(session, event.event_id, event.media_hint),
    ).catch((err) => {
      console.error("[WebRTC] Renegotiation failed", err);
    });
  }, [enqueueNegotiation, renegotiate]);

  const publishLocalMedia = useCallback(async (
    kind: "audio" | "video",
  ): Promise<void> => {
    const localStream = kind === "audio"
      ? await startMicrophone()
      : await startCamera();
    const session = sessionRef.current;

    if (!session) {
      throw new Error("WebRTC session is not active");
    }

    await enqueueNegotiation(async () => {
      if (sessionRef.current !== session) {
        throw new DOMException(
          "WebRTC session is no longer active",
          "AbortError",
        );
      }

      const negotiationNeeded = await session.setLocalStream(localStream);

      if (sessionRef.current !== session) {
        throw new DOMException(
          "WebRTC session is no longer active",
          "AbortError",
        );
      }

      if (!negotiationNeeded) {
        return;
      }

      await renegotiate(session, crypto.randomUUID());
    });
  }, [enqueueNegotiation, renegotiate, startCamera, startMicrophone]);

  const clearError = useCallback((): void => {
    setError(null);
    setStatus((current) => (current === "error" ? "idle" : current));
  }, []);

  useEffect(() => {
    return listenToTransport(handleWebRTCOfferNeeded);
  }, [handleWebRTCOfferNeeded, listenToTransport]);

  useEffect(() => {
    const receiverTracks = receiverTracksByMidRef.current;

    return () => {
      const session = sessionRef.current;

      sessionRef.current = null;
      startPromiseRef.current = null;
      negotiationRef.current = Promise.resolve();
      subscriptionsByMidRef.current.clear();
      receiverTracks.clear();
      session?.close();
    };
  }, []);

  return (
    <CallMediaContext.Provider
      value={{
        status,
        connectionState,
        error,
        remoteMedia,
        start,
        publishLocalMedia,
        stop,
        clearError,
      }}
    >
      {children}
    </CallMediaContext.Provider>
  );
}

function receivingCapacity(media: MediaHint[]): ReceivingCapacity {
  return {
    audio: media.filter((item) => item.kind === "audio").length,
    video: media.filter((item) => item.kind === "video").length,
  };
}

function isAbortError(err: unknown): boolean {
  return err instanceof DOMException && err.name === "AbortError";
}

function isTimeoutError(err: unknown): boolean {
  return err instanceof DOMException && err.name === "TimeoutError";
}

function addTrackToParticipant(
  current: RemoteParticipantMedia[],
  participantId: string,
  track: MediaStreamTrack,
): RemoteParticipantMedia[] {
  const existing = current.find(
    (participant) => participant.participantId === participantId,
  );

  if (!existing) {
    return [
      ...current,
      {
        participantId,
        stream: new MediaStream([track]),
      },
    ];
  }

  if (!existing.stream.getTrackById(track.id)) {
    existing.stream.addTrack(track);
  }

  return [...current];
}

function createSubscriptionMap(
  media: MediaInfo[],
): Map<string, RemoteSubscription> {
  return new Map(
    media.map((item) => [
      item.mid,
      {
        participantId: item.participant_id,
        trackId: item.track_id,
        kind: item.kind,
      },
    ]),
  );
}

function sameSubscription(
  left: RemoteSubscription | undefined,
  right: RemoteSubscription | undefined,
): boolean {
  if (!left || !right) {
    return left === right;
  }

  return (
    left.participantId === right.participantId &&
    left.trackId === right.trackId &&
    left.kind === right.kind
  );
}
