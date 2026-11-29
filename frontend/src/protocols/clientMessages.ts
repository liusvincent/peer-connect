type ClientRequestBase = {
  request_id: string;
};

export type WebRTCOfferRequest = ClientRequestBase & {
  type: "webrtc-offer";
  sdp: string;
};

export type CreateUserRequest = ClientRequestBase & {
  type: "create-user";
  user_name: string;
};

export type CreateRoomRequest = ClientRequestBase & {
  type: "create-room";
};

export type JoinRoomRequest = ClientRequestBase & {
  type: "join-room";
  room_id: string;
};

export type LeaveRoomRequest = ClientRequestBase & {
  type: "leave-room";
};

export type UpdateMediaStateRequest = ClientRequestBase & {
  type: "update-media-state";
  camera_enabled?: boolean;
  microphone_enabled?: boolean;
};

export type ClientRequest =
  | WebRTCOfferRequest
  | CreateUserRequest
  | CreateRoomRequest
  | JoinRoomRequest
  | LeaveRoomRequest
  | UpdateMediaStateRequest;

type ClientEventBase = {
  event_id: string;
};

export type WebRTCReady = ClientEventBase & {
  type: "webrtc-ready";
};

export type WebRTCIceCandidatePayload = {
  candidate: string;
  sdp_mid: string | null;
  sdp_m_line_index: number | null;
};

export type WebRTCIceCandidate = ClientEventBase & {
  type: "webrtc-ice-candidate";
  candidate: WebRTCIceCandidatePayload | null;
};

export type ClientEvent = WebRTCReady | WebRTCIceCandidate;

export type ClientMessage = ClientRequest | ClientEvent;
