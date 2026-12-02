# Peer Connect Frontend

The frontend is a React application for joining and participating in group video calls. It has two main jobs:

- Display room, participant, and media state to the user.
- Manage the browser's WebTransport, WebRTC, camera, and microphone resources.

WebTransport carries messages between the browser and server. WebRTC carries the actual audio and video.

## How a User Moves Through the Frontend

Each user follows the same basic path:

1. The home page accepts a display name and either creates a room or joins an existing one.
2. Creating a room goes directly to the room. Joining one opens the lobby and requests camera and microphone access for a preview.
3. The user can still join if media permission is denied or no device is available.
4. The room page starts WebRTC and displays local and remote participants.
5. Camera and microphone controls update both the local tracks and the participant state stored by the server.
6. Leaving the room, navigating away, or closing the page starts cleanup.

## Ownership

Long-lived browser resources are owned by four React providers:

- `WebTransportProvider` owns the server connection, participant identity, ICE configuration, requests, and server events.
- `RoomProvider` owns the frontend's current room snapshot and room operations, while the server remains the source of truth.
- `LocalMediaProvider` owns camera and microphone capture, track state, and device errors.
- `CallMediaProvider` owns the WebRTC connection, negotiation, subscriptions, and remote media.

## Frontend Boundaries

Frontend responsibilities flow through a small set of layers:

```text
service → provider → context → hook → page or component
```

Services wrap low-level WebTransport and WebRTC browser APIs. Providers coordinate those services and own their React state and lifecycle. Contexts carry provider values through the application, while custom hooks give pages and components a small, typed interface to them. Contexts and hooks do not own connections themselves.

React Router controls which resource owners are mounted. The home page does not need media providers. The lobby and room share the local-media and call-media providers, so those resources remain available while moving from preview into the call and are cleaned up when leaving the meeting flow.

## Media Handling

Local media is optional. The frontend can establish WebRTC and receive remote participants even when the user does not share a camera or microphone.

The local media provider requests only the tracks that are missing and notices when a device track ends. The call media provider publishes available local tracks and groups incoming remote tracks by participant.

The server identifies each remote subscription during WebRTC negotiation. The frontend uses that information to attach every received track to the correct participant. Negotiations run one at a time so participant changes cannot produce overlapping offers.

Camera and microphone controls update the browser track immediately and then report the change to the server. If the server rejects the update, the frontend restores the previous local state.

## Lifecycle and Errors

Room creation, joining, and leaving use single-flight operations so repeated clicks cannot start duplicate work. Leaving the lobby cancels an unfinished join, and connection setup has a 30-second timeout so the interface cannot wait forever.

When a WebTransport connection closes, pending requests are rejected and connection state is cleared. When a WebRTC session closes, remote tracks, subscription data, and negotiation state are cleared. Local tracks are stopped when their provider unmounts.

Route changes leave the active room, while the browser's `pagehide` event closes WebTransport when the page is unloaded.

Expected failures are handled where they occur. Cancelled operations are ignored, media errors do not prevent the user from joining, connection failures clear stale state, and failed server updates restore optimistic interface changes. User-facing failures are shown with simple messages, while technical details are logged to the browser console with a WebTransport, WebRTC, or room label.
