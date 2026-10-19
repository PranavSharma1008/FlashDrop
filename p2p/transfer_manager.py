import hashlib
import json
import os
import socket
import struct
import threading
import time
import uuid
from pathlib import Path
from queue import Queue


class TransferCancelled(Exception):
    pass

from .config import CHUNK_SIZE, CONNECTION_TIMEOUT, MAX_RETRIES, SOCKET_BUFFER_SIZE, TMP_DIR, TRANSFER_TIMEOUT


def _recv_exact(conn: socket.socket, length: int) -> bytes:
    data = bytearray()
    while len(data) < length:
        chunk = conn.recv(length - len(data))
        if not chunk:
            raise ConnectionError("Connection closed during receive.")
        data.extend(chunk)
    return bytes(data)


def _send_json_line(conn: socket.socket, payload: dict) -> None:
    conn.sendall((json.dumps(payload) + "\n").encode("utf-8"))


def _recv_json_line(conn: socket.socket) -> dict:
    buffer = bytearray()
    while True:
        ch = conn.recv(1)
        if not ch:
            raise ConnectionError("Connection closed before JSON line.")
        if ch == b"\n":
            break
        buffer.extend(ch)
    return json.loads(buffer.decode("utf-8"))


def _calculate_file_checksum(file_path: Path) -> str:
    """Calculate SHA-256 checksum of file."""
    hasher = hashlib.sha256()
    with file_path.open("rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _send_chunk_with_retry(conn: socket.socket, chunk_data: bytes, chunk_index: int, max_retries: int = MAX_RETRIES) -> bool:
    """Send a chunk with retry mechanism."""
    hdr = struct.pack("!II", chunk_index, len(chunk_data))
    for attempt in range(max_retries):
        try:
            conn.sendall(hdr)
            conn.sendall(chunk_data)
            return True
        except (OSError, ConnectionError):
            if attempt == max_retries - 1:
                return False
            time.sleep(0.05 * (attempt + 1))
    return False


def _recv_chunk_with_retry(conn: socket.socket, max_retries: int = MAX_RETRIES) -> tuple[int, bytes, bool]:
    """Receive a chunk with retry mechanism. Returns (chunk_index, chunk_data, success)"""
    for attempt in range(max_retries):
        try:
            header = _recv_exact(conn, 8)
            chunk_index, length = struct.unpack("!II", header)
            chunk = _recv_exact(conn, length)
            return chunk_index, chunk, True
        except (OSError, ConnectionError):
            if attempt == max_retries - 1:
                return -1, b"", False
            time.sleep(0.05 * (attempt + 1))
    return -1, b"", False


class TransferManager:
    def __init__(self):
        self._lock = threading.RLock()
        self.uploaded_files = {}
        self.transfers = {}
        self.incoming_files = {}
        self.receiving_progress = {}  # Track incoming files from peers
        self.receiving_transfers = {}
        self.cancel_flags = {}
        self._last_inbox_sync = 0.0
        self.settings = {
            "pin": "",
            "auto_delete_outbox": False,
            "allow_unknown": True,
            "allowed_ips": set(),
        }

    def register_upload(self, source_path: Path, original_name: str) -> dict:
        file_id = str(uuid.uuid4())
        safe_name = os.path.basename(original_name)
        stored_path = TMP_DIR / f"{file_id}_{safe_name}"
        source_path.replace(stored_path)
        file_info = {
            "file_id": file_id,
            "name": safe_name,
            "stored_path": str(stored_path),
            "size": stored_path.stat().st_size,
            "created_at": time.time(),
            "status": "ready",
        }
        with self._lock:
            self.uploaded_files[file_id] = file_info
        return file_info

    def list_outbox(self) -> list:
        with self._lock:
            return list(self.uploaded_files.values())

    def _sync_inbox_from_disk(self) -> None:
        now = time.time()
        if now - self._last_inbox_sync < 1.5:
            return
        self._last_inbox_sync = now
        try:
            from .config import INBOX_DIR
            if INBOX_DIR.is_dir():
                with self._lock:
                    existing_paths = {Path(meta["stored_path"]).resolve() for meta in self.incoming_files.values() if "stored_path" in meta}
                    existing_names = {meta.get("name") for meta in self.incoming_files.values()}
                    for p in INBOX_DIR.iterdir():
                        if p.is_file() and not p.name.startswith("."):
                            if p.resolve() not in existing_paths and p.name not in self.incoming_files and p.name not in existing_names:
                                stat = p.stat()
                                file_id = str(uuid.uuid4())
                                self.incoming_files[file_id] = {
                                    "file_id": file_id,
                                    "name": p.name,
                                    "stored_path": str(p),
                                    "size": stat.st_size,
                                    "created_at": stat.st_mtime,
                                    "status": "completed",
                                    "peer_ip": "127.0.0.1",
                                }
                                existing_paths.add(p.resolve())
                                existing_names.add(p.name)
        except Exception:
            pass

    def list_inbox(self) -> list:
        self._sync_inbox_from_disk()
        with self._lock:
            return [
                {
                    "file_id": file_id,
                    "name": file_meta["name"],
                    "size": file_meta["size"],
                    "created_at": file_meta["created_at"],
                }
                for file_id, file_meta in self.incoming_files.items()
                if Path(file_meta["stored_path"]).is_file()
            ]

    def get_incoming_file(self, filename: str) -> dict | None:
        self._sync_inbox_from_disk()
        safe_name = os.path.basename(filename)
        with self._lock:
            if filename in self.incoming_files:
                meta = self.incoming_files[filename]
                if Path(meta["stored_path"]).is_file():
                    return dict(meta)
            for file_meta in self.incoming_files.values():
                if (file_meta.get("name") == filename or file_meta.get("name") == safe_name or file_meta.get("file_id") == filename) and Path(file_meta["stored_path"]).is_file():
                    return dict(file_meta)
        return None

    def _register_incoming_file(self, peer_ip: str, filename: str, stored_path: Path, size: int) -> dict:
        file_id = str(uuid.uuid4())
        metadata = {
            "file_id": file_id,
            "peer_ip": peer_ip,
            "name": filename,
            "stored_path": str(stored_path),
            "size": size,
            "created_at": time.time(),
            "status": "received",
        }
        with self._lock:
            self.incoming_files[file_id] = metadata
        return metadata

    def register_imported_file(self, filename: str, stored_path: Path, size: int, source_device: str = "USB") -> dict:
        """Register a file imported locally via USB or external interface."""
        return self._register_incoming_file(source_device, filename, stored_path, size)


    def create_transfer(self, target_ip: str, files: list) -> str:
        transfer_id = str(uuid.uuid4())
        now = time.time()
        with self._lock:
            self.transfers[transfer_id] = {
                "id": transfer_id,
                "target_ip": target_ip,
                "status": "queued",
                "created_at": now,
                "started_at": None,
                "ended_at": None,
                "bytes_total": sum(f["size"] for f in files),
                "bytes_sent": 0,
                "speed_mbps": 0.0,
                "eta_seconds": None,
                "files": [{"name": f["name"], "size": f["size"]} for f in files],
                "current_file_name": "",
                "current_file_size": 0,
                "current_file_index": 0,
                "error": "",
                "cancelled": False,
            }
            self.cancel_flags[transfer_id] = False
        return transfer_id

    def get_transfer(self, transfer_id: str) -> dict | None:
        with self._lock:
            transfer = self.transfers.get(transfer_id) or self.receiving_transfers.get(transfer_id)
            if not transfer:
                return None
            return dict(transfer)

    def list_transfers(self) -> list:
        with self._lock:
            return list(self.transfers.values()) + list(self.receiving_transfers.values())

    def _cleanup_outbox_files(self, files: list) -> None:
        for file_meta in files:
            stored_path = Path(file_meta["stored_path"])
            if stored_path.exists():
                try:
                    stored_path.unlink()
                except OSError:
                    pass
            with self._lock:
                self.uploaded_files.pop(file_meta["file_id"], None)

    def cancel_transfer(self, transfer_id: str) -> bool:
        with self._lock:
            if transfer_id in self.transfers:
                self.cancel_flags[transfer_id] = True
                self.transfers[transfer_id]["cancelled"] = True
                return True
            if transfer_id in self.receiving_transfers:
                self.cancel_flags[transfer_id] = True
                self.receiving_transfers[transfer_id]["cancelled"] = True
                return True
            return False

    def is_transfer_cancelled(self, transfer_id: str) -> bool:
        with self._lock:
            return self.cancel_flags.get(transfer_id, False)

    def get_receiving_progress(self) -> list:
        """Get progress of files currently actively being received"""
        with self._lock:
            now = time.time()
            active = []
            stale_keys = []
            for key, p in self.receiving_progress.items():
                updated_at = p.get("updated_at", now)
                bytes_recv = p.get("bytes_received", 0)
                bytes_tot = p.get("bytes_total", 0)
                # If file finished receiving or has stalled for > 3 seconds, prune it
                if (bytes_tot > 0 and bytes_recv >= bytes_tot) or (now - updated_at > 3):
                    stale_keys.append(key)
                else:
                    active.append(p)
            for k in stale_keys:
                self.receiving_progress.pop(k, None)
            return active

    def _remove_receiving_progress(self, peer_ip: str, file_name: str) -> None:
        with self._lock:
            key = f"{peer_ip}:{file_name}"
            self.receiving_progress.pop(key, None)

    def _clear_receiving_progress(self, transfer_id: str = None) -> None:
        with self._lock:
            if transfer_id:
                keys = [k for k, v in self.receiving_progress.items() if v.get("transfer_id") == transfer_id]
                for k in keys:
                    self.receiving_progress.pop(k, None)
            else:
                self.receiving_progress.clear()

    def _update_receiving_progress(self, transfer_id: str, peer_ip: str, file_name: str, bytes_received: int, bytes_total: int) -> None:
        """Update progress for incoming file from peer"""
        with self._lock:
            key = f"{peer_ip}:{file_name}"
            speed_bps = 0
            eta_seconds = None
            
            if key in self.receiving_progress:
                prev = self.receiving_progress[key]
                elapsed = time.time() - prev.get("started_at", time.time())
                if elapsed > 0:
                    speed_bps = bytes_received / elapsed
                    remaining = max(bytes_total - bytes_received, 0)
                    eta_seconds = remaining / speed_bps if speed_bps > 0 else None
            
            self.receiving_progress[key] = {
                "transfer_id": transfer_id,
                "peer_ip": peer_ip,
                "file_name": file_name,
                "bytes_received": bytes_received,
                "bytes_total": bytes_total,
                "speed_mbps": speed_bps / (1024 * 1024),
                "eta_seconds": eta_seconds,
                "progress_percent": int((bytes_received / bytes_total * 100) if bytes_total > 0 else 0),
                "started_at": self.receiving_progress.get(key, {}).get("started_at", time.time()),
                "updated_at": time.time(),
            }

    def _update_receiving_transfer(self, transfer_id: str, bytes_received: int) -> None:
        with self._lock:
            transfer = self.receiving_transfers.get(transfer_id)
            if not transfer:
                return
            transfer["bytes_received"] = bytes_received
            elapsed = time.time() - transfer.get("started_at", time.time())
            speed_bps = bytes_received / elapsed if elapsed > 0 else 0.0
            transfer["speed_mbps"] = speed_bps / (1024 * 1024)
            remaining = max(transfer.get("bytes_total", 0) - bytes_received, 0)
            transfer["eta_seconds"] = remaining / speed_bps if speed_bps > 0 else None

    def update_settings(self, pin: str, auto_delete_outbox: bool, allow_unknown: bool) -> dict:
        with self._lock:
            self.settings["pin"] = pin
            self.settings["auto_delete_outbox"] = auto_delete_outbox
            self.settings["allow_unknown"] = allow_unknown
        return self.get_settings()

    def add_allowed_ip(self, ip: str) -> None:
        with self._lock:
            self.settings["allowed_ips"].add(ip)

    def get_settings(self) -> dict:
        with self._lock:
            return {
                "pin_enabled": bool(self.settings["pin"]),
                "auto_delete_outbox": self.settings["auto_delete_outbox"],
                "allow_unknown": self.settings["allow_unknown"],
            }

    def can_accept(self, peer_ip: str, pin: str) -> tuple[bool, str]:
        with self._lock:
            if self.settings["pin"] and pin != self.settings["pin"]:
                return False, "Invalid PIN."
            if not self.settings["allow_unknown"] and peer_ip not in self.settings["allowed_ips"]:
                return False, "Peer IP is not allowed."
        return True, ""

    def _update_progress(self, transfer_id: str, bytes_sent: int, elapsed: float) -> None:
        with self._lock:
            t = self.transfers[transfer_id]
            t["bytes_sent"] = bytes_sent
            speed_bps = bytes_sent / elapsed if elapsed > 0 else 0.0
            t["speed_mbps"] = speed_bps / (1024 * 1024)
            remaining = max(t["bytes_total"] - bytes_sent, 0)
            t["eta_seconds"] = (remaining / speed_bps) if speed_bps > 0 else None

    def _send_single_file(self, transfer_id: str, conn: socket.socket, file_meta: dict, file_index: int, total_files: int, total_sent: int, started: float) -> int:
        file_path = Path(file_meta["stored_path"])
        file_size = file_meta["size"]
        file_checksum = _calculate_file_checksum(file_path)

        _send_json_line(
            conn,
            {
                "type": "session_start",
                "pin": self.settings["pin"],
                "files": [
                    {
                        "name": file_meta["name"],
                        "size": file_size,
                        "checksum": file_checksum,
                    }
                ],
            },
        )
        response = _recv_json_line(conn)
        if not response.get("ok"):
            raise RuntimeError(response.get("error", "Receiver rejected transfer."))

        num_chunks = (file_size + CHUNK_SIZE - 1) // CHUNK_SIZE
        _send_json_line(
            conn,
            {
                "type": "file_start",
                "name": file_meta["name"],
                "size": file_size,
                "num_chunks": num_chunks,
                "chunk_size": CHUNK_SIZE,
            },
        )

        chunk_index = 0
        with file_path.open("rb") as fh:
            while True:
                if self.is_transfer_cancelled(transfer_id):
                    raise TransferCancelled("Transfer cancelled by user.")

                chunk_data = fh.read(CHUNK_SIZE)
                if not chunk_data:
                    break

                if not _send_chunk_with_retry(conn, chunk_data, chunk_index):
                    raise RuntimeError(f"Failed to send chunk {chunk_index} for {file_meta['name']}")

                total_sent += len(chunk_data)
                self._update_progress(transfer_id, total_sent, time.time() - started)
                chunk_index += 1

        conn.sendall(struct.pack("!II", 0xFFFFFFFF, 0))
        _send_json_line(conn, {"type": "session_end"})
        done = _recv_json_line(conn)
        if not done.get("ok"):
            raise RuntimeError(done.get("error", "Transfer finished with remote error."))

        return total_sent

    def send_files_to_peer(self, transfer_id: str, target_ip: str, tcp_port: int, files: list) -> None:
        with self._lock:
            t = self.transfers[transfer_id]
            t["status"] = "running"
            t["started_at"] = time.time()

        pin = self.settings["pin"]
        total_sent = 0
        started = time.time()

        try:
            with socket.create_connection((target_ip, tcp_port), timeout=CONNECTION_TIMEOUT) as conn:
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                conn.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, SOCKET_BUFFER_SIZE)
                conn.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, SOCKET_BUFFER_SIZE)
                conn.settimeout(TRANSFER_TIMEOUT)

                files_payload = [{"name": f["name"], "size": f["size"]} for f in files]
                _send_json_line(
                    conn,
                    {
                        "type": "session_start",
                        "pin": pin,
                        "files": files_payload,
                    },
                )
                response = _recv_json_line(conn)
                if not response.get("ok"):
                    raise RuntimeError(response.get("error", "Receiver rejected transfer."))

                for index, file_meta in enumerate(files, start=1):
                    if self.is_transfer_cancelled(transfer_id):
                        raise TransferCancelled("Transfer cancelled by user.")

                    file_path = Path(file_meta["stored_path"])
                    file_size = file_meta["size"]

                    with self._lock:
                        t = self.transfers[transfer_id]
                        t["current_file_name"] = file_meta["name"]
                        t["current_file_size"] = file_size
                        t["current_file_index"] = index

                    num_chunks = (file_size + CHUNK_SIZE - 1) // CHUNK_SIZE if file_size > 0 else 1
                    _send_json_line(
                        conn,
                        {
                            "type": "file_start",
                            "name": file_meta["name"],
                            "size": file_size,
                            "num_chunks": num_chunks,
                            "chunk_size": CHUNK_SIZE,
                        },
                    )

                    chunk_index = 0
                    if file_size > 0:
                        with file_path.open("rb") as fh:
                            while True:
                                if self.is_transfer_cancelled(transfer_id):
                                    raise TransferCancelled("Transfer cancelled by user.")

                                chunk_data = fh.read(CHUNK_SIZE)
                                if not chunk_data:
                                    break

                                if not _send_chunk_with_retry(conn, chunk_data, chunk_index):
                                    raise RuntimeError(f"Failed to send chunk {chunk_index} for {file_meta['name']}")

                                total_sent += len(chunk_data)
                                self._update_progress(transfer_id, total_sent, time.time() - started)
                                chunk_index += 1

                    # Send end of file marker
                    conn.sendall(struct.pack("!II", 0xFFFFFFFF, 0))
                    ack = _recv_json_line(conn)
                    if not ack.get("ok"):
                        raise RuntimeError(ack.get("error", f"Receiver error on {file_meta['name']}"))

                # Send end of session marker
                _send_json_line(conn, {"type": "session_end"})
                _recv_json_line(conn)

            # Remove transferred files from outbox queue upon successful completion
            self._cleanup_outbox_files(files)

            with self._lock:
                t = self.transfers[transfer_id]
                t["status"] = "completed"
                t["ended_at"] = time.time()
                t["bytes_sent"] = t["bytes_total"]
                elapsed = max(t["ended_at"] - t["started_at"], 0.001)
                t["speed_mbps"] = (t["bytes_total"] / elapsed) / (1024 * 1024)
                t["eta_seconds"] = 0

        except Exception as exc:
            with self._lock:
                t = self.transfers[transfer_id]
                if isinstance(exc, TransferCancelled):
                    t["status"] = "cancelled"
                    t["error"] = str(exc)
                else:
                    t["status"] = "failed"
                    t["error"] = str(exc)
                t["ended_at"] = time.time()

    def receive_files_from_peer(self, conn: socket.socket, peer_ip: str) -> None:
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, SOCKET_BUFFER_SIZE)
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, SOCKET_BUFFER_SIZE)
        conn.settimeout(TRANSFER_TIMEOUT)

        session = _recv_json_line(conn)
        if session.get("type") != "session_start":
            _send_json_line(conn, {"ok": False, "error": "Invalid protocol start."})
            return

        allowed, error = self.can_accept(peer_ip, session.get("pin", ""))
        if not allowed:
            _send_json_line(conn, {"ok": False, "error": error})
            return

        self.add_allowed_ip(peer_ip)
        _send_json_line(conn, {"ok": True})

        transfer_id = str(uuid.uuid4())
        session_files = session.get("files", [])
        total_expected = sum(int(f.get("size", 0)) for f in session_files)
        total_bytes_received = 0

        with self._lock:
            self.receiving_transfers[transfer_id] = {
                "id": transfer_id,
                "peer_ip": peer_ip,
                "status": "running",
                "created_at": time.time(),
                "started_at": time.time(),
                "ended_at": None,
                "bytes_total": total_expected,
                "bytes_received": 0,
                "speed_mbps": 0.0,
                "eta_seconds": None,
                "files": [{"name": f.get("name"), "size": int(f.get("size", 0))} for f in session_files],
                "error": "",
                "cancelled": False,
            }
            self.cancel_flags[transfer_id] = False

        try:
            while True:
                msg = _recv_json_line(conn)
                if msg.get("type") == "session_end":
                    _send_json_line(conn, {"ok": True})
                    break
                if msg.get("type") != "file_start":
                    raise RuntimeError("Invalid file start message.")

                if self.is_transfer_cancelled(transfer_id):
                    raise TransferCancelled("Receiving cancelled by user.")

                file_name = os.path.basename(msg["name"])
                expected_size = int(msg["size"])
                written_bytes = 0
                temp_path = TMP_DIR / f"{uuid.uuid4()}_{file_name}.part"

                try:
                    with temp_path.open("wb") as fh:
                        if expected_size > 0:
                            buf = memoryview(bytearray(262144))
                            while written_bytes < expected_size:
                                if self.is_transfer_cancelled(transfer_id):
                                    raise TransferCancelled("Receiving cancelled by user.")

                                header = _recv_exact(conn, 8)
                                chunk_index, length = struct.unpack("!II", header)
                                if chunk_index == 0xFFFFFFFF and length == 0:
                                    break

                                rem = length
                                while rem > 0:
                                    if self.is_transfer_cancelled(transfer_id):
                                        raise TransferCancelled("Receiving cancelled by user.")
                                    n = conn.recv_into(buf[:min(rem, 262144)])
                                    if n == 0:
                                        raise ConnectionError(f"Connection lost while receiving {file_name}")
                                    fh.write(buf[:n])
                                    rem -= n
                                    written_bytes += n
                                    total_bytes_received += n

                                self._update_receiving_progress(transfer_id, peer_ip, file_name, written_bytes, expected_size)
                                self._update_receiving_transfer(transfer_id, total_bytes_received)

                        # Read EOF marker
                        header = _recv_exact(conn, 8)
                        eof_index, eof_length = struct.unpack("!II", header)
                        if eof_index != 0xFFFFFFFF or eof_length != 0:
                            raise RuntimeError("Invalid end of file marker")

                    if written_bytes != expected_size:
                        raise RuntimeError(
                            f"Size mismatch for {file_name}: expected {expected_size}, got {written_bytes}"
                        )

                    from .config import INBOX_DIR
                    safe_name = os.path.basename(file_name)
                    dest_path = INBOX_DIR / safe_name
                    counter = 1
                    stem = Path(safe_name).stem
                    ext = Path(safe_name).suffix
                    while dest_path.exists():
                        dest_path = INBOX_DIR / f"{stem}_{counter}{ext}"
                        counter += 1
                    temp_path.replace(dest_path)
                    self._register_incoming_file(peer_ip, dest_path.name, dest_path, expected_size)
                    self._remove_receiving_progress(peer_ip, file_name)
                    _send_json_line(conn, {"ok": True})

                except Exception as e:
                    self._remove_receiving_progress(peer_ip, file_name)
                    if temp_path.exists():
                        try:
                            temp_path.unlink()
                        except OSError:
                            pass
                    _send_json_line(conn, {"ok": False, "error": str(e)})
                    raise

        except Exception as exc:
            with self._lock:
                self._clear_receiving_progress(transfer_id)
                transfer = self.receiving_transfers.get(transfer_id)
                if transfer:
                    if isinstance(exc, TransferCancelled):
                        transfer["status"] = "cancelled"
                        transfer["error"] = str(exc)
                    else:
                        transfer["status"] = "failed"
                        transfer["error"] = str(exc)
                    transfer["ended_at"] = time.time()
            return

        with self._lock:
            self._clear_receiving_progress(transfer_id)
            transfer = self.receiving_transfers.get(transfer_id)
            if transfer:
                transfer["status"] = "completed"
                transfer["ended_at"] = time.time()
                transfer["bytes_received"] = transfer["bytes_total"]
                elapsed = max(transfer["ended_at"] - transfer["started_at"], 0.001)
                transfer["speed_mbps"] = (transfer["bytes_total"] / elapsed) / (1024 * 1024)
                transfer["eta_seconds"] = 0

    def get_outbox_file(self, file_id: str) -> dict | None:
        with self._lock:
            info = self.uploaded_files.get(file_id)
            if not info:
                return None
            if not Path(info["stored_path"]).is_file():
                return None
            return dict(info)

    def remove_outbox_file(self, file_id: str) -> bool:
        with self._lock:
            file_info = self.uploaded_files.get(file_id)
            if not file_info:
                return False
            stored_path = Path(file_info["stored_path"])
            if stored_path.exists():
                stored_path.unlink()
            del self.uploaded_files[file_id]
            return True

    def remove_inbox_file(self, identifier: str) -> bool:
        safe_name = os.path.basename(identifier)
        from .config import INBOX_DIR
        disk_file = INBOX_DIR / safe_name
        removed = False
        with self._lock:
            if identifier in self.incoming_files:
                file_meta = self.incoming_files.pop(identifier)
                file_path = Path(file_meta["stored_path"])
                if file_path.exists() and file_path.is_file():
                    try:
                        file_path.unlink()
                    except OSError:
                        pass
                removed = True
            for file_id, file_meta in list(self.incoming_files.items()):
                if file_meta["name"] == safe_name or file_meta["name"] == identifier or file_id == identifier:
                    file_path = Path(file_meta["stored_path"])
                    if file_path.exists() and file_path.is_file():
                        try:
                            file_path.unlink()
                        except OSError:
                            pass
                    del self.incoming_files[file_id]
                    removed = True
        if disk_file.exists() and disk_file.is_file():
            try:
                disk_file.unlink()
                removed = True
            except OSError:
                pass
        return removed

    def clear_all_inbox(self) -> int:
        count = 0
        with self._lock:
            for file_id, file_meta in list(self.incoming_files.items()):
                file_path = Path(file_meta["stored_path"])
                if file_path.exists() and file_path.is_file():
                    try:
                        file_path.unlink()
                        count += 1
                    except OSError:
                        pass
                del self.incoming_files[file_id]
        self.purge_temp_storage()
        return count

    def prune_expired_inbox(self, max_age_seconds: int = 600) -> int:
        """Automatically remove received files older than max_age_seconds only if enabled in settings"""
        if not self.settings.get("auto_delete_inbox", False):
            return 0
        now = time.time()
        removed = 0
        with self._lock:
            for file_id, file_meta in list(self.incoming_files.items()):
                created = file_meta.get("created_at", now)
                if now - created > max_age_seconds:
                    file_path = Path(file_meta["stored_path"])
                    if file_path.exists() and file_path.is_file():
                        try:
                            file_path.unlink()
                        except OSError:
                            pass
                    del self.incoming_files[file_id]
                    removed += 1
        if removed:
            self.purge_temp_storage()
        return removed

    def clear_all_outbox(self) -> int:
        count = 0
        with self._lock:
            for file_id, file_info in list(self.uploaded_files.items()):
                stored_path = Path(file_info["stored_path"])
                if stored_path.exists() and stored_path.is_file():
                    try:
                        stored_path.unlink()
                        count += 1
                    except OSError:
                        pass
                del self.uploaded_files[file_id]
        self.purge_temp_storage()
        return count

    def purge_temp_storage(self) -> int:
        """Purge any orphan or unreferenced temporary files from TMP_DIR to free up Mac disk storage."""
        reclaimed_bytes = 0
        with self._lock:
            active_paths = set()
            for meta in self.uploaded_files.values():
                try:
                    active_paths.add(Path(meta["stored_path"]).resolve())
                except Exception:
                    pass
            for meta in self.incoming_files.values():
                try:
                    active_paths.add(Path(meta["stored_path"]).resolve())
                except Exception:
                    pass

        try:
            for p in TMP_DIR.glob("*"):
                if p.is_file():
                    try:
                        resolved = p.resolve()
                        if resolved not in active_paths:
                            reclaimed_bytes += p.stat().st_size
                            p.unlink()
                    except OSError:
                        pass
        except Exception:
            pass
        return reclaimed_bytes
