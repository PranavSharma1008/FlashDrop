import atexit
import json
import os
import shutil
import socket
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from flask import Flask, jsonify, render_template, request, Response, stream_with_context

from p2p.config import APP_HOST, APP_PORT, TMP_DIR, TCP_HOST, TCP_PORT
from p2p.exporter import create_pdf_document, create_zip_archive
from p2p.network import get_all_local_ips, get_local_ip
from p2p.tcp_server import TCPReceiverServer
from p2p.transfer_manager import TransferManager

app = Flask(__name__)
# Allow large file uploads (no limit - based on system memory)
app.config['MAX_CONTENT_LENGTH'] = None
transfer_manager = TransferManager()
receiver = TCPReceiverServer(TCP_HOST, TCP_PORT, transfer_manager)
receiver.start()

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


def start_timely_cleanup_worker():
    def _worker():
        while True:
            time.sleep(30)
            try:
                transfer_manager.prune_expired_inbox(max_age_seconds=600)
            except Exception:
                pass

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()


start_timely_cleanup_worker()


@app.route("/")
def home():
    return render_template("index.html", local_ip=get_local_ip(), app_port=APP_PORT, tcp_port=TCP_PORT)


@app.get("/api/local-info")
def local_info():
    return jsonify(
        {
            "ip": get_local_ip(),
            "all_ips": get_all_local_ips(),
            "app_port": APP_PORT,
            "tcp_port": TCP_PORT,
            "settings": transfer_manager.get_settings(),
        }
    )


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
    app_port = int(data.get("app_port") or APP_PORT)
    tcp_port = int(data.get("tcp_port") or TCP_PORT)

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

    # Test HTTP connectivity to peer
    url = f"http://{clean_ip}:{app_port}/api/local-info"
    peer_info = {}
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "FlashDrop-P2P"})
        with urllib.request.urlopen(req, timeout=4.0) as response:  # noqa: S310
            body = response.read().decode("utf-8")
            peer_info = json.loads(body)
            if "tcp_port" in peer_info:
                tcp_port = int(peer_info["tcp_port"])
            if "app_port" in peer_info:
                app_port = int(peer_info["app_port"])
    except Exception:
        peer_info = {"ip": clean_ip, "app_port": app_port, "tcp_port": tcp_port}

    # Best-effort reciprocal connection so remote peer registers this peer as allowed
    try:
        notify_url = f"http://{clean_ip}:{app_port}/api/reciprocal-connect"
        my_ip = get_local_ip()
        payload = json.dumps({"peer_ip": my_ip, "app_port": APP_PORT, "tcp_port": TCP_PORT}).encode("utf-8")
        notify_req = urllib.request.Request(notify_url, data=payload, headers={"Content-Type": "application/json", "User-Agent": "FlashDrop-P2P"})
        urllib.request.urlopen(notify_req, timeout=2.0)  # noqa: S310
    except Exception:
        pass

    # Test TCP socket connectivity
    tcp_connected = False
    try:
        test_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        test_sock.settimeout(3.0)
        test_sock.connect((clean_ip, tcp_port))
        test_sock.close()
        tcp_connected = True
    except Exception:
        pass

    transfer_manager.add_allowed_ip(clean_ip)
    return jsonify({
        "ok": True,
        "peer_ip": clean_ip,
        "peer": {
            "ip": clean_ip,
            "app_port": app_port,
            "tcp_port": tcp_port
        },
        "peer_info": peer_info,
        "tcp_connected": tcp_connected
    })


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
        contact_email="pranav2410991479@gmail.com",
    )


@app.get("/download/<path:filename>")
def download_file(filename: str):
    safe_name = os.path.basename(filename)
    incoming = transfer_manager.get_incoming_file(safe_name)
    if not incoming:
        return jsonify({"error": "File not found"}), 404

    file_path = Path(incoming["stored_path"])
    if not file_path.exists() or not file_path.is_file():
        return jsonify({"error": "File not found"}), 404

    file_size = file_path.stat().st_size
    
    content_type = "application/octet-stream"
    if safe_name.lower().endswith(('.txt', '.md', '.py', '.js', '.html', '.css', '.json', '.xml')):
        content_type = "text/plain"
    elif safe_name.lower().endswith(('.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp')):
        content_type = "image/jpeg"
    elif safe_name.lower().endswith(('.mp4', '.avi', '.mkv', '.mov')):
        content_type = "video/mp4"
    elif safe_name.lower().endswith(('.mp3', '.wav', '.flac')):
        content_type = "audio/mpeg"
    elif safe_name.lower().endswith(('.pdf',)):
        content_type = "application/pdf"
    elif safe_name.lower().endswith(('.zip', '.rar', '.7z', '.tar', '.gz')):
        content_type = "application/zip"

    def generate():
        with file_path.open("rb") as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                yield chunk

    response = Response(
        stream_with_context(generate()),
        content_type=content_type,
        headers={
            "Content-Disposition": f"attachment; filename={safe_name}",
            "Content-Length": str(file_size),
            "Cache-Control": "no-cache, no-store, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
            "X-Accel-Buffering": "no",
            "Accept-Ranges": "none",
        },
    )
    return response


@app.get("/download-outbox/<file_id>")
def download_outbox_file(file_id: str):
    outbox_file = transfer_manager.get_outbox_file(file_id)
    if not outbox_file:
        return jsonify({"error": "File not found"}), 404

    file_path = Path(outbox_file["stored_path"])
    if not file_path.exists() or not file_path.is_file():
        return jsonify({"error": "File not found"}), 404

    safe_name = outbox_file["name"]
    file_size = file_path.stat().st_size

    content_type = "application/octet-stream"
    if safe_name.lower().endswith(('.txt', '.md', '.py', '.js', '.html', '.css', '.json', '.xml')):
        content_type = "text/plain"
    elif safe_name.lower().endswith(('.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp')):
        content_type = "image/jpeg"
    elif safe_name.lower().endswith(('.mp4', '.avi', '.mkv', '.mov')):
        content_type = "video/mp4"
    elif safe_name.lower().endswith(('.mp3', '.wav', '.flac')):
        content_type = "audio/mpeg"
    elif safe_name.lower().endswith(('.pdf',)):
        content_type = "application/pdf"
    elif safe_name.lower().endswith(('.zip', '.rar', '.7z', '.tar', '.gz')):
        content_type = "application/zip"

    def generate():
        with file_path.open("rb") as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                yield chunk

    response = Response(
        stream_with_context(generate()),
        content_type=content_type,
        headers={
            "Content-Disposition": f"attachment; filename={safe_name}",
            "Content-Length": str(file_size),
            "Cache-Control": "no-cache, no-store, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
            "X-Accel-Buffering": "no",
            "Accept-Ranges": "none",
        },
    )
    return response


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
    return jsonify({"ok": True, "count": count})


@app.post("/api/purge-storage")
def purge_storage():
    reclaimed = transfer_manager.purge_temp_storage()
    return jsonify({"ok": True, "reclaimed_bytes": reclaimed})


@app.delete("/api/outbox/<file_id>")
def remove_outbox_file(file_id: str):
    if file_id == "all":
        count = transfer_manager.clear_all_outbox()
        return jsonify({"ok": True, "count": count})
    success = transfer_manager.remove_outbox_file(file_id)
    if not success:
        return jsonify({"ok": False, "error": "File not found."}), 404
    return jsonify({"ok": True})


@app.delete("/api/inbox/all")
def clear_all_inbox():
    count = transfer_manager.clear_all_inbox()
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
        return jsonify({"ok": True, "count": count})
    success = transfer_manager.remove_inbox_file(filename)
    if not success:
        return jsonify({"ok": False, "error": "File not found."}), 404
    return jsonify({"ok": True})


if __name__ == "__main__":
    app.run(host=APP_HOST, port=APP_PORT, debug=True, use_reloader=False)
