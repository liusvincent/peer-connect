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

class FakeSender {
  track: MediaStreamTrack | null;
  readonly replaceTrack = vi.fn(async (track: MediaStreamTrack | null) => {
    this.track = track;
  });

  constructor(track: MediaStreamTrack) {
    this.track = track;
  }
}

class FakePeerConnection {
  static instances: FakePeerConnection[] = [];

  readonly listeners = new Map<string, EventHandler[]>();
  readonly transceivers: Array<{
    direction: RTCRtpTransceiverDirection;
    receiver: { track: TestMediaStreamTrack };
  }> = [];
  readonly receivers: Array<{ track: TestMediaStreamTrack }> = [];
  readonly senders: FakeSender[] = [];

  connectionState: RTCPeerConnectionState = "new";
  iceGatheringState: RTCIceGatheringState = "new";
  iceConnectionState: RTCIceConnectionState = "new";
  localDescription: RTCSessionDescription | null = null;

  readonly addTrack = vi.fn((track: MediaStreamTrack) => {
    this.transceivers.push({
      direction: "sendrecv",
      receiver: { track: new TestMediaStreamTrack(track.kind as "audio" | "video") },
    });
    const sender = new FakeSender(track);
    this.senders.push(sender);
    return sender;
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

  it("adds each local track once and only creates missing receiving capacity", async () => {
    const session = createWebRTCSession({
      iceServers: [],
      onRemoteTrack: vi.fn(),
    });
    const peer = FakePeerConnection.instances[0];
    const video = new TestMediaStreamTrack("video", "camera");
    const stream = asMediaStream(new TestMediaStream([video]));

    await expect(session.setLocalStream(stream)).resolves.toBe(true);
    await expect(session.setLocalStream(stream)).resolves.toBe(false);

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

  it("replaces an ended local track without adding another sender", async () => {
    const session = createWebRTCSession({
      iceServers: [],
      onRemoteTrack: vi.fn(),
    });
    const peer = FakePeerConnection.instances[0];
    const oldCamera = new TestMediaStreamTrack("video", "old-camera");
    const newCamera = new TestMediaStreamTrack("video", "new-camera");

    await expect(
      session.setLocalStream(
        asMediaStream(new TestMediaStream([oldCamera])),
      ),
    ).resolves.toBe(true);
    oldCamera.end();
    await expect(
      session.setLocalStream(
        asMediaStream(new TestMediaStream([newCamera])),
      ),
    ).resolves.toBe(false);

    expect(peer.addTrack).toHaveBeenCalledOnce();
    expect(peer.senders[0].replaceTrack).toHaveBeenCalledWith(newCamera);
    expect(peer.senders[0].track).toBe(newCamera);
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
