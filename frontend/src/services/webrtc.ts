import type { WebRTCIceCandidatePayload } from "../protocols";

export type RemoteTrackInfo = {
  track: MediaStreamTrack;
  stream: MediaStream | null;
  mid: string | null;
};

export type ReceivingCapacity = {
  audio: number;
  video: number;
};

type WebRTCSessionOptions = {
  iceServers: RTCIceServer[];
  onRemoteTrack: (media: RemoteTrackInfo) => void;
  onConnectionStateChange?: (state: RTCPeerConnectionState) => void;
  onIceCandidateError?: (error: unknown) => void;
};

type SendIceCandidate = (
  candidate: WebRTCIceCandidatePayload | null,
) => Promise<void>;

export interface WebRTCSession {
  setLocalStream: (localStream: MediaStream) => Promise<boolean>;
  ensureReceivingCapacity: (capacity: ReceivingCapacity) => void;
  createOffer: () => Promise<string>;
  startIceCandidateSignaling: (sendCandidate: SendIceCandidate) => void;
  applyAnswer: (sdp: string) => Promise<void>;
  waitUntilConnected: () => Promise<void>;
  close: () => void;
};

export function createWebRTCSession(options: WebRTCSessionOptions): WebRTCSession {
  const pc = new RTCPeerConnection({
    iceServers: options.iceServers,
  });

  let closed = false;
  let sendIceCandidate: SendIceCandidate | null = null;
  let iceCandidateSendFailed = false;
  let iceCandidateSendChain = Promise.resolve();
  const pendingIceCandidates: (WebRTCIceCandidatePayload | null)[] = [];
  const connectionWaiters = new Set<{
    resolve: () => void;
    reject: (error: Error) => void;
  }>();
  const localSenders = new Map<"audio" | "video", RTCRtpSender>();

  pc.addEventListener("track", (event) => {
    options.onRemoteTrack({
      track: event.track,
      stream: event.streams[0] ?? null,
      mid: event.transceiver.mid,
    });
  });

  pc.addEventListener("connectionstatechange", () => {
    settleConnectionWaiters();
    options.onConnectionStateChange?.(pc.connectionState);
  });

  pc.addEventListener("icegatheringstatechange", () => {
    if (import.meta.env.DEV) {
      console.debug("[WebRTC] ICE gathering state", pc.iceGatheringState);
    }
  });

  pc.addEventListener("iceconnectionstatechange", () => {
    if (import.meta.env.DEV) {
      console.debug("[WebRTC] ICE connection state", pc.iceConnectionState);
    }
  });

  pc.addEventListener("icecandidate", (event) => {
    // Wait for the final null event before signaling end-of-candidates.
    if (event.candidate && !event.candidate.candidate) {
      return;
    }

    const candidate = event.candidate
      ? {
          candidate: event.candidate.candidate,
          sdp_mid: event.candidate.sdpMid,
          sdp_m_line_index: event.candidate.sdpMLineIndex,
        }
      : null;

    queueIceCandidate(candidate);
  });

  pc.addEventListener("icecandidateerror", (event) => {
    console.error("[WebRTC] ICE candidate error", event);
  });

  function queueIceCandidate(
    candidate: WebRTCIceCandidatePayload | null,
  ): void {
    if (closed || iceCandidateSendFailed) {
      return;
    }

    if (!sendIceCandidate) {
      pendingIceCandidates.push(candidate);
      return;
    }

    iceCandidateSendChain = iceCandidateSendChain
      .then(() => sendIceCandidate?.(candidate))
      .then(() => undefined)
      .catch((error: unknown) => {
        iceCandidateSendFailed = true;
        options.onIceCandidateError?.(error);
      });
  }

  function startIceCandidateSignaling(
    handler: SendIceCandidate,
  ): void {
    if (closed) {
      throw new Error("WebRTC session has already closed");
    }

    if (sendIceCandidate) {
      throw new Error("ICE candidate signaling has already started");
    }

    sendIceCandidate = handler;

    for (const candidate of pendingIceCandidates.splice(0)) {
      queueIceCandidate(candidate);
    }
  }

  async function setLocalStream(localStream: MediaStream): Promise<boolean> {
    if (closed) {
      throw new Error("WebRTC session has already closed");
    }

    let negotiationNeeded = false;

    for (const track of localStream.getTracks()) {
      if (track.kind !== "audio" && track.kind !== "video") {
        continue;
      }

      const sender = localSenders.get(track.kind);

      if (sender) {
        if (sender.track !== track) {
          await sender.replaceTrack(track);
        }
        continue;
      }

      localSenders.set(track.kind, pc.addTrack(track, localStream));
      negotiationNeeded = true;
    }

    return negotiationNeeded;
  }

  function ensureReceivingCapacity(capacity: ReceivingCapacity): void {
    if (closed) {
      throw new Error("WebRTC session has already closed");
    }

    for (const kind of ["audio", "video"] as const) {
      const desiredCapacity = capacity[kind];
      const availableCapacity = pc
        .getTransceivers()
        .filter(
          (transceiver) =>
            transceiver.receiver.track.kind === kind &&
            (transceiver.direction === "recvonly" ||
              transceiver.direction === "sendrecv"),
        ).length;

      for (let index = availableCapacity; index < desiredCapacity; index += 1) {
        pc.addTransceiver(kind, { direction: "recvonly" });
      }
    }
  }

  async function createOffer(): Promise<string> {
    try {
      const offer = await pc.createOffer();
      await pc.setLocalDescription(offer);

      if (!pc.localDescription) {
        throw new Error("WebRTC local description was not created");
      }

      return pc.localDescription.sdp;
    } catch (err) {
      close();
      throw new Error("Failed to create WebRTC offer", { cause: err });
    }
  }

  async function applyAnswer(sdp: string): Promise<void> {
    if (closed) {
      throw new Error("WebRTC session has already closed");
    }

    try {
      await pc.setRemoteDescription({
        type: "answer",
        sdp,
      });
    } catch (err) {
      close();
      throw new Error("Failed to apply WebRTC answer", { cause: err });
    }
  }

  function waitUntilConnected(): Promise<void> {
    if (pc.connectionState === "connected") {
      return Promise.resolve();
    }

    if (
      closed ||
      pc.connectionState === "failed" ||
      pc.connectionState === "closed"
    ) {
      return Promise.reject(new Error("WebRTC connection failed"));
    }

    return new Promise((resolve, reject) => {
      connectionWaiters.add({ resolve, reject });
    });
  }

  function settleConnectionWaiters(): void {
    if (pc.connectionState === "connected") {
      for (const waiter of connectionWaiters) {
        waiter.resolve();
      }
      connectionWaiters.clear();
      return;
    }

    if (pc.connectionState === "failed" || pc.connectionState === "closed") {
      rejectConnectionWaiters(new Error("WebRTC connection failed"));
    }
  }

  function rejectConnectionWaiters(error: Error): void {
    for (const waiter of connectionWaiters) {
      waiter.reject(error);
    }
    connectionWaiters.clear();
  }

  function close(): void {
    if (closed) return;
    
    closed = true;
    iceCandidateSendFailed = true;
    sendIceCandidate = null;
    pendingIceCandidates.length = 0;
    localSenders.clear();
    rejectConnectionWaiters(new Error("WebRTC session closed"));

    for (const receiver of pc.getReceivers()) {
      receiver.track?.stop();
    }

    pc.close();
  }

  return {
    setLocalStream,
    ensureReceivingCapacity,
    createOffer,
    startIceCandidateSignaling,
    applyAnswer,
    waitUntilConnected,
    close,
  };
}
