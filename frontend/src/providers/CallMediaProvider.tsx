import { useEffect, useRef, useState, type ReactNode } from "react";

import type {
  ClientRequest,
  ServerEvent,
  WebRTCOfferNeeded,
} from "../protocols";

import { useWebTransport } from "../hooks/useWebTransport";
import { useLocalMedia } from "../hooks/useLocalMedia";
import type { MediaInfo } from "../types/models";

import {
  type CallMediaStatus,
  type RemoteParticipantMedia,
  type RemoteSubscription,
  CallMediaContext,
} from "../contexts/CallMediaContext";

import {
  type WebRTCSession,
  type RemoteTrackInfo,
  createWebRTCSession,
} from "../services/webrtc";

export function CallMediaProvider({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<CallMediaStatus>("idle");
  const [error, setError] = useState<string | null>(null);
  const [remoteMedia, setRemoteMedia] = useState<RemoteParticipantMedia[]>([]);
  const [connectionState, setConnectionState] =
    useState<RTCPeerConnectionState | null>(null);

  const transport = useWebTransport();
  const localMedia = useLocalMedia();

  const sessionRef = useRef<WebRTCSession | null>(null);
  const startPromiseRef = useRef<Promise<WebRTCSession> | null>(null);

  const subscriptionsByMidRef = useRef<Map<string, RemoteSubscription>>(
    new Map(),
  );
  const receiverTracksByMidRef = useRef<Map<string, MediaStreamTrack>>(
    new Map(),
  );

  useEffect(() => {
    const subscriptionsByMid = subscriptionsByMidRef.current;
    const receiverTracksByMid = receiverTracksByMidRef.current;

    return () => {
      sessionRef.current?.close();
      sessionRef.current = null;
      subscriptionsByMid.clear();
      receiverTracksByMid.clear();
    };
  }, []);

  useEffect(() => {
    return transport.listen(handleWebRTCOfferNeeded);
  }, [transport]);

  const negotiationRef = useRef<Promise<void>>(Promise.resolve());

  function handleWebRTCOfferNeeded(event: ServerEvent): void {
    if (event.type !== "webrtc-offer-needed") return;

    negotiationRef.current = negotiationRef.current
      .then(() => renegotiate(event))
      .catch((err) => {
        console.error("WebRTC renegotiation failed", err);
      });
  }

  async function start(): Promise<WebRTCSession> {
    if (sessionRef.current) {
      return sessionRef.current;
    }

    if (startPromiseRef.current) {
      return startPromiseRef.current;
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
  }

  async function startSession(): Promise<WebRTCSession> {
    const session = createWebRTCSession({
      iceServers: transport.iceServers,
      onRemoteTrack(media) {
        handleRemoteTrack(media);
      },
      onConnectionStateChange(state) {
        handleConnectionStateChange(state);
      },
      onIceCandidateError(error) {
        console.error("Failed to signal ICE candidate", error);
        endFailedSession(session);
      },
    });

    sessionRef.current = session;

    try {
      const localStream = localMedia.stream ?? (await localMedia.start());

      session.addLocalStream(localStream);

      const offerSdp = await session.createOffer();

      const message = {
        request_id: crypto.randomUUID(),
        type: "webrtc-offer",
        sdp: offerSdp,
      } satisfies ClientRequest;

      const answer = await transport.request(message);

      session.startIceCandidateSignaling((candidate) =>
        transport.sendEvent({
          type: "webrtc-ice-candidate",
          event_id: crypto.randomUUID(),
          candidate,
        }),
      );

      subscriptionsByMidRef.current = createSubscriptionMap(answer.media_info);

      await session.applyAnswer(answer.sdp);

      await transport.sendEvent({
        type: "webrtc-ready",
        event_id: crypto.randomUUID(),
      });

      return session;
    } catch (err) {
      if (sessionRef.current === session) {
        stop();
      } else {
        session.close();
      }
      throw err;
    }
  }

  function stop(): void {
    const session = sessionRef.current;
    if (sessionRef.current === session) {
      sessionRef.current = null;
      subscriptionsByMidRef.current.clear();
      receiverTracksByMidRef.current.clear();
      startPromiseRef.current = null;

      setStatus("idle");
      setConnectionState(null);
      setRemoteMedia([]);
    }

    session?.close();
  }

  function handleRemoteTrack(media: RemoteTrackInfo): void {
    if (!media.mid) return;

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
        if (receiverTracksByMidRef.current.get(mid) !== track) {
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

  function removeRemoteTrack(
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
  }

  function handleConnectionStateChange(state: RTCPeerConnectionState): void {
    if (!sessionRef.current) {
      return;
    }

    setConnectionState(state);

    if (state === "connected") {
      setStatus("connected");
      return;
    }

    if (state === "failed") {
      endFailedSession(sessionRef.current);
      return;
    }

    if (state === "closed") {
      resetSession(sessionRef.current);
    }
  }

  function endFailedSession(session: WebRTCSession | null): void {
    if (!session || sessionRef.current !== session) {
      return;
    }

    sessionRef.current = null;
    subscriptionsByMidRef.current.clear();
    receiverTracksByMidRef.current.clear();
    session.close();

    setStatus("error");
    setRemoteMedia([]);
    setError("The call connection failed.");
  }

  function resetSession(session: WebRTCSession | null): void {
    if (!session || sessionRef.current !== session) {
      return;
    }

    sessionRef.current = null;
    subscriptionsByMidRef.current.clear();
    receiverTracksByMidRef.current.clear();

    setStatus("idle");
    setConnectionState(null);
    setRemoteMedia([]);
  }

  function clearError(): void {
    setError(null);

    if (status === "error") {
      setStatus("idle");
    }
  }

  async function renegotiate(event: WebRTCOfferNeeded): Promise<void> {
    const session = sessionRef.current;

    if (!session) {
      return;
    }

    try {
      session.handleReceivingTransceivers(event.media_hint);

      const offerSdp = await session.createOffer();

      const message = {
        request_id: event.event_id,
        type: "webrtc-offer",
        sdp: offerSdp,
      } satisfies ClientRequest;

      const answer = await transport.request(message);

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
      stop();
      throw err;
    }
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

  return (
    <CallMediaContext.Provider
      value={{
        status,
        connectionState,
        error,
        remoteMedia,
        start,
        stop,
        clearError,
      }}
    >
      {children}
    </CallMediaContext.Provider>
  );
}
