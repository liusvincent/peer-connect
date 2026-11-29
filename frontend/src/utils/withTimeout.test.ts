import { afterEach, describe, expect, it, vi } from "vitest";

import { withTimeout } from "./withTimeout";

describe("withTimeout", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("returns an operation that finishes before the deadline", async () => {
    await expect(
      withTimeout(Promise.resolve("done"), 100, "too slow"),
    ).resolves.toBe("done");
  });

  it("rejects an operation that exceeds the deadline", async () => {
    vi.useFakeTimers();

    const result = withTimeout(
      new Promise<never>(() => {}),
      100,
      "connection timed out",
    );

    const expectation = expect(result).rejects.toMatchObject({
      name: "TimeoutError",
      message: "connection timed out",
    });

    await vi.advanceTimersByTimeAsync(100);
    await expectation;
  });
});
