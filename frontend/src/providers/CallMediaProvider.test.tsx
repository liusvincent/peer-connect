import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ServerEvent } from "../protocols";
import { useCallMedia } from "../hooks/useCallMedia";
import { deferred } from "../test/deferred";
import {
  asMediaStream,
  asMediaTrack,
  installMediaStreamFake,
  TestMediaStream,
  TestMediaStreamTrack,
} from "../test/media";
import type {
  RemoteTrackInfo,
} from "../services/webrtc";
import { CallMediaProvider } from "./CallMediaProvider";

const transport = vi.hoisted(() => ({
  iceServers: [] as RTCIceServer[],
  request: vi.fn(),
  sendEvent: vi.fn(),
  listen: vi.fn(),
}));

const localMedia = vi.hoisted(() => ({
  stream: null as MediaStream | null,
  status: "error" as "idle" | "requesting" | "ready" | "error",
  start: vi.fn(),
  startCamera: vi.fn(),
  startMicrophone: vi.fn(),
}));

const webrtcMocks = vi.hoisted(() => ({
  createSession: vi.fn(),
}));

vi.mock("../hooks/useWebTransport", () => ({
  useWebTransport: () => transport,
}));

vi.mock("../hooks/useLocalMedia", () => ({
  useLocalMedia: () => localMedia,
}));

vi.mock("../services/webrtc", () => ({
  createWebRTCSession: webrtcMocks.createSession,
}));

type SessionCallbacks = {
  onRemoteTrack: (media: RemoteTrackInfo) => void;
  onConnectionStateChange?: (state: RTCPeerConnectionState) => void;
  onIceCandidateError?: (error: unknown) => void;
};

let transportListener!: (event: ServerEvent) => void | Promise<void>;
let callbacks!: SessionCallbacks;

function makeSession() {
  return {
    setLocalStream: vi.fn(async () => true),
    ensureReceivingCapacity: vi.fn(),
    createOffer: vi.fn(async () => "offer-sdp"),
    startIceCandidateSignaling: vi.fn(),
    applyAnswer: vi.fn(async () => undefined),
    waitUntilConnected: vi.fn(async () => {
      callbacks.onConnectionStateChange?.("connected");
    }),
    close: vi.fn(),
  };
}

let session!: ReturnType<typeof makeSession>;

function Wrapper({ children }: { children: ReactNode }) {
  return <CallMediaProvider>{children}</CallMediaProvider>;
}

function answer(
  requestId: string,
  mediaInfo: Array<{
    mid: string;
    participant_id: string;
    track_id: string;
    kind: "audio" | "video";
  }> = [],
) {
  return {
    request_id: requestId,
    type: "webrtc-answer" as const,
    sdp: `${requestId}-answer-sdp`,
    media_info: mediaInfo,
  };
}

describe("CallMediaProvider", () => {
  beforeEach(() => {
    installMediaStreamFake();
    transport.iceServers = [];
    transport.request.mockReset();
    transport.sendEvent.mockReset().mockResolvedValue(undefined);
    transport.listen.mockReset().mockImplementation((listener) => {
      transportListener = listener;
      return vi.fn();
    });

    localMedia.stream = null;
    localMedia.status = "error";
    localMedia.start.mockReset();
    localMedia.startCamera.mockReset();
    localMedia.startMicrophone.mockReset();

    session = makeSession();
    webrtcMocks.createSession.mockReset().mockImplementation((options) => {
      callbacks = options;
      return session;
    });
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("shares setup and connects without requiring local media", async () => {
    transport.request.mockResolvedValue(answer("initial"));
    const { result } = renderHook(() => useCallMedia(), { wrapper: Wrapper });

    let first!: ReturnType<typeof result.current.start>;
    let second!: ReturnType<typeof result.current.start>;
    act(() => {
      first = result.current.start();
      second = result.current.start();
    });

    await act(async () => {
      await Promise.all([first, second]);
    });

    expect(webrtcMocks.createSession).toHaveBeenCalledOnce();
    expect(localMedia.start).not.toHaveBeenCalled();
    expect(session.ensureReceivingCapacity).toHaveBeenCalledWith({
      audio: 1,
      video: 1,
    });
    expect(session.createOffer).toHaveBeenCalledOnce();
    expect(transport.request).toHaveBeenCalledOnce();
    expect(session.startIceCandidateSignaling).toHaveBeenCalledOnce();
    expect(session.applyAnswer).toHaveBeenCalledWith("initial-answer-sdp");
    expect(transport.sendEvent).toHaveBeenCalledWith(
      expect.objectContaining({ type: "webrtc-ready" }),
    );
    expect(result.current.status).toBe("connected");
  });

  it("treats session closure during local track attachment as cancellation", async () => {
    const camera = new TestMediaStreamTrack("video", "camera");
    localMedia.stream = asMediaStream(new TestMediaStream([camera]));
    localMedia.status = "ready";
    const attaching = deferred<boolean>();
    session.setLocalStream.mockReturnValue(attaching.promise);
    const { result } = renderHook(() => useCallMedia(), { wrapper: Wrapper });

    let starting!: ReturnType<typeof result.current.start>;
    act(() => {
      starting = result.current.start();
    });
    const expectation = expect(starting).rejects.toMatchObject({
      name: "AbortError",
    });
    await waitFor(() => expect(session.setLocalStream).toHaveBeenCalledOnce());

    act(() => result.current.stop());
    attaching.resolve(true);

    await act(async () => {
      await expectation;
    });
    expect(result.current.status).toBe("idle");
    expect(result.current.error).toBeNull();
  });

  it("serializes server-requested renegotiations", async () => {
    const firstRenegotiation = deferred<ReturnType<typeof answer>>();
    transport.request
      .mockResolvedValueOnce(answer("initial"))
      .mockReturnValueOnce(firstRenegotiation.promise)
      .mockResolvedValueOnce(answer("event-2"));
    const { result } = renderHook(() => useCallMedia(), { wrapper: Wrapper });
    await act(async () => {
      await result.current.start();
    });

    act(() => {
      transportListener({
        type: "webrtc-offer-needed",
        event_id: "event-1",
        media_hint: [
          {
            participant_id: "participant-1",
            track_id: "camera-1",
            kind: "video",
          },
        ],
      });
      transportListener({
        type: "webrtc-offer-needed",
        event_id: "event-2",
        media_hint: [],
      });
    });

    await waitFor(() => expect(transport.request).toHaveBeenCalledTimes(2));
    expect(session.createOffer).toHaveBeenCalledTimes(2);

    firstRenegotiation.resolve(answer("event-1"));

    await waitFor(() => expect(transport.request).toHaveBeenCalledTimes(3));
    expect(session.createOffer).toHaveBeenCalledTimes(3);
    expect(session.ensureReceivingCapacity).toHaveBeenCalledWith({
      audio: 0,
      video: 1,
    });
  });

  it("does not let an old negotiation block media after restarting", async () => {
    const firstSession = makeSession();
    const secondSession = makeSession();
    const oldNegotiation = deferred<ReturnType<typeof answer>>();
    let secondCallbacks!: SessionCallbacks;

    webrtcMocks.createSession
      .mockReset()
      .mockImplementationOnce((options) => {
        firstSession.waitUntilConnected.mockImplementation(async () => {
          options.onConnectionStateChange?.("connected");
        });
        return firstSession;
      })
      .mockImplementationOnce((options) => {
        secondCallbacks = options;
        secondSession.waitUntilConnected.mockImplementation(async () => {
          options.onConnectionStateChange?.("connected");
        });
        return secondSession;
      });
    transport.request
      .mockResolvedValueOnce(answer("first-session"))
      .mockReturnValueOnce(oldNegotiation.promise)
      .mockResolvedValueOnce(answer("second-session"))
      .mockResolvedValueOnce(
        answer("new-negotiation", [
          {
            mid: "0",
            participant_id: "remote-participant",
            track_id: "remote-camera",
            kind: "video",
          },
        ]),
      );
    const { result } = renderHook(() => useCallMedia(), { wrapper: Wrapper });

    await act(async () => {
      await result.current.start();
    });
    act(() => {
      transportListener({
        type: "webrtc-offer-needed",
        event_id: "old-negotiation",
        media_hint: [],
      });
    });
    await waitFor(() => expect(transport.request).toHaveBeenCalledTimes(2));

    act(() => result.current.stop());
    await act(async () => {
      await result.current.start();
    });
    act(() => {
      transportListener({
        type: "webrtc-offer-needed",
        event_id: "new-negotiation",
        media_hint: [
          {
            participant_id: "remote-participant",
            track_id: "remote-camera",
            kind: "video",
          },
        ],
      });
    });

    await waitFor(() => expect(transport.request).toHaveBeenCalledTimes(4));

    const remoteTrack = new TestMediaStreamTrack("video", "receiver-track");
    act(() => {
      secondCallbacks.onRemoteTrack({
        track: asMediaTrack(remoteTrack),
        stream: null,
        mid: "0",
      });
    });

    expect(result.current.remoteMedia[0]?.participantId).toBe(
      "remote-participant",
    );

    oldNegotiation.resolve(answer("old-negotiation"));
    await act(async () => {
      await Promise.resolve();
    });
  });

  it("publishes newly acquired local media through renegotiation", async () => {
    const camera = new TestMediaStreamTrack("video", "camera");
    const cameraStream = asMediaStream(new TestMediaStream([camera]));
    localMedia.startCamera.mockResolvedValue(cameraStream);
    transport.request
      .mockResolvedValueOnce(answer("initial"))
      .mockResolvedValueOnce(answer("publish-camera"));
    const { result } = renderHook(() => useCallMedia(), { wrapper: Wrapper });

    await act(async () => {
      await result.current.start();
      await result.current.publishLocalMedia("video");
    });

    expect(localMedia.startCamera).toHaveBeenCalledOnce();
    expect(session.setLocalStream).toHaveBeenCalledWith(cameraStream);
    expect(session.createOffer).toHaveBeenCalledTimes(2);
    expect(transport.request).toHaveBeenLastCalledWith(
      expect.objectContaining({ type: "webrtc-offer" }),
    );
    expect(session.applyAnswer).toHaveBeenLastCalledWith(
      "publish-camera-answer-sdp",
    );
  });

  it("does not renegotiate when replacing an existing sender track", async () => {
    const camera = new TestMediaStreamTrack("video", "replacement-camera");
    const cameraStream = asMediaStream(new TestMediaStream([camera]));
    localMedia.startCamera.mockResolvedValue(cameraStream);
    session.setLocalStream.mockResolvedValue(false);
    transport.request.mockResolvedValue(answer("initial"));
    const { result } = renderHook(() => useCallMedia(), { wrapper: Wrapper });

    await act(async () => {
      await result.current.start();
      await result.current.publishLocalMedia("video");
    });

    expect(session.setLocalStream).toHaveBeenCalledWith(cameraStream);
    expect(session.createOffer).toHaveBeenCalledOnce();
    expect(transport.request).toHaveBeenCalledOnce();
  });

  it("moves a reused receiver slot to its new participant", async () => {
    transport.request
      .mockResolvedValueOnce(
        answer("initial", [
          {
            mid: "0",
            participant_id: "participant-1",
            track_id: "camera-1",
            kind: "video",
          },
        ]),
      )
      .mockResolvedValueOnce(
        answer("event-1", [
          {
            mid: "0",
            participant_id: "participant-2",
            track_id: "camera-2",
            kind: "video",
          },
        ]),
      );
    const { result } = renderHook(() => useCallMedia(), { wrapper: Wrapper });
    await act(async () => {
      await result.current.start();
    });

    const track = new TestMediaStreamTrack("video", "receiver-track");
    act(() => {
      callbacks.onRemoteTrack({
        track: asMediaTrack(track),
        stream: null,
        mid: "0",
      });
    });
    expect(result.current.remoteMedia[0]?.participantId).toBe("participant-1");

    act(() => {
      transportListener({
        type: "webrtc-offer-needed",
        event_id: "event-1",
        media_hint: [],
      });
    });

    await waitFor(() => {
      expect(result.current.remoteMedia).toHaveLength(1);
      expect(result.current.remoteMedia[0]?.participantId).toBe("participant-2");
      expect(
        result.current.remoteMedia[0]?.stream.getTrackById("receiver-track"),
      ).toBe(track);
    });
  });

  it("closes the session and exposes setup failures", async () => {
    transport.request.mockRejectedValue(new Error("negotiation failed"));
    const { result } = renderHook(() => useCallMedia(), { wrapper: Wrapper });

    await act(async () => {
      await expect(result.current.start()).rejects.toThrow("negotiation failed");
    });

    expect(session.close).toHaveBeenCalledOnce();
    expect(result.current.status).toBe("error");
    expect(result.current.error).toBe("Could not connect to the call.");
    expect(result.current.remoteMedia).toEqual([]);
  });

  it("reports a distinct error when connection setup times out", async () => {
    vi.useFakeTimers();
    transport.request.mockResolvedValue(answer("initial"));
    session.waitUntilConnected.mockReturnValue(new Promise<void>(() => {}));
    const { result } = renderHook(() => useCallMedia(), { wrapper: Wrapper });

    let starting!: ReturnType<typeof result.current.start>;
    act(() => {
      starting = result.current.start();
    });
    const expectation = expect(starting).rejects.toMatchObject({
      name: "TimeoutError",
    });

    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
      await expectation;
    });

    expect(session.close).toHaveBeenCalledOnce();
    expect(result.current.status).toBe("error");
    expect(result.current.error).toBe("The call connection timed out.");
  });
});
