import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useLocalMedia } from "../hooks/useLocalMedia";
import { deferred } from "../test/deferred";
import {
  asMediaStream,
  installMediaStreamFake,
  TestMediaStream,
  TestMediaStreamTrack,
} from "../test/media";
import { LocalMediaProvider } from "./LocalMediaProvider";

let getUserMedia: ReturnType<typeof vi.fn>;

function Wrapper({ children }: { children: ReactNode }) {
  return <LocalMediaProvider>{children}</LocalMediaProvider>;
}

describe("LocalMediaProvider", () => {
  beforeEach(() => {
    installMediaStreamFake();
    getUserMedia = vi.fn();
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: { getUserMedia },
    });
  });

  it("reports browser permission failures", async () => {
    getUserMedia.mockRejectedValue(
      new DOMException("Permission denied", "NotAllowedError"),
    );
    const { result } = renderHook(() => useLocalMedia(), { wrapper: Wrapper });

    await act(async () => {
      await expect(result.current.start()).rejects.toMatchObject({
        name: "NotAllowedError",
      });
    });

    expect(result.current.status).toBe("error");
    expect(result.current.error).toBe("Camera or microphone permission was denied.");
    expect(result.current.stream).toBeNull();
  });

  it("discards and stops media that arrives after stop", async () => {
    const media = deferred<MediaStream>();
    const track = new TestMediaStreamTrack("video", "late-camera");
    getUserMedia.mockReturnValue(media.promise);
    const { result } = renderHook(() => useLocalMedia(), { wrapper: Wrapper });

    let starting!: ReturnType<typeof result.current.start>;
    act(() => {
      starting = result.current.start();
    });
    await waitFor(() => expect(getUserMedia).toHaveBeenCalledOnce());

    act(() => result.current.stop());
    media.resolve(asMediaStream(new TestMediaStream([track])));

    await expect(starting).rejects.toMatchObject({ name: "AbortError" });
    expect(track.readyState).toBe("ended");
    expect(result.current.status).toBe("idle");
    expect(result.current.stream).toBeNull();
  });

  it("serializes incremental device requests and toggles their tracks", async () => {
    const microphone = new TestMediaStreamTrack("audio", "microphone");
    const camera = new TestMediaStreamTrack("video", "camera");
    getUserMedia
      .mockResolvedValueOnce(asMediaStream(new TestMediaStream([microphone])))
      .mockResolvedValueOnce(asMediaStream(new TestMediaStream([camera])));
    const { result } = renderHook(() => useLocalMedia(), { wrapper: Wrapper });

    await act(async () => {
      await result.current.startMicrophone();
      await result.current.startCamera();
    });

    expect(getUserMedia).toHaveBeenNthCalledWith(1, {
      audio: true,
      video: false,
    });
    expect(getUserMedia).toHaveBeenNthCalledWith(2, {
      audio: false,
      video: true,
    });
    expect(result.current.stream?.getTracks()).toHaveLength(2);

    act(() => {
      result.current.setMicEnabled(false);
      result.current.setCameraEnabled(false);
    });
    expect(microphone.enabled).toBe(false);
    expect(camera.enabled).toBe(false);
    expect(result.current.micEnabled).toBe(false);
    expect(result.current.cameraEnabled).toBe(false);
  });

  it("removes tracks that end unexpectedly and keeps remaining media", async () => {
    const microphone = new TestMediaStreamTrack("audio", "microphone");
    const camera = new TestMediaStreamTrack("video", "camera");
    getUserMedia.mockResolvedValue(
      asMediaStream(new TestMediaStream([microphone, camera])),
    );
    const { result } = renderHook(() => useLocalMedia(), { wrapper: Wrapper });

    await act(async () => {
      await result.current.start();
    });
    act(() => camera.end());

    expect(result.current.stream?.getTracks()).toEqual([microphone]);
    expect(result.current.cameraEnabled).toBe(false);
    expect(result.current.micEnabled).toBe(true);
    expect(result.current.status).toBe("ready");
    expect(result.current.error).toBe("The camera stopped unexpectedly.");

    act(() => microphone.end());

    expect(result.current.stream).toBeNull();
    expect(result.current.micEnabled).toBe(false);
    expect(result.current.status).toBe("error");
    expect(result.current.error).toBe("The microphone stopped unexpectedly.");
  });

  it("ignores an ended event from a replaced track", async () => {
    const oldCamera = new TestMediaStreamTrack("video", "old-camera");
    const newCamera = new TestMediaStreamTrack("video", "new-camera");
    getUserMedia
      .mockResolvedValueOnce(asMediaStream(new TestMediaStream([oldCamera])))
      .mockResolvedValueOnce(asMediaStream(new TestMediaStream([newCamera])));
    const { result } = renderHook(() => useLocalMedia(), { wrapper: Wrapper });

    await act(async () => {
      await result.current.startCamera();
    });
    oldCamera.stop();
    await act(async () => {
      await result.current.startCamera();
    });
    act(() => oldCamera.end());

    expect(result.current.stream?.getTracks()).toEqual([newCamera]);
    expect(result.current.cameraEnabled).toBe(true);
    expect(result.current.status).toBe("ready");
    expect(result.current.error).toBeNull();
  });
});
