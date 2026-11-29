let nextTrackId = 1;

export class TestMediaStreamTrack extends EventTarget {
  readonly id: string;
  readonly kind: "audio" | "video";
  enabled = true;
  readyState: MediaStreamTrackState = "live";

  constructor(kind: "audio" | "video", id = `${kind}-${nextTrackId++}`) {
    super();
    this.kind = kind;
    this.id = id;
  }

  stop(): void {
    if (this.readyState === "ended") return;
    this.readyState = "ended";
  }

  end(): void {
    if (this.readyState === "live") {
      this.readyState = "ended";
    }
    this.dispatchEvent(new Event("ended"));
  }
}

export class TestMediaStream {
  private readonly tracks: TestMediaStreamTrack[];

  constructor(tracks: TestMediaStreamTrack[] = []) {
    this.tracks = [...tracks];
  }

  getTracks(): TestMediaStreamTrack[] {
    return [...this.tracks];
  }

  getAudioTracks(): TestMediaStreamTrack[] {
    return this.tracks.filter((track) => track.kind === "audio");
  }

  getVideoTracks(): TestMediaStreamTrack[] {
    return this.tracks.filter((track) => track.kind === "video");
  }

  getTrackById(id: string): TestMediaStreamTrack | null {
    return this.tracks.find((track) => track.id === id) ?? null;
  }

  addTrack(track: TestMediaStreamTrack): void {
    if (!this.tracks.includes(track)) {
      this.tracks.push(track);
    }
  }

  removeTrack(track: TestMediaStreamTrack): void {
    const index = this.tracks.indexOf(track);
    if (index !== -1) {
      this.tracks.splice(index, 1);
    }
  }
}

export function installMediaStreamFake(): void {
  Object.defineProperty(globalThis, "MediaStream", {
    configurable: true,
    value: TestMediaStream,
    writable: true,
  });
}

export function asMediaStream(stream: TestMediaStream): MediaStream {
  return stream as unknown as MediaStream;
}

export function asMediaTrack(track: TestMediaStreamTrack): MediaStreamTrack {
  return track as unknown as MediaStreamTrack;
}
