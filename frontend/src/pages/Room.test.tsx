import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import {
  MemoryRouter,
  Route,
  Routes,
  useLocation,
} from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import Room from "./Room";

const transport = vi.hoisted(() => ({
  user: { id: "participant-1", name: "Vincent" },
}));

const room = vi.hoisted(() => ({
  room: {
    id: "room-1",
    participants: {
      "participant-1": {
        id: "participant-1",
        name: "Vincent",
        camera_enabled: false,
        microphone_enabled: false,
      },
    },
  },
  status: "joined",
  leaveRoom: vi.fn(),
  updateMediaState: vi.fn(),
}));

const localMedia = vi.hoisted(() => ({
  stream: null as MediaStream | null,
  status: "idle",
  error: null,
  cameraEnabled: false,
  micEnabled: false,
  setCameraEnabled: vi.fn(),
  setMicEnabled: vi.fn(),
}));

const callMedia = vi.hoisted(() => ({
  status: "connected",
  error: null,
  remoteMedia: [],
  start: vi.fn(),
  stop: vi.fn(),
  publishLocalMedia: vi.fn(),
}));

vi.mock("../hooks/useWebTransport", () => ({
  useWebTransport: () => transport,
}));

vi.mock("../hooks/useRoom", () => ({
  useRoom: () => room,
}));

vi.mock("../hooks/useLocalMedia", () => ({
  useLocalMedia: () => localMedia,
}));

vi.mock("../hooks/useCallMedia", () => ({
  useCallMedia: () => callMedia,
}));

function Destination() {
  return <div>{useLocation().pathname}</div>;
}

function renderRoom() {
  return render(
    <MemoryRouter initialEntries={["/room/room-1"]}>
      <Routes>
        <Route path="/room/:roomId" element={<Room />} />
        <Route path="*" element={<Destination />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("Room", () => {
  beforeEach(() => {
    room.status = "joined";
    room.leaveRoom.mockReset().mockResolvedValue(undefined);
    room.updateMediaState.mockReset().mockResolvedValue(undefined);
    localMedia.stream = null;
    localMedia.status = "idle";
    localMedia.cameraEnabled = false;
    localMedia.micEnabled = false;
    localMedia.setCameraEnabled.mockReset();
    localMedia.setMicEnabled.mockReset();
    callMedia.status = "connected";
    callMedia.start.mockReset().mockResolvedValue(undefined);
    callMedia.stop.mockReset();
    callMedia.publishLocalMedia.mockReset().mockResolvedValue(undefined);
  });

  it("starts call media on entry and stops it on unmount", async () => {
    const view = renderRoom();

    await waitFor(() => expect(callMedia.start).toHaveBeenCalledOnce());
    await waitFor(() => {
      expect(room.updateMediaState).toHaveBeenCalledWith({
        cameraEnabled: false,
        microphoneEnabled: false,
      });
    });
    view.unmount();

    expect(callMedia.stop).toHaveBeenCalledOnce();
  });

  it("does not log expected call-start cancellation", async () => {
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
    callMedia.start.mockRejectedValue(
      new DOMException("Media request was cancelled", "AbortError"),
    );

    renderRoom();

    await waitFor(() => expect(callMedia.start).toHaveBeenCalledOnce());
    await act(async () => {
      await Promise.resolve();
    });

    expect(consoleError).not.toHaveBeenCalled();
  });

  it("leaves the room and returns home", async () => {
    const user = userEvent.setup();
    renderRoom();

    await user.click(screen.getAllByRole("button")[2]);

    expect(room.leaveRoom).toHaveBeenCalledOnce();
    expect(await screen.findByText("/")).toBeInTheDocument();
  });

  it.each([
    ["video", 0],
    ["audio", 1],
  ] as const)("publishes missing %s media", async (kind, buttonIndex) => {
    const user = userEvent.setup();
    renderRoom();

    await user.click(screen.getAllByRole("button")[buttonIndex]);

    expect(callMedia.publishLocalMedia).toHaveBeenCalledWith(kind);
    expect(room.updateMediaState).toHaveBeenCalledWith(
      kind === "video"
        ? { cameraEnabled: true }
        : { microphoneEnabled: true },
    );
  });

  it("updates shared state when muting an existing camera track", async () => {
    const user = userEvent.setup();
    localMedia.cameraEnabled = true;
    localMedia.stream = {
      getVideoTracks: () => [{ readyState: "live" }],
      getAudioTracks: () => [],
    } as unknown as MediaStream;
    renderRoom();

    await user.click(screen.getAllByRole("button")[0]);

    expect(localMedia.setCameraEnabled).toHaveBeenCalledWith(false);
    expect(room.updateMediaState).toHaveBeenCalledWith({
      cameraEnabled: false,
    });
    expect(callMedia.publishLocalMedia).not.toHaveBeenCalled();
  });

  it("restores an existing camera track when its state update fails", async () => {
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
    const user = userEvent.setup();
    localMedia.cameraEnabled = true;
    localMedia.stream = {
      getVideoTracks: () => [{ readyState: "live" }],
      getAudioTracks: () => [],
    } as unknown as MediaStream;
    renderRoom();

    await waitFor(() => {
      expect(room.updateMediaState).toHaveBeenCalledWith({
        cameraEnabled: true,
        microphoneEnabled: false,
      });
    });
    localMedia.setCameraEnabled.mockClear();
    room.updateMediaState.mockRejectedValueOnce(new Error("server error"));

    await user.click(screen.getAllByRole("button")[0]);

    await waitFor(() => {
      expect(localMedia.setCameraEnabled).toHaveBeenLastCalledWith(true);
    });
    expect(screen.getByText(
      "Could not update your camera. Please try again.",
    )).toBeInTheDocument();
    expect(consoleError).toHaveBeenCalledWith(
      "[Room] Could not update camera state",
      expect.any(Error),
    );
  });

  it("disables newly published media when its state update fails", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const user = userEvent.setup();
    renderRoom();

    await waitFor(() => {
      expect(room.updateMediaState).toHaveBeenCalledWith({
        cameraEnabled: false,
        microphoneEnabled: false,
      });
    });
    localMedia.setCameraEnabled.mockClear();
    room.updateMediaState.mockRejectedValueOnce(new Error("server error"));

    await user.click(screen.getAllByRole("button")[0]);

    await waitFor(() => {
      expect(localMedia.setCameraEnabled).toHaveBeenCalledWith(false);
    });
    expect(screen.getByText(
      "Could not update your camera. Please try again.",
    )).toBeInTheDocument();
  });

  it("does not overwrite concurrent camera and microphone changes", () => {
    localMedia.cameraEnabled = true;
    localMedia.micEnabled = true;
    localMedia.stream = {
      getVideoTracks: () => [{ readyState: "live" }],
      getAudioTracks: () => [{ readyState: "live" }],
    } as unknown as MediaStream;
    renderRoom();
    const buttons = screen.getAllByRole("button");

    act(() => {
      fireEvent.click(buttons[0]);
      fireEvent.click(buttons[1]);
    });

    expect(room.updateMediaState).toHaveBeenCalledWith({
      cameraEnabled: false,
    });
    expect(room.updateMediaState).toHaveBeenCalledWith({
      microphoneEnabled: false,
    });
  });

  it("reports when a live local track disappears", async () => {
    const camera = { readyState: "live" };
    localMedia.cameraEnabled = true;
    localMedia.stream = {
      getVideoTracks: () => [camera],
      getAudioTracks: () => [],
    } as unknown as MediaStream;
    const view = renderRoom();
    await waitFor(() => expect(callMedia.start).toHaveBeenCalledOnce());
    room.updateMediaState.mockClear();

    camera.readyState = "ended";
    localMedia.cameraEnabled = false;
    view.rerender(
      <MemoryRouter initialEntries={["/room/room-1"]}>
        <Routes>
          <Route path="/room/:roomId" element={<Room />} />
          <Route path="*" element={<Destination />} />
        </Routes>
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(room.updateMediaState).toHaveBeenCalledWith({
        cameraEnabled: false,
      });
    });
    expect(room.updateMediaState).not.toHaveBeenCalledWith(
      expect.objectContaining({ microphoneEnabled: false }),
    );
  });
});
