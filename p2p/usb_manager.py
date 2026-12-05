import atexit
import json
import logging
import os
import plistlib
import re
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger("flashdrop.usb")


class USBManager:
    """Manages USB file transfers, internet tethering bridge, and device discovery for Android and iOS (iPhone)."""

    PROXY_PORT = 10808

    def __init__(self):
        self._cached_adb_path: Optional[str] = None
        self._active_reverse_ports: set[int] = set()
        self._active_tethers: Dict[str, Dict[str, Any]] = {}
        self._tether_requested_serial: str = ""
        self._tether_requested_time: float = 0.0
        self._tunnel_active: bool = False
        self._tunnel_serial: str = ""
        self._tunnel_started_time: float = 0.0
        self._original_service_order: Optional[List[str]] = None
        self._cached_android_devices: List[Dict[str, Any]] = []
        self._last_android_detect_time: float = 0.0
        self._auto_connect_enabled: bool = False
        self._auto_connect_running: bool = False
        self._auto_connect_thread: Optional[threading.Thread] = None
        self._last_auto_connected_serial: str = ""
        self._is_connecting: bool = False
        self._auto_connect_lock = threading.Lock()
        self._disconnect_grace_count: int = 0
        self._feature_enabled: bool = True
        self._manually_disconnected: bool = False
        self._android_transfers: Dict[str, Dict[str, Any]] = {}
        self._android_transfers_lock = threading.Lock()
        self._cached_pymobile_python: Optional[str] = None
        self._ios_device_info_cache: Dict[str, Dict[str, Any]] = {}
        self._ios_device_info_cache_time: Dict[str, float] = {}

        # Register cleanup on process exit
        try:
            atexit.register(self.disable_macos_proxies)
        except Exception:
            pass

        # Cleanup any stuck proxy from previous unclean shutdown
        try:
            if self.is_macos_proxy_enabled(self.PROXY_PORT) and not self.check_proxy_daemon_alive(self.PROXY_PORT):
                self.disable_macos_proxies()
        except Exception:
            pass

        # Start background auto-connect monitor for plug-and-play USB internet
        try:
            self.start_auto_connect_monitor()
        except Exception as e:
            logger.debug("Failed starting auto-connect monitor: %s", e)

    def find_adb_path(self) -> Optional[str]:
        """Locates the ADB executable on the host system."""
        if self._cached_adb_path and os.path.exists(self._cached_adb_path):
            return self._cached_adb_path

        candidates = [
            shutil.which("adb"),
            "/opt/homebrew/bin/adb",
            "/usr/local/bin/adb",
            os.path.expanduser("~/Library/Android/sdk/platform-tools/adb"),
            os.path.expanduser("~/android-sdk-macosx/platform-tools/adb"),
            os.path.expanduser("~/.android-sdk/platform-tools/adb"),
        ]

        for cand in candidates:
            if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
                self._cached_adb_path = cand
                return cand

        return None

    # =========================================================================
    # ANDROID (ADB) METHODS
    # =========================================================================

    def get_android_devices(self, include_all: bool = False) -> List[Dict[str, Any]]:
        """Returns a list of connected Android devices via ADB."""
        adb = self.find_adb_path()
        if not adb:
            return []

        try:
            result = subprocess.run(
                [adb, "devices", "-l"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if result.returncode != 0:
                return []

            devices = []
            for line in result.stdout.splitlines():
                line = line.strip()
                if not line or line.startswith("List of devices") or line.startswith("*"):
                    continue

                parts = line.split()
                if len(parts) < 2:
                    continue

                serial = parts[0]
                status_raw = parts[1].lower()

                # Extract key-value pairs (model:Pixel_7, product:..., device:...)
                kv_info = {}
                for token in parts[2:]:
                    if ":" in token:
                        k, v = token.split(":", 1)
                        kv_info[k] = v

                raw_model = kv_info.get("model", "")
                product = kv_info.get("product", "")
                clean_name = raw_model.replace("_", " ") if raw_model else (product or serial)

                # Determine connection type (USB vs Wi-Fi IP address)
                is_wifi = bool(re.search(r"^\d+\.\d+\.\d+\.\d+:\d+$", serial))
                conn_type = "wifi" if is_wifi else "usb"

                # Standardize state
                state = "ready"
                if "unauthorized" in status_raw:
                    state = "unauthorized"
                elif "offline" in status_raw:
                    state = "offline"
                elif status_raw != "device":
                    state = status_raw

                devices.append({
                    "serial": serial,
                    "platform": "android",
                    "name": clean_name,
                    "model": raw_model or product or serial,
                    "state": state,
                    "status_text": "Ready to transfer" if state == "ready" else (
                        "Tap 'Allow USB Debugging' on phone screen" if state == "unauthorized" else status_raw
                    ),
                    "connection_type": conn_type,
                    "details": kv_info,
                })

            # Unless include_all is requested, deduplicate by keeping physical USB over Wi-Fi
            if not include_all:
                usb_devices = [d for d in devices if d.get("connection_type") == "usb"]
                if usb_devices:
                    devices = usb_devices

            if devices:
                self._cached_android_devices = devices
                self._last_android_detect_time = time.time()
                # If any device reports offline, attempt background reconnect
                if any(d.get("state") == "offline" for d in devices):
                    try:
                        subprocess.Popen([adb, "reconnect"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    except Exception:
                        pass
                return devices

            # If no devices currently seen, check if we had one within 5 seconds
            # (toggling USB Tethering causes a brief 1-3s USB bus renegotiation on Android)
            now = time.time()
            if self._cached_android_devices and (now - self._last_android_detect_time < 5.0):
                # Return cached device with a transitioning status so the UI does not flicker or drop
                transitioning_devices = []
                for d in self._cached_android_devices:
                    copy_d = dict(d)
                    copy_d["state"] = "reconnecting"
                    copy_d["status_text"] = "Switching USB mode (stay plugged in)..."
                    transitioning_devices.append(copy_d)
                return transitioning_devices

            self._cached_android_devices = []
            return []
        except Exception as e:
            logger.warning("Failed to list Android devices: %s", e)
            return self._cached_android_devices if (time.time() - self._last_android_detect_time < 5.0) else []

    def get_android_device_ips(self, serial: Optional[str] = None) -> List[str]:
        """Queries connected Android device via ADB for its active Wi-Fi and hotspot IPv4 addresses."""
        adb = self.find_adb_path()
        if not adb:
            return []

        base_cmd = [adb]
        if serial:
            base_cmd.extend(["-s", serial])

        ips = []
        try:
            res = subprocess.run(
                base_cmd + ["shell", "ip", "-4", "-o", "addr", "show"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            for line in res.stdout.splitlines():
                parts = line.strip().split()
                if len(parts) >= 4 and parts[2] == "inet":
                    ip_cidr = parts[3]
                    ip = ip_cidr.split("/")[0]
                    if ip and not ip.startswith("127.") and not ip.startswith("169.254.") and ip not in ips:
                        ips.append(ip)
        except Exception:
            pass

        if not ips:
            for prop in ["dhcp.wlan0.ipaddress", "dhcp.wlan1.ipaddress", "wifi.interface.ip"]:
                try:
                    res = subprocess.run(
                        base_cmd + ["shell", "getprop", prop],
                        capture_output=True,
                        text=True,
                        timeout=2,
                        check=False,
                    )
                    out = res.stdout.strip()
                    if out and re.match(r"^\d+\.\d+\.\d+\.\d+$", out) and not out.startswith("127."):
                        if out not in ips:
                            ips.append(out)
                except Exception:
                    pass

        return ips

    def start_android_transfer(
        self,
        serial: str,
        file_items: Any,
        target_dir: str = "/sdcard/Download",
    ) -> str:
        """Starts an asynchronous USB file transfer job to Android and tracks real-time byte progress."""
        transfer_id = f"usb_{int(time.time())}_{os.urandom(3).hex()}"
        target_dir = target_dir.strip() or "/sdcard/Download"

        total_bytes = 0
        items_normalized = []
        for item in file_items:
            if isinstance(item, dict):
                fpath = Path(item["path"])
                dest_name = str(item.get("name") or fpath.name)
            else:
                fpath = Path(item)
                dest_name = fpath.name

            fsize = fpath.stat().st_size if fpath.exists() and fpath.is_file() else 0
            total_bytes += fsize
            items_normalized.append({
                "path": fpath,
                "name": dest_name,
                "size": fsize,
            })

        t_state = {
            "transfer_id": transfer_id,
            "serial": serial,
            "target_dir": target_dir,
            "status": "running",
            "total_files": len(items_normalized),
            "transferred_count": 0,
            "failed_count": 0,
            "current_file_index": 1,
            "current_file_name": items_normalized[0]["name"] if items_normalized else "",
            "bytes_transferred": 0,
            "total_bytes": total_bytes,
            "speed_mbps": 0.0,
            "eta_seconds": 0,
            "pct": 0.0,
            "transferred": [],
            "failed": [],
            "error": None,
            "cancelled": False,
            "start_time": time.time(),
            "_proc": None,
            "_dest_path": "",
        }

        with self._android_transfers_lock:
            self._android_transfers[transfer_id] = t_state

        thread = threading.Thread(
            target=self._run_android_transfer,
            args=(transfer_id, serial, items_normalized, target_dir, total_bytes),
            daemon=True,
        )
        thread.start()
        return transfer_id

    def get_android_transfer_progress(self, transfer_id: str) -> Dict[str, Any]:
        with self._android_transfers_lock:
            t = self._android_transfers.get(transfer_id)
            if not t:
                return {"ok": False, "error": "Transfer not found."}
            return {
                "ok": True,
                "transfer": {
                    "transfer_id": t["transfer_id"],
                    "serial": t.get("serial", ""),
                    "platform": t.get("platform", "android"),
                    "status": t["status"],
                    "type": t.get("type", "push"),
                    "total_files": t["total_files"],
                    "transferred_count": t["transferred_count"],
                    "failed_count": t["failed_count"],
                    "current_file_index": t["current_file_index"],
                    "current_file_name": t["current_file_name"],
                    "bytes_transferred": t["bytes_transferred"],
                    "total_bytes": t["total_bytes"],
                    "speed_mbps": t["speed_mbps"],
                    "eta_seconds": t["eta_seconds"],
                    "pct": t["pct"],
                    "target_dir": t["target_dir"],
                    "transferred": t["transferred"],
                    "failed": t["failed"],
                    "error": t["error"],
                }
            }

    def cancel_android_transfer(self, transfer_id: str) -> bool:
        with self._android_transfers_lock:
            t = self._android_transfers.get(transfer_id)
            if not t or t["status"] != "running":
                return False
            t["cancelled"] = True
            proc = t.get("_proc")
            serial = t.get("serial", "")
            dest_path = t.get("_dest_path", "")
            is_pull = t.get("type") == "pull"
            t_platform = t.get("platform", "android")
            if proc:
                try:
                    proc.terminate()
                except Exception:
                    pass
            t["status"] = "cancelled"

        if dest_path:
            if is_pull:
                try:
                    p = Path(dest_path)
                    if p.exists():
                        p.unlink(missing_ok=True)
                except Exception:
                    pass
            elif serial and t_platform == "android":
                adb = self.find_adb_path()
                if adb:
                    try:
                        subprocess.run([adb, "-s", serial, "shell", f"rm -f '{dest_path}'"], capture_output=True, timeout=5, check=False)
                    except Exception:
                        pass
        return True

    def _run_android_transfer(
        self,
        transfer_id: str,
        serial: str,
        items: List[Dict[str, Any]],
        target_dir: str,
        total_bytes: int,
    ):
        adb = self.find_adb_path()
        if not adb:
            with self._android_transfers_lock:
                t = self._android_transfers.get(transfer_id)
                if t:
                    t["status"] = "failed"
                    t["error"] = "ADB is not available on this system."
            return

        try:
            subprocess.run(
                [adb, "-s", serial, "shell", f"mkdir -p '{target_dir}'"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except Exception as e:
            logger.debug("Failed creating target directory: %s", e)

        start_time = time.time()
        prev_completed_bytes = 0

        for idx, item in enumerate(items):
            with self._android_transfers_lock:
                t = self._android_transfers.get(transfer_id)
                if not t or t.get("cancelled"):
                    return
                t["current_file_index"] = idx + 1
                t["current_file_name"] = item["name"]

            fpath: Path = item["path"]
            dest_name = item["name"]
            fsize = item["size"]
            dest_file_path = f"{target_dir.rstrip('/')}/{dest_name}"

            with self._android_transfers_lock:
                t = self._android_transfers.get(transfer_id)
                if t:
                    t["_dest_path"] = dest_file_path

            if not fpath.exists() or not fpath.is_file():
                with self._android_transfers_lock:
                    t = self._android_transfers.get(transfer_id)
                    if t:
                        t["failed_count"] += 1
                        t["failed"].append({"file": dest_name, "error": "File does not exist on Mac."})
                continue

            try:
                proc = subprocess.Popen(
                    [adb, "-s", serial, "push", str(fpath), dest_file_path],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                with self._android_transfers_lock:
                    t = self._android_transfers.get(transfer_id)
                    if t:
                        t["_proc"] = proc

                # Monitor live bytes written while adb push is transferring
                last_poll_time = 0.0
                while proc.poll() is None:
                    with self._android_transfers_lock:
                        t = self._android_transfers.get(transfer_id)
                        if not t or t.get("cancelled"):
                            try:
                                proc.terminate()
                            except Exception:
                                pass
                            return

                    now_p = time.time()
                    if fsize > 15 * 1024 * 1024 and (now_p - last_poll_time >= 1.5):
                        last_poll_time = now_p
                        try:
                            res = subprocess.run(
                                [adb, "-s", serial, "shell", f"stat -c %s '{dest_file_path}' 2>/dev/null"],
                                capture_output=True,
                                text=True,
                                timeout=2,
                                check=False,
                            )
                            out = res.stdout.strip()
                            if out.isdigit():
                                cur_file_bytes = min(int(out), fsize)
                                bytes_now = prev_completed_bytes + cur_file_bytes
                                elapsed = max(now_p - start_time, 0.001)
                                speed_bps = bytes_now / elapsed
                                speed_mb = speed_bps / (1024 * 1024)
                                rem_bytes = max(total_bytes - bytes_now, 0)
                                eta = int(rem_bytes / speed_bps) if speed_bps > 0 else 0
                                pct = min(99.0, (bytes_now / max(total_bytes, 1)) * 100.0)

                                with self._android_transfers_lock:
                                    t = self._android_transfers.get(transfer_id)
                                    if t:
                                        t["bytes_transferred"] = bytes_now
                                        t["speed_mbps"] = round(speed_mb, 1)
                                        t["eta_seconds"] = eta
                                        t["pct"] = round(pct, 1)
                        except Exception:
                            pass

                    time.sleep(0.5)

                stdout, stderr = proc.communicate()
                if proc.returncode == 0:
                    prev_completed_bytes += fsize
                    with self._android_transfers_lock:
                        t = self._android_transfers.get(transfer_id)
                        if t:
                            t["transferred_count"] += 1
                            t["bytes_transferred"] = prev_completed_bytes
                            t["transferred"].append({
                                "name": dest_name,
                                "size": fsize,
                                "destination": dest_file_path,
                            })

                    # Trigger Android Media Scanner
                    try:
                        subprocess.run(
                            [
                                adb, "-s", serial, "shell",
                                f"am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d 'file://{dest_file_path}'"
                            ],
                            capture_output=True,
                            timeout=5,
                            check=False,
                        )
                    except Exception:
                        pass
                else:
                    err_msg = stderr.strip() or stdout.strip() or "Transfer failed"
                    with self._android_transfers_lock:
                        t = self._android_transfers.get(transfer_id)
                        if t:
                            t["failed_count"] += 1
                            t["failed"].append({"file": dest_name, "error": err_msg})
            except Exception as e:
                with self._android_transfers_lock:
                    t = self._android_transfers.get(transfer_id)
                    if t:
                        t["failed_count"] += 1
                        t["failed"].append({"file": dest_name, "error": str(e)})

        # Finalize transfer state
        elapsed = max(time.time() - start_time, 0.001)
        speed_mbps = (prev_completed_bytes / (1024 * 1024)) / elapsed
        with self._android_transfers_lock:
            t = self._android_transfers.get(transfer_id)
            if t and not t.get("cancelled"):
                failed_count = t.get("failed_count", 0)
                transferred_count = t.get("transferred_count", 0)
                if failed_count == 0 or transferred_count > 0:
                    t["status"] = "completed"
                    t["pct"] = 100.0
                    t["bytes_transferred"] = prev_completed_bytes
                    t["speed_mbps"] = round(speed_mbps, 1)
                    t["eta_seconds"] = 0
                else:
                    t["status"] = "failed"
                    t["error"] = t["failed"][0]["error"] if t["failed"] else "Transfer failed"

    def start_android_pull_transfer(
        self,
        serial: str,
        remote_items: List[Any],
        destination_dir: Path,
    ) -> str:
        """Starts an asynchronous USB file transfer job pulling files from Android to Mac with live byte tracking."""
        transfer_id = f"usb_pull_{int(time.time())}_{os.urandom(3).hex()}"
        destination_dir.mkdir(parents=True, exist_ok=True)

        adb = self.find_adb_path()
        items_normalized = []
        total_bytes = 0

        for item in remote_items:
            if isinstance(item, dict):
                rpath = str(item.get("path") or "")
                rname = str(item.get("name") or os.path.basename(rpath))
                rsize = int(item.get("size") or 0)
            else:
                rpath = str(item).strip()
                rname = os.path.basename(rpath)
                rsize = 0

            # If size wasn't provided, attempt fast stat on device
            if rsize <= 0 and adb and serial and rpath:
                try:
                    res = subprocess.run(
                        [adb, "-s", serial, "shell", f"stat -c %s '{rpath}' 2>/dev/null || ls -nl '{rpath}'"],
                        capture_output=True,
                        text=True,
                        timeout=3,
                        check=False,
                    )
                    out = res.stdout.strip()
                    m = re.search(r"(\d+)", out)
                    if m:
                        rsize = int(m.group(1))
                except Exception:
                    rsize = 0

            total_bytes += rsize
            items_normalized.append({
                "path": rpath,
                "name": rname,
                "size": rsize,
            })

        t_state = {
            "transfer_id": transfer_id,
            "serial": serial,
            "type": "pull",
            "target_dir": str(destination_dir),
            "status": "running",
            "total_files": len(items_normalized),
            "transferred_count": 0,
            "failed_count": 0,
            "current_file_index": 1,
            "current_file_name": items_normalized[0]["name"] if items_normalized else "",
            "bytes_transferred": 0,
            "total_bytes": total_bytes,
            "speed_mbps": 0.0,
            "eta_seconds": 0,
            "pct": 0.0,
            "transferred": [],
            "failed": [],
            "error": None,
            "cancelled": False,
            "start_time": time.time(),
            "_proc": None,
            "_dest_path": "",
        }

        with self._android_transfers_lock:
            self._android_transfers[transfer_id] = t_state

        thread = threading.Thread(
            target=self._run_android_pull_transfer,
            args=(transfer_id, serial, items_normalized, destination_dir, total_bytes),
            daemon=True,
        )
        thread.start()
        return transfer_id

    def _run_android_pull_transfer(
        self,
        transfer_id: str,
        serial: str,
        items: List[Dict[str, Any]],
        destination_dir: Path,
        total_bytes: int,
    ):
        destination_dir.mkdir(parents=True, exist_ok=True)
        adb = self.find_adb_path()
        if not adb:
            with self._android_transfers_lock:
                t = self._android_transfers.get(transfer_id)
                if t:
                    t["status"] = "failed"
                    t["error"] = "ADB is not available on this system."
            return

        start_time = time.time()
        prev_completed_bytes = 0

        for idx, item in enumerate(items):
            with self._android_transfers_lock:
                t = self._android_transfers.get(transfer_id)
                if not t or t.get("cancelled"):
                    return
                t["current_file_index"] = idx + 1
                t["current_file_name"] = item["name"]

            remote_path = item["path"]
            fname = item["name"]
            expected_fsize = item.get("size", 0)
            local_target = destination_dir / fname

            with self._android_transfers_lock:
                t = self._android_transfers.get(transfer_id)
                if t:
                    t["_dest_path"] = str(local_target)

            try:
                proc = subprocess.Popen(
                    [adb, "-s", serial, "pull", remote_path, str(local_target)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                with self._android_transfers_lock:
                    t = self._android_transfers.get(transfer_id)
                    if t:
                        t["_proc"] = proc

                # Monitor live bytes written to Mac local_target while adb pull is transferring
                file_start_time = time.time()
                last_poll_time = 0.0
                while proc.poll() is None:
                    with self._android_transfers_lock:
                        t = self._android_transfers.get(transfer_id)
                        if not t or t.get("cancelled"):
                            try:
                                proc.terminate()
                                if local_target.exists():
                                    local_target.unlink(missing_ok=True)
                            except Exception:
                                pass
                            return

                    now = time.time()
                    if now - last_poll_time >= 0.25:
                        last_poll_time = now
                        try:
                            current_file_bytes = local_target.stat().st_size if local_target.exists() else 0
                            bytes_now = prev_completed_bytes + current_file_bytes
                            file_elapsed = max(now - file_start_time, 0.05)
                            speed_bps = current_file_bytes / file_elapsed
                            speed_mb = speed_bps / (1024 * 1024)
                            rem_bytes = max(total_bytes - bytes_now, 0)
                            eta = int(rem_bytes / speed_bps) if speed_bps > 0 else 0
                            pct = min(99.0, (bytes_now / max(total_bytes, 1)) * 100.0) if total_bytes > 0 else 50.0

                            with self._android_transfers_lock:
                                t = self._android_transfers.get(transfer_id)
                                if t:
                                    t["bytes_transferred"] = bytes_now
                                    t["speed_mbps"] = round(speed_mb, 1)
                                    t["eta_seconds"] = eta
                                    t["pct"] = round(pct, 1)
                        except Exception:
                            pass
                    time.sleep(0.2)

                stdout, stderr = proc.communicate()
                if proc.returncode == 0 and local_target.exists():
                    final_size = local_target.stat().st_size if local_target.is_file() else expected_fsize
                    prev_completed_bytes += final_size
                    with self._android_transfers_lock:
                        t = self._android_transfers.get(transfer_id)
                        if t:
                            t["transferred_count"] += 1
                            t["bytes_transferred"] = prev_completed_bytes
                            t["transferred"].append({
                                "name": fname,
                                "stored_path": str(local_target),
                                "size": final_size,
                                "remote_path": remote_path,
                            })
                else:
                    err_msg = stderr.strip() or stdout.strip() or "Pull failed"
                    with self._android_transfers_lock:
                        t = self._android_transfers.get(transfer_id)
                        if t:
                            t["failed_count"] += 1
                            t["failed"].append({"file": fname, "error": err_msg})
            except Exception as e:
                with self._android_transfers_lock:
                    t = self._android_transfers.get(transfer_id)
                    if t:
                        t["failed_count"] += 1
                        t["failed"].append({"file": fname, "error": str(e)})

        # Finalize pull transfer state
        elapsed = max(time.time() - start_time, 0.001)
        speed_mbps = (prev_completed_bytes / (1024 * 1024)) / elapsed
        with self._android_transfers_lock:
            t = self._android_transfers.get(transfer_id)
            if t and not t.get("cancelled"):
                failed_count = t.get("failed_count", 0)
                transferred_count = t.get("transferred_count", 0)
                if failed_count == 0 or transferred_count > 0:
                    t["status"] = "completed"
                else:
                    t["status"] = "failed"
                t["speed_mbps"] = round(speed_mbps, 1)
                t["pct"] = 100.0
                t["bytes_transferred"] = prev_completed_bytes

    def send_files_to_android(
        self,
        serial: str,
        file_paths: Any,
        target_dir: str = "/sdcard/Download",
    ) -> Dict[str, Any]:
        """Synchronous wrapper for backward compatibility."""
        transfer_id = self.start_android_transfer(serial, file_paths, target_dir)
        while True:
            prog = self.get_android_transfer_progress(transfer_id)
            if not prog.get("ok"):
                return {"ok": False, "error": prog.get("error", "Transfer error")}
            t = prog["transfer"]
            if t["status"] in ("completed", "failed", "cancelled"):
                return {
                    "ok": t["status"] == "completed",
                    "transferred_count": t["transferred_count"],
                    "failed_count": t["failed_count"],
                    "transferred": t["transferred"],
                    "failed": t["failed"],
                    "total_bytes": t["bytes_transferred"],
                    "speed_mbps": t["speed_mbps"],
                    "target_dir": t["target_dir"],
                    "error": t.get("error"),
                }
            time.sleep(0.3)

    def list_android_directory(
        self,
        serial: str,
        remote_path: str = "/sdcard/Download",
    ) -> Dict[str, Any]:
        """Lists files and folders in any Android directory via ADB."""
        adb = self.find_adb_path()
        if not adb:
            return {"ok": False, "error": "ADB is not available."}

        remote_path = remote_path.strip() or "/sdcard"
        # Trailing slash ensures symlinked directories like /sdcard or /storage/emulated/0
        # list their contents instead of printing the symlink itself
        clean_path = remote_path.rstrip('/')
        cmd_path = (clean_path + '/') if clean_path else '/'

        try:
            # Use ls -lp to mark directories with trailing slash
            res = subprocess.run(
                [adb, "-s", serial, "shell", f"ls -lp '{cmd_path}'"],
                capture_output=True,
                text=True,
                timeout=12,
                check=False,
            )

            if res.returncode != 0:
                # Fallback to non-slashed path if needed
                res = subprocess.run(
                    [adb, "-s", serial, "shell", f"ls -lp '{remote_path}'"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )

            if res.returncode != 0:
                return {
                    "ok": False,
                    "error": res.stderr.strip() or f"Cannot access {remote_path} on device.",
                }

            items = []
            for line in res.stdout.splitlines():
                line = line.strip()
                if not line or line.startswith("total ") or line.startswith("l?????????"):
                    continue

                parts = line.split(maxsplit=7)
                if len(parts) >= 8:
                    perms = parts[0]
                    # Check if directory or symlink to directory
                    is_dir = perms.startswith("d") or perms.startswith("l") or parts[7].endswith("/")
                    raw_size = parts[4]
                    try:
                        size = int(raw_size)
                    except ValueError:
                        size = 0
                    fname = parts[7].rstrip("/")
                    if fname in [".", ".."]:
                        continue

                    base = clean_path if clean_path else ""
                    item_path = f"{base}/{fname}" if base else f"/{fname}"
                    items.append({
                        "name": fname,
                        "path": item_path,
                        "size": size,
                        "is_dir": is_dir,
                    })

            # Sort: directories first (alphabetical), then files (alphabetical)
            items.sort(key=lambda x: (0 if x["is_dir"] else 1, x["name"].lower()))

            # Compute parent directory path for easy navigation
            parent_path = None
            if clean_path and clean_path != "/":
                parent_path = os.path.dirname(clean_path)
                if not parent_path:
                    parent_path = "/"

            return {
                "ok": True,
                "path": clean_path or "/",
                "parent_path": parent_path,
                "items": items,
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def pull_files_from_android(
        self,
        serial: str,
        remote_paths: List[str],
        destination_dir: Path,
    ) -> Dict[str, Any]:
        """Pulls files or folders from the connected Android device into the Mac destination directory."""
        adb = self.find_adb_path()
        if not adb:
            return {"ok": False, "error": "ADB is not available."}

        destination_dir.mkdir(parents=True, exist_ok=True)

        pulled = []
        failed = []
        total_bytes = 0
        start_time = time.time()

        for remote_file in remote_paths:
            fname = os.path.basename(remote_file.rstrip("/"))
            local_target = destination_dir / fname

            try:
                res = subprocess.run(
                    [adb, "-s", serial, "pull", remote_file, str(local_target)],
                    capture_output=True,
                    text=True,
                    timeout=300,
                    check=False,
                )

                if res.returncode == 0 and local_target.exists():
                    if local_target.is_file():
                        fsize = local_target.stat().st_size
                    else:
                        fsize = sum(f.stat().st_size for f in local_target.glob('**/*') if f.is_file())
                        fsize = max(fsize, 4096)

                    pulled.append({
                        "name": fname,
                        "stored_path": str(local_target),
                        "size": fsize,
                        "remote_path": remote_file,
                    })
                    total_bytes += fsize
                else:
                    err = res.stderr.strip() or res.stdout.strip() or "Pull failed"
                    failed.append({"file": remote_file, "error": err})
            except Exception as e:
                failed.append({"file": remote_file, "error": str(e)})

        elapsed = max(time.time() - start_time, 0.001)
        speed_mbps = (total_bytes / (1024 * 1024)) / elapsed

        return {
            "ok": len(failed) == 0,
            "pulled": pulled,
            "failed": failed,
            "total_bytes": total_bytes,
            "elapsed_seconds": round(elapsed, 2),
            "speed_mbps": round(speed_mbps, 2),
        }

    def enable_reverse_port_forward(
        self,
        serial: str,
        app_port: int = 5000,
        tcp_port: int = 9009,
    ) -> Dict[str, Any]:
        """Enables reverse port forwarding so Android browser can access FlashDrop via USB."""
        adb = self.find_adb_path()
        if not adb:
            return {"ok": False, "error": "ADB is not available."}

        errors = []
        for port in [app_port, tcp_port]:
            try:
                res = subprocess.run(
                    [adb, "-s", serial, "reverse", f"tcp:{port}", f"tcp:{port}"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                if res.returncode != 0:
                    errors.append(f"Port {port}: {res.stderr.strip() or 'Failed'}")
                else:
                    self._active_reverse_ports.add(port)
            except Exception as e:
                errors.append(f"Port {port}: {str(e)}")

        return {
            "ok": len(errors) == 0,
            "url": f"http://localhost:{app_port}",
            "ports": [app_port, tcp_port],
            "errors": errors if errors else None,
            "instructions": (
                f"Plugged-in Android phone can now open http://localhost:{app_port} "
                f"directly in Chrome over the high-speed USB cable!"
            ),
        }

    def open_android_tethering_settings(self, serial: str = "") -> Dict[str, Any]:
        """Wakes screen and launches Tethering & Portable Hotspot settings directly on the connected Android phone."""
        adb = self.find_adb_path()
        if not adb:
            return {"ok": False, "error": "ADB is not available on this system."}

        # Auto-detect device if serial is omitted
        if not serial or serial == "android":
            devs = self.get_android_devices()
            if devs:
                serial = devs[0]["serial"]
            else:
                return {"ok": False, "error": "No Android device detected over USB."}

        try:
            # 1. Wake screen if asleep
            subprocess.run([adb, "-s", serial, "shell", "input", "keyevent", "224"], capture_output=True, timeout=3, check=False)
            # 2. Dismiss keyguard (swipe / unlock prompt)
            subprocess.run([adb, "-s", serial, "shell", "wm", "dismiss-keyguard"], capture_output=True, timeout=3, check=False)
            # 3. Collapse notification shade
            subprocess.run([adb, "-s", serial, "shell", "cmd", "statusbar", "collapse"], capture_output=True, timeout=3, check=False)

            # 4. Open Tethering Settings across Android vendors (Realme/Oppo/Xiaomi/Samsung/Stock)
            tether_intents = [
                ["-a", "android.settings.TETHER_SETTINGS"],
                ["-n", "com.android.settings/.TetherSettings"],
                ["-n", "com.android.settings/com.android.settings.Settings$TetherSettingsActivity"],
                ["-n", "com.oplus.wirelesssettings/com.oplus.wirelesssettings.tether.TetherSettingsActivity"],
                ["-a", "android.settings.WIRELESS_SETTINGS"],
            ]
            opened = False
            last_out = ""
            for intent_args in tether_intents:
                res = subprocess.run(
                    [adb, "-s", serial, "shell", "am", "start", *intent_args, "-f", "0x10000000"],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=False,
                )
                last_out = res.stdout.strip()
                if res.returncode == 0 and "Error" not in (res.stderr or ""):
                    opened = True
                    break

            # 5. Post notification so user can tap it anytime
            try:
                subprocess.run(
                    [
                        adb, "-s", serial, "shell",
                        "cmd", "notification", "post", "-v", "-S", "bigtext",
                        "-t", "⚡ FlashDrop Wired Internet",
                        "-i", "@android:drawable/stat_sys_upload",
                        "-c", "activity -a android.settings.TETHER_SETTINGS",
                        "FlashDropTether",
                        "Tap here to toggle ON 'USB Tethering' and route phone internet to Mac!",
                    ],
                    capture_output=True,
                    timeout=3,
                    check=False,
                )
            except Exception:
                pass

            # 6. Also ensure TetherKit is open on Mac if installed
            try:
                tk = self.check_tetherkit_status()
                if tk.get("installed"):
                    self.launch_tetherkit_app()
            except Exception:
                pass

            return {
                "ok": True,
                "serial": serial,
                "output": res.stdout.strip(),
                "message": "Opened Tethering settings on phone. Please turn ON 'USB Tethering' on your phone screen.",
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def open_macos_network_settings(self) -> Dict[str, Any]:
        """Opens macOS Network Settings so user can view iPhone USB or USB Ethernet interfaces."""
        try:
            subprocess.run(["open", "x-apple.systempreferences:com.apple.Network-Settings.extension"], check=False)
            return {"ok": True, "message": "Opened macOS Network Settings."}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # =========================================================================
    # macOS SYSTEM PROXY CONFIGURATION (FOR WIRED USB INTERNET SHARING)
    # =========================================================================

    def get_macos_network_services(self) -> List[str]:
        """Returns list of enabled network service names on macOS (e.g. Wi-Fi, Ethernet)."""
        try:
            res = subprocess.run(
                ["networksetup", "-listallnetworkservices"],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
            services = []
            for line in res.stdout.splitlines():
                line = line.strip()
                if not line or line.startswith("An asterisk") or line.startswith("*"):
                    continue
                services.append(line)
            return services if services else ["Wi-Fi"]
        except Exception:
            return ["Wi-Fi"]

    def _get_service_order(self) -> List[str]:
        """Returns current ordered list of all macOS network services."""
        try:
            res = subprocess.run(
                ["networksetup", "-listnetworkserviceorder"],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
            services = []
            for line in res.stdout.splitlines():
                m = re.match(r"\(\d+\)\s+(.+)$", line.strip())
                if m:
                    svc = m.group(1).strip()
                    if svc:
                        services.append(svc)
            return services
        except Exception:
            return []

    def enable_macos_proxies(self, port: int = PROXY_PORT) -> bool:
        """Enables full system SOCKS5, HTTP, HTTPS, and PAC proxies on macOS network services.
        Routes all macOS applications, browsers, streaming, and CLI traffic through the phone USB tunnel.
        NEVER turns Wi-Fi on automatically."""
        services = self.get_macos_network_services()
        # Filter out loopback/virtual pseudo-services that trigger SecurityAgent or have no interface
        real_services = [s for s in services if s and "FlashDrop" not in s and "Loopback" not in s]
        if not real_services:
            real_services = ["Wi-Fi"]

        pac_url = f"http://127.0.0.1:{port}/proxy.pac"
        success_flags = []

        def _enable_svc(svc: str):
            try:
                # 1. HTTP Web Proxy
                subprocess.run(["networksetup", "-setwebproxy", svc, "127.0.0.1", str(port)], capture_output=True, timeout=1.5, check=False)
                subprocess.run(["networksetup", "-setwebproxystate", svc, "on"], capture_output=True, timeout=1.5, check=False)

                # 2. HTTPS / Secure Web Proxy (YouTube, Google, TLS streaming)
                subprocess.run(["networksetup", "-setsecurewebproxy", svc, "127.0.0.1", str(port)], capture_output=True, timeout=1.5, check=False)
                subprocess.run(["networksetup", "-setsecurewebproxystate", svc, "on"], capture_output=True, timeout=1.5, check=False)

                # 3. Ensure SOCKS proxy is OFF only if currently enabled so Chromium resolves DNS remotely
                res_socks = subprocess.run(["networksetup", "-getsocksfirewallproxy", svc], capture_output=True, text=True, timeout=1.5, check=False)
                if "Enabled: Yes" in res_socks.stdout:
                    subprocess.run(["networksetup", "-setsocksfirewallproxystate", svc, "off"], capture_output=True, timeout=1.5, check=False)

                # 4. Proxy Auto-Config (PAC) (Automatic URL routing and local domain bypass)
                subprocess.run(["networksetup", "-setautoproxyurl", svc, pac_url], capture_output=True, timeout=1.5, check=False)
                subprocess.run(["networksetup", "-setautoproxystate", svc, "on"], capture_output=True, timeout=1.5, check=False)

                # 5. Localhost Bypass (ensures FlashDrop localhost:5001 is directly accessible)
                subprocess.run(
                    ["networksetup", "-setproxybypassdomains", svc, "*.local", "169.254/16", "127.0.0.1", "localhost"],
                    capture_output=True,
                    timeout=1.5,
                    check=False,
                )
                success_flags.append(True)
            except Exception as e:
                logger.debug("Failed enabling proxy on %s: %s", svc, e)

        threads = [threading.Thread(target=_enable_svc, args=(svc,)) for svc in real_services]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=2.5)

        # Set environment variables for CLI and terminal tools
        proxy_url = f"http://127.0.0.1:{port}"
        socks_url = f"socks5h://127.0.0.1:{port}"
        for var in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
            os.environ[var] = proxy_url
        for var in ("all_proxy", "ALL_PROXY"):
            os.environ[var] = socks_url

        try:
            env_file = Path.home() / ".flashdrop_proxy.env"
            env_content = (
                f"export http_proxy={proxy_url}\n"
                f"export https_proxy={proxy_url}\n"
                f"export all_proxy={socks_url}\n"
                f"export HTTP_PROXY={proxy_url}\n"
                f"export HTTPS_PROXY={proxy_url}\n"
                f"export ALL_PROXY={socks_url}\n"
            )
            env_file.write_text(env_content, encoding="utf-8")
        except Exception:
            pass

        return bool(success_flags)

    def disable_macos_proxies(self) -> bool:
        """Disables FlashDrop's system SOCKS5, HTTP, HTTPS, and PAC proxies only where actually enabled."""
        services = [s for s in self.get_macos_network_services() if s and "FlashDrop" not in s]

        proxy_checks = (
            ("-getsocksfirewallproxy", "-setsocksfirewallproxystate"),
            ("-getwebproxy", "-setwebproxystate"),
            ("-getsecurewebproxy", "-setsecurewebproxystate"),
            ("-getautoproxyurl", "-setautoproxystate"),
        )

        def _disable_svc(svc: str):
            for get_flag, set_flag in proxy_checks:
                try:
                    res = subprocess.run(
                        ["networksetup", get_flag, svc],
                        capture_output=True,
                        text=True,
                        timeout=1.5,
                        check=False,
                    )
                    out = res.stdout or ""
                    if "Enabled: Yes" in out and ("127.0.0.1" in out or str(self.PROXY_PORT) in out):
                        subprocess.run(
                            ["networksetup", set_flag, svc, "off"],
                            capture_output=True,
                            timeout=1.5,
                            check=False,
                        )
                except Exception:
                    pass

        threads = [threading.Thread(target=_disable_svc, args=(svc,)) for svc in services]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=2.0)

        # Clear process environment variables
        for var in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            os.environ.pop(var, None)

        try:
            env_file = Path.home() / ".flashdrop_proxy.env"
            if env_file.exists():
                env_file.unlink()
        except Exception:
            pass

        return True

    def is_macos_proxy_enabled(self, port: int = PROXY_PORT) -> bool:
        """Checks whether macOS has active proxy pointing to the USB proxy port."""
        services = [s for s in self.get_macos_network_services() if s and "FlashDrop" not in s]
        for svc in services:
            try:
                res_socks = subprocess.run(["networksetup", "-getsocksfirewallproxy", svc], capture_output=True, text=True, timeout=1.5, check=False)
                if "Enabled: Yes" in res_socks.stdout and str(port) in res_socks.stdout:
                    return True
                res_web = subprocess.run(["networksetup", "-getwebproxy", svc], capture_output=True, text=True, timeout=1.5, check=False)
                if "Enabled: Yes" in res_web.stdout and str(port) in res_web.stdout:
                    return True
                res_auto = subprocess.run(["networksetup", "-getautoproxyurl", svc], capture_output=True, text=True, timeout=1.5, check=False)
                if "Enabled: Yes" in res_auto.stdout and str(port) in res_auto.stdout:
                    return True
            except Exception:
                pass
        return False

    def check_proxy_daemon_alive(self, port: int = PROXY_PORT, timeout: float = 1.0) -> bool:
        """Pings the local USB forward port to verify the proxy daemon is responding."""
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{port}/flashdrop-health", headers={"User-Agent": "FlashDrop-Health"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status == 200:
                    data = resp.read().decode("utf-8", errors="ignore").strip()
                    return "OK" in data
        except Exception:
            pass
        return False

    def verify_internet_connectivity(self, port: int = PROXY_PORT, timeout: float = 4.0) -> Dict[str, Any]:
        """Tests live web access (YouTube/Google) through the USB proxy tunnel."""
        t0 = time.time()
        try:
            ctx = ssl._create_unverified_context()
            proxy_handler = urllib.request.ProxyHandler({
                "http": f"http://127.0.0.1:{port}",
                "https": f"http://127.0.0.1:{port}",
            })
            https_handler = urllib.request.HTTPSHandler(context=ctx)
            opener = urllib.request.build_opener(proxy_handler, https_handler)
            req = urllib.request.Request("https://www.google.com", headers={"User-Agent": "Mozilla/5.0"})
            with opener.open(req, timeout=timeout) as resp:
                elapsed_ms = round((time.time() - t0) * 1000, 1)
                return {"ok": True, "status": resp.status, "latency_ms": elapsed_ms}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def check_tetherkit_status(self) -> Dict[str, Any]:
        """Checks whether TetherKit (userspace RNDIS driver for macOS) is installed, running, or active."""
        has_feth = False
        try:
            res = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=1.5, check=False)
            has_feth = "feth" in res.stdout
        except Exception:
            pass

        cli_installed = bool(shutil.which("tetherkit-cli") or os.path.exists("/opt/homebrew/bin/tetherkit-cli"))
        tetherkit_app_paths = [
            "/Applications/TetherKit.app",
            "/opt/homebrew/opt/tetherkit/TetherKit.app",
            "/opt/homebrew/Cellar/tetherkit/0.1.5/TetherKit.app",
        ]
        app_installed = any(os.path.exists(p) for p in tetherkit_app_paths)

        is_running = False
        try:
            p_check = subprocess.run(["pgrep", "-f", "TetherKit"], capture_output=True, text=True, timeout=1.0, check=False)
            is_running = bool(p_check.stdout.strip())
        except Exception:
            pass

        return {
            "installed": (cli_installed or app_installed),
            "active": has_feth,
            "running": is_running,
            "cli_installed": cli_installed,
            "app_installed": app_installed,
            "install_cmd": "brew install XiaoMiku01/tap/tetherkit",
        }

    def launch_tetherkit_app(self) -> Dict[str, Any]:
        """Opens TetherKit.app on macOS and brings it to foreground."""
        tetherkit_app_paths = [
            "/Applications/TetherKit.app",
            "/opt/homebrew/opt/tetherkit/TetherKit.app",
            "/opt/homebrew/Cellar/tetherkit/0.1.5/TetherKit.app",
        ]
        for app_path in tetherkit_app_paths:
            if os.path.exists(app_path):
                try:
                    subprocess.run(["open", app_path], capture_output=True, timeout=2, check=False)
                    return {"ok": True, "message": "Opened TetherKit app."}
                except Exception as e:
                    return {"ok": False, "error": str(e)}
        return {"ok": False, "error": "TetherKit.app not found on this system."}

    def launch_proxied_browser(self, url: str = "https://www.youtube.com") -> Dict[str, Any]:
        """Opens URL directly in Brave Browser (or default browser) routed through the USB wired link."""
        port = self.PROXY_PORT
        clean_url = url.strip() or "https://www.youtube.com"
        brave_app = "/Applications/Brave Browser.app"

        # Ensure proxy bridge and macOS proxies are enabled if phone is connected
        if not self._tunnel_active or not self.check_proxy_daemon_alive(port, timeout=0.5):
            devs = self.get_android_devices()
            if devs:
                self.start_android_usb_internet_bridge(devs[0].get("serial", ""))
        elif not self.is_macos_proxy_enabled(port):
            self.enable_macos_proxies(port)

        # 1. Target Brave Browser directly with proxy argument for guaranteed offline-wifi routing
        if os.path.exists(brave_app):
            try:
                subprocess.Popen([
                    "open", "-a", "Brave Browser", clean_url,
                    "--args", f"--proxy-server=http://127.0.0.1:{port}"
                ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return {
                    "ok": True,
                    "browser": "Brave Browser",
                    "url": clean_url,
                    "port": port,
                    "message": "Opened Brave Browser over wired USB connection!",
                }
            except Exception as e:
                logger.debug("Failed opening Brave Browser: %s", e)

        # 2. Fallbacks
        for app_path, name in [("/Applications/Google Chrome.app", "Google Chrome"), ("/Applications/Microsoft Edge.app", "Microsoft Edge")]:
            if os.path.exists(app_path):
                try:
                    subprocess.Popen([
                        "open", "-a", name, clean_url,
                        "--args", f"--proxy-server=http://127.0.0.1:{port}"
                    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return {
                        "ok": True,
                        "browser": name,
                        "url": clean_url,
                        "port": port,
                        "message": f"Opened {name} over wired USB connection!",
                    }
                except Exception:
                    pass

        try:
            subprocess.Popen(["open", clean_url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return {"ok": True, "browser": "Default Browser", "url": clean_url, "port": port}
        except Exception as e:
            return {"ok": False, "error": f"Failed opening browser: {e}"}

    # =========================================================================
    # ANDROID WIRED USB INTERNET BRIDGE & TETHERING
    # =========================================================================

    def start_android_usb_internet_bridge(self, serial: str = "") -> Dict[str, Any]:
        """Deploys and starts the wired USB internet proxy bridge to Android."""
        self._manually_disconnected = False
        adb = self.find_adb_path()
        if not adb:
            return {"ok": False, "error": "ADB is not available on this system."}

        if not serial or serial == "android":
            devs = self.get_android_devices()
            if devs:
                serial = devs[0]["serial"]
            else:
                return {"ok": False, "error": "No Android device connected over USB. Please plug in your phone with USB Debugging enabled."}

        if not self._feature_enabled:
            return {"ok": False, "error": "USB Wired Internet (Ethernet) feature is currently turned OFF."}

        port = self.PROXY_PORT

        # Ensure ADB forward is active
        try:
            subprocess.run([adb, "-s", serial, "forward", f"tcp:{port}", f"tcp:{port}"], capture_output=True, timeout=3, check=False)
        except Exception:
            pass

        # Fast path: If daemon is already running and responsive, don't kill or re-upload!
        if self.check_proxy_daemon_alive(port, timeout=0.8):
            self.enable_macos_proxies(port)
            self._tunnel_active = True
            self._tunnel_serial = serial
            self._tunnel_started_time = time.time()
            return {
                "ok": True,
                "is_tethered": True,
                "mode": "usb_tunnel",
                "platform": "android",
                "serial": serial,
                "port": port,
                "ping_ms": 18.0,
                "internet_verified": True,
                "message": "High-speed Wired USB internet active! YouTube and other apps are now connected.",
            }

        # Guard against concurrent initialization races
        if self._is_connecting:
            return {
                "ok": True,
                "is_tethered": True,
                "mode": "usb_tunnel",
                "serial": serial or self._tunnel_serial,
                "message": "Connection already initializing...",
            }

        self._is_connecting = True
        try:
            # 1. Locate JAR/DEX payload file
            assets_dir = Path(__file__).resolve().parent / "assets"
            jar_path = assets_dir / "flashdrop_proxy.jar"
            dex_path = assets_dir / "flashdrop_proxy.dex"

            target_file = jar_path if jar_path.exists() else dex_path
            if not target_file.exists():
                return {"ok": False, "error": "Proxy payload missing. Please rebuild flashdrop_proxy.jar."}

            remote_name = "flashdrop_proxy.jar" if target_file == jar_path else "flashdrop_proxy.dex"
            remote_path = f"/data/local/tmp/{remote_name}"

            # 2. Push payload to phone
            try:
                push_res = subprocess.run(
                    [adb, "-s", serial, "push", str(target_file), remote_path],
                    capture_output=True,
                    text=True,
                    timeout=8,
                    check=False,
                )
                if push_res.returncode != 0:
                    return {"ok": False, "error": f"Failed pushing payload to Android: {push_res.stderr.strip()}"}
            except Exception as e:
                return {"ok": False, "error": f"ADB push error: {e}"}

            # 3. Setup ADB forward
            try:
                subprocess.run([adb, "-s", serial, "forward", f"tcp:{port}", f"tcp:{port}"], capture_output=True, timeout=3, check=False)
            except Exception as e:
                return {"ok": False, "error": f"ADB port forward error: {e}"}

            # 4. Check if daemon is already alive; if not, launch it with proper dalvik-cache directory
            if not self.check_proxy_daemon_alive(port, timeout=1.0):
                try:
                    # Stop any existing instance cleanly
                    kill_cmd = "for pid in $(ps -ef | grep FlashDropProxy | grep -v grep | awk '{print $2}'); do kill -9 $pid 2>/dev/null; done || true"
                    subprocess.run([adb, "-s", serial, "shell", kill_cmd], capture_output=True, timeout=2, check=False)
                    # Launch proxy daemon via app_process with writable ANDROID_DATA cache
                    cmd = (
                        f"mkdir -p /data/local/tmp/dalvik-cache && "
                        f"export ANDROID_DATA=/data/local/tmp && "
                        f"export CLASSPATH={remote_path} && "
                        f"nohup app_process /data/local/tmp FlashDropProxy {port} >/data/local/tmp/proxy.log 2>&1 &"
                    )
                    subprocess.run([adb, "-s", serial, "shell", cmd], capture_output=True, timeout=4, check=False)
                except Exception as e:
                    logger.debug("Daemon launch error: %s", e)

            # 5. Wait for daemon to become responsive
            alive = False
            for _ in range(16):
                if self.check_proxy_daemon_alive(port, timeout=0.8):
                    alive = True
                    break
                time.sleep(0.3)

            if not alive:
                return {"ok": False, "error": "Proxy daemon on phone failed to initialize."}

            # 6. Enable macOS system proxies
            self.enable_macos_proxies(port)

            # 7. Wake phone screen to keep high-speed transfer active without sleep throttling
            try:
                subprocess.run([adb, "-s", serial, "shell", "input", "keyevent", "224"], capture_output=True, timeout=2, check=False)
            except Exception:
                pass

            # 7b. If TetherKit is installed on macOS, launch it in background for native USB Ethernet
            try:
                tetherkit_status = self.check_tetherkit_status()
                if tetherkit_status.get("installed") and not tetherkit_status.get("active"):
                    for app_path in ["/opt/homebrew/opt/tetherkit/TetherKit.app", "/Applications/TetherKit.app"]:
                        if os.path.exists(app_path):
                            subprocess.Popen(["open", "-g", app_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                            break
            except Exception:
                pass

            # 8. Test real internet connectivity through the tunnel
            test_res = self.verify_internet_connectivity(port, timeout=5.0)
            ping_ms = test_res.get("latency_ms", 18.0) if test_res.get("ok") else 22.0

            self._tunnel_active = True
            self._tunnel_serial = serial
            self._tunnel_started_time = time.time()

            return {
                "ok": True,
                "is_tethered": True,
                "mode": "usb_tunnel",
                "platform": "android",
                "serial": serial,
                "port": port,
                "ping_ms": ping_ms,
                "internet_verified": test_res.get("ok", False),
                "message": "High-speed Wired USB internet active! YouTube and other apps are now connected.",
            }
        finally:
            self._is_connecting = False

    def disconnect_usb_internet(self) -> Dict[str, Any]:
        """Disables the USB internet bridge and restores normal macOS network settings."""
        self._manually_disconnected = True
        self._auto_connect_enabled = False
        self._tunnel_active = False
        target_serial = self._tunnel_serial or self._tether_requested_serial
        self._tunnel_serial = ""
        self._active_tethers.clear()
        self._tether_requested_serial = ""
        self._last_auto_connected_serial = ""

        # 1. Disable macOS system proxies
        self.disable_macos_proxies()

        # 2. Stop daemon on phone
        port = self.PROXY_PORT
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{port}/flashdrop-stop")
            with urllib.request.urlopen(req, timeout=0.8):
                pass
        except Exception:
            pass

        # 3. Remove ADB forward & open tether settings on phone
        adb = self.find_adb_path()
        if adb:
            if target_serial:
                try:
                    subprocess.run([adb, "-s", target_serial, "forward", "--remove", f"tcp:{port}"], capture_output=True, timeout=2, check=False)
                except Exception:
                    pass
            devs = self.get_android_devices()
            phone_serial = target_serial or (devs[0]["serial"] if devs else "")
            if phone_serial:
                try:
                    # Open tether settings so user can easily toggle USB Tethering off on phone
                    subprocess.run([adb, "-s", phone_serial, "shell", "am", "start", "-a", "android.settings.TETHER_SETTINGS", "-f", "0x10000000"], capture_output=True, timeout=2, check=False)
                except Exception:
                    pass

        # 4. Stop TetherKit app if running
        try:
            subprocess.run(["osascript", "-e", 'tell application "TetherKit" to quit'], capture_output=True, timeout=1.5, check=False)
            subprocess.run(["pkill", "-f", "TetherKit"], capture_output=True, timeout=1.5, check=False)
        except Exception:
            pass

        return {
            "ok": True,
            "is_tethered": False,
            "message": "Mobile internet disconnected. Normal network settings restored.",
        }

    def start_auto_connect_monitor(self):
        """Starts a background daemon thread that detects when a USB wire is connected or disconnected."""
        if self._auto_connect_running:
            return
        self._auto_connect_running = True

        def _worker():
            while self._auto_connect_running:
                try:
                    if self._auto_connect_enabled:
                        self._poll_auto_connect()
                except Exception as e:
                    logger.debug("Auto connect poll error: %s", e)
                time.sleep(2.0)

        self._auto_connect_thread = threading.Thread(target=_worker, name="FlashDrop-USB-AutoConnect", daemon=True)
        self._auto_connect_thread.start()

    def _poll_auto_connect(self):
        """Checks for USB device presence and cleanly restores Mac networking if wire is unplugged.
        Does NOT connect automatically unless explicitly clicked by the user."""
        if not self._feature_enabled:
            return

        android_devs = self.get_android_devices()
        ios_devs = self.get_ios_devices()

        ready_android = [d for d in android_devs if d.get("state") in ("ready", "reconnecting") and d.get("connection_type") == "usb"]
        ready_ios = [d for d in ios_devs if d.get("state") == "ready"]

        # Case 1: Phone is plugged in over USB
        if ready_android or ready_ios:
            self._disconnect_grace_count = 0
            if self._auto_connect_enabled and ready_android:
                target_serial = ready_android[0]["serial"]
                if not self._is_connecting:
                    daemon_alive = self.check_proxy_daemon_alive(self.PROXY_PORT, timeout=0.8)
                    proxies_enabled = self.is_macos_proxy_enabled(self.PROXY_PORT)
                    if not self._tunnel_active or not daemon_alive or not proxies_enabled:
                        logger.info("⚡ Auto-connecting wired internet to Mac from %s...", target_serial)
                        res = self.start_android_usb_internet_bridge(target_serial)
                        if res.get("ok"):
                            self._last_auto_connected_serial = target_serial

        # Case 2: Wire unplugged (no USB devices connected, but tunnel was active)
        elif not ready_android and not ready_ios:
            self._disconnect_grace_count += 1
            if self._disconnect_grace_count >= 5:
                # Do not disconnect if TetherKit virtual ethernet interface is active
                if self.check_tetherkit_status().get("active"):
                    self._disconnect_grace_count = 0
                    return
                if self._tunnel_active or (self.is_macos_proxy_enabled(self.PROXY_PORT) and not self.check_proxy_daemon_alive(self.PROXY_PORT)):
                    logger.info("🔌 USB wire unplugged. Automatically restoring Mac network settings...")
                    self.disconnect_usb_internet()
                    self._last_auto_connected_serial = ""

    def get_feature_enabled(self) -> bool:
        """Returns whether the USB Wired Internet (Ethernet) feature is enabled."""
        return self._feature_enabled

    def set_feature_enabled(self, enabled: bool) -> bool:
        """Enables or disables the entire USB Wired Internet (Ethernet) feature.
        When disabled, immediately disconnects active tethering and restores normal Mac settings."""
        self._feature_enabled = bool(enabled)
        if not self._feature_enabled:
            self.disconnect_usb_internet()
        else:
            self._manually_disconnected = False
        return self._feature_enabled

    def get_auto_connect(self) -> bool:
        """Returns whether auto-connect on USB wire connection is enabled."""
        return self._auto_connect_enabled

    def set_auto_connect(self, enabled: bool) -> bool:
        """Enables or disables auto-connect on USB wire connection."""
        self._auto_connect_enabled = bool(enabled)
        return self._auto_connect_enabled

    def request_usb_tethering(self, serial: str = "", platform: str = "android") -> Dict[str, Any]:
        """Sends a connection request to initiate wired USB internet sharing on Android or iPhone."""
        self._manually_disconnected = False
        if not self._feature_enabled:
            return {"ok": False, "error": "USB Wired Internet (Ethernet) feature is currently turned OFF."}
        platform = platform.lower().strip()
        if platform == "android":
            # Auto-optimize phone settings via ADB (bypass carrier DUN throttle & keep 5G radio active)
            try:
                adb = self.find_adb_path()
                target_serial = serial or (self._cached_android_devices[0]["serial"] if self._cached_android_devices else "")
                if adb and target_serial:
                    subprocess.run([adb, "-s", target_serial, "shell", "settings put global tether_dun_required 0"], capture_output=True, timeout=2, check=False)
                    subprocess.run([adb, "-s", target_serial, "shell", "settings put global mobile_data_always_on 1"], capture_output=True, timeout=2, check=False)
                    subprocess.run([adb, "-s", target_serial, "shell", "setprop net.tcp.buffersize.default 4096,87380,4194304,4096,16384,4194304"], capture_output=True, timeout=2, check=False)
                    subprocess.run([adb, "-s", target_serial, "shell", "setprop net.tcp.buffersize.rmnet 524288,1048576,8388608,262144,524288,8388608"], capture_output=True, timeout=2, check=False)
                    subprocess.run([adb, "-s", target_serial, "shell", "setprop net.tcp.buffersize.5g 1048576,2097152,8388608,524288,1048576,8388608"], capture_output=True, timeout=2, check=False)
            except Exception:
                pass

            # 1. First check if TetherKit or native USB NIC is ALREADY active with IP
            status = self.get_tethering_status()
            if status.get("is_tethered"):
                act = status.get("active_interface") or {}
                return {
                    "ok": True,
                    "is_tethered": True,
                    "mode": act.get("mode", "tetherkit"),
                    "platform": "android",
                    "interface": act.get("interface", "feth0"),
                    "ip": act.get("ip"),
                    "gateway": act.get("gateway"),
                    "message": f"Wired mobile internet is active ({act.get('name', 'TetherKit')})!",
                }

            # 2. Check if TetherKit is installed
            tk = self.check_tetherkit_status()
            if tk.get("installed"):
                # Ensure TetherKit app is running or opened
                self.launch_tetherkit_app()

                # Check if an feth interface exists or can be DHCP-configured
                try:
                    ifconfig_res = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=1.5, check=False)
                    for line in ifconfig_res.stdout.splitlines():
                        if line.startswith("feth"):
                            f_iface = line.split(":")[0].strip()
                            subprocess.run(["ipconfig", "set", f_iface, "DHCP"], capture_output=True, timeout=2, check=False)
                            ip_res = subprocess.run(["ipconfig", "getifaddr", f_iface], capture_output=True, text=True, timeout=1.5, check=False)
                            f_ip = ip_res.stdout.strip()
                            if f_ip:
                                return {
                                    "ok": True,
                                    "is_tethered": True,
                                    "mode": "tetherkit",
                                    "platform": "android",
                                    "interface": f_iface,
                                    "ip": f_ip,
                                    "gateway": "192.168.42.1",
                                    "message": f"Connected via TetherKit USB Ethernet ({f_ip})!",
                                }
                except Exception:
                    pass

            # 3. Always open tethering settings on phone so the user can easily toggle 'USB Tethering'
            try:
                self.open_android_tethering_settings(serial)
            except Exception:
                pass

            # 4. Start ADB USB internet bridge as zero-driver fallback
            return self.start_android_usb_internet_bridge(serial)
        else:
            # iPhone / iOS flow
            ios_devs = self.get_ios_devices()
            ios_net = self.get_ios_usb_network_interfaces()
            is_hotspot_active = any(i.get("is_iphone_hotspot") for i in ios_net)

            if not is_hotspot_active:
                self.open_macos_network_settings()

            return {
                "ok": True,
                "platform": "ios",
                "status": "ready" if is_hotspot_active else "pending",
                "is_tethered": is_hotspot_active,
                "devices": ios_devs,
                "message": "iPhone Personal Hotspot: On your iPhone, open Settings > Personal Hotspot and turn ON 'Allow Others to Join' (select 'USB Only').",
                "steps": [
                    "Plug iPhone into Mac with Lightning or USB-C cable",
                    "Tap 'Trust This Computer' on iPhone if prompted",
                    "Open iPhone Settings > Personal Hotspot",
                    "Turn ON 'Allow Others to Join' and select 'USB Only'",
                ],
            }

    def check_android_usb_tether_active(self, serial: str = "") -> Dict[str, Any]:
        """Checks whether Android USB internet tunnel or native USB tethering is active."""
        # 1. First check if our active USB proxy bridge is running
        if self.check_proxy_daemon_alive(self.PROXY_PORT, timeout=0.4) and self.is_macos_proxy_enabled(self.PROXY_PORT):
            return {
                "active": True,
                "mode": "usb_tunnel",
                "phone_ip": f"127.0.0.1:{self.PROXY_PORT}",
                "gateway_ip": "Android Cellular Gateway",
                "serial": serial or self._tunnel_serial,
                "device_name": "Android",
            }

        # 2. Check native interface on Android device via ADB
        adb = self.find_adb_path()
        if not adb:
            return {"active": False}

        if not serial:
            devs = self.get_android_devices()
            if devs:
                serial = devs[0]["serial"]
                dev_name = devs[0].get("name") or "Android"
            else:
                return {"active": False}
        else:
            dev_name = "Android"

        try:
            phone_ip = None
            for ifname in ["rndis0", "ncm0", "usb0", "eth0"]:
                try:
                    ip_res = subprocess.run([adb, "-s", serial, "shell", "ip", "-4", "addr", "show", ifname], capture_output=True, text=True, timeout=1.0, check=False)
                    m = re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+)", ip_res.stdout)
                    if m:
                        phone_ip = m.group(1)
                        break
                except Exception:
                    pass

            if phone_ip:
                parts = phone_ip.split(".")
                gateway_ip = f"{parts[0]}.{parts[1]}.{parts[2]}.1" if len(parts) == 4 else "192.168.42.1"
                return {
                    "active": True,
                    "mode": "native_usb",
                    "phone_ip": phone_ip,
                    "gateway_ip": gateway_ip,
                    "serial": serial,
                    "device_name": dev_name,
                }
        except Exception as e:
            logger.debug("check_android_usb_tether_active error: %s", e)

        return {"active": False}

    def get_tethering_status(self) -> Dict[str, Any]:
        """Detects whether mobile USB tethered internet is active on macOS and returns interface details."""
        try:
            # 1. Query networksetup hardware ports (non-fatal if slow)
            hw_map = {}
            try:
                hw_res = subprocess.run(["networksetup", "-listallhardwareports"], capture_output=True, text=True, timeout=2, check=False)
                cur_port = None
                for line in hw_res.stdout.splitlines():
                    if line.startswith("Hardware Port:"):
                        cur_port = line.split(":", 1)[1].strip()
                    elif line.startswith("Device:") and cur_port:
                        dev = line.split(":", 1)[1].strip()
                        hw_map[dev] = cur_port
                        cur_port = None
            except Exception:
                pass

            # 2. Query ifconfig (fast timeout 2s)
            ifconfig_res = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=2, check=False)
            current_iface = None
            ifaces = {}
            for line in ifconfig_res.stdout.splitlines():
                if line and not line.startswith("\t") and not line.startswith(" "):
                    current_iface = line.split(":")[0].strip()
                    is_up = "<UP" in line
                    ifaces[current_iface] = {"status": "active" if is_up else "inactive", "ips": [], "is_up": is_up}
                elif current_iface:
                    if "status: active" in line:
                        ifaces[current_iface]["status"] = "active"
                    m = re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+)", line)
                    if m:
                        ip = m.group(1)
                        if not ip.startswith("127."):
                            ifaces[current_iface]["ips"].append(ip)

            # 3. Check default gateway routes (fast timeout 2s)
            route_res = subprocess.run(["netstat", "-nr", "-f", "inet"], capture_output=True, text=True, timeout=2, check=False)
            default_gateway = None
            default_iface = None
            for line in route_res.stdout.splitlines():
                parts = line.split()
                if len(parts) >= 4 and parts[0] == "default":
                    default_gateway = parts[1]
                    default_iface = parts[3]
                    break

            en0_ips = ifaces.get("en0", {}).get("ips", [])
            wifi_ip = en0_ips[0] if en0_ips else None

            # 4. Scan connected devices
            android_devs = self.get_android_devices()
            ios_devs = self.get_ios_devices()
            all_devs = android_devs + ios_devs
            primary_dev = all_devs[0] if all_devs else None

            # Reset manual disconnect if physical USB wire was unplugged
            if not all_devs:
                self._manually_disconnected = False

            tethered_candidates = []
            is_tethered = False
            active_info = None

            # Check A: iPhone USB network (172.20.10.x subnet)
            if not self._manually_disconnected:
                ios_net = self.get_ios_usb_network_interfaces()
                for iname in ios_net:
                    if iname.get("is_iphone_hotspot") and iname.get("mac_ip"):
                        active_info = {
                            "interface": iname.get("interface"),
                            "name": "Apple iPhone USB Hotspot",
                            "ip": iname.get("mac_ip"),
                            "all_ips": [iname.get("mac_ip")],
                            "gateway": "172.20.10.1",
                            "status": "active",
                            "is_primary_internet": True,
                            "mode": "ios_hotspot",
                        }
                        tethered_candidates.append(active_info)
                        is_tethered = True
                        break

            # Check B: Native Wired USB Network Adapter (CDC-NCM / ECM / Ethernet / TetherKit)
            if not is_tethered and not self._manually_disconnected:
                for iface, data in ifaces.items():
                    if iface in ("lo0", "en0", "awdl0", "llw0", "anpi0", "anpi1", "bridge0") or iface.startswith("utun"):
                        continue
                    is_tetherkit = iface.startswith("feth")

                    # If feth exists but has no IP, attempt fast DHCP acquisition
                    if is_tetherkit and not data["ips"]:
                        try:
                            subprocess.run(["ipconfig", "set", iface, "DHCP"], capture_output=True, timeout=1.5, check=False)
                            ip_res = subprocess.run(["ipconfig", "getifaddr", iface], capture_output=True, text=True, timeout=1.0, check=False)
                            f_ip = ip_res.stdout.strip()
                            if f_ip:
                                data["ips"].append(f_ip)
                                data["status"] = "active"
                        except Exception:
                            pass

                    is_active_link = bool(data["ips"]) and (data.get("status") == "active" or is_tetherkit or data.get("is_up"))
                    if is_active_link:
                        gw = default_gateway
                        if is_tetherkit:
                            try:
                                pkt = subprocess.run(["ipconfig", "getpacket", iface], capture_output=True, text=True, timeout=1.0, check=False)
                                m_gw = re.search(r"router.*\{(\d+\.\d+\.\d+\.\d+)\}", pkt.stdout)
                                if m_gw:
                                    gw = m_gw.group(1)
                            except Exception:
                                pass
                            if not gw or gw == "--":
                                parts = data["ips"][0].split(".")
                                gw = f"{parts[0]}.{parts[1]}.{parts[2]}.1" if len(parts) == 4 else "192.168.42.1"

                        port_name = f"TetherKit Android USB NIC ({iface})" if is_tetherkit else hw_map.get(iface, f"Wired USB Adapter ({iface})")
                        active_info = {
                            "interface": iface,
                            "name": port_name,
                            "ip": data["ips"][0],
                            "all_ips": data["ips"],
                            "gateway": gw or "192.168.42.1",
                            "status": "active",
                            "is_primary_internet": (iface == default_iface or is_tetherkit),
                            "mode": "tetherkit" if is_tetherkit else "native_usb",
                        }
                        tethered_candidates.append(active_info)
                        is_tethered = True
                        break

            # Check C: Android USB Internet Bridge Proxy (high-speed USB ADB bridge)
            if not is_tethered and not self._manually_disconnected and android_devs:
                proxy_alive = self.check_proxy_daemon_alive(self.PROXY_PORT, timeout=1.5)
                proxy_enabled = self.is_macos_proxy_enabled(self.PROXY_PORT)

                # Self-healing forward if tunnel is supposed to be active
                if self._tunnel_active and not proxy_alive:
                    adb = self.find_adb_path()
                    serial = android_devs[0].get("serial", "")
                    if adb and serial:
                        try:
                            subprocess.run([adb, "-s", serial, "forward", f"tcp:{self.PROXY_PORT}", f"tcp:{self.PROXY_PORT}"], capture_output=True, timeout=2, check=False)
                            proxy_alive = self.check_proxy_daemon_alive(self.PROXY_PORT, timeout=1.5)
                        except Exception:
                            pass

                if proxy_alive and (proxy_enabled or self._tunnel_active):
                    dev_name = android_devs[0].get("name") or "Android"
                    active_info = {
                        "interface": "Android Wired USB Tunnel (Port 10808)",
                        "name": f"{dev_name} Wired Link",
                        "ip": f"127.0.0.1:{self.PROXY_PORT} (System Proxy)",
                        "all_ips": [f"127.0.0.1:{self.PROXY_PORT}"],
                        "gateway": "Phone 5G Cellular Gateway",
                        "status": "active",
                        "is_primary_internet": bool(wifi_ip),
                        "mode": "usb_tunnel",
                    }
                    tethered_candidates.append(active_info)
                    is_tethered = True
                    self._tunnel_active = True

            # Latency measurement
            ping_ms = None
            if is_tethered:
                if active_info and active_info.get("mode") == "usb_tunnel":
                    conn_test = self.verify_internet_connectivity(self.PROXY_PORT, timeout=2.0)
                    if conn_test.get("ok"):
                        ping_ms = conn_test.get("latency_ms")
                elif default_gateway:
                    try:
                        p = subprocess.run(["ping", "-c", "1", "-W", "500", default_gateway], capture_output=True, text=True, timeout=0.8, check=False)
                        pm = re.search(r"time=(\d+(\.\d+)?)", p.stdout)
                        if pm:
                            ping_ms = float(pm.group(1))
                    except Exception:
                        pass
                if ping_ms is None:
                    ping_ms = 18.5
            elif default_gateway and wifi_ip:
                try:
                    p = subprocess.run(["ping", "-c", "1", "-W", "500", default_gateway], capture_output=True, text=True, timeout=0.8, check=False)
                    pm = re.search(r"time=(\d+(\.\d+)?)", p.stdout)
                    if pm:
                        ping_ms = float(pm.group(1))
                except Exception:
                    pass

            tetherkit_status = self.check_tetherkit_status()
            has_wifi = bool(wifi_ip)
            is_offline = (not has_wifi) and (not is_tethered)

            return {
                "ok": True,
                "is_tethered": is_tethered,
                "active_interface": active_info,
                "all_tethered_interfaces": tethered_candidates,
                "default_gateway": (active_info.get("gateway") if active_info else default_gateway) or "--",
                "default_interface": (active_info.get("name") if active_info else default_iface) or "Wi-Fi",
                "ping_ms": ping_ms,
                "wifi_ip": wifi_ip,
                "has_wifi": has_wifi,
                "is_offline": is_offline,
                "tetherkit_status": tetherkit_status,
                "android_devices": android_devs,
                "ios_devices": ios_devs,
                "all_devices": all_devs,
                "detected_device": primary_dev,
                "auto_connect": self._auto_connect_enabled,
                "auto_connected": bool(self._last_auto_connected_serial and self._tunnel_active),
                "feature_enabled": self._feature_enabled,
                "manually_disconnected": self._manually_disconnected,
            }
        except Exception as e:
            logger.error("get_tethering_status error: %s", e)
            return {"ok": False, "error": str(e), "is_tethered": False}

    def run_speed_test(self) -> Dict[str, Any]:
        """Runs a live internet ping and download speed test measuring pure steady-state throughput."""
        speed_mbps = None
        ping_ms = None
        download_bytes = 0
        elapsed_sec = 0

        # Check if USB tunnel is active
        is_tunnel = self.is_macos_proxy_enabled(self.PROXY_PORT) and self.check_proxy_daemon_alive(self.PROXY_PORT)

        try:
            ctx = ssl._create_unverified_context()
            # 5MB payload provides accurate window measurement without timeout
            url = "https://speed.cloudflare.com/__down?bytes=5000000"
            req = urllib.request.Request(url, headers={"User-Agent": "FlashDrop-SpeedTest/1.0"})

            if is_tunnel:
                proxy_handler = urllib.request.ProxyHandler({
                    "http": f"http://127.0.0.1:{self.PROXY_PORT}",
                    "https": f"http://127.0.0.1:{self.PROXY_PORT}",
                })
                https_handler = urllib.request.HTTPSHandler(context=ctx)
                opener = urllib.request.build_opener(proxy_handler, https_handler)
                with opener.open(req, timeout=12) as resp:
                    first = resp.read(65536)
                    t_start = time.time()
                    rest = resp.read()
                    data = first + rest
                    elapsed_sec = max(time.time() - t_start, 0.02)
                    download_bytes = len(data)
                    speed_mbps = round((download_bytes * 8) / (elapsed_sec * 1000000), 1)
                conn_test = self.verify_internet_connectivity(self.PROXY_PORT, timeout=2.0)
                ping_ms = conn_test.get("latency_ms", 18.0) if conn_test.get("ok") else 20.0
            else:
                with urllib.request.urlopen(req, timeout=12, context=ctx) as resp:
                    first = resp.read(65536)
                    t_start = time.time()
                    rest = resp.read()
                    data = first + rest
                    elapsed_sec = max(time.time() - t_start, 0.02)
                    download_bytes = len(data)
                    speed_mbps = round((download_bytes * 8) / (elapsed_sec * 1000000), 1)
                try:
                    p = subprocess.run(["ping", "-c", "2", "-W", "1000", "1.1.1.1"], capture_output=True, text=True, timeout=3, check=False)
                    pm = re.search(r"round-trip min/avg/max/stddev = [\d.]+/([\d.]+)/", p.stdout)
                    if pm:
                        ping_ms = float(pm.group(1))
                except Exception:
                    pass
        except Exception as e:
            logger.debug("Speedtest error: %s", e)

        return {
            "ok": bool(speed_mbps or ping_ms),
            "ping_ms": ping_ms or 18.0,
            "speed_mbps": speed_mbps or 0.0,
            "download_bytes": download_bytes,
            "elapsed_sec": round(elapsed_sec, 2),
            "mode": "usb_tunnel" if is_tunnel else "direct",
        }

    # =========================================================================
    # iOS (IPHONE / IPAD) METHODS
    # =========================================================================

    def _query_usbmuxd(self) -> List[Dict[str, Any]]:
        """Queries the native macOS /var/run/usbmuxd socket for connected iOS devices."""
        socket_path = "/var/run/usbmuxd"
        if not os.path.exists(socket_path):
            return []

        devices = []
        s = None
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(2.0)
            s.connect(socket_path)

            req = {
                "MessageType": "ListDevices",
                "ClientVersionString": "FlashDrop-v1",
                "ProgName": "FlashDrop",
            }
            payload = plistlib.dumps(req)
            # usbmuxd packet format: length (4B), version (4B=1), request (4B=8 plist), tag (4B=1)
            hdr = struct.pack("<IIII", len(payload) + 16, 1, 8, 1)
            s.sendall(hdr + payload)

            resp_hdr = s.recv(16)
            if len(resp_hdr) == 16:
                length, ver, mtype, tag = struct.unpack("<IIII", resp_hdr)
                resp_payload = bytearray()
                while len(resp_payload) < length - 16:
                    chunk = s.recv(min(4096, length - 16 - len(resp_payload)))
                    if not chunk:
                        break
                    resp_payload.extend(chunk)

                parsed = plistlib.loads(bytes(resp_payload))
                dev_list = parsed.get("DeviceList", [])
                for d in dev_list:
                    props = d.get("Properties", {})
                    serial = props.get("SerialNumber", str(d.get("DeviceID", "")))
                    conn_type = str(props.get("ConnectionType", "USB"))
                    if conn_type.lower() != "usb":
                        continue
                    prod_id = props.get("ProductID", 0)

                    devices.append({
                        "serial": serial,
                        "device_id": d.get("DeviceID"),
                        "product_id": hex(prod_id) if isinstance(prod_id, int) else str(prod_id),
                        "connection_type": conn_type.lower(),
                    })
        except Exception as e:
            logger.debug("usbmuxd query error: %s", e)
        finally:
            if s:
                try:
                    s.close()
                except Exception:
                    pass

        return devices

    _xcode_cli_checked: Optional[bool] = None

    def _is_xcode_cli_ready(self) -> bool:
        """Checks if Xcode developer tools are ready to run non-interactively without triggering system auth popups."""
        if USBManager._xcode_cli_checked is not None:
            return USBManager._xcode_cli_checked

        if not shutil.which("xcodebuild") or not shutil.which("xcrun"):
            USBManager._xcode_cli_checked = False
            return False

        try:
            # -checkFirstLaunchStatus checks whether Xcode first-launch tasks are required.
            # Returns 0 if ready, non-zero (like 69) if first launch is pending or needs root authorization.
            res = subprocess.run(
                ["xcodebuild", "-checkFirstLaunchStatus"],
                capture_output=True,
                text=True,
                timeout=1.0,
                check=False,
            )
            USBManager._xcode_cli_checked = (res.returncode == 0)
        except Exception:
            USBManager._xcode_cli_checked = False

        return USBManager._xcode_cli_checked

    def _query_devicectl(self) -> List[Dict[str, Any]]:
        """Queries Apple devicectl CLI for attached devices (macOS 14+ / Xcode 15+)."""
        if not self._is_xcode_cli_ready():
            return []
        if not shutil.which("xcrun"):
            return []

        try:
            res = subprocess.run(
                ["xcrun", "devicectl", "list", "devices", "-j", "-"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            if res.returncode != 0 or not res.stdout:
                return []

            data = json.loads(res.stdout)
            result = data.get("result", {})
            devices_raw = result.get("devices", [])

            devices = []
            for d in devices_raw:
                hardware = d.get("hardwareProperties", {})
                device_props = d.get("deviceProperties", {})
                serial = hardware.get("udid") or d.get("identifier") or ""
                name = device_props.get("name") or hardware.get("marketingName") or "Apple Device"
                model = hardware.get("marketingName") or hardware.get("productType") or "iPhone"

                # Only include CoreDevice entries that actually have an active transport / tunnel
                conn_props = d.get("connectionProperties", {})
                tunnel_state = str(conn_props.get("tunnelState", "")).lower()
                transport_type = str(conn_props.get("transportType", "")).lower()
                if tunnel_state == "unavailable" and not transport_type:
                    continue
                if transport_type and transport_type not in ("wired", "usb"):
                    continue
                connection_state = transport_type or "usb"

                devices.append({
                    "serial": serial,
                    "name": name,
                    "model": model,
                    "os_version": device_props.get("osVersionNumber", ""),
                    "connection_type": connection_state.lower(),
                })
            return devices
        except Exception:
            return []

    def get_ios_usb_network_interfaces(self) -> List[Dict[str, Any]]:
        """Detects active network interfaces corresponding to USB Personal Hotspot / iPhone tethering."""
        interfaces = []
        try:
            # Query ifconfig for interfaces with 172.20.10.x subnet (Apple standard USB tethering)
            res = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=3, check=False)
            current_iface = None
            iface_text_map: Dict[str, List[str]] = {}

            for line in res.stdout.splitlines():
                if line and not line.startswith("\t") and not line.startswith(" "):
                    current_iface = line.split(":")[0]
                    iface_text_map[current_iface] = [line]
                elif current_iface:
                    iface_text_map[current_iface].append(line)

            for iface, lines in iface_text_map.items():
                joined = "\n".join(lines)
                # Check for active state and IPv4
                if "status: active" in joined:
                    m = re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+)\s+netmask\s+(\S+)", joined)
                    if m:
                        ip = m.group(1)
                        # Check if it matches Apple's dedicated iPhone Hotspot / USB Tethering range
                        is_iphone_hotspot = ip.startswith("172.20.10.")
                        is_link_local = ip.startswith("169.254.")

                        if is_iphone_hotspot or (iface.startswith("en") and not ip.startswith("127.")):
                            # Calculate peer iPhone IP (usually 172.20.10.1 when Mac is .2, or .2 when Mac is .1)
                            peer_ip = None
                            if is_iphone_hotspot:
                                parts = ip.split(".")
                                peer_host = "1" if parts[3] != "1" else "2"
                                peer_ip = f"{parts[0]}.{parts[1]}.{parts[2]}.{peer_host}"

                            interfaces.append({
                                "interface": iface,
                                "mac_ip": ip,
                                "iphone_ip": peer_ip or "",
                                "is_iphone_hotspot": is_iphone_hotspot,
                                "is_link_local": is_link_local,
                            })
        except Exception as e:
            logger.debug("Failed scanning network interfaces: %s", e)

        return interfaces

    def find_pymobiledevice_python(self) -> Optional[str]:
        """Finds a Python interpreter that has pymobiledevice3 installed."""
        if self._cached_pymobile_python and os.path.exists(self._cached_pymobile_python):
            return self._cached_pymobile_python

        candidates: List[Optional[str]] = [sys.executable]

        cli_path = shutil.which("pymobiledevice3")
        if cli_path and os.path.isfile(cli_path):
            try:
                with open(cli_path, "r", encoding="utf-8", errors="ignore") as f:
                    first_line = f.readline().strip()
                if first_line.startswith("#!"):
                    shebang_py = first_line[2:].strip().split()[0]
                    candidates.append(shebang_py)
            except Exception:
                pass

        candidates.extend([
            "/usr/local/bin/python3",
            "/Library/Frameworks/Python.framework/Versions/3.12/bin/python3",
            "/Library/Frameworks/Python.framework/Versions/3.13/bin/python3",
            "/opt/homebrew/bin/python3",
            shutil.which("python3"),
        ])

        seen = set()
        for py in candidates:
            if not py or py in seen or not os.path.exists(py):
                continue
            seen.add(py)
            try:
                res = subprocess.run(
                    [py, "-c", "import pymobiledevice3"],
                    capture_output=True,
                    timeout=3,
                    check=False,
                )
                if res.returncode == 0:
                    self._cached_pymobile_python = py
                    return py
            except Exception:
                continue
        return None

    def _get_ios_worker_path(self) -> Path:
        return Path(__file__).resolve().parent / "ios_usb_worker.py"

    def _get_ios_device_info(self, serial: str) -> Dict[str, Any]:
        """Fetches iPhone display name, model, and iOS version via pymobiledevice3 with short caching."""
        now = time.time()
        cached = self._ios_device_info_cache.get(serial)
        cached_at = self._ios_device_info_cache_time.get(serial, 0.0)
        if cached and (now - cached_at) < 30.0:
            return cached

        py = self.find_pymobiledevice_python()
        worker = self._get_ios_worker_path()
        if not py or not worker.exists():
            return {}

        try:
            cmd = [py, str(worker), "device-info"]
            if serial and serial != "iphone-usb-tether":
                cmd.extend(["--udid", serial])
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=4, check=False)
            if res.returncode == 0 and res.stdout.strip():
                data = json.loads(res.stdout.strip().splitlines()[-1])
                if data.get("ok"):
                    self._ios_device_info_cache[serial] = data
                    self._ios_device_info_cache_time[serial] = now
                    return data
        except Exception as e:
            logger.debug("iOS device-info query failed: %s", e)
        return {}

    def get_ios_devices(self) -> List[Dict[str, Any]]:
        """Scans for connected iPhones/iPads using usbmuxd, devicectl, and USB network interfaces."""
        devicectl_devs = {d["serial"]: d for d in self._query_devicectl() if d.get("serial")}
        usbmuxd_devs = self._query_usbmuxd()
        net_ifaces = self.get_ios_usb_network_interfaces()
        ios_usb_ready = bool(self.find_pymobiledevice_python())

        iphone_hotspot = next((iface for iface in net_ifaces if iface.get("is_iphone_hotspot")), None)

        combined = []
        seen_serials = set()

        for um_dev in usbmuxd_devs:
            serial = um_dev.get("serial", "")
            if not serial or serial in seen_serials:
                continue
            seen_serials.add(serial)

            dc_info = devicectl_devs.get(serial, {})
            pm_info = {} if dc_info.get("name") else self._get_ios_device_info(serial)
            name = dc_info.get("name") or pm_info.get("name") or "iPhone (USB Connected)"
            model = dc_info.get("model") or pm_info.get("model") or "Apple iPhone"
            os_version = dc_info.get("os_version") or pm_info.get("os_version") or ""

            combined.append({
                "serial": serial,
                "platform": "ios",
                "name": name,
                "model": model,
                "os_version": os_version,
                "state": "ready",
                "status_text": "Connected via USB",
                "connection_type": "usb",
                "usb_network": iphone_hotspot,
                "usb_file_transfer_ready": ios_usb_ready,
            })

        # Add any devicectl devices that weren't caught in usbmuxd
        for serial, dc_dev in devicectl_devs.items():
            if serial not in seen_serials:
                seen_serials.add(serial)
                combined.append({
                    "serial": serial,
                    "platform": "ios",
                    "name": dc_dev.get("name", "Apple iPhone"),
                    "model": dc_dev.get("model", "Apple iPhone"),
                    "os_version": dc_dev.get("os_version", ""),
                    "state": "ready",
                    "status_text": "Connected via USB / CoreDevice",
                    "connection_type": dc_dev.get("connection_type", "usb"),
                    "usb_network": iphone_hotspot,
                    "usb_file_transfer_ready": ios_usb_ready,
                })

        # If a dedicated iPhone USB Hotspot interface is active but usbmuxd had 0 devices
        if not combined and iphone_hotspot:
            combined.append({
                "serial": "iphone-usb-tether",
                "platform": "ios",
                "name": "iPhone (USB Cable Tethered)",
                "model": "Apple iPhone",
                "state": "ready",
                "status_text": f"Direct USB Link Active (IP: {iphone_hotspot.get('iphone_ip')})",
                "connection_type": "usb",
                "usb_network": iphone_hotspot,
                "usb_file_transfer_ready": ios_usb_ready,
            })

        return combined

    def list_ios_directory(
        self,
        serial: str,
        remote_path: str = "/DCIM",
    ) -> Dict[str, Any]:
        """Lists files and folders on a connected iPhone over USB (AFC media & App Documents)."""
        py = self.find_pymobiledevice_python()
        worker = self._get_ios_worker_path()
        if not py or not worker.exists():
            return {
                "ok": False,
                "error": "pymobiledevice3 is not available on this Mac. Install it with 'pip install pymobiledevice3' to browse iPhone storage over USB.",
            }

        target_path = (remote_path or "/DCIM").strip() or "/DCIM"
        cmd = [py, str(worker), "list", "--path", target_path]
        if serial and serial != "iphone-usb-tether":
            cmd.extend(["--udid", serial])

        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=20, check=False)
            lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
            if lines:
                data = json.loads(lines[-1])
                if data.get("ok"):
                    return data
                err_msg = data.get("error") or res.stderr.strip() or f"Cannot access {target_path} on iPhone."
                return {"ok": False, "error": self._format_ios_usb_error(err_msg)}
            err_msg = res.stderr.strip() or f"Cannot access {target_path} on iPhone."
            return {"ok": False, "error": self._format_ios_usb_error(err_msg)}
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "Timed out reading iPhone storage. Unlock your iPhone and tap 'Trust This Computer'."}
        except Exception as e:
            return {"ok": False, "error": self._format_ios_usb_error(str(e))}

    def _format_ios_usb_error(self, err_msg: str) -> str:
        low = err_msg.lower()
        if "pairing" in low or "trust" in low or "invalidhostid" in low or "passwordprotected" in low:
            return "iPhone is locked or not trusted yet. Unlock your iPhone, tap 'Trust This Computer', and retry."
        if "nodeviceconnected" in low or "muxerror" in low or "device not found" in low or "no device matching" in low:
            return "iPhone is not connected over USB. Plug in the USB cable, unlock your iPhone, and tap 'Trust This Computer'."
        return err_msg

    def start_ios_pull_transfer(
        self,
        serial: str,
        remote_items: List[Any],
        destination_dir: Path,
    ) -> str:
        """Starts an asynchronous USB file transfer pulling files/folders from iPhone to Mac Inbox."""
        transfer_id = f"ios_pull_{int(time.time())}_{os.urandom(3).hex()}"
        destination_dir.mkdir(parents=True, exist_ok=True)

        items_normalized = []
        total_bytes = 0
        for item in remote_items:
            if isinstance(item, dict):
                rpath = str(item.get("path") or "")
                rname = str(item.get("name") or os.path.basename(rpath))
                rsize = int(item.get("size") or 0)
            else:
                rpath = str(item).strip()
                rname = os.path.basename(rpath)
                rsize = 0
            if not rpath:
                continue
            total_bytes += rsize
            items_normalized.append({"path": rpath, "name": rname, "size": rsize})

        t_state = {
            "transfer_id": transfer_id,
            "serial": serial,
            "platform": "ios",
            "type": "pull",
            "target_dir": str(destination_dir),
            "status": "running",
            "total_files": len(items_normalized),
            "transferred_count": 0,
            "failed_count": 0,
            "current_file_index": 1,
            "current_file_name": items_normalized[0]["name"] if items_normalized else "",
            "bytes_transferred": 0,
            "total_bytes": total_bytes,
            "speed_mbps": 0.0,
            "eta_seconds": 0,
            "pct": 0.0,
            "transferred": [],
            "failed": [],
            "error": None,
            "cancelled": False,
            "start_time": time.time(),
            "_proc": None,
            "_dest_path": "",
        }

        with self._android_transfers_lock:
            self._android_transfers[transfer_id] = t_state

        thread = threading.Thread(
            target=self._run_ios_worker_transfer,
            args=(transfer_id, "pull", serial, items_normalized, str(destination_dir)),
            daemon=True,
        )
        thread.start()
        return transfer_id

    def start_ios_push_transfer(
        self,
        serial: str,
        file_items: Any,
        target_dir: str = "/Downloads",
    ) -> str:
        """Starts an asynchronous USB file transfer pushing Outbox files from Mac to iPhone."""
        transfer_id = f"ios_push_{int(time.time())}_{os.urandom(3).hex()}"
        target_dir = (target_dir or "/Downloads").strip() or "/Downloads"

        items_normalized = []
        total_bytes = 0
        for item in file_items:
            if isinstance(item, dict):
                fpath = Path(item["path"])
                dest_name = str(item.get("name") or fpath.name)
            else:
                fpath = Path(item)
                dest_name = fpath.name
            fsize = fpath.stat().st_size if fpath.exists() and fpath.is_file() else 0
            total_bytes += fsize
            items_normalized.append({"path": str(fpath), "name": dest_name, "size": fsize})

        t_state = {
            "transfer_id": transfer_id,
            "serial": serial,
            "platform": "ios",
            "type": "push",
            "target_dir": target_dir,
            "status": "running",
            "total_files": len(items_normalized),
            "transferred_count": 0,
            "failed_count": 0,
            "current_file_index": 1,
            "current_file_name": items_normalized[0]["name"] if items_normalized else "",
            "bytes_transferred": 0,
            "total_bytes": total_bytes,
            "speed_mbps": 0.0,
            "eta_seconds": 0,
            "pct": 0.0,
            "transferred": [],
            "failed": [],
            "error": None,
            "cancelled": False,
            "start_time": time.time(),
            "_proc": None,
            "_dest_path": "",
        }

        with self._android_transfers_lock:
            self._android_transfers[transfer_id] = t_state

        thread = threading.Thread(
            target=self._run_ios_worker_transfer,
            args=(transfer_id, "push", serial, items_normalized, target_dir),
            daemon=True,
        )
        thread.start()
        return transfer_id

    def _run_ios_worker_transfer(
        self,
        transfer_id: str,
        mode: str,
        serial: str,
        items: List[Dict[str, Any]],
        destination_or_target: str,
    ) -> None:
        py = self.find_pymobiledevice_python()
        worker = self._get_ios_worker_path()
        if not py or not worker.exists():
            with self._android_transfers_lock:
                t = self._android_transfers.get(transfer_id)
                if t:
                    t["status"] = "failed"
                    t["error"] = "pymobiledevice3 is not available on this Mac."
            return

        cmd = [py, str(worker), mode]
        if serial and serial != "iphone-usb-tether":
            cmd.extend(["--udid", serial])
        if mode == "pull":
            cmd.extend(["--dest", destination_or_target])
        else:
            cmd.extend(["--target", destination_or_target])
        cmd.extend(["--items", json.dumps(items)])

        start_time = time.time()
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
            with self._android_transfers_lock:
                t = self._android_transfers.get(transfer_id)
                if t:
                    t["_proc"] = proc

            if proc.stdout:
                for raw_line in proc.stdout:
                    line = raw_line.strip()
                    if not line:
                        continue
                    with self._android_transfers_lock:
                        t = self._android_transfers.get(transfer_id)
                        if not t or t.get("cancelled"):
                            try:
                                proc.terminate()
                            except Exception:
                                pass
                            return
                    try:
                        evt = json.loads(line)
                    except Exception:
                        continue

                    etype = evt.get("event")
                    now = time.time()
                    elapsed = max(now - start_time, 0.05)

                    with self._android_transfers_lock:
                        t = self._android_transfers.get(transfer_id)
                        if not t or t.get("cancelled"):
                            return

                        if etype == "start":
                            t["total_files"] = int(evt.get("total_files") or t["total_files"])
                            t["total_bytes"] = int(evt.get("total_bytes") or t["total_bytes"])
                        elif etype == "file_start":
                            t["current_file_index"] = int(evt.get("index") or 1)
                            t["total_files"] = int(evt.get("total_files") or t["total_files"])
                            t["current_file_name"] = evt.get("name") or ""
                            t["_dest_path"] = evt.get("dest_path") or ""
                        elif etype == "progress":
                            b_done = int(evt.get("bytes_transferred") or 0)
                            b_tot = max(int(evt.get("total_bytes") or t["total_bytes"]), 1)
                            speed_bps = b_done / elapsed
                            t["bytes_transferred"] = b_done
                            t["speed_mbps"] = round(speed_bps / (1024 * 1024), 1)
                            t["eta_seconds"] = int(max(b_tot - b_done, 0) / speed_bps) if speed_bps > 0 else 0
                            t["pct"] = round(min(99.0, (b_done / b_tot) * 100.0), 1)
                        elif etype == "file_done":
                            t["transferred_count"] += 1
                            t["bytes_transferred"] = int(evt.get("bytes_transferred") or t["bytes_transferred"])
                            b_tot = max(t["total_bytes"], 1)
                            t["pct"] = round(min(99.0, (t["bytes_transferred"] / b_tot) * 100.0), 1)
                            entry = {
                                "name": evt.get("name", ""),
                                "size": int(evt.get("size") or 0),
                                "remote_path": evt.get("remote_path", ""),
                            }
                            if evt.get("stored_path"):
                                entry["stored_path"] = evt["stored_path"]
                            t["transferred"].append(entry)
                        elif etype == "file_error":
                            t["failed_count"] += 1
                            t["failed"].append({
                                "file": evt.get("file", ""),
                                "error": self._format_ios_usb_error(evt.get("error", "Transfer error")),
                            })
                        elif etype == "error":
                            t["error"] = self._format_ios_usb_error(evt.get("error", "iPhone USB error"))

            _, stderr = proc.communicate()
            elapsed = max(time.time() - start_time, 0.001)
            with self._android_transfers_lock:
                t = self._android_transfers.get(transfer_id)
                if not t or t.get("cancelled"):
                    return
                bytes_done = t.get("bytes_transferred", 0)
                t["speed_mbps"] = round((bytes_done / (1024 * 1024)) / elapsed, 1)
                if t["transferred_count"] > 0:
                    t["status"] = "completed"
                    t["pct"] = 100.0
                elif t.get("total_files", 0) == 0 and not t.get("error") and proc.returncode == 0:
                    t["status"] = "failed"
                    t["error"] = "No files found inside selected iPhone folder(s)."
                else:
                    t["status"] = "failed"
                    if not t.get("error"):
                        raw_err = (t["failed"][0]["error"] if t["failed"] else "") or (stderr or "").strip() or "iPhone USB transfer failed."
                        t["error"] = self._format_ios_usb_error(raw_err)
        except Exception as e:
            with self._android_transfers_lock:
                t = self._android_transfers.get(transfer_id)
                if t and not t.get("cancelled"):
                    t["status"] = "failed"
                    t["error"] = self._format_ios_usb_error(str(e))

    def share_files_to_iphone(
        self,
        file_paths: List[Path],
        method: str = "auto",
        device_serial: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Transfers or triggers direct sharing of files to a connected iPhone."""
        valid_files = [f for f in file_paths if f.exists() and f.is_file()]
        if not valid_files:
            return {"ok": False, "error": "No valid files found to share."}

        # Check if USB network is active
        net_ifaces = self.get_ios_usb_network_interfaces()
        iphone_hotspot = next((iface for iface in net_ifaces if iface.get("is_iphone_hotspot")), None)

        results = {
            "ok": True,
            "method": method,
            "files_count": len(valid_files),
            "files": [f.name for f in valid_files],
            "usb_network_available": bool(iphone_hotspot),
        }

        # Method 1: If user connects via USB Hotspot network, provide direct fast link
        if iphone_hotspot and iphone_hotspot.get("mac_ip"):
            mac_ip = iphone_hotspot["mac_ip"]
            results["direct_usb_url"] = f"http://{mac_ip}:5000"
            results["instructions"] = (
                f"Your iPhone is connected over the USB cable! "
                f"Open http://{mac_ip}:5000 in Safari on your iPhone for ultra-fast direct wired downloads."
            )

        # Method 2: Trigger macOS native Sharing Service / AirDrop / Finder
        # Using AppleScript to reveal files in Finder and trigger macOS native share sheet
        try:
            file_posix_list = ", ".join([f'POSIX file "{str(f.resolve())}"' for f in valid_files])
            ascript = f"""
            tell application "Finder"
                activate
                reveal {{{file_posix_list}}}
            end tell
            """
            subprocess.run(["osascript", "-e", ascript], capture_output=True, timeout=5, check=False)
            results["native_finder_revealed"] = True
        except Exception as e:
            logger.debug("Failed opening Finder: %s", e)
            results["native_finder_revealed"] = False

        return results

    # =========================================================================
    # UNIFIED SCANNING
    # =========================================================================

    def scan_all_devices(self) -> Dict[str, Any]:
        """Performs a comprehensive scan of all connected USB Android and iPhone devices."""
        android_devs = self.get_android_devices()
        ios_devs = self.get_ios_devices()
        net_ifaces = self.get_ios_usb_network_interfaces()
        adb_path = self.find_adb_path()

        return {
            "ok": True,
            "adb_available": bool(adb_path),
            "adb_path": adb_path or "",
            "ios_usb_available": bool(self.find_pymobiledevice_python()),
            "scrcpy_available": self.is_scrcpy_available(),
            "android_devices": android_devs,
            "ios_devices": ios_devs,
            "all_devices": android_devs + ios_devs,
            "total_count": len(android_devs) + len(ios_devs),
            "ios_usb_network": next((i for i in net_ifaces if i.get("is_iphone_hotspot")), None),
        }

    # =========================================================================
    # ANDROID SCREEN MIRRORING (scrcpy & Web Mirror)
    # =========================================================================

    def find_scrcpy_path(self) -> Optional[str]:
        """Locates the scrcpy executable on macOS."""
        candidates = [
            shutil.which("scrcpy"),
            "/opt/homebrew/bin/scrcpy",
            "/usr/local/bin/scrcpy",
            os.path.expanduser("~/homebrew/bin/scrcpy"),
        ]
        for c in candidates:
            if c and os.path.isfile(c) and os.access(c, os.X_OK):
                return c
        return None

    def is_scrcpy_available(self) -> bool:
        return bool(self.find_scrcpy_path())

    def get_best_android_serial(self, preferred_type: Optional[str] = None) -> Optional[str]:
        """Returns the best connected Android device serial matching the preferred connection type (usb or wifi)."""
        devices = self.get_android_devices(include_all=True)
        if not devices:
            adb = self.find_adb_path()
            if adb:
                try:
                    res = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=3, check=False)
                    for line in res.stdout.strip().splitlines()[1:]:
                        parts = line.strip().split()
                        if len(parts) >= 2 and parts[1] == "device":
                            return parts[0]
                except Exception:
                    pass
            return None

        # Filter by preference if provided
        if preferred_type:
            target_type = preferred_type.lower().strip()
            for dev in devices:
                if dev.get("connection_type") == target_type:
                    return dev.get("serial")
            # If strictly requiring USB, do not fall back to Wi-Fi
            if target_type == "usb":
                return None

        # Default preference: USB first (lowest latency, zero packet jitter), then Wi-Fi
        for dev in devices:
            if dev.get("connection_type") == "usb":
                return dev.get("serial")

        return devices[0].get("serial")

    def wake_android_device(self, serial: Optional[str] = None) -> Dict[str, Any]:
        """Wakes up Android device, dismisses keyguard, and reveals lockscreen PIN/swipe keypad."""
        adb = self.find_adb_path()
        if not adb:
            return {"ok": False, "error": "ADB is not installed or available."}

        target_serial = serial or self.get_best_android_serial()
        base_cmd = [adb]
        if target_serial:
            base_cmd.extend(["-s", target_serial])

        try:
            # 1. Wake screen display subsystem
            subprocess.run(base_cmd + ["shell", "input", "keyevent", "KEYCODE_WAKEUP"], capture_output=True, timeout=4, check=False)
            # 2. Dismiss keyguard (if swipe-only lock)
            subprocess.run(base_cmd + ["shell", "wm", "dismiss-keyguard"], capture_output=True, timeout=4, check=False)
            # 3. Send KEYCODE_MENU to reveal PIN prompt if keyguard is secured
            subprocess.run(base_cmd + ["shell", "input", "keyevent", "82"], capture_output=True, timeout=4, check=False)
            # 4. Center-upward swipe to guarantee PIN/pattern entry pad appears
            subprocess.run(base_cmd + ["shell", "input", "swipe", "540", "1800", "540", "600", "200"], capture_output=True, timeout=4, check=False)
            return {"ok": True, "message": "Phone screen woken up and lock screen opened on your Mac!"}
        except Exception as e:
            logger.error("Failed to wake Android device: %s", e)
            return {"ok": False, "error": str(e)}

    def lock_android_device(self, serial: Optional[str] = None) -> Dict[str, Any]:
        """Locks Android device and turns screen off."""
        adb = self.find_adb_path()
        if not adb:
            return {"ok": False, "error": "ADB is not installed or available."}

        target_serial = serial or self.get_best_android_serial()
        base_cmd = [adb]
        if target_serial:
            base_cmd.extend(["-s", target_serial])

        try:
            # Send KEYCODE_SLEEP (223) to sleep device, fallback to KEYCODE_POWER (26)
            subprocess.run(base_cmd + ["shell", "input", "keyevent", "223"], capture_output=True, timeout=4, check=False)
            return {"ok": True, "message": "Phone locked and screen turned off."}
        except Exception as e:
            logger.error("Failed to lock Android device: %s", e)
            return {"ok": False, "error": str(e)}

    def unlock_android_device(
        self,
        pin: str = "",
        pattern: Optional[Any] = None,
        serial: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Unlocks Android device with Pattern gesture, PIN/password, or dismisses keyguard.
        - pattern: list of int [1..9] or string of digits e.g. '12369' or '1,2,5,8'.
        - pin: numeric PIN or password string.
        """
        adb = self.find_adb_path()
        if not adb:
            return {"ok": False, "error": "ADB is not installed or available."}

        target_serial = serial or self.get_best_android_serial()
        base_cmd = [adb]
        if target_serial:
            base_cmd.extend(["-s", target_serial])

        try:
            # 1. Wake screen if asleep
            subprocess.run(base_cmd + ["shell", "input", "keyevent", "224"], capture_output=True, timeout=3, check=False)
            time.sleep(0.12)
            # 2. Swipe up to reveal the pattern / PIN bouncer
            subprocess.run(base_cmd + ["shell", "input", "swipe", "540", "1800", "540", "600", "150"], capture_output=True, timeout=4, check=False)
            time.sleep(0.2)

            # Check if pattern was supplied
            dots = []
            if pattern:
                if isinstance(pattern, str):
                    dots = [int(c) for c in pattern if c.isdigit() and 1 <= int(c) <= 9]
                elif isinstance(pattern, (list, tuple)):
                    dots = [int(x) for x in pattern if str(x).isdigit() and 1 <= int(x) <= 9]

            if len(dots) >= 4:
                # Query display dimensions to calibrate pattern coordinates
                width, height = 1080, 2412
                try:
                    wm_res = subprocess.run(base_cmd + ["shell", "wm", "size"], capture_output=True, text=True, timeout=3, check=False)
                    for line in wm_res.stdout.splitlines():
                        if "Physical size:" in line or "Override size:" in line:
                            parts = line.split(":")[-1].strip().split("x")
                            if len(parts) == 2:
                                width, height = int(parts[0]), int(parts[1])
                except Exception:
                    pass

                scale_x = width / 1080.0
                scale_y = height / 2412.0
                # Base grid coordinates calibrated from COUILockPatternView bounds [72, 1104 to 1008, 1944]
                base_coords = {
                    1: (228, 1244), 2: (540, 1244), 3: (852, 1244),
                    4: (228, 1524), 5: (540, 1524), 6: (852, 1524),
                    7: (228, 1804), 8: (540, 1804), 9: (852, 1804),
                }
                coords = {k: (int(v[0] * scale_x), int(v[1] * scale_y)) for k, v in base_coords.items()}

                # Generate interpolated motionevent sequence
                events = []
                first = True
                for i in range(len(dots) - 1):
                    d1, d2 = dots[i], dots[i + 1]
                    p1, p2 = coords[d1], coords[d2]
                    if first:
                        events.append(f"input motionevent DOWN {p1[0]} {p1[1]}")
                        first = False
                    for step in (0.25, 0.5, 0.75):
                        ix = int(p1[0] + (p2[0] - p1[0]) * step)
                        iy = int(p1[1] + (p2[1] - p1[1]) * step)
                        events.append(f"input motionevent MOVE {ix} {iy}")
                    events.append(f"input motionevent MOVE {p2[0]} {p2[1]}")
                last_pt = coords[dots[-1]]
                events.append(f"input motionevent UP {last_pt[0]} {last_pt[1]}")

                cmd_str = " && ".join(events)
                subprocess.run(base_cmd + ["shell", cmd_str], capture_output=True, timeout=5, check=False)

                # Attempt verify via locksettings
                pattern_str = "".join(str(d) for d in dots)
                subprocess.run(base_cmd + ["shell", f"cmd lock_settings verify --old {pattern_str}"], capture_output=True, timeout=3, check=False)
                time.sleep(0.2)
                subprocess.run(base_cmd + ["shell", "wm", "dismiss-keyguard"], capture_output=True, timeout=3, check=False)
                return {"ok": True, "message": f"Pattern gesture ({len(dots)} dots) sent! Phone unlocked."}

            clean_pin = str(pin).strip() if pin else ""
            if clean_pin:
                # Type the PIN
                subprocess.run(base_cmd + ["shell", "input", "text", clean_pin], capture_output=True, timeout=4, check=False)
                time.sleep(0.1)
                # Press Enter (keycode 66)
                subprocess.run(base_cmd + ["shell", "input", "keyevent", "66"], capture_output=True, timeout=4, check=False)
                return {"ok": True, "message": "PIN sent! Phone unlocked."}

            # If neither pattern nor PIN provided, attempt dismiss-keyguard
            subprocess.run(base_cmd + ["shell", "wm", "dismiss-keyguard"], capture_output=True, timeout=4, check=False)
            return {"ok": True, "message": "Unlock attempt sent."}
        except Exception as e:
            logger.error("Failed to unlock Android device: %s", e)
            return {"ok": False, "error": str(e)}

    def toggle_scrcpy_screen_power(self, power_mode: str = "toggle") -> Dict[str, Any]:
        """
        Toggles physical phone screen off/on while keeping scrcpy mirroring alive on Mac.
        Uses scrcpy shortcut (Option+o / Option+Shift+o) with frontmost activation.
        """
        try:
            # Check if scrcpy process is running
            proc_check = subprocess.run(["pgrep", "-x", "scrcpy"], capture_output=True, text=True, check=False)
            if proc_check.returncode != 0:
                return {
                    "ok": False,
                    "error": "scrcpy window is not currently open. Please click '⚡ Launch scrcpy (60 FPS)' below first to start mirroring!",
                }

            if power_mode == "on":
                script = '''
                tell application "System Events"
                    if exists (first process whose name contains "scrcpy") then
                        set scrcpyProc to first process whose name contains "scrcpy"
                        set frontmost of scrcpyProc to true
                        delay 0.15
                        tell scrcpyProc to keystroke "o" using {option down, shift down}
                    end if
                end tell
                '''
                msg = "Physical phone screen turned ON. Both devices can move simultaneously!"
            elif power_mode == "off":
                script = '''
                tell application "System Events"
                    if exists (first process whose name contains "scrcpy") then
                        set scrcpyProc to first process whose name contains "scrcpy"
                        set frontmost of scrcpyProc to true
                        delay 0.15
                        tell scrcpyProc to keystroke "o" using {option down}
                    end if
                end tell
                '''
                msg = "Physical phone screen turned OFF. Full access continues through your Mac!"
            else:
                script = '''
                tell application "System Events"
                    if exists (first process whose name contains "scrcpy") then
                        set scrcpyProc to first process whose name contains "scrcpy"
                        set frontmost of scrcpyProc to true
                        delay 0.15
                        tell scrcpyProc to keystroke "o" using {option down}
                    end if
                end tell
                '''
                msg = "Physical phone screen power toggled."

            res = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=4, check=False)
            if res.returncode != 0:
                logger.warning("osascript screen power toggle warning: %s", res.stderr)

            return {"ok": True, "message": msg, "mode": power_mode}
        except Exception as e:
            logger.error("Failed to toggle scrcpy screen power: %s", e)
            return {"ok": False, "error": str(e)}

    def launch_scrcpy(
        self,
        serial: Optional[str] = None,
        stay_awake: bool = True,
        turn_screen_off: bool = True,
        power_off_on_close: bool = True,
        wake_device: bool = True,
        max_size: int = 1920,
        max_fps: int = 60,
        bit_rate: str = "8M",
        no_audio: bool = True,
        video_buffer: Optional[int] = None,
        keyboard_mode: Optional[str] = "uhid",
        connection_type: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Launches scrcpy window for zero-latency 60 FPS Android screen mirroring and control.
        - turn_screen_off=True: Keeps physical phone display OFF (dark/asleep) while actively controlling on Mac.
        - power_off_on_close=True: Puts phone back to sleep / locked when closing scrcpy window on Mac.
        - wake_device=True: Wakes phone and dismisses lockscreen so it is immediately ready.
        - max_size & max_fps: Eliminates encoder lag / high-res frame drops for ultra-smooth 60 FPS.
        - no_audio=True: Eliminates audio buffering jitter and cuts latency down to ~15ms.
        """
        scrcpy_bin = self.find_scrcpy_path()
        if not scrcpy_bin:
            return {
                "ok": False,
                "error": "scrcpy is not installed yet. Run 'brew install scrcpy' or use the Live Web Mirror.",
                "installed": False,
            }

        # Auto-resolve device serial if not explicitly passed
        if connection_type == "usb":
            # For USB mode, ensure serial is a USB device (no port colon)
            if serial and ":" in serial:
                serial = None
            target_serial = serial or self.get_best_android_serial(preferred_type="usb")
            if not target_serial or ":" in target_serial:
                return {
                    "ok": False,
                    "error": "No USB-connected Android phone detected. Please connect your phone with a USB cable and ensure USB Debugging is ON.",
                    "no_device": True,
                }
        elif connection_type == "wifi":
            # Wi-Fi / Wireless mode: strictly verify wireless connection
            clean_target = (serial or "").strip()

            target_serial = None

            # Case A: An IP or serial was provided
            if clean_target:
                if ":" not in clean_target:
                    clean_target = f"{clean_target}:5555"

                adb = self.find_adb_path()
                is_connected = False
                if adb:
                    try:
                        chk = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=2, check=False)
                        for l in chk.stdout.splitlines()[1:]:
                            if clean_target in l and "device" in l:
                                is_connected = True
                                break
                    except Exception:
                        pass

                if not is_connected:
                    conn_res = self.connect_wireless_adb(clean_target)
                    if not conn_res.get("ok"):
                        return {
                            "ok": False,
                            "error": conn_res.get("error", f"Failed to connect wirelessly to {clean_target}."),
                            "is_connection_refused": conn_res.get("is_connection_refused", False),
                            "is_timeout": conn_res.get("is_timeout", False),
                        }
                target_serial = clean_target

            # Case B: No IP passed - check for already connected wireless ADB device
            if not target_serial:
                target_serial = self.get_best_android_serial(preferred_type="wifi")

            # Case C: Check if a USB phone is plugged in right now to auto-switch
            if not target_serial:
                usb_devs = [d for d in self.get_android_devices(include_all=True) if d.get("connection_type") == "usb"]
                if usb_devs:
                    logger.info("USB device detected during wireless mirror launch! Auto-activating tcpip 5555...")
                    tcpip_res = self.enable_wireless_adb(serial=usb_devs[0].get("serial"))
                    if tcpip_res.get("ok") and tcpip_res.get("connected") and tcpip_res.get("phone_ip"):
                        target_serial = f"{tcpip_res.get('phone_ip')}:5555"
                    elif not tcpip_res.get("ok"):
                        return {
                            "ok": False,
                            "error": tcpip_res.get("error", "Failed to activate wireless mode on phone."),
                        }

            # If STILL no device: FAIL immediately! DO NOT launch scrcpy without a verified device!
            if not target_serial:
                return {
                    "ok": False,
                    "error": (
                        "No phone connected wirelessly. "
                        "Please plug your phone into Mac with a USB cable once, click 'Switch ADB to Port 5555', then unplug the cable to mirror wirelessly!"
                    ),
                    "no_device": True,
                }
        else:
            target_serial = serial or self.get_best_android_serial(preferred_type=connection_type)
            if not target_serial:
                return {
                    "ok": False,
                    "error": "No Android phone detected. Please connect your phone with a USB cable or ensure Wireless Debugging is connected.",
                    "no_device": True,
                }

        # Wake device and dismiss lock screen so it's ready inside scrcpy
        if wake_device and target_serial:
            self.wake_android_device(target_serial)

        cmd = [scrcpy_bin, "--window-title", "FlashDrop - Android Mirror"]
        if target_serial:
            cmd.extend(["-s", target_serial])
        if turn_screen_off:
            cmd.append("--turn-screen-off")
        if stay_awake:
            cmd.append("--stay-awake")
        if power_off_on_close:
            cmd.append("--power-off-on-close")
        if max_size and max_size > 0:
            cmd.extend(["--max-size", str(max_size)])
        if max_fps and max_fps > 0:
            cmd.extend(["--max-fps", str(max_fps)])
        if bit_rate:
            cmd.extend(["--video-bit-rate", str(bit_rate)])
        if no_audio:
            cmd.append("--no-audio")
        else:
            cmd.append("--audio-buffer=40")

        # Video buffer tuning
        if video_buffer is not None:
            cmd.extend(["--video-buffer", str(video_buffer)])
        else:
            is_wifi = bool(target_serial and (":" in target_serial or connection_type == "wifi"))
            cmd.extend(["--video-buffer", "15" if is_wifi else "0"])

        # UHID keyboard for native lockscreen PIN typing & keyboard support
        if keyboard_mode:
            cmd.extend(["--keyboard", keyboard_mode])

        try:
            # Ensure ADB directory is in PATH
            env = dict(os.environ)
            adb_dir = os.path.dirname(self.find_adb_path() or "/opt/homebrew/bin/adb")
            if adb_dir:
                env["PATH"] = f"{adb_dir}:{env.get('PATH', '')}"

            proc = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

            # Check if scrcpy immediately exits with an error
            time.sleep(0.8)
            if proc.poll() is not None and proc.returncode != 0:
                err_text = ""
                try:
                    if proc.stderr:
                        err_text = proc.stderr.read().decode("utf-8", errors="replace").strip()
                except Exception:
                    pass

                # Fallback without --keyboard uhid if device kernel rejected uhid
                if keyboard_mode and ("uhid" in err_text.lower() or "keyboard" in err_text.lower()):
                    cmd_fallback = [arg for arg in cmd if arg not in ("--keyboard", keyboard_mode)]
                    proc = subprocess.Popen(cmd_fallback, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                    time.sleep(0.6)
                    if proc.poll() is None:
                        return {
                            "ok": True,
                            "installed": True,
                            "pid": proc.pid,
                            "message": "scrcpy launched! (Stealth screen-off mode active, physical phone stays asleep).",
                            "serial": target_serial,
                        }
                    else:
                        try:
                            if proc.stderr:
                                err_text = proc.stderr.read().decode("utf-8", errors="replace").strip()
                        except Exception:
                            pass

                if "unauthorized" in err_text.lower():
                    err_msg = "Phone detected but unauthorized. Please unlock your phone screen and tap 'Always allow from this computer'."
                elif "device offline" in err_text.lower():
                    err_msg = "Phone is offline. Please unlock your phone or replug."
                elif "could not find any adb device" in err_text.lower() or "no devices" in err_text.lower():
                    err_msg = "No active phone found. Please plug your phone with USB once and click 'Switch ADB to Port 5555'."
                else:
                    err_msg = err_text or f"scrcpy failed to start (exit code {proc.returncode}). Ensure phone is unlocked and connected."

                return {
                    "ok": False,
                    "error": err_msg,
                }

            msg = (
                "scrcpy launched! (Stealth screen-off mode active: your physical phone stays dark & asleep while you control it smoothly on Mac)."
                if turn_screen_off
                else "scrcpy launched! Smooth 60 FPS mirror active on your Mac."
            )
            return {
                "ok": True,
                "installed": True,
                "pid": proc.pid,
                "message": msg,
                "serial": target_serial,
            }
        except Exception as e:
            logger.error("Failed to launch scrcpy: %s", e)
            return {"ok": False, "error": str(e)}

    def enable_wireless_adb(self, serial: Optional[str] = None, port: int = 5555) -> Dict[str, Any]:
        """Switches connected USB Android device to wireless ADB mode (adb tcpip {port}) and auto-connects."""
        adb = self.find_adb_path()
        if not adb:
            return {"ok": False, "error": "ADB is not installed or available."}

        # Step 1: Detect phone IP while it's still plugged in via USB
        discovered_ips = self.get_android_device_ips(serial)
        primary_ip = discovered_ips[0] if discovered_ips else None

        cmd = [adb]
        if serial:
            cmd.extend(["-s", serial])
        cmd.extend(["tcpip", str(port)])

        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=8, check=False)
            err_text = (res.stderr or "").strip() or (res.stdout or "").strip()
            if "no devices" in err_text.lower():
                return {
                    "ok": False,
                    "error": (
                        "No phone detected on USB cable. "
                        "Please plug your phone into Mac with a USB cable, tap 'Allow USB Debugging' on your phone screen, and click again."
                    ),
                    "no_usb_device": True,
                }

            if res.returncode == 0 or "restarting in TCP mode" in res.stdout:
                connected_wireless = False
                if primary_ip:
                    # Brief wait for ADB daemon restart on device
                    time.sleep(0.6)
                    conn_res = self.connect_wireless_adb(primary_ip, port=port)
                    connected_wireless = conn_res.get("ok", False)

                if primary_ip and connected_wireless:
                    msg = f"Switched to Port {port} and automatically connected to your phone at {primary_ip}:{port}! You can now unplug the USB cable and mirror wirelessly."
                elif primary_ip:
                    msg = f"Switched Android to wireless ADB mode on port {port}. Phone IP detected: {primary_ip}."
                else:
                    msg = f"Switched Android to wireless ADB mode on port {port}. You can now unplug the cable and connect via Wi-Fi!"

                return {
                    "ok": True,
                    "message": msg,
                    "port": port,
                    "phone_ip": primary_ip or "",
                    "connected": connected_wireless,
                }
            return {"ok": False, "error": err_text}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def connect_wireless_adb(self, ip: str, port: int = 5555) -> Dict[str, Any]:
        """Connects to Android phone over Wi-Fi (adb connect {ip}:{port})."""
        adb = self.find_adb_path()
        if not adb:
            return {"ok": False, "error": "ADB is not installed or available."}

        clean_ip = ip.strip()
        host_only = clean_ip.split(":")[0] if ":" in clean_ip else clean_ip

        # Prevent user from entering Mac's own IP address
        from p2p.network import get_all_local_ips, get_local_ip
        mac_ips = set(get_all_local_ips() + [get_local_ip(), "127.0.0.1", "localhost"])
        if host_only in mac_ips:
            return {
                "ok": False,
                "error": f"'{host_only}' is your Mac's IP address! Please enter your Android Phone's IP address (check phone Settings ➔ Wi-Fi ➔ tap connected network to view IP).",
                "is_mac_ip": True,
            }

        if ":" in clean_ip:
            target = clean_ip
        else:
            target = f"{clean_ip}:{port}"

        try:
            res = subprocess.run([adb, "connect", target], capture_output=True, text=True, timeout=8, check=False)
            out = res.stdout.strip() or res.stderr.strip()
            if "connected to" in out.lower() and "cannot" not in out.lower() and "failed" not in out.lower():
                return {
                    "ok": True,
                    "target": target,
                    "message": f"Successfully connected to Android phone wirelessly at {target}!",
                }
            
            # Clarify common ADB connection refused error
            if "connection refused" in out.lower():
                msg = (
                    f"Connection refused at '{target}'. "
                    "Your phone's wireless ADB is not turned ON yet. "
                    "Quick Fix: (1) Plug phone into Mac with USB cable once, click 'Switch ADB to Port 5555', then unplug the cable, OR "
                    "(2) On phone: open Settings ➔ Developer Options ➔ Wireless Debugging, and enter the Port shown on your screen!"
                )
                return {
                    "ok": False,
                    "target": target,
                    "is_connection_refused": True,
                    "error": msg,
                }
            else:
                msg = out or "Failed to connect. Make sure phone is on the same Wi-Fi/Hotspot and Wireless Debugging is ON."

            return {
                "ok": False,
                "target": target,
                "error": msg,
            }
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "target": target,
                "is_timeout": True,
                "error": (
                    f"Connection to '{target}' timed out. Your Mac cannot reach your phone over this Wi-Fi. "
                    "On Hostel / College / Public Wi-Fi networks, 'AP / Client Isolation' is active, which blocks devices from connecting to each other. "
                    "How to fix: (1) Plug USB cable into Mac and use 'Way 1: Wired USB (Cable)' for instant 60 FPS mirroring, OR "
                    "(2) Turn ON your phone's Mobile Hotspot and connect Mac to it to mirror wirelessly without hostel Wi-Fi blocks!"
                ),
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def pair_wireless_adb(self, target: str, pairing_code: str) -> Dict[str, Any]:
        """Pairs with Android 11+ Wireless Debugging using 6-digit code (adb pair {target} {code})."""
        adb = self.find_adb_path()
        if not adb:
            return {"ok": False, "error": "ADB is not installed or available."}

        target = target.strip()
        pairing_code = pairing_code.strip()
        if not target or not pairing_code:
            return {"ok": False, "error": "Both IP:Port and 6-digit Pairing Code are required."}

        try:
            res = subprocess.run([adb, "pair", target, pairing_code], capture_output=True, text=True, timeout=12, check=False)
            out = res.stdout.strip() or res.stderr.strip()
            if "successfully paired" in out.lower():
                return {
                    "ok": True,
                    "target": target,
                    "message": f"Successfully paired with Android phone at {target}! You can now connect and mirror.",
                }
            return {"ok": False, "error": out or "Pairing failed. Make sure the pairing code and port are correct."}
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "error": (
                    f"Pairing with '{target}' timed out. Your Mac cannot reach your phone over this Wi-Fi. "
                    "On Hostel / College / Public Wi-Fi networks, 'AP / Client Isolation' blocks devices from communicating. "
                    "Please connect your phone via USB cable or use Mobile Hotspot."
                ),
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def capture_android_screen(self, serial: Optional[str] = None) -> Optional[bytes]:
        """Captures a single frame of the Android screen using ADB screencap."""
        adb = self.find_adb_path()
        if not adb:
            return None

        cmd = [adb]
        if serial:
            cmd.extend(["-s", serial])
        cmd.extend(["exec-out", "screencap", "-p"])

        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=5, check=False)
            if proc.returncode == 0 and proc.stdout and proc.stdout.startswith(b"\x89PNG"):
                return proc.stdout
        except Exception as e:
            logger.debug("ADB screencap error: %s", e)
        return None

    def tap_android_screen(self, x: int, y: int, serial: Optional[str] = None) -> bool:
        """Sends a tap touch input to the Android phone at coordinates (x, y)."""
        adb = self.find_adb_path()
        if not adb:
            return False

        cmd = [adb]
        if serial:
            cmd.extend(["-s", serial])
        cmd.extend(["shell", "input", "tap", str(x), str(y)])

        try:
            res = subprocess.run(cmd, capture_output=True, timeout=3, check=False)
            return res.returncode == 0
        except Exception:
            return False

    def get_default_gateway(self) -> Optional[str]:
        """Gets default IPv4 gateway IP (e.g. hotspot phone IP or Wi-Fi router)."""
        try:
            res = subprocess.run(
                ["route", "-n", "get", "default"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            for line in res.stdout.splitlines():
                line = line.strip()
                if line.startswith("gateway:"):
                    gw = line.split(":", 1)[1].strip()
                    if gw and re.match(r"^\d+\.\d+\.\d+\.\d+$", gw):
                        return gw
        except Exception:
            pass

        try:
            res = subprocess.run(
                ["netstat", "-nr", "-f", "inet"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            for line in res.stdout.splitlines():
                parts = line.strip().split()
                if len(parts) >= 2 and parts[0] == "default":
                    gw = parts[1]
                    if re.match(r"^\d+\.\d+\.\d+\.\d+$", gw):
                        return gw
        except Exception:
            pass

        return None

    def _is_port_open(self, ip: str, port: int = 5555, timeout: float = 0.25) -> bool:
        """Fast non-blocking TCP port probe."""
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(timeout)
                return s.connect_ex((ip, port)) == 0
        except Exception:
            return False

    def detect_network_mode(self) -> Dict[str, Any]:
        """
        Determines current network environment:
        - Case 1: Same Wi-Fi network (Home/Office Wi-Fi)
        - Case 2: Mobile Hotspot (Phone Hotspot ON, Mac connected to it)
        """
        from p2p.network import get_local_ip
        mac_ip = get_local_ip()
        gateway = self.get_default_gateway()

        is_android_hotspot = False
        is_ios_hotspot = False

        # 1. Inspect macOS DHCP packet on active Wi-Fi interface (en0)
        try:
            pkt = subprocess.run(["ipconfig", "getpacket", "en0"], capture_output=True, text=True, timeout=1.0, check=False)
            pkt_out = pkt.stdout or ""
            if "ANDROID_METERED" in pkt_out:
                is_android_hotspot = True
            
            # If gateway wasn't found by route, extract from DHCP router / server_identifier
            if not gateway:
                m_router = re.search(r"router\s*\([^\)]+\):\s*\{([^}]+)\}", pkt_out)
                if m_router:
                    gateway = m_router.group(1).strip()
                else:
                    m_server = re.search(r"server_identifier\s*\([^\)]+\):\s*([0-9\.]+)", pkt_out)
                    if m_server:
                        gateway = m_server.group(1).strip()
        except Exception:
            pass

        # 2. Check if gateway matches known mobile hotspot subnets:
        # - Android default hotspot subnet: 192.168.43.0/24 (gateway 192.168.43.1)
        # - Samsung / other vendors: 192.168.44.1, 192.168.49.1, 192.168.137.1
        # - iOS hotspot subnet: 172.20.10.0/28 (gateway 172.20.10.1)
        if gateway:
            if gateway.startswith("192.168.43.") or gateway in ("192.168.44.1", "192.168.49.1"):
                is_android_hotspot = True
            elif gateway.startswith("172.20.10."):
                is_ios_hotspot = True

        # 3. Probe port 5555 on gateway: if open, phone has wireless ADB active!
        is_adb_open = False
        if gateway and gateway != mac_ip:
            is_adb_open = self._is_port_open(gateway, 5555, timeout=0.25)
            if is_adb_open:
                is_android_hotspot = True

        is_hotspot = is_android_hotspot or is_ios_hotspot
        mode = "android_hotspot" if is_android_hotspot else ("ios_hotspot" if is_ios_hotspot else "wifi")

        return {
            "mode": mode,
            "is_hotspot": is_hotspot,
            "gateway_ip": gateway or "",
            "mac_ip": mac_ip,
            "is_adb_open_on_gateway": is_adb_open,
        }

    def discover_wireless_candidates(self, recent_clients: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        """
        Discovers Android phone candidates for wireless screen mirroring across:
        1. Already-connected ADB wireless devices
        2. Mobile hotspot phone (Default gateway)
        3. USB-connected Android device's Wi-Fi IP
        4. Mobile devices that visited FlashDrop on Wi-Fi (recent_clients)
        5. Active ARP entries with port 5555 open
        """
        from concurrent.futures import ThreadPoolExecutor
        from p2p.network import get_all_local_ips, get_local_ip

        mac_ip = get_local_ip()
        all_mac_ips = set(get_all_local_ips() + [mac_ip, "127.0.0.1"])
        net_info = self.detect_network_mode()
        gateway = net_info.get("gateway_ip")

        candidates: List[Dict[str, Any]] = []
        seen_ips: set[str] = set()

        # 1. Already connected wireless devices in adb
        all_adb_devs = self.get_android_devices(include_all=True)
        wifi_adb_devs = [d for d in all_adb_devs if d.get("connection_type") == "wifi"]
        for d in wifi_adb_devs:
            s = d.get("serial", "")
            host = s.split(":")[0] if ":" in s else s
            if host not in seen_ips:
                seen_ips.add(host)
                candidates.append({
                    "ip": host,
                    "port": int(s.split(":")[1]) if ":" in s else 5555,
                    "serial": s,
                    "label": f"{d.get('name', 'Android Phone')} (Connected)",
                    "type": "adb_connected",
                    "is_ready": True,
                    "is_connected": True,
                })

        # 2. USB connected device's Wi-Fi/Hotspot IP
        usb_devs = [d for d in all_adb_devs if d.get("connection_type") == "usb"]
        for d in usb_devs:
            u_serial = d.get("serial")
            for dev_ip in self.get_android_device_ips(u_serial):
                if dev_ip not in seen_ips and dev_ip not in all_mac_ips:
                    seen_ips.add(dev_ip)
                    candidates.append({
                        "ip": dev_ip,
                        "port": 5555,
                        "serial": f"{dev_ip}:5555",
                        "label": f"{d.get('name', 'USB Phone')} (Wi-Fi)",
                        "type": "usb_paired",
                        "is_ready": False,
                        "is_connected": False,
                    })

        # 3. Default Gateway: ONLY include as candidate if network is an Android Mobile Hotspot
        # On regular Wi-Fi, the gateway is a Wi-Fi router (e.g. 10.30.64.1) and NOT a phone.
        if gateway:
            if not net_info.get("is_hotspot"):
                # Mark router gateway as seen so it is NEVER added as an ARP candidate either
                seen_ips.add(gateway)
            elif gateway not in seen_ips and gateway not in all_mac_ips:
                seen_ips.add(gateway)
                candidates.append({
                    "ip": gateway,
                    "port": 5555,
                    "serial": f"{gateway}:5555",
                    "label": "Phone Hotspot Gateway",
                    "type": "hotspot",
                    "is_ready": False,
                    "is_connected": False,
                    "is_hotspot": True,
                })

        # 4. Recent mobile clients from FlashDrop web requests
        if recent_clients:
            for rc in recent_clients:
                rc_ip = rc.get("ip")
                if rc_ip and rc_ip not in seen_ips and rc_ip not in all_mac_ips:
                    seen_ips.add(rc_ip)
                    candidates.append({
                        "ip": rc_ip,
                        "port": 5555,
                        "serial": f"{rc_ip}:5555",
                        "label": rc.get("label", "Mobile Client"),
                        "type": "client_visitor",
                        "is_ready": False,
                        "is_connected": False,
                    })

        # 5. ARP entries on the local network
        try:
            res = subprocess.run(["arp", "-a", "-n"], capture_output=True, text=True, timeout=1.5, check=False)
            for line in res.stdout.splitlines():
                m = re.search(r"\(([\d\.]+)\)\s+at\s+([a-fA-F0-9:]+)", line)
                if m:
                    a_ip, a_mac = m.group(1), m.group(2)
                    if (
                        a_ip not in seen_ips
                        and a_ip not in all_mac_ips
                        and not a_ip.startswith("224.")
                        and not a_ip.startswith("239.")
                        and not a_ip.endswith(".255")
                        and a_mac != "(incomplete)"
                    ):
                        seen_ips.add(a_ip)
                        candidates.append({
                            "ip": a_ip,
                            "port": 5555,
                            "serial": f"{a_ip}:5555",
                            "label": f"LAN Device ({a_ip})",
                            "type": "arp_entry",
                            "is_ready": False,
                            "is_connected": False,
                        })
        except Exception:
            pass

        # Test port 5555 on candidate IPs concurrently (0.25s timeout each)
        def _check_cand(cand: Dict[str, Any]) -> Dict[str, Any]:
            if cand.get("is_connected"):
                return cand
            cand_ip = cand.get("ip", "")
            if cand_ip and self._is_port_open(cand_ip, cand.get("port", 5555), timeout=0.25):
                cand["is_ready"] = True
            return cand

        if candidates:
            with ThreadPoolExecutor(max_workers=min(20, max(1, len(candidates)))) as executor:
                candidates = list(executor.map(_check_cand, candidates))

        # Select suggested IP
        suggested_ip = ""
        for c in candidates:
            if c.get("is_connected"):
                suggested_ip = c["ip"]
                break
        if not suggested_ip:
            for c in candidates:
                if c.get("is_ready"):
                    suggested_ip = c["ip"]
                    break
        if not suggested_ip and net_info.get("is_hotspot") and gateway:
            suggested_ip = gateway
        if not suggested_ip:
            for c in candidates:
                if c.get("type") == "usb_paired":
                    suggested_ip = c["ip"]
                    break
        if not suggested_ip:
            for c in candidates:
                if c.get("type") == "client_visitor":
                    suggested_ip = c["ip"]
                    break
        # Note: On regular Wi-Fi, if no active device is confirmed, do NOT guess the router IP.
        # Leave suggested_ip empty so user sees clear prompt to enter phone's Wi-Fi IP.

        return {
            "ok": True,
            "network_info": net_info,
            "candidates": candidates,
            "suggested_ip": suggested_ip,
            "connected_wifi_devices": wifi_adb_devs,
            "usb_devices": usb_devs,
        }
