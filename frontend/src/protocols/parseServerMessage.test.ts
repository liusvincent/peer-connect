import { describe, expect, it } from "vitest";

import { parseServerMessage } from "./parseServerMessage";

describe("parseServerMessage", () => {
  it.each([
    ["create-user", "user-answer"],
    ["create-room", "joined-room"],
    ["join-room", "joined-room"],
    ["leave-room", "left-room"],
    ["update-media-state", "media-state-updated"],
    ["webrtc-offer", "webrtc-answer"],
  ] as const)("maps %s to %s", (requestType, responseType) => {
    const response = { request_id: "request-1", type: responseType };

    expect(
      parseServerMessage(requestType, response as never),
    ).toBe(response);
  });

  it("rejects application errors", () => {
    expect(() =>
      parseServerMessage("create-room", {
        request_id: "request-1",
        type: "request-error",
        message: "room creation failed",
      }),
    ).toThrow("room creation failed");
  });

  it("rejects a response for a different request type", () => {
    expect(() =>
      parseServerMessage("leave-room", {
        request_id: "request-1",
        type: "joined-room",
        room: { id: "room-1", participants: {} },
      }),
    ).toThrow("Expected left-room, received joined-room");
  });
});
