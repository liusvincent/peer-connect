export type Participant = {
  id: string;
  name: string;
  camera_enabled: boolean;
  microphone_enabled: boolean;
};

export type Room = {
  id: string;
  participants: Record<string, Participant>;
};

export type MediaHint = {
  participant_id: string;
  track_id: string;
  kind: "audio" | "video";
};

export type MediaInfo = MediaHint & {
  mid: string;
};
