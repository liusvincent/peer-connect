import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import VideoGrid from "./VideoGrid";

const callMedia = vi.hoisted(() => ({
  remoteMedia: [] as Array<{
    participantId: string;
    stream: MediaStream;
  }>,
}));

const localMedia = vi.hoisted(() => ({
  stream: null as MediaStream | null,
  cameraEnabled: false,
  micEnabled: false,
}));

const room = vi.hoisted(() => ({
  room: {
    id: "room-1",
    participants: {},
  } as {
    id: string;
    participants: Record<
      string,
      {
        id: string;
        name: string;
        camera_enabled: boolean;
        microphone_enabled: boolean;
      }
    >;
  },
}));

const transport = vi.hoisted(() => ({
  user: { id: "local-user", name: "Vincent" },
}));

vi.mock("../hooks/useCallMedia", () => ({
  useCallMedia: () => callMedia,
}));

vi.mock("../hooks/useLocalMedia", () => ({
  useLocalMedia: () => localMedia,
}));

vi.mock("../hooks/useRoom", () => ({
  useRoom: () => room,
}));

vi.mock("../hooks/useWebTransport", () => ({
  useWebTransport: () => transport,
}));

describe("VideoGrid", () => {
  beforeEach(() => {
    callMedia.remoteMedia = [];
    room.room.participants = {
      "local-user": {
        id: "local-user",
        name: "Vincent",
        camera_enabled: false,
        microphone_enabled: false,
      },
      "remote-user": {
        id: "remote-user",
        name: "Alice",
        camera_enabled: false,
        microphone_enabled: false,
      },
    };
  });

  it("renders a remote participant without a media stream", () => {
    render(<VideoGrid />);

    expect(screen.getByText("Vincent (You)")).toBeInTheDocument();
    expect(screen.getByText("Alice")).toBeInTheDocument();
    expect(screen.getByText("A")).toBeInTheDocument();
  });

  it("does not render stale media for a participant who left the room", () => {
    callMedia.remoteMedia = [
      {
        participantId: "departed-user",
        stream: {
          getVideoTracks: () => [],
        } as unknown as MediaStream,
      },
    ];

    render(<VideoGrid />);

    expect(screen.queryByText("departed-user")).not.toBeInTheDocument();
  });
});
