import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  asMediaStream,
  asMediaTrack,
  installMediaStreamFake,
  TestMediaStream,
  TestMediaStreamTrack,
} from "../test/media";
import { createWebRTCSession } from "./webrtc";

type EventHandler = (event: never) => void;

class FakePeerConnection {
  static instances: FakePeerConnection[] = [];

  readonly listeners = new Map<string, EventHandler[]>();
  readonly transceivers: Array<{
    direction: RTCRtpTransceiverDirection;
    receiver: { track: TestMediaStreamTrack };
  }> = [];
  readonly receivers: Array<{ track: TestMediaStreamTrack }> = [];

  connectionState: RTCPeerConnectionState = "new";
  iceGatheringState: RTCIceGatheringState = "new";
  iceConnectionState: RTCIceConnectionState = "new";
  localDescription: RTCSessionDescription | null = null;

  readonly addTrack = vi.fn((track: MediaStreamTrack) => {
    this.transceivers.push({
      direction: "sendrecv",
      receiver: { track: new TestMediaStreamTrack(track.kind as "audio" | "video") },
    });
  });
  readonly addTransceiver = vi.fn((kind: "audio" | "video", init: RTCRtpTransceiverInit) => {
    this.transceivers.push({
      direction: init.direction ?? "sendrecv",
      receiver: { track: new TestMediaStreamTrack(kind) },
    });
  });
  readonly createOffer = vi.fn(async () => ({ type: "offer", sdp: "offer-sdp" }) as RTCSessionDescriptionInit);
  readonly setLocalDescription = vi.fn(async (description: RTCSessionDescriptionInit) => {
    this.localDescription = description as RTCSessionDescription;
  });
  readonly setRemoteDescription = vi.fn(async () => undefined);
  readonly close = vi.fn(() => {
    this.connectionState = "closed";
  });

  constructor(configuration: RTCConfiguration) {
    void configuration;
    FakePeerConnection.instances.push(this);
  }

  addEventListener(type: string, handler: EventHandler): void {
    const handlers = this.listeners.get(type) ?? [];
    handlers.push(handler);
    this.listeners.set(type, handlers);
  }

  emit(type: string, event: unknown = {}): void {
    for (const handler of this.listeners.get(type) ?? []) {
      handler(event as never);
    }
  }

  getTransceivers() {
    return this.transceivers;
  }

  getReceivers() {
    return this.receivers;
  }
}

describe("createWebRTCSession", () => {
  beforeEach(() => {
    FakePeerConnection.instances = [];
    installMediaStreamFake();
    vi.stubGlobal("RTCPeerConnection", FakePeerConnection);
  });

  it("adds each local track once and only creates missing receiving capacity", () => {
    const session = createWebRTCSession({
      iceServers: [],
      onRemoteTrack: vi.fn(),
    });
    const peer = FakePeerConnection.instances[0];
    const video = new TestMediaStreamTrack("video", "camera");
    const stream = asMediaStream(new TestMediaStream([video]));

    expect(session.addLocalStream(stream)).toBe(true);
    expect(session.addLocalStream(stream)).toBe(false);

    session.ensureReceivingCapacity({ audio: 1, video: 2 });
    session.ensureReceivingCapacity({ audio: 1, video: 2 });

    expect(peer.addTrack).toHaveBeenCalledOnce();
    expect(peer.addTransceiver).toHaveBeenCalledTimes(2);
    expect(peer.addTransceiver).toHaveBeenCalledWith("audio", {
      direction: "recvonly",
    });
    expect(peer.addTransceiver).toHaveBeenCalledWith("video", {
      direction: "recvonly",
    });
  });

  it("queues ICE candidates until signaling starts and sends them in order", async () => {
    const session = createWebRTCSession({
      iceServers: [],
      onRemoteTrack: vi.fn(),
    });
    const peer = FakePeerConnection.instances[0];
    const sent: unknown[] = [];

    peer.emit("icecandidate", {
      candidate: {
        candidate: "candidate-1",
        sdpMid: "0",
        sdpMLineIndex: 0,
      },
    });
    peer.emit("icecandidate", { candidate: null });

    session.startIceCandidateSignaling(async (candidate) => {
      sent.push(candidate);
    });

    await vi.waitFor(() => {
      expect(sent).toEqual([
        {
          candidate: "candidate-1",
          sdp_mid: "0",
          sdp_m_line_index: 0,
        },
        null,
      ]);
    });
  });

  it("creates offers and applies answers", async () => {
    const session = createWebRTCSession({
      iceServers: [],
      onRemoteTrack: vi.fn(),
    });
    const peer = FakePeerConnection.instances[0];

    await expect(session.createOffer()).resolves.toBe("offer-sdp");
    await session.applyAnswer("answer-sdp");

    expect(peer.setLocalDescription).toHaveBeenCalledWith({
      type: "offer",
      sdp: "offer-sdp",
    });
    expect(peer.setRemoteDescription).toHaveBeenCalledWith({
      type: "answer",
      sdp: "answer-sdp",
    });
  });

  it("closes once, stops receiver tracks, and rejects connection waiters", async () => {
    const onRemoteTrack = vi.fn();
    const session = createWebRTCSession({ iceServers: [], onRemoteTrack });
    const peer = FakePeerConnection.instances[0];
    const remoteTrack = new TestMediaStreamTrack("video", "remote-camera");
    peer.receivers.push({ track: remoteTrack });

    peer.emit("track", {
      track: asMediaTrack(remoteTrack),
      streams: [],
      transceiver: { mid: "1" },
    });

    const connected = session.waitUntilConnected();
    session.close();
    session.close();

    await expect(connected).rejects.toThrow("WebRTC session closed");
    expect(remoteTrack.readyState).toBe("ended");
    expect(peer.close).toHaveBeenCalledOnce();
    expect(onRemoteTrack).toHaveBeenCalledWith({
      track: remoteTrack,
      stream: null,
      mid: "1",
    });
  });
});
