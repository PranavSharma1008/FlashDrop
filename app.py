import atexit
import json
import logging
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import mimetypes
from flask import Flask, jsonify, render_template, request, Response, stream_with_context, send_from_directory, send_file

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

from p2p.config import APP_HOST, APP_PORT, TMP_DIR, TCP_HOST, TCP_PORT, INBOX_DIR, OUTBOX_DIR
from p2p.exporter import create_pdf_document, create_zip_archive
from p2p.network import get_all_local_ips, get_local_ip
from p2p.rag_engine import RAGEngine
from p2p.tcp_server import TCPReceiverServer
from p2p.transfer_manager import TransferManager
from p2p.usb_manager import USBManager

app = Flask(__name__)
# Allow large file uploads (no limit - based on system memory)
app.config['MAX_CONTENT_LENGTH'] = None
transfer_manager = TransferManager()
receiver = TCPReceiverServer(TCP_HOST, TCP_PORT, transfer_manager)
receiver.start()
usb_manager = USBManager()
rag_engine = RAGEngine()


def graceful_shutdown(signum=None, frame=None):
    sig_info = f" (signal {signum})" if signum is not None else ""
    logging.info(f"FlashDrop stopping cleanly{sig_info}...")
    try:
        if usb_manager:
            logging.info("Restoring macOS network proxies and disconnecting USB tethering...")
            usb_manager.disconnect_usb_internet()
            usb_manager.disable_macos_proxies()
    except Exception as e:
        logging.error(f"Error restoring network proxies during shutdown: {e}")
    try:
        cleanup_temp_files()
    except Exception:
        pass
    try:
        if receiver:
            receiver.stop()
    except Exception:
        pass
    os._exit(0)


# Register signal handlers for clean terminal termination
for sig_name in ("SIGHUP", "SIGINT", "SIGTERM", "SIGQUIT"):
    if hasattr(signal, sig_name):
        try:
            signal.signal(getattr(signal, sig_name), graceful_shutdown)
        except (ValueError, OSError):
            pass


def start_terminal_watchdog():
    """Detects when controlling terminal window is closed/cut or parent exits."""
    parent_pid_str = os.environ.get("FLASHDROP_PARENT_PID")
    parent_pid = int(parent_pid_str) if parent_pid_str and parent_pid_str.isdigit() else None
    was_terminal = sys.stdin.isatty() if hasattr(sys.stdin, "isatty") else False

    def _watch():
        while True:
            time.sleep(1.0)
            # 1. If explicit parent launcher script was terminated
            if parent_pid:
                try:
                    os.kill(parent_pid, 0)
                except OSError:
                    logging.info("Parent launcher closed. Shutting down FlashDrop...")
                    graceful_shutdown()

            # 2. If launched from an interactive terminal and terminal was closed (orphaned to PID 1)
            if was_terminal and os.getppid() == 1:
                logging.info("Controlling terminal closed. Shutting down FlashDrop...")
                graceful_shutdown()

    w_thread = threading.Thread(target=_watch, daemon=True, name="TerminalWatchdog")
    w_thread.start()


start_terminal_watchdog()


# Cleanup any leftover temp files on startup
def cleanup_temp_files():
    """Clean up any leftover temp files"""
    try:
        for file_path in TMP_DIR.iterdir():
            if file_path.is_file():
                try:
                    file_path.unlink()
                except OSError:
                    pass
    except Exception:
        pass

cleanup_temp_files()
atexit.register(cleanup_temp_files)
try:
    if usb_manager:
        atexit.register(usb_manager.disable_macos_proxies)
except Exception:
    pass


def start_timely_cleanup_worker():
    def _worker():
        while True:
            time.sleep(30)
            try:
                if transfer_manager.settings.get("auto_delete_inbox", False):
                    transfer_manager.prune_expired_inbox(max_age_seconds=600)
            except Exception:
                pass

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()


start_timely_cleanup_worker()


@app.route("/")
def home():
    return render_template("index.html", local_ip=get_local_ip(), app_port=APP_PORT, tcp_port=TCP_PORT)


@app.route("/favicon.ico")
def favicon():
    return send_from_directory(os.path.join(app.root_path, "static"), "favicon.ico", mimetype="image/vnd.microsoft.icon")


# Track mobile & browser clients visiting FlashDrop on local Wi-Fi / Hotspot / Tunnel
RECENT_MOBILE_CLIENTS: Dict[str, Dict[str, Any]] = {}
WEB_PEER_DELIVERIES: Dict[str, List[Dict[str, Any]]] = {}
WEB_PEER_REQUESTS: Dict[str, List[Dict[str, Any]]] = {}
_WEB_PEER_LOCK = threading.RLock()


def _get_request_client_ip() -> str:
    forwarded = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    return forwarded or (request.remote_addr or "127.0.0.1")


def _detect_client_platform(ua: str) -> tuple[str, str]:
    low = (ua or "").lower()
    if "iphone" in low:
        return "iphone", "iPhone"
    if "ipad" in low:
        return "ipad", "iPad"
    if "android" in low:
        return "android", "Android Phone"
    if "macintosh" in low or "mac os x" in low:
        return "mac", "Mac Browser"
    if "windows" in low:
        return "windows", "Windows PC"
    if "linux" in low:
        return "linux", "Linux PC"
    return "browser", "LAN Device"


def _get_host_name() -> str:
    try:
        name = socket.gethostname().split(".")[0].strip()
        return name or "Mac"
    except Exception:
        return "Mac"


def _is_host_request() -> bool:
    # Requests routed through a reverse proxy/tunnel (X-Forwarded-For) are remote
    if request.headers.get("X-Forwarded-For"):
        return False
    c_ip = request.remote_addr or ""
    all_mac_ips = set(get_all_local_ips() + [get_local_ip(), "127.0.0.1", "::1"])
    return c_ip in all_mac_ips


def _upsert_web_client(
    c_ip: str,
    ua: str,
    client_id: Optional[str] = None,
    custom_label: Optional[str] = None,
    custom_platform: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    if not c_ip or _is_host_request():
        return None
    platform, default_label = _detect_client_platform(ua)
    if custom_platform:
        platform = custom_platform
    label = (custom_label or "").strip() or default_label
    is_android = platform == "android"
    is_ios = platform in ("iphone", "ipad")
    is_mobile = is_android or is_ios or "mobile" in (ua or "").lower()
    key = client_id.strip() if client_id and client_id.strip() else f"ip:{c_ip}"
    entry = {
        "client_id": key,
        "ip": c_ip,
        "platform": platform,
        "label": label,
        "is_android": is_android,
        "is_ios": is_ios,
        "is_mobile": is_mobile,
        "last_seen": time.time(),
    }
    with _WEB_PEER_LOCK:
        # Replace IP-only placeholder once the browser checks in with a real client_id
        if client_id and client_id.strip():
            RECENT_MOBILE_CLIENTS.pop(f"ip:{c_ip}", None)
        RECENT_MOBILE_CLIENTS[key] = entry
    return entry


def _list_active_web_clients(exclude_client_id: Optional[str] = None) -> List[Dict[str, Any]]:
    mac_ip = get_local_ip()
    all_mac_ips = set(get_all_local_ips() + [mac_ip, "127.0.0.1", "::1"])
    now = time.time()
    valid: List[Dict[str, Any]] = []
    stale_keys: List[str] = []
    with _WEB_PEER_LOCK:
        for key, data in list(RECENT_MOBILE_CLIENTS.items()):
            if now - data.get("last_seen", 0) >= 600:
                stale_keys.append(key)
                continue
            if data.get("ip") in all_mac_ips and not data.get("client_id", "").startswith("web_"):
                continue
            if exclude_client_id and data.get("client_id") == exclude_client_id:
                continue
            valid.append(dict(data))
        for k in stale_keys:
            RECENT_MOBILE_CLIENTS.pop(k, None)
    valid.sort(key=lambda c: c.get("last_seen", 0), reverse=True)
    return valid


@app.before_request
def _track_mobile_client():
    try:
        c_ip = _get_request_client_ip()
        ua = request.headers.get("User-Agent", "")
        if "FlashDrop-P2P" in ua:
            return
        cid = request.headers.get("X-FlashDrop-Client-Id")
        _upsert_web_client(c_ip, ua, client_id=cid)
    except Exception:
        pass


@app.get("/api/local-info")
def local_info():
    ip = get_local_ip()
    is_offline = (ip == "127.0.0.1")
    ua = request.headers.get("User-Agent", "")
    client_platform, client_label = _detect_client_platform(ua)
    is_host = _is_host_request()
    return jsonify(
        {
            "ip": ip,
            "all_ips": get_all_local_ips(),
            "is_offline": is_offline,
            "mode_label": "Wired USB / Localhost Mode" if is_offline else f"Wi-Fi LAN ({ip})",
            "app_port": APP_PORT,
            "tcp_port": TCP_PORT,
            "host_name": _get_host_name(),
            "is_host_device": is_host,
            "client_ip": _get_request_client_ip(),
            "client_platform": "mac" if is_host else client_platform,
            "client_label": f"{_get_host_name()} (Mac Host)" if is_host else client_label,
            "settings": transfer_manager.get_settings(),
        }
    )


@app.post("/api/network/heartbeat")
def network_heartbeat():
    """Registers an active browser device and returns any pending incoming web transfers/requests."""
    data = request.get_json(silent=True) or {}
    c_ip = _get_request_client_ip()
    ua = request.headers.get("User-Agent", "")
    client_id = str(data.get("client_id") or request.headers.get("X-FlashDrop-Client-Id") or "").strip()
    custom_label = str(data.get("label") or "").strip() or None
    custom_platform = str(data.get("platform") or "").strip() or None

    if not _is_host_request():
        _upsert_web_client(c_ip, ua, client_id=client_id or None, custom_label=custom_label, custom_platform=custom_platform)

    deliveries, requests_list = _collect_incoming_for_client(client_id, c_ip)
    return jsonify({
        "ok": True,
        "client_ip": c_ip,
        "is_host_device": _is_host_request(),
        "incoming": deliveries,
        "file_requests": requests_list,
    })


@app.get("/api/network/detected-clients")
def get_detected_clients():
    """Returns connected browser/mobile devices on local Wi-Fi / Hotspot."""
    mac_ip = get_local_ip()
    caller_cid = str(request.args.get("client_id") or request.headers.get("X-FlashDrop-Client-Id") or "").strip() or None
    valid_clients = _list_active_web_clients(exclude_client_id=caller_cid)

    return jsonify({
        "ok": True,
        "mac_ip": mac_ip,
        "host_name": _get_host_name(),
        "is_host_device": _is_host_request(),
        "clients": valid_clients,
    })


def _collect_incoming_for_client(client_id: str, client_ip: str) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    keys = []
    if client_id:
        keys.append(client_id)
    if client_ip:
        keys.append(f"ip:{client_ip}")
        keys.append(client_ip)
    deliveries: List[Dict[str, Any]] = []
    seen_deliv = set()
    reqs: List[Dict[str, Any]] = []
    seen_req = set()
    now = time.time()
    with _WEB_PEER_LOCK:
        for k in keys:
            for item in WEB_PEER_DELIVERIES.get(k, []):
                if now - item.get("created_at", now) < 3600 and item["delivery_id"] not in seen_deliv:
                    seen_deliv.add(item["delivery_id"])
                    deliveries.append(dict(item))
            for r in WEB_PEER_REQUESTS.get(k, []):
                if now - r.get("created_at", now) < 600 and r["request_id"] not in seen_req:
                    seen_req.add(r["request_id"])
                    reqs.append(dict(r))
    return deliveries, reqs


@app.post("/api/peer/send-to-client")
def send_to_web_client():
    """Queues selected Outbox files for live delivery to a connected browser/iPhone/Android peer."""
    data = request.get_json(force=True) or {}
    target_client_id = str(data.get("target_client_id") or "").strip()
    target_ip = str(data.get("target_ip") or "").strip()
    sender_label = str(data.get("sender_label") or "").strip()
    file_ids = data.get("file_ids", [])

    if not file_ids:
        return jsonify({"ok": False, "error": "Select at least one file to send."}), 400
    if not target_client_id and not target_ip:
        return jsonify({"ok": False, "error": "Target connected device is required."}), 400

    outbox_map = {f["file_id"]: f for f in transfer_manager.list_outbox()}
    selected = []
    total_bytes = 0
    for fid in file_ids:
        fmeta = outbox_map.get(fid)
        if fmeta and Path(fmeta["stored_path"]).is_file():
            sz = int(fmeta.get("size") or 0)
            total_bytes += sz
            selected.append({
                "file_id": fmeta["file_id"],
                "name": fmeta["name"],
                "size": sz,
                "download_url": f"/download-outbox/{fmeta['file_id']}",
            })

    if not selected:
        return jsonify({"ok": False, "error": "Selected files are no longer available in Outbox."}), 404

    if not sender_label:
        if _is_host_request():
            sender_label = f"{_get_host_name()} (Mac Host)"
        else:
            _, lbl = _detect_client_platform(request.headers.get("User-Agent", ""))
            sender_label = f"{lbl} ({_get_request_client_ip()})"

    delivery = {
        "delivery_id": f"dlv_{uuid.uuid4().hex[:10]}",
        "sender_label": sender_label,
        "sender_ip": _get_request_client_ip(),
        "created_at": time.time(),
        "files": selected,
        "total_bytes": total_bytes,
    }

    target_keys = set()
    if target_client_id:
        target_keys.add(target_client_id)
    if target_ip:
        target_keys.add(target_ip)
        target_keys.add(f"ip:{target_ip}")

    with _WEB_PEER_LOCK:
        for k in target_keys:
            WEB_PEER_DELIVERIES.setdefault(k, []).append(delivery)

    return jsonify({
        "ok": True,
        "delivery": delivery,
        "transferred_count": len(selected),
        "total_bytes": total_bytes,
    })


@app.post("/api/peer/request-from-client")
def request_from_web_client():
    """Sends a live file-request prompt to a connected iPhone/Android/browser peer."""
    data = request.get_json(force=True) or {}
    target_client_id = str(data.get("target_client_id") or "").strip()
    target_ip = str(data.get("target_ip") or "").strip()
    if not target_client_id and not target_ip:
        return jsonify({"ok": False, "error": "Target device is required."}), 400

    requester_label = f"{_get_host_name()} (Mac Host)" if _is_host_request() else _detect_client_platform(request.headers.get("User-Agent", ""))[1]
    req_obj = {
        "request_id": f"req_{uuid.uuid4().hex[:10]}",
        "requester_label": requester_label,
        "requester_ip": _get_request_client_ip(),
        "created_at": time.time(),
    }
    target_keys = set()
    if target_client_id:
        target_keys.add(target_client_id)
    if target_ip:
        target_keys.add(target_ip)
        target_keys.add(f"ip:{target_ip}")

    with _WEB_PEER_LOCK:
        for k in target_keys:
            WEB_PEER_REQUESTS.setdefault(k, []).append(req_obj)

    return jsonify({"ok": True, "request": req_obj})


@app.get("/api/peer/incoming")
def get_peer_incoming():
    client_id = str(request.args.get("client_id") or request.headers.get("X-FlashDrop-Client-Id") or "").strip()
    c_ip = _get_request_client_ip()
    deliveries, reqs = _collect_incoming_for_client(client_id, c_ip)
    return jsonify({"ok": True, "incoming": deliveries, "file_requests": reqs})


@app.post("/api/peer/ack")
def ack_peer_incoming():
    data = request.get_json(silent=True) or {}
    client_id = str(data.get("client_id") or request.headers.get("X-FlashDrop-Client-Id") or "").strip()
    delivery_id = str(data.get("delivery_id") or "").strip()
    request_id = str(data.get("request_id") or "").strip()
    c_ip = _get_request_client_ip()
    keys = [k for k in (client_id, c_ip, f"ip:{c_ip}") if k]

    with _WEB_PEER_LOCK:
        for k in keys:
            if delivery_id and k in WEB_PEER_DELIVERIES:
                WEB_PEER_DELIVERIES[k] = [d for d in WEB_PEER_DELIVERIES[k] if d.get("delivery_id") != delivery_id]
            if request_id and k in WEB_PEER_REQUESTS:
                WEB_PEER_REQUESTS[k] = [r for r in WEB_PEER_REQUESTS[k] if r.get("request_id") != request_id]
    return jsonify({"ok": True})


@app.post("/api/settings")
def update_settings():
    data = request.get_json(force=True)
    pin = str(data.get("pin", "")).strip()
    auto_delete_outbox = bool(data.get("auto_delete_outbox", False))
    allow_unknown = bool(data.get("allow_unknown", True))
    settings = transfer_manager.update_settings(pin, auto_delete_outbox, allow_unknown)
    return jsonify({"ok": True, "settings": settings})


@app.post("/api/connect")
def connect_peer():
    try:
        data = request.get_json(force=True) or {}
    except Exception:
        data = {}

    raw_ip = str(data.get("peer_ip") or data.get("ip") or "").strip()
    requested_type = str(data.get("peer_type") or "").strip()
    requested_cid = str(data.get("client_id") or "").strip()
    app_port = int(data.get("app_port") or APP_PORT)
    tcp_port = int(data.get("tcp_port") or TCP_PORT)

    if requested_type == "mac_host" and not raw_ip:
        raw_ip = get_local_ip()

    if not raw_ip:
        return jsonify({"ok": False, "error": "Peer IP address is required."}), 400

    # Clean IP address if user pasted full http://192.168.1.8:5000 URL
    clean_ip = raw_ip
    if "://" in clean_ip:
        clean_ip = clean_ip.split("://")[1]
    clean_ip = clean_ip.split("/")[0]

    # Extract custom port if user passed 192.168.1.8:5001
    if ":" in clean_ip:
        parts = clean_ip.split(":")
        clean_ip = parts[0]
        try:
            app_port = int(parts[1])
        except ValueError:
            pass

    if not clean_ip:
        return jsonify({"ok": False, "error": "Invalid Peer IP address format."}), 400

    my_ip = get_local_ip()
    all_mac_ips = set(get_all_local_ips() + [my_ip, "127.0.0.1", "localhost"])

    # Direct connection to Host Mac (used by iPhone/Android/remote browsers sending to Mac Inbox)
    if requested_type == "mac_host" or clean_ip in all_mac_ips:
        host_label = f"{_get_host_name()} (Mac Host)"
        return jsonify({
            "ok": True,
            "peer_ip": my_ip,
            "peer_type": "mac_host",
            "peer_label": host_label,
            "peer": {"ip": my_ip, "app_port": APP_PORT, "tcp_port": TCP_PORT},
            "peer_info": {"ip": my_ip, "app_port": APP_PORT, "tcp_port": TCP_PORT},
            "tcp_connected": False,
        })

    # Check if IP corresponds to an open Web/Mobile browser client (e.g. iPhone Safari)
    matched_web_client = None
    for c in _list_active_web_clients():
        if (requested_cid and c.get("client_id") == requested_cid) or c.get("ip") == clean_ip:
            matched_web_client = c
            break

    # Test HTTP connectivity to peer (for another Mac/PC running FlashDrop)
    http_reachable = False
    peer_info = {}
    if requested_type != "web_peer":
        url = f"http://{clean_ip}:{app_port}/api/local-info"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "FlashDrop-P2P"})
            with urllib.request.urlopen(req, timeout=2.5) as response:  # noqa: S310
                body = response.read().decode("utf-8")
                peer_info = json.loads(body)
                http_reachable = True
                if "tcp_port" in peer_info:
                    tcp_port = int(peer_info["tcp_port"])
                if "app_port" in peer_info:
                    app_port = int(peer_info["app_port"])
        except Exception:
            peer_info = {"ip": clean_ip, "app_port": app_port, "tcp_port": tcp_port}

    # Best-effort reciprocal connection so remote peer registers this peer as allowed
    if http_reachable:
        try:
            notify_url = f"http://{clean_ip}:{app_port}/api/reciprocal-connect"
            payload = json.dumps({"peer_ip": my_ip, "app_port": APP_PORT, "tcp_port": TCP_PORT}).encode("utf-8")
            notify_req = urllib.request.Request(notify_url, data=payload, headers={"Content-Type": "application/json", "User-Agent": "FlashDrop-P2P"})
            urllib.request.urlopen(notify_req, timeout=2.0)  # noqa: S310
        except Exception:
            pass

    # Test TCP socket connectivity
    tcp_connected = False
    if requested_type != "web_peer":
        try:
            test_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            test_sock.settimeout(2.0)
            test_sock.connect((clean_ip, tcp_port))
            test_sock.close()
            tcp_connected = True
        except Exception:
            pass

    if tcp_connected or http_reachable:
        transfer_manager.add_allowed_ip(clean_ip)
        return jsonify({
            "ok": True,
            "peer_ip": clean_ip,
            "peer_type": "tcp_peer",
            "peer_label": peer_info.get("host_name") or clean_ip,
            "peer": {"ip": clean_ip, "app_port": app_port, "tcp_port": tcp_port},
            "peer_info": peer_info,
            "tcp_connected": tcp_connected,
        })

    if matched_web_client:
        return jsonify({
            "ok": True,
            "peer_ip": clean_ip,
            "peer_type": "web_peer",
            "client_id": matched_web_client.get("client_id"),
            "peer_label": f"{matched_web_client.get('label', 'Device')} ({clean_ip})",
            "peer": {"ip": clean_ip, "app_port": app_port, "tcp_port": tcp_port},
            "peer_info": matched_web_client,
            "tcp_connected": False,
        })

    return jsonify({
        "ok": False,
        "error": f"Could not reach FlashDrop at {clean_ip}. On iPhone/Android/browser, open http://{my_ip}:{APP_PORT} or scan the QR Code to connect automatically.",
    }), 400


@app.post("/api/reciprocal-connect")
def reciprocal_connect():
    try:
        data = request.get_json(force=True) or {}
        raw_ip = str(data.get("peer_ip") or "").strip()
        if raw_ip:
            transfer_manager.add_allowed_ip(raw_ip)
        return jsonify({"ok": True})
    except Exception:
        return jsonify({"ok": True})


@app.post("/api/upload")
def upload_files():
    try:
        files = request.files.getlist("files")
    except OSError as e:
        if getattr(e, "errno", None) == 28:
            return jsonify({"ok": False, "error": "Insufficient disk space. Please free up storage on this Mac and try again."}), 507
        raise

    if not files:
        return jsonify({"ok": False, "error": "No files provided."}), 400

    saved = []
    for idx, item in enumerate(files, start=1):
        filename = item.filename
        if not filename or not filename.strip():
            filename = f"photo_{idx}.jpg"
        try:
            with tempfile.NamedTemporaryFile(delete=False) as tmp:
                item.save(tmp.name)
                info = transfer_manager.register_upload(Path(tmp.name), filename)
                saved.append(info)
        except OSError as e:
            if getattr(e, "errno", None) == 28:
                return jsonify({"ok": False, "error": "Insufficient disk space. Please free up storage on this Mac and try again."}), 507
            raise

    return jsonify({"ok": True, "files": saved, "outbox": transfer_manager.list_outbox()})


@app.post("/api/upload-to-inbox")
def upload_to_inbox():
    """Allows iPhone, Android, or any peer browser to send files directly to Mac's Inbox."""
    try:
        files = request.files.getlist("files")
    except OSError as e:
        if getattr(e, "errno", None) == 28:
            return jsonify({"ok": False, "error": "Insufficient disk space on Mac."}), 507
        raise

    if not files:
        return jsonify({"ok": False, "error": "No files provided."}), 400

    saved = []
    total_bytes = 0
    client_ip = _get_request_client_ip()
    _, dev_label = _detect_client_platform(request.headers.get("User-Agent", ""))
    source_label = f"{dev_label} ({client_ip})"

    for idx, item in enumerate(files, start=1):
        filename = item.filename
        if not filename or not filename.strip():
            filename = f"mobile_upload_{idx}.jpg"
        safe_name = os.path.basename(filename) or f"mobile_upload_{idx}.jpg"
        dest_path = INBOX_DIR / safe_name
        counter = 1
        stem = Path(safe_name).stem
        ext = Path(safe_name).suffix
        while dest_path.exists():
            dest_path = INBOX_DIR / f"{stem}_{counter}{ext}"
            counter += 1

        if dest_path.resolve().parent != INBOX_DIR.resolve():
            return jsonify({"ok": False, "error": "Invalid filename."}), 400

        item.save(str(dest_path))
        fsize = dest_path.stat().st_size
        total_bytes += fsize
        info = transfer_manager.register_imported_file(
            filename=dest_path.name,
            stored_path=dest_path,
            size=fsize,
            source_device=source_label,
        )
        saved.append(info)

    return jsonify({
        "ok": True,
        "files": saved,
        "transferred_count": len(saved),
        "total_bytes": total_bytes,
        "inbox": transfer_manager.list_inbox(),
    })


@app.post("/api/transfer-to-inbox")
def transfer_outbox_to_inbox():
    """Moves/copies selected Outbox files directly into Mac Inbox (Received Files)."""
    data = request.get_json(force=True) or {}
    file_ids = data.get("file_ids", [])
    if not file_ids:
        return jsonify({"ok": False, "error": "No files selected."}), 400

    outbox_files = {f["file_id"]: f for f in transfer_manager.list_outbox()}
    transferred = []
    total_bytes = 0
    client_ip = _get_request_client_ip()
    _, dev_label = _detect_client_platform(request.headers.get("User-Agent", ""))
    client_name = f"{dev_label} ({client_ip})"

    for fid in file_ids:
        if fid in outbox_files:
            fmeta = outbox_files[fid]
            src = Path(fmeta["stored_path"])
            if src.is_file():
                safe_name = os.path.basename(fmeta["name"]) or "shared_file"
                dest = INBOX_DIR / safe_name
                counter = 1
                stem = Path(safe_name).stem
                ext = Path(safe_name).suffix
                while dest.exists():
                    dest = INBOX_DIR / f"{stem}_{counter}{ext}"
                    counter += 1
                shutil.copy2(src, dest)
                fsize = dest.stat().st_size
                total_bytes += fsize
                info = transfer_manager.register_imported_file(
                    filename=dest.name,
                    stored_path=dest,
                    size=fsize,
                    source_device=client_name,
                )
                transferred.append(info)

    if not transferred:
        return jsonify({"ok": False, "error": "Selected files are no longer available."}), 404

    return jsonify({
        "ok": True,
        "transferred": transferred,
        "transferred_count": len(transferred),
        "total_bytes": total_bytes,
        "inbox": transfer_manager.list_inbox(),
    })


@app.post("/api/generate-test-file")
def generate_test_file():
    """Generates a dummy 10GB (or custom size) test file directly into Outbox or Inbox for benchmarking."""
    data = request.get_json(silent=True) or {}
    try:
        size_gb = float(data.get("size_gb", 10))
    except (ValueError, TypeError):
        size_gb = 10.0
    target = data.get("target", "inbox")

    filename = f"{int(size_gb)}GB_speed_test.bin"
    file_bytes = int(size_gb * 1024 * 1024 * 1024)

    if target == "outbox":
        file_id = str(uuid.uuid4())
        dest_path = TMP_DIR / f"{file_id}_{filename}"
        with dest_path.open("wb") as f:
            f.truncate(file_bytes)
        file_info = {
            "file_id": file_id,
            "name": filename,
            "stored_path": str(dest_path),
            "size": dest_path.stat().st_size,
            "created_at": time.time(),
            "status": "ready",
        }
        with transfer_manager._lock:
            transfer_manager.uploaded_files[file_id] = file_info
        return jsonify({
            "ok": True,
            "file": file_info,
            "outbox": transfer_manager.list_outbox(),
            "message": f"Generated {size_gb}GB test file in Outbox!",
        })
    else:
        dest_path = INBOX_DIR / filename
        with dest_path.open("wb") as f:
            f.truncate(file_bytes)
        info = transfer_manager.register_imported_file(
            filename=dest_path.name,
            stored_path=dest_path,
            size=dest_path.stat().st_size,
            source_device="Benchmark Generator",
        )
        return jsonify({
            "ok": True,
            "file": info,
            "inbox": transfer_manager.list_inbox(),
            "message": f"Generated {size_gb}GB test file in Inbox!",
        })




@app.get("/api/outbox")
def outbox():
    return jsonify({"files": transfer_manager.list_outbox()})


@app.get("/api/inbox")
def inbox():
    return jsonify({"files": transfer_manager.list_inbox()})


@app.get("/features")
def features_page():
    return render_template("info_page.html", page_title="Features", page_id="features")


@app.get("/get-app")
def get_app_page():
    return render_template("info_page.html", page_title="Download", page_id="get-app")


@app.get("/about")
def about_page():
    return render_template("info_page.html", page_title="About", page_id="about")


@app.get("/contact")
def contact_page():
    return render_template(
        "info_page.html",
        page_title="Contact",
        page_id="contact",
        contact_email="shpranav1008@gmail.com",
    )


def stream_file_fast(file_path: Path, download_name: str, mime_type: str = "application/octet-stream"):
    file_size = file_path.stat().st_size
    range_header = request.headers.get("Range", None)

    if range_header:
        byte_start = 0
        byte_end = file_size - 1
        m = re.search(r"bytes=(\d+)-(\d*)", range_header)
        if m:
            byte_start = int(m.group(1))
            if m.group(2):
                byte_end = int(m.group(2))
        length = byte_end - byte_start + 1

        def generate_range():
            with file_path.open("rb") as f:
                f.seek(byte_start)
                remaining = length
                while remaining > 0:
                    chunk = f.read(min(remaining, 1048576))  # 1MB high-speed buffer
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    yield chunk

        return Response(
            generate_range(),
            status=206,
            mimetype=mime_type,
            headers={
                "Content-Range": f"bytes {byte_start}-{byte_end}/{file_size}",
                "Accept-Ranges": "bytes",
                "Content-Length": str(length),
                "Content-Disposition": f'attachment; filename="{download_name}"',
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    def generate_full():
        with file_path.open("rb") as f:
            while True:
                chunk = f.read(1048576)  # 1MB high-speed buffer
                if not chunk:
                    break
                yield chunk

    return Response(
        generate_full(),
        status=200,
        mimetype=mime_type,
        headers={
            "Content-Disposition": f'attachment; filename="{download_name}"',
            "Content-Length": str(file_size),
            "Accept-Ranges": "bytes",
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/download/<path:filename>")
def download_file(filename: str):
    safe_name = os.path.basename(filename)
    incoming = (
        transfer_manager.get_incoming_file(filename)
        or transfer_manager.get_incoming_file(safe_name)
        or _find_file_info(filename, safe_name)
    )
    if not incoming:
        return jsonify({"error": "File not found"}), 404

    file_path = Path(incoming["stored_path"])
    if not file_path.exists() or not file_path.is_file():
        return jsonify({"error": "File not found"}), 404

    download_name = incoming.get("name", safe_name)
    mime_type, _ = mimetypes.guess_type(download_name)
    if not mime_type:
        mime_type = "application/octet-stream"

    return stream_file_fast(file_path, download_name, mime_type)


@app.get("/download-outbox/<file_id>")
def download_outbox_file(file_id: str):
    outbox_file = transfer_manager.get_outbox_file(file_id)
    if not outbox_file:
        return jsonify({"error": "File not found"}), 404

    file_path = Path(outbox_file["stored_path"])
    if not file_path.exists() or not file_path.is_file():
        return jsonify({"error": "File not found"}), 404

    safe_name = outbox_file["name"]
    mime_type, _ = mimetypes.guess_type(safe_name)
    if not mime_type:
        mime_type = "application/octet-stream"

    return stream_file_fast(file_path, safe_name, mime_type)



@app.post("/api/download-zip")
def download_zip():
    data = request.get_json(force=True) or {}
    folder = data.get("folder", "inbox")
    file_ids = data.get("file_ids", [])
    filenames = data.get("filenames", [])

    files_info = []
    if folder == "outbox":
        outbox_map = {f["file_id"]: f for f in transfer_manager.list_outbox()}
        for fid in file_ids:
            if fid in outbox_map:
                fmeta = outbox_map[fid]
                files_info.append((fmeta["name"], Path(fmeta["stored_path"])))
    else:
        for fname in filenames:
            incoming = transfer_manager.get_incoming_file(fname)
            if incoming:
                files_info.append((incoming["name"], Path(incoming["stored_path"])))

    if not files_info:
        return jsonify({"error": "No valid files selected for ZIP download."}), 400

    zip_bytes = create_zip_archive(files_info)
    return Response(
        zip_bytes,
        content_type="application/zip",
        headers={
            "Content-Disposition": "attachment; filename=flashdrop_files.zip",
            "Content-Length": str(len(zip_bytes)),
            "Cache-Control": "no-cache, no-store, must-revalidate",
        },
    )


@app.post("/api/download-pdf")
def download_pdf():
    data = request.get_json(force=True) or {}
    folder = data.get("folder", "inbox")
    file_ids = data.get("file_ids", [])
    filenames = data.get("filenames", [])

    files_info = []
    if folder == "outbox":
        outbox_map = {f["file_id"]: f for f in transfer_manager.list_outbox()}
        for fid in file_ids:
            if fid in outbox_map:
                fmeta = outbox_map[fid]
                files_info.append((fmeta["name"], Path(fmeta["stored_path"])))
    else:
        for fname in filenames:
            incoming = transfer_manager.get_incoming_file(fname)
            if incoming:
                files_info.append((incoming["name"], Path(incoming["stored_path"])))

    if not files_info:
        return jsonify({"error": "No valid files selected for PDF export."}), 400

    pdf_bytes = create_pdf_document(files_info)
    return Response(
        pdf_bytes,
        content_type="application/pdf",
        headers={
            "Content-Disposition": "attachment; filename=flashdrop_document.pdf",
            "Content-Length": str(len(pdf_bytes)),
            "Cache-Control": "no-cache, no-store, must-revalidate",
        },
    )


@app.post("/api/send")
def send_files():
    data = request.get_json(force=True)
    peer_ip = str(data.get("peer_ip", "")).strip()
    file_ids = data.get("file_ids", [])
    tcp_port = int(data.get("tcp_port", TCP_PORT))

    if not file_ids and "files" in data and isinstance(data["files"], list):
        file_ids = [
            f.get("file_id") for f in data["files"]
            if isinstance(f, dict) and f.get("file_id")
        ]

    if not peer_ip:
        return jsonify({"ok": False, "error": "Peer IP is required."}), 400
    if not file_ids:
        return jsonify({"ok": False, "error": "Select at least one file."}), 400

    file_map = {f["file_id"]: f for f in transfer_manager.list_outbox()}
    files = [file_map[fid] for fid in file_ids if fid in file_map]
    if not files:
        return jsonify({"ok": False, "error": "Selected files are not available."}), 400

    transfer_id = transfer_manager.create_transfer(peer_ip, files)
    thread = threading.Thread(
        target=transfer_manager.send_files_to_peer,
        args=(transfer_id, peer_ip, tcp_port, files),
        daemon=True,
    )
    thread.start()
    return jsonify({"ok": True, "transfer_id": transfer_id})


@app.get("/api/transfers")
def transfers():
    return jsonify({"transfers": transfer_manager.list_transfers()})


@app.get("/api/transfers/<transfer_id>")
def transfer_status(transfer_id: str):
    transfer = transfer_manager.get_transfer(transfer_id)
    if not transfer:
        return jsonify({"ok": False, "error": "Transfer not found."}), 404
    return jsonify({"ok": True, "transfer": transfer})


@app.post("/api/transfers/<transfer_id>/cancel")
def cancel_transfer(transfer_id: str):
    canceled = transfer_manager.cancel_transfer(transfer_id)
    if not canceled:
        return jsonify({"ok": False, "error": "Transfer not found."}), 404
    return jsonify({"ok": True, "transfer_id": transfer_id, "status": "cancelled"})


@app.get("/api/receiving")
def receiving_progress():
    """Get progress of files being received from peers"""
    progress = transfer_manager.get_receiving_progress()
    return jsonify({"ok": True, "progress": progress})


@app.delete("/api/outbox/all")
def clear_all_outbox():
    count = transfer_manager.clear_all_outbox()
    rag_engine.clear_all_index()
    return jsonify({"ok": True, "count": count})


@app.post("/api/purge-storage")
def purge_storage():
    reclaimed = transfer_manager.purge_temp_storage()
    return jsonify({"ok": True, "reclaimed_bytes": reclaimed})


@app.delete("/api/outbox/<file_id>")
def remove_outbox_file(file_id: str):
    if file_id == "all":
        count = transfer_manager.clear_all_outbox()
        rag_engine.clear_all_index()
        return jsonify({"ok": True, "count": count})
    success = transfer_manager.remove_outbox_file(file_id)
    if not success:
        return jsonify({"ok": False, "error": "File not found."}), 404
    rag_engine.delete_file_index(file_id)
    return jsonify({"ok": True})


@app.delete("/api/inbox/all")
def clear_all_inbox():
    count = transfer_manager.clear_all_inbox()
    rag_engine.clear_all_index()
    return jsonify({"ok": True, "count": count})


@app.post("/api/inbox/cleanup")
def cleanup_inbox():
    try:
        data = request.get_json(silent=True) or {}
    except Exception:
        data = {}
    max_age = int(data.get("max_age_seconds", 600))
    count = transfer_manager.prune_expired_inbox(max_age_seconds=max_age)
    return jsonify({"ok": True, "removed": count})


@app.delete("/api/inbox/<path:filename>")
def remove_inbox_file(filename: str):
    if filename == "all":
        count = transfer_manager.clear_all_inbox()
        rag_engine.clear_all_index()
        return jsonify({"ok": True, "count": count})
    success = transfer_manager.remove_inbox_file(filename)
    if not success:
        return jsonify({"ok": False, "error": "File not found."}), 404
    rag_engine.delete_file_index(filename)
    rag_engine.delete_file_index(os.path.basename(filename))
    return jsonify({"ok": True})


# =============================================================================
# USB DEVICE & TRANSFER API ROUTES (ANDROID & IPHONE)
# =============================================================================

@app.get("/api/usb/status")
@app.get("/api/usb/devices")
def usb_devices_status():
    """Returns detected USB Android and iPhone devices, plus connection states."""
    data = usb_manager.scan_all_devices()
    return jsonify(data)


@app.post("/api/usb/android/send")
def usb_android_send():
    """Transfers selected Outbox files directly to a selected Android device via USB."""
    data = request.get_json(force=True) or {}
    serial = str(data.get("serial", "")).strip()
    file_ids = data.get("file_ids", [])
    target_dir = str(data.get("target_dir", "/sdcard/Download")).strip()

    if not serial:
        return jsonify({"ok": False, "error": "No Android device selected."}), 400

    if not file_ids:
        return jsonify({"ok": False, "error": "No files selected to send."}), 400

    outbox_files = {f["file_id"]: f for f in transfer_manager.list_outbox()}
    file_items = []
    for fid in file_ids:
        if fid in outbox_files:
            file_items.append({
                "path": Path(outbox_files[fid]["stored_path"]),
                "name": outbox_files[fid]["name"],
            })

    if not file_items:
        return jsonify({"ok": False, "error": "Selected files are no longer available in Outbox."}), 404

    transfer_id = usb_manager.start_android_transfer(serial, file_items, target_dir)
    return jsonify({"ok": True, "transfer_id": transfer_id})


def _resolve_outbox_items(file_ids: list) -> list[dict]:
    """Resolves selected Outbox file IDs to local file metadata dictionaries."""
    outbox_files = {f["file_id"]: f for f in transfer_manager.list_outbox()}
    items = []
    for fid in file_ids:
        if fid in outbox_files:
            items.append({
                "path": Path(outbox_files[fid]["stored_path"]),
                "name": outbox_files[fid]["name"],
            })
    return items


def _get_usb_transfer_status_response(transfer_id: str):
    """Returns USB transfer progress and registers newly pulled files into Mac Inbox."""
    res = usb_manager.get_android_transfer_progress(transfer_id)
    if res.get("ok"):
        t = res.get("transfer", {})
        if t.get("type") == "pull":
            platform_label = "iPhone USB" if t.get("platform") == "ios" else "Android USB"
            for item in t.get("transferred", []):
                if not item.get("_registered"):
                    try:
                        p = Path(item["stored_path"])
                        transfer_manager.register_imported_file(
                            filename=item["name"],
                            stored_path=p,
                            size=item["size"],
                            source_device=f"{platform_label} ({t.get('serial', '')})",
                        )
                        item["_registered"] = True
                    except Exception:
                        pass
    return res


@app.get("/api/usb/android/transfer-status")
@app.get("/api/usb/ios/transfer-status")
def usb_android_transfer_status():
    transfer_id = str(request.args.get("id", "")).strip()
    if not transfer_id:
        return jsonify({"ok": False, "error": "Transfer ID is required."}), 400
    return jsonify(_get_usb_transfer_status_response(transfer_id))


@app.post("/api/usb/android/cancel")
@app.post("/api/usb/ios/cancel")
def usb_android_cancel():
    data = request.get_json(force=True) or {}
    transfer_id = str(data.get("transfer_id", "")).strip()
    if not transfer_id:
        return jsonify({"ok": False, "error": "Transfer ID is required."}), 400
    canceled = usb_manager.cancel_android_transfer(transfer_id)
    return jsonify({"ok": canceled})


@app.get("/api/usb/android/files")
def usb_android_list_files():
    """Lists files from an Android folder (e.g. /sdcard/Download) via USB."""
    serial = str(request.args.get("serial", "")).strip()
    path = str(request.args.get("path", "/sdcard/Download")).strip()

    if not serial:
        return jsonify({"ok": False, "error": "Device serial is required."}), 400

    res = usb_manager.list_android_directory(serial, path)
    return jsonify(res)


@app.post("/api/usb/android/pull")
def usb_android_pull_files():
    """Starts pulling files from the Android device into Mac's Inbox asynchronously via USB with live progress."""
    data = request.get_json(force=True) or {}
    serial = str(data.get("serial", "")).strip()
    remote_paths = data.get("remote_paths", [])

    if not serial:
        return jsonify({"ok": False, "error": "Device serial is required."}), 400

    if not remote_paths:
        return jsonify({"ok": False, "error": "No remote files selected to pull."}), 400

    transfer_id = usb_manager.start_android_pull_transfer(serial, remote_paths, INBOX_DIR)
    return jsonify({
        "ok": True,
        "transfer_id": transfer_id,
        "message": f"Started pulling {len(remote_paths)} file(s).",
    })


@app.post("/api/usb/android/reverse-tunnel")
def usb_android_reverse_tunnel():
    """Enables adb reverse port forwarding for opening FlashDrop in mobile browser over USB."""
    data = request.get_json(force=True) or {}
    serial = str(data.get("serial", "")).strip()
    app_p = int(data.get("app_port", APP_PORT))
    tcp_p = int(data.get("tcp_port", TCP_PORT))

    if not serial:
        return jsonify({"ok": False, "error": "Device serial is required."}), 400

    res = usb_manager.enable_reverse_port_forward(serial, app_p, tcp_p)
    return jsonify(res)


@app.post("/api/usb/android/tethering")
@app.post("/api/usb/tether/settings")
def usb_tether_open_settings():
    """Opens USB Tethering settings on Android or macOS Network Settings for iPhone."""
    data = request.get_json(silent=True) or {}
    serial = str(data.get("serial", "")).strip()
    platform = str(data.get("platform", "android")).strip().lower()

    if platform == "ios":
        res = usb_manager.open_macos_network_settings()
        return jsonify(res)

    res = usb_manager.open_android_tethering_settings(serial)
    return jsonify(res)


@app.post("/api/usb/tether/request")
def usb_tether_request():
    """Sends a connection request to the connected phone to turn on USB internet tethering."""
    data = request.get_json(silent=True) or {}
    serial = str(data.get("serial", "")).strip()
    platform = str(data.get("platform", "android")).strip().lower()

    if not serial and platform == "android":
        devs = usb_manager.get_android_devices()
        if devs:
            serial = devs[0]["serial"]

    res = usb_manager.request_usb_tethering(serial, platform)
    return jsonify(res)


@app.post("/api/usb/tether/disconnect")
def usb_tether_disconnect():
    """Disconnects wired USB mobile internet and restores default macOS network settings."""
    res = usb_manager.disconnect_usb_internet()
    return jsonify(res)


@app.get("/api/usb/tether/status")
def usb_tether_status():
    """Returns the current wired USB internet connection status and active interfaces."""
    res = usb_manager.get_tethering_status()
    return jsonify(res)


@app.post("/api/usb/tether/speedtest")
def usb_tether_speedtest():
    """Measures live download throughput and latency over the current internet connection."""
    res = usb_manager.run_speed_test()
    return jsonify(res)


@app.route("/api/usb/tether/auto-connect", methods=["GET", "POST"])
def usb_tether_auto_connect():
    """Gets or sets the auto-connect preference for wired USB mobile internet."""
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        enabled = bool(data.get("enabled", True))
        usb_manager.set_auto_connect(enabled)
        return jsonify({"ok": True, "auto_connect": enabled})
    return jsonify({"ok": True, "auto_connect": usb_manager.get_auto_connect()})


@app.route("/api/usb/tether/feature", methods=["GET", "POST"])
def usb_tether_feature():
    """Gets or sets whether the USB Wired Internet (Ethernet) feature is enabled."""
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        enabled = bool(data.get("enabled", True))
        usb_manager.set_feature_enabled(enabled)
        return jsonify({"ok": True, "feature_enabled": enabled})
    return jsonify({"ok": True, "feature_enabled": usb_manager.get_feature_enabled()})


@app.post("/api/network/optimize")
def optimize_network_speed():
    """Runs kernel TCP buffer tuning, carrier throttle bypass (TTL 65), and cellular MTU alignment."""
    results = {}
    adb = usb_manager.find_adb_path()
    if adb:
        devs = usb_manager.get_android_devices()
        if devs:
            serial = devs[0]["serial"]
            subprocess.run([adb, "-s", serial, "shell", "settings put global tether_dun_required 0"], capture_output=True, timeout=2, check=False)
            subprocess.run([adb, "-s", serial, "shell", "settings put global mobile_data_always_on 1"], capture_output=True, timeout=2, check=False)
            subprocess.run([adb, "-s", serial, "shell", "setprop net.tcp.buffersize.default 4096,87380,4194304,4096,16384,4194304"], capture_output=True, timeout=2, check=False)
            subprocess.run([adb, "-s", serial, "shell", "setprop net.tcp.buffersize.rmnet 524288,1048576,8388608,262144,524288,8388608"], capture_output=True, timeout=2, check=False)
            subprocess.run([adb, "-s", serial, "shell", "setprop net.tcp.buffersize.5g 1048576,2097152,8388608,524288,1048576,8388608"], capture_output=True, timeout=2, check=False)
            results["phone"] = "Android 5G radio kept alive, DUN restriction cleared, and 8MB TCP cellular buffers applied."

    ttl_out = subprocess.run(["sysctl", "-n", "net.inet.ip.ttl"], capture_output=True, text=True, check=False).stdout.strip()
    ttl_ok = (ttl_out == "65")

    subprocess.run(["dscacheutil", "-flushcache"], capture_output=True, check=False)
    subprocess.run(["killall", "-HUP", "mDNSResponder"], capture_output=True, check=False)
    results["dns"] = "macOS DNS cache flushed."

    return jsonify({
        "ok": True,
        "ttl_65_applied": ttl_ok,
        "current_ttl": ttl_out,
        "results": results,
        "sudo_command": "sudo ./optimize_network.sh",
        "instructions": "For full 5G carrier bypass: Run 'sudo ./optimize_network.sh' in Terminal to set TTL 65 and 16MB kernel buffers." if not ttl_ok else "All network and 5G carrier bypass optimizations active!"
    })


@app.post("/api/usb/tether/launch-browser")
def usb_tether_launch_browser():
    """Launches local browser (Brave/Chrome) routed directly through USB proxy tunnel."""
    data = request.get_json(silent=True) or {}
    url = str(data.get("url", "https://www.youtube.com")).strip()
    res = usb_manager.launch_proxied_browser(url)
    return jsonify(res)


@app.get("/api/usb/tether/tetherkit")
def usb_tetherkit_info():
    """Returns TetherKit driver installation status and instructions."""
    res = usb_manager.check_tetherkit_status()
    return jsonify(res)


@app.post("/api/usb/tether/tetherkit/launch")
def usb_tetherkit_launch():
    """Launches TetherKit.app on macOS and brings it to foreground."""
    res = usb_manager.launch_tetherkit_app()
    return jsonify(res)


@app.get("/api/usb/ios/files")
def usb_ios_list_files():
    """Lists files from an iPhone folder (e.g. /DCIM, /Apps, /Downloads) via USB."""
    serial = str(request.args.get("serial", "")).strip()
    path = str(request.args.get("path", "/DCIM")).strip() or "/DCIM"
    res = usb_manager.list_ios_directory(serial, path)
    return jsonify(res)


@app.post("/api/usb/ios/pull")
def usb_ios_pull_files():
    """Starts pulling files or folders from the connected iPhone into Mac Inbox over USB."""
    data = request.get_json(force=True) or {}
    serial = str(data.get("serial", "")).strip()
    remote_paths = data.get("remote_paths", [])

    if not remote_paths:
        return jsonify({"ok": False, "error": "No iPhone files selected to import."}), 400

    if not usb_manager.find_pymobiledevice_python():
        return jsonify({
            "ok": False,
            "error": "pymobiledevice3 is required to import files from iPhone over USB.",
        }), 400

    transfer_id = usb_manager.start_ios_pull_transfer(serial, remote_paths, INBOX_DIR)
    return jsonify({
        "ok": True,
        "transfer_id": transfer_id,
        "message": f"Started importing {len(remote_paths)} item(s) from iPhone.",
    })


@app.post("/api/usb/ios/push")
def usb_ios_push():
    """Pushes selected Outbox files directly to a connected iPhone folder over USB."""
    data = request.get_json(force=True) or {}
    serial = str(data.get("serial", "")).strip()
    file_ids = data.get("file_ids", [])
    target_dir = str(data.get("target_dir", "/Downloads")).strip() or "/Downloads"

    if not file_ids:
        return jsonify({"ok": False, "error": "No files selected to send."}), 400

    file_items = _resolve_outbox_items(file_ids)
    if not file_items:
        return jsonify({"ok": False, "error": "Selected files are no longer available in Outbox."}), 404

    if not usb_manager.find_pymobiledevice_python():
        return jsonify({
            "ok": False,
            "error": "pymobiledevice3 is required for direct iPhone USB push.",
        }), 400

    transfer_id = usb_manager.start_ios_push_transfer(serial, file_items, target_dir)
    return jsonify({"ok": True, "transfer_id": transfer_id})


@app.post("/api/usb/ios/send")
def usb_ios_send():
    """Transfers or triggers direct sharing to iPhone."""
    data = request.get_json(force=True) or {}
    serial = str(data.get("serial", "")).strip()
    file_ids = data.get("file_ids", [])
    method = str(data.get("method", "auto")).strip()

    if not file_ids:
        return jsonify({"ok": False, "error": "No files selected to share."}), 400

    file_items = _resolve_outbox_items(file_ids)
    file_paths = [item["path"] for item in file_items]

    if not file_paths:
        return jsonify({"ok": False, "error": "Selected files are no longer in Outbox."}), 404

    res = usb_manager.share_files_to_iphone(file_paths, method, serial)
    return jsonify(res)


@app.get("/api/usb/ios/network")
def usb_ios_network():
    """Returns active USB tethering / Hotspot network interface info for connected iPhone."""
    ifaces = usb_manager.get_ios_usb_network_interfaces()
    return jsonify({
        "ok": True,
        "interfaces": ifaces,
        "has_usb_network": any(i.get("is_iphone_hotspot") for i in ifaces),
    })


@app.get("/api/screen-mirror/status")
def screen_mirror_status():
    """Returns availability of screen mirror tools (scrcpy, devices, adb)."""
    android_devs = usb_manager.get_android_devices(include_all=True)
    ios_devs = usb_manager.get_ios_devices()
    usb_android = [d for d in android_devs if d.get("connection_type") == "usb"]
    wifi_android = [d for d in android_devs if d.get("connection_type") == "wifi"]
    net_info = usb_manager.detect_network_mode()
    return jsonify({
        "ok": True,
        "scrcpy_available": usb_manager.is_scrcpy_available(),
        "adb_available": bool(usb_manager.find_adb_path()),
        "android_devices": android_devs,
        "usb_android_devices": usb_android,
        "wifi_android_devices": wifi_android,
        "has_android": len(android_devs) > 0,
        "has_usb_android": len(usb_android) > 0,
        "has_wifi_android": len(wifi_android) > 0,
        "has_ios": len(ios_devs) > 0,
        "network_info": net_info,
        "is_hotspot": net_info.get("is_hotspot", False),
        "gateway_ip": net_info.get("gateway_ip", ""),
    })


@app.get("/api/screen-mirror/android/discover")
def screen_mirror_android_discover():
    """Discovers Android phones on local Wi-Fi, phone hotspot, or paired USB for wireless mirroring."""
    valid_clients = []
    now = time.time()
    mac_ip = get_local_ip()
    all_mac_ips = set(get_all_local_ips() + [mac_ip, "127.0.0.1"])
    for ip, data in list(RECENT_MOBILE_CLIENTS.items()):
        if now - data.get("last_seen", 0) < 600 and ip not in all_mac_ips:
            valid_clients.append(data)

    res = usb_manager.discover_wireless_candidates(recent_clients=valid_clients)
    return jsonify(res)


@app.post("/api/screen-mirror/launch")
def screen_mirror_launch():
    """
    Launch native screen mirroring for connected Android or iPhone:
    - android_scrcpy / scrcpy: Ultra low-latency 60 FPS mirror and control via scrcpy
    - android_tcpip: Switch phone to wireless ADB mode (port 5555)
    - android_connect: Connect to phone over Wi-Fi
    - wired: iOS QuickTime Player Movie Recording session (60 FPS over USB)
    - wireless: Native macOS Sequoia iPhone Mirroring app
    - airplay: macOS AirPlay Receiver / AirDrop & Handoff Settings
    """
    data = request.get_json(silent=True) or {}
    method = str(data.get("method", "android_scrcpy")).lower().strip()
    serial = data.get("serial") or None
    ip = str(data.get("ip", "")).strip()
    port = int(data.get("port") or 5555)

    try:
        # --- Android Methods ---
        if method in ("android_scrcpy", "scrcpy"):
            target_serial = serial
            if not target_serial and ip:
                target_serial = f"{ip}:{port}" if ":" not in ip else ip
            res = usb_manager.launch_scrcpy(
                serial=target_serial,
                stay_awake=data.get("stay_awake", True),
                turn_screen_off=data.get("turn_screen_off", True),
                power_off_on_close=data.get("power_off_on_close", True),
                wake_device=data.get("wake_device", True),
                max_size=int(data.get("max_size") if data.get("max_size") is not None else 1024),
                max_fps=int(data.get("max_fps") if data.get("max_fps") is not None else 60),
                bit_rate=str(data.get("bit_rate") or "4M"),
                no_audio=data.get("no_audio", True),
                video_buffer=data.get("video_buffer"),
                connection_type=data.get("connection_type"),
            )
            return jsonify(res), (200 if res.get("ok") else 400)

        elif method == "android_tcpip":
            res = usb_manager.enable_wireless_adb(serial=serial, port=port)
            return jsonify(res), (200 if res.get("ok") else 400)

        elif method == "android_connect":
            if not ip:
                return jsonify({"ok": False, "error": "Phone IP address is required."}), 400
            res = usb_manager.connect_wireless_adb(ip=ip, port=port)
            return jsonify(res), (200 if res.get("ok") else 400)

        # --- iOS Methods ---
        elif method == "wired":
            if sys.platform != "darwin":
                return jsonify({"ok": False, "error": "QuickTime mirroring requires macOS."}), 400
            script = 'tell application "QuickTime Player" to activate\ntell application "QuickTime Player" to new movie recording'
            subprocess.Popen(["osascript", "-e", script], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            return jsonify({
                "ok": True,
                "method": "wired",
                "message": "QuickTime Player opened. Click the arrow (⌵) next to the Record button and select 'iPhone' under Camera & Audio to mirror at 60 FPS zero lag.",
            })

        elif method == "wireless":
            if sys.platform != "darwin":
                return jsonify({"ok": False, "error": "iPhone Mirroring app requires macOS."}), 400
            subprocess.Popen(["open", "-a", "iPhone Mirroring"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            return jsonify({
                "ok": True,
                "method": "wireless",
                "message": "Launched macOS iPhone Mirroring. Unlock your iPhone to view and control your phone directly on your Mac screen.",
            })

        elif method == "airplay":
            if sys.platform != "darwin":
                return jsonify({"ok": False, "error": "AirPlay settings requires macOS."}), 400
            subprocess.Popen(["open", "x-apple.systempreferences:com.apple.AirDrop-Handoff-Settings.extension"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            return jsonify({
                "ok": True,
                "method": "airplay",
                "message": "AirPlay Receiver settings opened. On your iPhone, swipe down to Control Center -> tap Screen Mirroring -> select your Mac.",
            })

        else:
            return jsonify({"ok": False, "error": f"Unknown mirror method '{method}'"}), 400

    except Exception as e:
        logging.error(f"Failed to launch screen mirror ({method}): {e}")
        return jsonify({"ok": False, "error": str(e)}), 500


@app.get("/api/screen-mirror/android/frame")
def screen_mirror_android_frame():
    """Captures and returns the current Android screen as a PNG image for in-browser live mirroring."""
    serial = request.args.get("serial") or None
    frame_bytes = usb_manager.capture_android_screen(serial=serial)
    if not frame_bytes:
        return jsonify({"ok": False, "error": "No frame captured from Android device."}), 404
    return Response(frame_bytes, mimetype="image/png")


@app.post("/api/screen-mirror/android/tap")
def screen_mirror_android_tap():
    """Sends a mouse click / tap event to the Android device."""
    data = request.get_json(silent=True) or {}
    try:
        x = int(data.get("x", 0))
        y = int(data.get("y", 0))
        serial = data.get("serial") or None
        success = usb_manager.tap_android_screen(x, y, serial=serial)
        return jsonify({"ok": success})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400


@app.post("/api/screen-mirror/android/pair")
def screen_mirror_android_pair():
    """Pairs with Android 11+ Wireless Debugging code."""
    data = request.get_json(silent=True) or {}
    target = str(data.get("target", "")).strip()
    code = str(data.get("code", "")).strip()
    res = usb_manager.pair_wireless_adb(target, code)
    return jsonify(res), (200 if res.get("ok") else 400)


@app.post("/api/screen-mirror/android/wake")
def screen_mirror_android_wake():
    """Wakes up Android phone and dismisses lockscreen / brings up PIN prompt."""
    data = request.get_json(silent=True) or {}
    serial = data.get("serial") or None
    res = usb_manager.wake_android_device(serial=serial)
    return jsonify(res), (200 if res.get("ok") else 400)


@app.post("/api/screen-mirror/android/lock")
def screen_mirror_android_lock():
    """Locks Android phone and turns off screen."""
    data = request.get_json(silent=True) or {}
    serial = data.get("serial") or None
    res = usb_manager.lock_android_device(serial=serial)
    return jsonify(res), (200 if res.get("ok") else 400)


@app.post("/api/screen-mirror/android/unlock")
def screen_mirror_android_unlock():
    """Unlocks Android phone with Pattern gesture, PIN/password, or dismisses keyguard."""
    data = request.get_json(silent=True) or {}
    serial = data.get("serial") or None
    pin = str(data.get("pin", "")).strip()
    pattern = data.get("pattern")
    res = usb_manager.unlock_android_device(pin=pin, pattern=pattern, serial=serial)
    return jsonify(res), (200 if res.get("ok") else 400)


@app.post("/api/screen-mirror/android/screen-power")
def screen_mirror_android_screen_power():
    """Toggles physical phone screen off/on while keeping mirroring running on Mac."""
    data = request.get_json(silent=True) or {}
    power_mode = str(data.get("power_mode", "toggle")).lower().strip()
    res = usb_manager.toggle_scrcpy_screen_power(power_mode=power_mode)
    return jsonify(res), (200 if res.get("ok") else 400)




# =============================================================================
# RAG (RETRIEVAL-AUGMENTED GENERATION) & AI CHAT API ROUTES
# =============================================================================

@app.get("/api/rag/status")
def rag_status():
    return jsonify({"ok": True, "status": rag_engine.get_status()})


@app.post("/api/rag/config")
def rag_config():
    try:
        data = request.get_json(force=True) or {}
    except Exception:
        data = {}
    api_key = str(data.get("api_key", "")).strip()
    model = str(data.get("model", "")).strip() or None
    status = rag_engine.set_config(api_key=api_key, model=model)
    return jsonify({"ok": True, "status": status})


def _find_file_info(identifier: str, filename_req: str = "") -> Optional[Dict[str, Any]]:
    candidates = [c for c in (identifier, filename_req) if c]
    for cand in candidates:
        file_info = transfer_manager.get_incoming_file(cand) or transfer_manager.get_outbox_file(cand)
        if file_info:
            return file_info
        for base_dir in (INBOX_DIR, OUTBOX_DIR):
            cand_p = base_dir / os.path.basename(cand)
            if cand_p.is_file():
                return {
                    "file_id": identifier or cand,
                    "name": cand_p.name,
                    "stored_path": str(cand_p),
                }
    return None


@app.post("/api/rag/index")
def rag_index():
    try:
        data = request.get_json(force=True) or {}
    except Exception:
        data = {}

    file_ids = data.get("file_ids") or []
    if isinstance(file_ids, str):
        file_ids = [f.strip() for f in file_ids.split(",") if f.strip()]

    single_id = str(data.get("file_id") or "").strip()
    single_name = str(data.get("filename") or "").strip()

    targets_to_index = []
    if file_ids:
        for fid in file_ids:
            if fid:
                targets_to_index.append((fid, fid))
    elif single_id or single_name:
        targets_to_index.append((single_id, single_name))

    if not targets_to_index:
        return jsonify({"ok": False, "error": "file_id, filename, or file_ids is required."}), 400

    results = []
    errors = []

    for fid, fname in targets_to_index:
        file_info = _find_file_info(fid, fname)
        if not file_info:
            errors.append(f"File '{fname or fid}' not found in Inbox or Outbox.")
            continue

        file_path = Path(file_info["stored_path"])
        item_id = file_info.get("file_id") or fid
        item_name = file_info.get("name") or file_path.name

        if not rag_engine.is_supported(item_name):
            errors.append(f"File type '{file_path.suffix}' of '{item_name}' is not supported.")
            continue

        try:
            res = rag_engine.index_file(file_path=file_path, file_id=item_id, filename=item_name)
            results.append(res)
        except Exception as e:
            logging.error(f"RAG indexing error on {item_name}: {e}")
            errors.append(f"Failed to index '{item_name}': {e}")

    if not results and errors:
        return jsonify({"ok": False, "error": "; ".join(errors)}), 400

    return jsonify({
        "ok": True,
        "result": results[0] if len(results) == 1 else {"total_indexed": len(results)},
        "results": results,
        "errors": errors,
    })


@app.post("/api/rag/ask")
def rag_ask():
    try:
        data = request.get_json(force=True) or {}
    except Exception:
        data = {}

    question = str(data.get("question", "")).strip()
    raw_file_ids = data.get("file_ids") or []
    if isinstance(raw_file_ids, str):
        raw_file_ids = [f.strip() for f in raw_file_ids.split(",") if f.strip()]

    single_file_id = data.get("file_id")
    extra_ids = []
    if single_file_id:
        if isinstance(single_file_id, str):
            extra_ids = [f.strip() for f in single_file_id.split(",") if f.strip()]
        elif isinstance(single_file_id, list):
            extra_ids = [str(x).strip() for x in single_file_id if x]

    def _clean_id(val: Any) -> Optional[str]:
        if not val:
            return None
        s = str(val).strip()
        if not s or s.lower() in ("none", "null", "undefined"):
            return None
        return s

    target_ids = []
    for item in list(raw_file_ids) + list(extra_ids):
        cleaned = _clean_id(item)
        if cleaned and cleaned not in target_ids:
            target_ids.append(cleaned)

    if not question:
        return jsonify({"ok": False, "error": "Question is required."}), 400

    # Auto-index all selected documents on the fly if not yet indexed
    for fid in target_ids:
        if not rag_engine.is_file_indexed(fid):
            file_info = _find_file_info(fid)
            if file_info and Path(file_info.get("stored_path", "")).is_file():
                file_p = Path(file_info["stored_path"])
                file_name = file_info.get("name") or file_p.name
                if rag_engine.is_supported(file_name):
                    try:
                        logging.info(f"Auto-indexing '{file_name}' before answering query...")
                        rag_engine.index_file(
                            file_p,
                            file_id=file_info.get("file_id") or fid,
                            filename=file_name,
                        )
                    except Exception as auto_idx_err:
                        logging.warning(f"Could not auto-index {fid}: {auto_idx_err}")

    try:
        res = rag_engine.query(question=question, file_ids=target_ids if target_ids else None)
        return jsonify({"ok": True, **res})
    except Exception as e:
        logging.error(f"RAG query error: {e}")
        return jsonify({"ok": False, "error": str(e)}), 500


@app.delete("/api/rag/file/<file_id>")
def rag_delete_file(file_id: str):
    if file_id == "all":
        deleted = rag_engine.clear_all_index()
    elif "," in file_id:
        deleted = 0
        for fid in file_id.split(","):
            fid = fid.strip()
            if fid:
                deleted += rag_engine.delete_file_index(fid)
    else:
        deleted = rag_engine.delete_file_index(file_id)
    return jsonify({"ok": True, "deleted_chunks": deleted})


if __name__ == "__main__":

    app.run(host=APP_HOST, port=APP_PORT, debug=True, use_reloader=False)
