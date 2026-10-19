# 🚀 FlashDrop Deployment Guide

FlashDrop supports two primary ways to be hosted online:

| Deployment Method | Best For | Hardware Features (USB Tethering & Mirroring) | Setup Difficulty |
| :--- | :--- | :---: | :---: |
| **Method 1: Cloudflare Tunnel (`./cloudfare.sh`)** | Personal use, accessing your Mac & phone over 5G/LTE from anywhere | ✅ Full Support (runs on your Mac) | ⭐ Easiest (1 command) |
| **Method 2: Cloud PaaS (Render / Railway)** | Multi-user online drop box & Gemini AI document chat | ❌ Disabled (no physical USB in cloud) | ⭐⭐ Moderate |

---

## 🌐 Method 1: Host via Cloudflare Tunnel (Recommended)

This method turns your local FlashDrop instance into a secure, globally accessible HTTPS website without opening ports on your home router.

### Why this is the best method:
- **Zero Cost**: 100% free with unlimited bandwidth.
- **Genuine SSL**: Includes a trusted DigiCert/Cloudflare certificate with no browser warnings.
- **Keeps USB & Screen Mirroring**: Because the server runs directly on your Mac, your connected Android or iPhone can still be mirrored, controlled, and tethered.
- **Bypasses CGNAT & Firewalls**: Works even on restrictive Wi-Fi networks (college, office, mobile hotspot).

### Step-by-Step Setup:
1. Install Cloudflare's tunnel CLI (one-time setup):
   ```bash
   brew install cloudflared
   ```
2. Run the automated FlashDrop tunnel launcher:
   ```bash
   chmod +x cloudfare.sh
   ./cloudfare.sh
   ```
3. Copy the live HTTPS URL printed in your terminal:
   ```text
   +--------------------------------------------------------------------------------------------+
   |  Your quick Tunnel has been created! Visit it at:                                          |
   |  https://your-unique-name.trycloudflare.com                                                |
   +--------------------------------------------------------------------------------------------+
   ```
4. Open the link on any device (even on 5G mobile data) from anywhere in the world!
5. To stop, simply press `Ctrl + C` in your terminal.

---

## ☁️ Method 2: Host on Render (Production Cloud PaaS)

Deploy FlashDrop to [Render](https://render.com) for 24/7 web access.

### 1. Requirements Checklist
- [x] `gunicorn` included in `requirements.txt`
- [x] `Procfile` configured: `web: gunicorn -w 1 -b 0.0.0.0:$PORT app:app`
- [x] Dynamic `PORT` environment handling in `p2p/config.py`
- [x] Single worker (`-w 1`) to prevent internal TCP port `9009` binding collisions

### 2. Prepare & Push Code to GitHub
```bash
git add .
git commit -m "Configure production cloud deployment"
git push origin main
```

### 3. Create Web Service on Render
1. Go to [dashboard.render.com](https://dashboard.render.com) and log in.
2. Click **New +** ➔ **Web Service**.
3. Connect your GitHub repository.
4. Configure the service:
   - **Name**: `flashdrop`
   - **Runtime**: `Python 3`
   - **Build Command**: `pip install -r requirements.txt`
   - **Start Command**: `gunicorn -w 1 -b 0.0.0.0:$PORT app:app`
   - **Plan**: `Free`
5. Expand **Advanced** ➔ **Add Environment Variable**:
   - Key: `GEMINI_API_KEY`
   - Value: `Your Google Gemini API Key`
6. Click **Create Web Service**.

### 4. Enable Persistent Disk (Prevent File Erasure on Restart)
On free cloud tiers, the filesystem is ephemeral and wipes when the service restarts. To make uploads persistent:
1. In your Render Dashboard, go to **Disks** ➔ **Add Disk**.
2. **Name**: `flashdrop-storage`
3. **Mount Path**: `/opt/render/project/src/data`
4. **Size**: `1 GB` (or desired size).
5. Save changes.

---

## 🚂 Method 3: Host on Railway

1. Sign in at [railway.app](https://railway.app) with GitHub.
2. Click **New Project** ➔ **Deploy from GitHub repo**.
3. Select your FlashDrop repository.
4. In **Variables**, add:
   - `GEMINI_API_KEY`: Your Gemini API key
5. Railway automatically detects `Procfile` and assigns a public HTTPS domain.

---

## 🛠️ Common Cloud Deployment Questions

### Q: Why do I need `-w 1` (single worker) in Gunicorn?
FlashDrop initializes a background raw TCP socket receiver on port `9009` ([tcp_server.py](p2p/tcp_server.py)) for high-speed local P2P streaming. If you run multiple Gunicorn workers (`-w 4`), each worker process tries to bind port `9009` simultaneously, resulting in `OSError: Address already in use`. `-w 1` ensures smooth, collision-free operation.

### Q: Why do USB Tethering and Screen Mirroring say "No device connected" on Render/Railway?
Physical features (USB cables, ADB, `scrcpy` 60 FPS screen mirroring, and TetherKit) require a physical cable connected between your computer and your phone. Remote cloud data centers in Oregon or Frankfurt do not have physical cables connected to your personal phone. If you need USB and screen mirroring, use **Method 1 (Cloudflare Tunnel)** on your local machine.
