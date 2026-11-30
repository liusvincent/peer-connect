import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import {
  MemoryRouter,
  Route,
  Routes,
  useLocation,
} from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import Home from "./Home";

const room = vi.hoisted(() => ({
  status: "idle",
  createRoom: vi.fn(),
}));

const transport = vi.hoisted(() => ({
  connectionError: null as string | null,
  clearConnectionError: vi.fn(),
}));

vi.mock("../hooks/useRoom", () => ({
  useRoom: () => room,
}));

vi.mock("../hooks/useWebTransport", () => ({
  useWebTransport: () => transport,
}));

function Destination() {
  const location = useLocation();
  return (
    <div>
      <span>{location.pathname}</span>
      <span>{String((location.state as { userName?: string } | null)?.userName)}</span>
    </div>
  );
}

function renderHome() {
  return render(
    <MemoryRouter initialEntries={["/"]}>
      <Routes>
        <Route path="/" element={<Home />} />
        <Route path="*" element={<Destination />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("Home", () => {
  beforeEach(() => {
    room.status = "idle";
    room.createRoom.mockReset();
    transport.connectionError = null;
    transport.clearConnectionError.mockReset();
  });

  it("sends joining users to the lobby with their display name", async () => {
    const user = userEvent.setup();
    renderHome();

    await user.type(
      screen.getByLabelText("Display name"),
      "Vincent",
    );
    await user.type(screen.getByLabelText("Room code"), "room-1");
    await user.click(screen.getByRole("button", { name: "Join" }));

    expect(screen.getByText("/lobby/room-1")).toBeInTheDocument();
    expect(screen.getByText("Vincent")).toBeInTheDocument();
  });

  it("creates a room and skips the lobby", async () => {
    const user = userEvent.setup();
    room.createRoom.mockResolvedValue({ id: "new-room", participants: {} });
    renderHome();

    await user.type(
      screen.getByLabelText("Display name"),
      "Vincent",
    );
    await user.click(screen.getByRole("button", { name: "New" }));

    expect(room.createRoom).toHaveBeenCalledWith("Vincent");
    expect(await screen.findByText("/room/new-room")).toBeInTheDocument();
  });

  it("shows and clears an unexpected connection error", async () => {
    const user = userEvent.setup();
    transport.connectionError = "Connection lost. Please try again.";
    renderHome();

    expect(screen.getByText(transport.connectionError)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Dismiss" }));

    expect(transport.clearConnectionError).toHaveBeenCalledOnce();
  });
});
