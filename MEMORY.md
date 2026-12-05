# FlashDrop Memory

## 1. Project Overview
FlashDrop is a local peer-to-peer file sharing, wired USB mobile tethering, and USB device management web application built with Flask and vanilla JavaScript.

## 2. Tech Stack
- **Backend**: Python, Flask (`app.py`), TCP socket server (`p2p/tcp_server.py`, `p2p/transfer_manager.py`), USB management (`p2p/usb_manager.py`, `p2p/ios_usb_worker.py`), RAG engine (`p2p/rag_engine.py`), exporter (`p2p/exporter.py`).
- **Frontend**: Vanilla HTML/CSS/JS (`templates/index.html`, `templates/info_page.html`, `static/app.js`, `static/styles.css`).
- **Domain**: Full-Stack Web Application & Database System.
- **Active Tools**: `unslop`, `Repo-Masters`, `graphify`, `diagram-design`, `cybersecurity`.
- **Forbidden Tools**: Desktop AI agent, vision grounding, and voice repos (`OmniParser`, `ShowUI`, `faster-whisper`, `RealtimeSTT`, `piper`, `smolagents`, `browser-use`, `openviking`, `mem0`, `letta`, `rumps`).

## 3. Architecture
- Flask HTTP app (`app.py`) serves the UI and REST APIs (default `APP_PORT=5000`) alongside `TCPReceiverServer` (`TCP_PORT=9009`) for high-speed peer-to-peer transfers.
- Supports three device transfer channels:
  1. **TCP P2P** (`tcp_peer`): Direct socket transfers between FlashDrop hosts.
  2. **Web / Mobile Browser Peer** (`mac_host` / `web_peer`): Bidirectional browser-to-Mac and browser-to-browser transfers via `/api/network/heartbeat`, `/api/network/detected-clients`, `/api/upload-to-inbox`, `/api/transfer-to-inbox`, `/api/peer/send-to-client`, `/api/peer/request-from-client`, `/api/peer/incoming`, and `/api/peer/ack`.
  3. **USB Cable** (`p2p/usb_manager.py`, `p2p/ios_usb_worker.py`): ADB transfers for Android and `pymobiledevice3` (AFC / HouseArrest) transfers for iPhone.

## 4. Important Decisions
- Remote browsers (iPhone, iPad, Android, remote computers) auto-detect as non-host clients via `/api/local-info` and auto-connect to `mac_host` so iPhone-to-Mac transfers work immediately without manual IP entry.
- Defined `checkDetectedClients()` in `static/app.js` (previously called on an interval without a definition) to drive the live Connected Devices list in Device Connection.

## 5. Completed Features
- Bidirectional Any-to-Any sharing in Device Connection (`Wi-Fi / Hotspot` and `USB Cable` iPhone guidance): Mac <-> iPhone, Android <-> Mac, and browser <-> browser transfers with live incoming file banners and Mac-initiated file requests.
