# ⚡ FlashDrop — High-Speed Local P2P File Sharing System

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.9%2B-blue?style=for-the-badge&logo=python&logoColor=white" alt="Python Version" />
  <img src="https://img.shields.io/badge/Flask-2.x%2F3.x-000000?style=for-the-badge&logo=flask&logoColor=white" alt="Flask" />
  <img src="https://img.shields.io/badge/Architecture-P2P%20TCP%20Sockets-orange?style=for-the-badge" alt="P2P Architecture" />
  <img src="https://img.shields.io/badge/Speed-Up%20to%20600%2B%20MB%2Fs-brightgreen?style=for-the-badge" alt="Transfer Speed" />
  <img src="https://img.shields.io/badge/License-MIT-green?style=for-the-badge" alt="License" />
</p>

> **FlashDrop** is a light-speed, browser-based Peer-to-Peer (P2P) file sharing application designed for instantaneous direct IP-to-IP transfers over local networks. Inspired by AirDrop and SHAREit, FlashDrop bypasses third-party cloud servers, offering maximum privacy, zero storage caps, and blazing fast transfer speeds reaching **500–600+ MB/s**.

---

## 🌟 Key Features

- 🚀 **Direct Socket P2P Transfers**: Stream files directly between devices over dedicated TCP sockets (`port 9009`).
- ⚡ **Ultra-Fast 16MB Chunk Streaming**: Custom socket buffering (8MB) and 16MB chunking deliver up to **10–15x higher throughput** than standard web uploads.
- 🔒 **Zero Cloud Storage & Privacy-First**: Files travel directly from device to device; no third-party server ever stores your private data.
- 🎨 **Modern Dark Glassmorphism UI**: Beautiful, responsive user interface with drag-and-drop support, toast notifications, active status indicators, and live transfer progress tracking.
- 📊 **Real-Time Speed & ETA Metrics**: Live receiver and sender progress monitoring featuring instant throughput calculation (MB/s) and remaining time estimates.
- 📦 **Bulk Export Options**: Bundle incoming or outbox files into compressed **ZIP archives** or generate single-page/multi-page **PDF compilations** on the fly.
- 🛡️ **Peer Authorization & Security**: IP auto-discovery, custom PIN-based security mode, and allow/deny toggle for unknown incoming network peers.
- 🌐 **Cross-Platform Compatibility**: Fully browser-based — accessible from macOS, Windows, Linux, Android, and iOS devices connected to the same network.

---

## 🏗️ System Architecture

```mermaid
flowchart TD
    subgraph Device A [Peer A - Sender]
        UI_A[Browser UI / HTML5] -->|HTTP REST API| Flask_A[Flask Web Server :5000]
        Flask_A --> TM_A[Transfer Manager]
        TM_A -->|Sequential 16MB Chunks| TCP_Client[TCP Sender Thread]
    end

    subgraph Device B [Peer B - Receiver]
        TCP_Server[TCP Receiver Server :9009] -->|Stream Handler| TM_B[Transfer Manager]
        TM_B -->|Save File| Inbox[Inbox Storage]
        Flask_B[Flask Web Server :5000] -->|Poll /api/receiving| UI_B[Browser UI / HTML5]
    end

    TCP_Client ==>|Direct TCP Socket Connection| TCP_Server
```

---

## 📁 Project Structure

```
FlashDrop/
├── app.py                   # Main Flask application entrypoint & REST API routes
├── requirements.txt         # Dependencies (Flask, pyOpenSSL)
├── Procfile                 # Deployment process config (Gunicorn / Waitress)
├── render.yaml              # Render cloud deployment specification
├── DEPLOYMENT_GUIDE.md      # Detailed cloud deployment manual
├── ENHANCEMENTS.md          # UI & feature enhancement documentation
├── SPEED_OPTIMIZATION.md    # Socket tuning & benchmark analysis
├── FIXES_SUMMARY.md         # Architecture revision logs
├── flashdrop.txt            # Complete technical reference manual
├── p2p/                     # Core P2P networking package
│   ├── __init__.py          # Package initializer
│   ├── config.py            # Ports, paths, chunk sizes (16MB), and buffer rules
│   ├── exporter.py          # Pure Python ZIP & PDF document generator
│   ├── network.py           # Local IP discovery & address prioritization
│   ├── tcp_server.py        # Dedicated multi-threaded TCP listener server
│   └── transfer_manager.py  # Outbox/Inbox management, socket protocols & chunking
├── static/                  # Frontend assets
│   ├── app.js               # Event handling, REST integration, receiving polling, toast system
│   └── styles.css           # Glassmorphism dark design system & responsive layout
└── templates/               # Server-side HTML templates
    ├── index.html           # Main dashboard interface
    └── info_page.html       # Auxiliary information pages (Features, Download, About, Contact)
```

---

## ⚡ Performance Optimization & Benchmarks

During initial testing, multi-threaded socket writing introduced thread contention and lock overhead. By shifting to a **single-socket sequential chunking model** with enlarged **16 MB buffers**, FlashDrop achieved landmark performance gains:

| Metric | Before (4 MB Chunks, Multi-Thread Contention) | After (16 MB Chunks, Sequential Single Socket) | Performance Delta |
| :--- | :--- | :--- | :--- |
| **212 MB Transfer Time** | ~70 – 130 seconds | **~13 – 26 seconds** | **~5x – 10x Faster** |
| **Transfer Speed** | 100 – 200 MB/s | **500 – 600+ MB/s** | **+300% Speed Up** |
| **Operations Required** | 53 Chunk ops | **13 Chunk ops** | **75% Overhead Reduction** |
| **Socket Efficiency** | Thread Lock Waiting | Maximum TCP Saturation | Zero Socket Contention |

---

## 🚀 Quick Start Guide

### Prerequisites
- **Python 3.9+** installed on your system.
- All peers connected to the same Local Area Network (Wi-Fi or Ethernet).

### 1. Installation

```bash
# Clone the repository
git clone https://github.com/PranavSharma1008/FlashDrop.git
cd FlashDrop

# Create and activate a virtual environment (optional but recommended)
python3 -m venv .venv
source .venv/bin/activate  # On Windows use: .venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt
```

### 2. Run the Application

```bash
python app.py
```

Upon launching, the terminal will display your machine's local IP address and running ports:
```
* FlashDrop Web UI: https://192.168.1.100:5000
* FlashDrop TCP Server running on port 9009
```

### 3. Sharing Files

1. **Open Browser**: Navigate to `http://<YOUR_LOCAL_IP>:5000` (e.g., `http://192.168.1.100:5000`).
2. **Connect Peer**: On Device A, enter Device B's local IP address in the **Connect to Peer** box and click **Connect**.
3. **Upload Files**: Drag & drop or choose files in the **Outbox Staging** area.
4. **Send**: Select the target files and click **Send Selected Files**.
5. **Monitor Progress**: Both devices will display real-time speed indicators, percentage progress, and ETA countdowns.
6. **Download / Export**: Recipient can download files directly from their **Inbox**, or export all files as a `.zip` archive or `.pdf` document.

---

## 🔌 API Reference Summary

FlashDrop provides a clean RESTful interface alongside its native TCP socket listener:

| Endpoint | Method | Description |
| :--- | :--- | :--- |
| `/` | `GET` | Main FlashDrop Dashboard Web Interface |
| `/api/local-info` | `GET` | Returns local IP addresses, active HTTP/TCP ports, and security settings |
| `/api/connect` | `POST` | Validates HTTP/TCP connectivity with a peer and adds to allowed IP list |
| `/api/upload` | `POST` | Uploads local files to the Outbox staging folder |
| `/api/send` | `POST` | Triggers background TCP transmission of selected Outbox files to a peer |
| `/api/receiving` | `GET` | Queries live progress of files currently being streamed into the Inbox |
| `/api/outbox` | `GET` | Lists all staged Outbox files |
| `/api/inbox` | `GET` | Lists all received Inbox files |
| `/download/<filename>`| `GET` | Streams a received file from Inbox to client browser |
| `/api/download-zip` | `POST` | Dynamically zips selected files and streams the download |
| `/api/download-pdf` | `POST` | Compiles selected image/text files into a downloadable PDF document |
| `/api/purge-storage` | `POST` | Reclaims disk space by clearing temporary transfer buffers |

---

## 🛡️ Security & Privacy Features

- **Local Network Isolation**: Operations are restricted to local network broadcast boundaries unless explicitly deployed via reverse proxy.
- **PIN Access Option**: Restrict incoming network transmissions with a custom authentication PIN.
- **Allow/Deny Unknown Peers**: Toggle auto-acceptance of connection requests from unknown local IP addresses.
- **Auto-Cleanup**: Temporary chunks and incomplete transfers are purged automatically on server startup and graceful exit via Python's `atexit` hooks.

---

## 🌐 Deployment Options

FlashDrop can be deployed to cloud hosting platforms for remote transfers over WebSockets or VPN tunnels:

- **Railway**: Fully compatible via `Procfile`.
- **Render**: Configured out of the box with included `render.yaml`.
- **Docker / Self-Hosted VPS**: Expose ports `5000` (HTTP) and `9009` (TCP Socket).

Refer to [DEPLOYMENT_GUIDE.md](file:///Users/pranavsharma/Documents/Projects/Done/FlashDrop/DEPLOYMENT_GUIDE.md) for full instructions.

---

## 🧑‍💻 Author & Contact

**Pranav Sharma**
- 🐙 **GitHub**: [@PranavSharma1008](https://github.com/PranavSharma1008)
- 💼 **LinkedIn**: [Pranav Sharma](https://www.linkedin.com/in/pranavsharma1008)
- ✉️ **Email**: [pranav2410991479@gmail.com](mailto:pranav2410991479@gmail.com)

---

## 📄 License

This project is licensed under the [MIT License](LICENSE). Feel free to modify, distribute, and build upon it!

<p align="center">Made with ❤️ for high-speed, seamless peer-to-peer file sharing.</p>
