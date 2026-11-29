import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import {
  MemoryRouter,
  Route,
  Routes,
  useLocation,
} from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import Lobby from "./Lobby";

const room = vi.hoisted(() => ({
  status: "idle",
  joinRoom: vi.fn(),
}));

const localMedia = vi.hoisted(() => ({
  stream: null,
  status: "error",
  error: "Camera or microphone permission was denied.",
  cameraEnabled: false,
  micEnabled: false,
  start: vi.fn(),
  setCameraEnabled: vi.fn(),
  setMicEnabled: vi.fn(),
  clearError: vi.fn(),
}));

vi.mock("../hooks/useRoom", () => ({
  useRoom: () => room,
}));

vi.mock("../hooks/useLocalMedia", () => ({
  useLocalMedia: () => localMedia,
}));

function Destination() {
  return <div>{useLocation().pathname}</div>;
}

describe("Lobby", () => {
  beforeEach(() => {
    room.status = "idle";
    room.joinRoom.mockReset();
    localMedia.start.mockReset().mockRejectedValue(
      new DOMException("Permission denied", "NotAllowedError"),
    );
    localMedia.clearError.mockReset();
  });

  it("allows joining without local media after permission is denied", async () => {
    const user = userEvent.setup();
    room.joinRoom.mockResolvedValue({ id: "room-1", participants: {} });
    render(
      <MemoryRouter
        initialEntries={[
          { pathname: "/lobby/room-1", state: { userName: "Vincent" } },
        ]}
      >
        <Routes>
          <Route path="/lobby/:roomId" element={<Lobby />} />
          <Route path="*" element={<Destination />} />
        </Routes>
      </MemoryRouter>,
    );

    await user.click(
      screen.getByRole("button", { name: "Join without media" }),
    );

    expect(room.joinRoom).toHaveBeenCalledWith("room-1", "Vincent");
    expect(await screen.findByText("/room/room-1")).toBeInTheDocument();
  });
});
