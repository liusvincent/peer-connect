import type { MediaHint } from "../types/models";
import type { WebRTCIceCandidatePayload } from "../protocols";

export type RemoteTrackInfo = {
  track: MediaStreamTrack;
  stream: MediaStream | null;
  mid: string | null;
};

type WebRTCSessionOptions = {
  onRemoteTrack: (media: RemoteTrackInfo) => void;
  onConnectionStateChange?: (state: RTCPeerConnectionState) => void;
  onIceCandidateError?: (error: unknown) => void;
};

type SendIceCandidate = (
  candidate: WebRTCIceCandidatePayload | null,
) => Promise<void>;

export interface WebRTCSession {
  addLocalStream: (localStream: MediaStream) => void;
  handleReceivingTransceivers: (media: MediaHint[]) => void;
  createOffer: () => Promise<string>;
  startIceCandidateSignaling: (sendCandidate: SendIceCandidate) => void;
  applyAnswer: (sdp: string) => Promise<void>;
  close: () => void;
};

export function createWebRTCSession(options: WebRTCSessionOptions): WebRTCSession {
  const pc = new RTCPeerConnection({
    iceServers: [
      { urls: "stun:stun.l.google.com:19302" }
    ]
  });

  let closed = false;
  let sendIceCandidate: SendIceCandidate | null = null;
  let iceCandidateSendFailed = false;
  let iceCandidateSendChain = Promise.resolve();
  const pendingIceCandidates: (WebRTCIceCandidatePayload | null)[] = [];

  pc.addEventListener("track", (event) => {
    options.onRemoteTrack({
      track: event.track,
      stream: event.streams[0] ?? null,
      mid: event.transceiver.mid,
    });
  });

  pc.addEventListener("connectionstatechange", () => {
    options.onConnectionStateChange?.(pc.connectionState);
  });

  pc.addEventListener("icegatheringstatechange", () => {
    console.log("ICE gathering state:", pc.iceGatheringState);
  });

  pc.addEventListener("iceconnectionstatechange", () => {
    console.log("ICE connection state:", pc.iceConnectionState);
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
    console.error("ICE candidate error:", event);
  });

  let localStreamAdded = false;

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

  function addLocalStream(localStream: MediaStream): void {
    if (closed) {
      throw new Error("WebRTC session has already closed");
    }

    if (localStreamAdded) {
      return;
    }
    
    for (const track of localStream.getTracks()) {
      pc.addTrack(track, localStream);
    }

    localStreamAdded = true;
  }

  function handleReceivingTransceivers(media: MediaHint[]): void {
    if (closed) {
      throw new Error("WebRTC session has already closed");
    }

    for (const kind of ["audio", "video"] as const) {
      const desiredCapacity = media.filter((item) => item.kind === kind).length;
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

  function close(): void {
    if (closed) return;
    
    closed = true;
    iceCandidateSendFailed = true;
    sendIceCandidate = null;
    pendingIceCandidates.length = 0;

    for (const receiver of pc.getReceivers()) {
      receiver.track?.stop();
    }

    pc.close();
  }

  return {
    addLocalStream,
    handleReceivingTransceivers,
    createOffer,
    startIceCandidateSignaling,
    applyAnswer,
    close,
  };
}
