# Peer Connect Backend

The backend is an asynchronous Python server for group video calls. It has two main jobs:

- Exchange control messages with each browser over WebTransport.
- Receive and redistribute audio and video through WebRTC.

The server behaves like a small SFU-style media relay. Each participant sends one copy of their media to the server, and the server gives that media to the other participants in the same room. It is a learning project, not a production SFU.

## How a Participant Moves Through the Server

Each connected participant follows the same basic path:

1. The browser opens a WebTransport session.
2. The browser creates a participant and then creates or joins a room.
3. The browser sends a WebRTC offer and ICE candidates.
4. The server creates a WebRTC connection and returns an answer.
5. When WebRTC is ready, the participant's media becomes active in the room.
6. New audio and video tracks are relayed to the other active participants.
7. Leaving the room or losing either connection starts cleanup.

WebTransport carries requests, responses, and events. WebRTC carries the actual audio and video. Keeping these two jobs separate makes both sides easier to reason about.

## Ownership

The backend is built around simple ownership rules:

- One `RoomManager` owns the room registry for the whole server.
- One `Room` owns its participants, published tracks, and media relay.
- One `WebTransportSession` owns one participant's message queue and meeting lifecycle.
- One `MeetingHandler` connects that participant's messages, room membership, and WebRTC state.
- One `WebRTCSession` owns that participant's peer connection and media subscriptions.

When an owner closes, it closes the resources below it. This makes cleanup predictable when a participant leaves, a connection fails, or the server shuts down.

## Media Forwarding

When a participant publishes a track, the room creates relayed copies for the other active participants. Each receiving WebRTC connection stores the copy as a `TrackSubscription`.

Outgoing tracks use reusable audio and video slots. Removing a subscription empties its slot without removing its WebRTC sender. A later track of the same kind can use that slot without changing the connection layout. If no matching slot exists, the server creates one and asks the browser to negotiate again.

This keeps normal participant changes simple while still allowing a room to grow when more outgoing tracks are needed.

## Concurrency and Cleanup

Several participants can act at the same time, so shared state must change in a known order:

- Each WebTransport session processes its messages sequentially through one bounded queue.
- The room manager protects the room registry with its own lock.
- Each room uses one lock for short state changes and another to preserve the order of media operations.
- Each WebRTC session serializes negotiation, subscription changes, ICE candidates, and closure.
- Participant callbacks run outside the room state lock, so a slow or failed connection cannot leave the shared state locked.

Close operations are safe to call more than once. Cleanup removes room membership, stops media publications and subscriptions, closes the peer connection, and then closes the transport session. Server shutdown stops new network input before closing active protocols and rooms.

## Errors and Logging

The backend separates expected client errors from unexpected server failures. Expected problems, such as an invalid message, a missing room, or an operation performed in the wrong state, are returned to the client as clear protocol errors.

Unexpected failures are logged with relevant connection, session, participant, and room information. The client receives a generic internal error so private server details are not exposed.

The server uses `INFO` logging by default. To start it with detailed debug logs, run:

```bash
PEER_CONNECT_LOG_LEVEL=DEBUG python main.py
```

`DEBUG` includes message handling, media subscriptions, and negotiation details. Third-party libraries stay quieter so application events remain easy to follow.
