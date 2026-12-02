# Peer Connect

Peer Connect is a full-stack group video calling application inspired by Google Meet. It was built to explore how real-time communication servers work, with WebRTC carrying audio and video and WebTransport carrying a custom JSON signaling protocol.

The Python backend acts as an SFU-like media relay: it manages rooms and participant state, accepts each participant's media tracks, and redistributes those tracks to the other participants in the room. Peer Connect is a learning project rather than a production SFU.

## Highlights

- Multi-participant rooms with server-authoritative participant and media state.
- Audio and video transport through WebRTC.
- Custom room, SDP, and ICE signaling over WebTransport.
- ICE/STUN connectivity with configurable TURN relay support.
- Concurrency-safe room, session, subscription, and negotiation lifecycles.
- Backend integration tests using real WebRTC peer connections and focused frontend provider and protocol tests.

## How It Works

Peer Connect separates control messages from media:

- **WebTransport** is the control plane. It carries room requests, state updates, SDP offers and answers, ICE candidates, and server events as JSON messages.
- **WebRTC** is the media plane. Each browser establishes a peer connection with the Python server for sending and receiving audio and video tracks.

```mermaid
flowchart LR
    A[React client] <-->|JSON signaling| B[WebTransport server]
    A <-->|WebRTC audio and video| C[WebRTC media relay]
    B --> D[Meeting session]
    D <--> E[Room manager]
    D <--> C
    E -->|room updates| B
```

See [ARCHITECTURE.md](ARCHITECTURE.md) for the complete system design.

## Built With

### Frontend

- React
- TypeScript
- Vite
- Tailwind CSS

### Backend

- Python and `asyncio`
- [aiortc](https://github.com/aiortc/aiortc) for WebRTC
- [aioquic](https://github.com/aiortc/aioquic) for QUIC, HTTP/3, and WebTransport

## Getting Started

### Prerequisites

- Node.js 20.19+ or 22.12+
- Python 3.12
- OpenSSL
- A Chromium-based browser with WebTransport support

The following commands are written for macOS and Linux.

### 1. Clone the repository

```bash
git clone https://github.com/liusvincent/peer-connect.git
cd peer-connect
```

### 2. Install the frontend

```bash
cd frontend
npm ci
cp .env.example .env.local
```

### 3. Install the backend

```bash
cd ../backend
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

### 4. Generate a local TLS certificate

WebTransport requires a TLS certificate. From the `backend` directory, run:

```bash
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 \
  -keyout key.pem -out cert.pem \
  -days 13 -nodes \
  -subj "/CN=localhost"
```

Generate its SHA-256 fingerprint:

```bash
openssl x509 -in cert.pem -outform DER \
  | openssl dgst -sha256 \
  | awk '{print toupper($2)}'
```

Add the fingerprint to `frontend/.env.local`:

```env
VITE_WEBTRANSPORT_URL=https://localhost:4433/wt
VITE_WEBTRANSPORT_CERTIFICATE_HASH=YOUR_64_CHARACTER_SHA256_HASH
```

> [!NOTE]
> The certificate validity period must not exceed 14 days, and the configured fingerprint must match the generated certificate.

### 5. Start the backend

From the `backend` directory with the virtual environment active:

```bash
python main.py
```

The WebTransport server listens on `https://localhost:4433/wt`.

### 6. Start the frontend

In another terminal:

```bash
cd frontend
npm run dev
```

Open the local URL printed by Vite, normally `http://localhost:5173`.

## Testing

### Backend

From the `backend` directory with the virtual environment active:

```bash
# Unit tests
pytest -m "not integration"

# Real WebRTC integration tests
pytest -m integration
```

### Frontend

From the `frontend` directory:

```bash
npm test
npm run lint
npm run build
```

## Documentation

- [System architecture](ARCHITECTURE.md)
- [Frontend architecture and development](frontend/README.md)
- [Backend architecture and development](backend/README.md)

## Deployment

The repository includes a Vercel configuration for the frontend and a Dockerfile with Docker Compose configuration for deploying the backend to a Linux host. A public deployment must provide:

- A valid TLS certificate and matching frontend certificate hash.
- UDP access to the backend's QUIC/WebTransport port.
- Frontend and backend environment configuration.
- A separately deployed TURN server when relay connectivity is required.

## License

Peer Connect is licensed under the MIT License. See [LICENSE](LICENSE) for details.
