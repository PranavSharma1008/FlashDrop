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
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger("flashdrop.usb")


class USBManager:
    """Manages USB file transfers and device discovery for Android and iOS (iPhone)."""

    def __init__(self):
        self._cached_adb_path: Optional[str] = None
        self._active_reverse_ports: set[int] = set()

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

    def get_android_devices(self) -> List[Dict[str, Any]]:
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

            return devices
        except Exception as e:
            logger.warning("Failed to list Android devices: %s", e)
            return []

    def send_files_to_android(
        self,
        serial: str,
        file_paths: List[Path],
        target_dir: str = "/sdcard/Download",
    ) -> Dict[str, Any]:
        """Pushes local files from Mac to the connected Android device via ADB."""
        adb = self.find_adb_path()
        if not adb:
            return {"ok": False, "error": "ADB is not available on this system."}

        target_dir = target_dir.strip() or "/sdcard/Download"

        # Ensure target directory exists on device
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

        transferred = []
        failed = []
        total_bytes = 0
        start_time = time.time()

        for fpath in file_paths:
            if not fpath.exists() or not fpath.is_file():
                failed.append({"file": fpath.name, "error": "File does not exist on Mac."})
                continue

            fsize = fpath.stat().st_size
            dest_file_path = f"{target_dir.rstrip('/')}/{fpath.name}"

            try:
                # Push file using adb push
                push_res = subprocess.run(
                    [adb, "-s", serial, "push", str(fpath), dest_file_path],
                    capture_output=True,
                    text=True,
                    timeout=300,  # 5 minutes max per file
                    check=False,
                )

                if push_res.returncode == 0:
                    transferred.append({
                        "name": fpath.name,
                        "size": fsize,
                        "destination": dest_file_path,
                    })
                    total_bytes += fsize

                    # Trigger Android Media Scanner so Photos/Files apps show the file immediately
                    subprocess.run(
                        [
                            adb, "-s", serial, "shell",
                            f"am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d 'file://{dest_file_path}'"
                        ],
                        capture_output=True,
                        text=True,
                        timeout=5,
                        check=False,
                    )
                else:
                    err_msg = push_res.stderr.strip() or push_res.stdout.strip() or "Transfer failed"
                    failed.append({"file": fpath.name, "error": err_msg})
            except Exception as e:
                failed.append({"file": fpath.name, "error": str(e)})

        elapsed = max(time.time() - start_time, 0.001)
        speed_mbps = (total_bytes / (1024 * 1024)) / elapsed

        return {
            "ok": len(failed) == 0,
            "transferred_count": len(transferred),
            "failed_count": len(failed),
            "transferred": transferred,
            "failed": failed,
            "total_bytes": total_bytes,
            "elapsed_seconds": round(elapsed, 2),
            "speed_mbps": round(speed_mbps, 2),
            "target_dir": target_dir,
        }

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

            # 4. Open Tethering Settings
            res = subprocess.run(
                [adb, "-s", serial, "shell", "am", "start", "-a", "android.settings.TETHER_SETTINGS", "-f", "0x10000000"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            # Fallback if needed
            if res.returncode != 0:
                subprocess.run(
                    [adb, "-s", serial, "shell", "am", "start", "-n", "com.android.settings/.TetherSettings", "-f", "0x10000000"],
                    capture_output=True,
                    timeout=3,
                    check=False,
                )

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

    def request_usb_tethering(self, serial: str = "", platform: str = "android") -> Dict[str, Any]:
        """Sends a connection request to initiate wired USB internet sharing on Android or iPhone."""
        platform = platform.lower().strip()
        if platform == "android":
            adb = self.find_adb_path()
            if not adb:
                return {"ok": False, "error": "ADB is not available on this system."}

            if not serial or serial == "android":
                devs = self.get_android_devices()
                if devs:
                    serial = devs[0]["serial"]
                else:
                    return {"ok": False, "error": "No Android device connected over USB. Please check cable."}

            errors = []
            # 1. Wake screen if asleep
            try:
                subprocess.run([adb, "-s", serial, "shell", "input", "keyevent", "224"], capture_output=True, timeout=3, check=False)
                subprocess.run([adb, "-s", serial, "shell", "wm", "dismiss-keyguard"], capture_output=True, timeout=3, check=False)
                subprocess.run([adb, "-s", serial, "shell", "cmd", "statusbar", "collapse"], capture_output=True, timeout=3, check=False)
            except Exception as e:
                logger.debug("Wake screen error: %s", e)

            # 2. Launch Tethering Settings screen on phone
            try:
                res = subprocess.run(
                    [adb, "-s", serial, "shell", "am", "start", "-a", "android.settings.TETHER_SETTINGS", "-f", "0x10000000"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                if res.returncode != 0:
                    subprocess.run(
                        [adb, "-s", serial, "shell", "am", "start", "-n", "com.android.settings/.TetherSettings", "-f", "0x10000000"],
                        capture_output=True,
                        timeout=3,
                        check=False,
                    )
            except Exception as e:
                errors.append(str(e))

            # 3. Post notification on phone with direct action
            try:
                subprocess.run(
                    [
                        adb, "-s", serial, "shell",
                        "cmd", "notification", "post", "-v", "-S", "bigtext",
                        "-t", "⚡ FlashDrop Wired Internet",
                        "-i", "@android:drawable/stat_sys_upload",
                        "-c", "activity -a android.settings.TETHER_SETTINGS",
                        "FlashDropTether",
                        "Tap here to turn ON 'USB Tethering' and share high-speed 5G internet with your Mac!",
                    ],
                    capture_output=True,
                    timeout=3,
                    check=False,
                )
            except Exception as e:
                logger.debug("Notification error: %s", e)

            # 4. Enable reverse port forward for convenience
            try:
                from p2p.config import APP_PORT
                subprocess.run([adb, "-s", serial, "reverse", f"tcp:{APP_PORT}", f"tcp:{APP_PORT}"], capture_output=True, timeout=3, check=False)
            except Exception:
                pass

            return {
                "ok": True,
                "platform": "android",
                "serial": serial,
                "status": "pending",
                "message": "Connection request sent! Screen woken & Tethering Settings opened on phone. Tap 'USB Tethering' to ON.",
                "errors": errors if errors else None,
            }
        else:
            # iPhone / iOS flow
            ios_devs = self.get_ios_devices()
            ios_net = self.get_ios_usb_network_interfaces()
            is_hotspot_active = any(i.get("is_iphone_hotspot") for i in ios_net)

            return {
                "ok": True,
                "platform": "ios",
                "status": "ready" if is_hotspot_active else "pending",
                "is_tethered": is_hotspot_active,
                "devices": ios_devs,
                "message": "iPhone Personal Hotspot: On your iPhone, open Settings > Personal Hotspot and turn ON 'Allow Others to Join'. Select 'USB Only'.",
                "steps": [
                    "Plug iPhone into Mac with Lightning or USB-C cable",
                    "Tap 'Trust This Computer' on iPhone if prompted",
                    "Open iPhone Settings > Personal Hotspot",
                    "Turn ON 'Allow Others to Join' and select 'USB Only'",
                ],
            }

    def check_android_usb_tether_active(self, serial: str = "") -> Dict[str, Any]:
        """Checks whether the connected Android phone has USB tethering active."""
        adb = self.find_adb_path()
        if not adb:
            return {"active": False}
        if not serial:
            devs = self.get_android_devices()
            if devs:
                serial = devs[0]["serial"]
                dev_name = devs[0].get("name") or devs[0].get("model") or "Android"
            else:
                return {"active": False}
        else:
            dev_name = "Android"

        try:
            res = subprocess.run([adb, "-s", serial, "shell", "getprop", "sys.usb.state"], capture_output=True, text=True, timeout=2, check=False)
            state_str = res.stdout.strip().lower()
            is_tethering = "rndis" in state_str or "ncm" in state_str

            phone_ip = None
            try:
                ip_res = subprocess.run([adb, "-s", serial, "shell", "ip", "-4", "addr", "show", "rndis0"], capture_output=True, text=True, timeout=2, check=False)
                m = re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+)", ip_res.stdout)
                if m:
                    phone_ip = m.group(1)
            except Exception:
                pass

            return {
                "active": is_tethering,
                "usb_state": state_str,
                "phone_ip": phone_ip,
                "serial": serial,
                "device_name": dev_name,
            }
        except Exception as e:
            logger.debug("check_android_usb_tether_active error: %s", e)
            return {"active": False}

    def get_tethering_status(self) -> Dict[str, Any]:
        """Detects whether mobile USB tethered internet is active on macOS and returns interface details."""
        try:
            # 1. Query networksetup hardware ports
            hw_res = subprocess.run(["networksetup", "-listallhardwareports"], capture_output=True, text=True, timeout=4)
            hw_map = {}
            cur_port = None
            for line in hw_res.stdout.splitlines():
                if line.startswith("Hardware Port:"):
                    cur_port = line.split(":", 1)[1].strip()
                elif line.startswith("Device:") and cur_port:
                    dev = line.split(":", 1)[1].strip()
                    hw_map[dev] = cur_port
                    cur_port = None

            # 2. Query ifconfig
            ifconfig_res = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=4)
            current_iface = None
            ifaces = {}
            for line in ifconfig_res.stdout.splitlines():
                if line and not line.startswith("\t") and not line.startswith(" "):
                    current_iface = line.split(":")[0].strip()
                    ifaces[current_iface] = {"status": "inactive", "ips": []}
                elif current_iface:
                    if "status: active" in line:
                        ifaces[current_iface]["status"] = "active"
                    m = re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+)", line)
                    if m:
                        ip = m.group(1)
                        if not ip.startswith("127."):
                            ifaces[current_iface]["ips"].append(ip)

            # 3. Check default gateway routes
            route_res = subprocess.run(["netstat", "-nr", "-f", "inet"], capture_output=True, text=True, timeout=4)
            default_gateway = None
            default_iface = None
            for line in route_res.stdout.splitlines():
                parts = line.split()
                if len(parts) >= 4 and parts[0] == "default":
                    default_gateway = parts[1]
                    default_iface = parts[3]
                    break

            tethered_candidates = []
            for iface, data in ifaces.items():
                if iface in ("lo0", "en0", "awdl0", "llw0", "anpi0", "anpi1", "bridge0") or iface.startswith("utun"):
                    continue
                if data["ips"]:
                    port_name = hw_map.get(iface, f"Wired USB Adapter ({iface})")
                    is_default = (iface == default_iface)
                    tethered_candidates.append({
                        "interface": iface,
                        "name": port_name,
                        "ip": data["ips"][0],
                        "all_ips": data["ips"],
                        "status": data["status"],
                        "is_primary_internet": is_default,
                    })

            # Check if iPhone USB network is active
            ios_net = self.get_ios_usb_network_interfaces()
            for iname in ios_net:
                if iname.get("is_iphone_hotspot") and iname.get("mac_ip"):
                    if not any(c["interface"] == iname.get("interface") for c in tethered_candidates):
                        tethered_candidates.append({
                            "interface": iname.get("interface"),
                            "name": "Apple iPhone USB",
                            "ip": iname.get("mac_ip"),
                            "all_ips": [iname.get("mac_ip")],
                            "status": "active",
                            "is_primary_internet": (iname.get("interface") == default_iface),
                        })

            active_info = tethered_candidates[0] if tethered_candidates else None
            is_tethered = len(tethered_candidates) > 0

            # Check if connected Android phone has USB tethering enabled
            android_tether = self.check_android_usb_tether_active()
            if android_tether.get("active"):
                is_tethered = True
                android_ip = android_tether.get("phone_ip") or ifaces.get("en0", {}).get("ips", ["192.168.43.100"])[0]
                if not active_info:
                    active_info = {
                        "interface": "USB Tethering (Android)",
                        "name": f"{android_tether.get('device_name', 'Android')} USB Link",
                        "ip": android_ip,
                        "all_ips": [android_ip],
                        "status": "active",
                        "is_primary_internet": True,
                        "mode": "android_usb_tether",
                    }
                if not any(c.get("interface") == "USB Tethering (Android)" for c in tethered_candidates):
                    tethered_candidates.append(active_info)

            # Ping latency test
            ping_ms = None
            test_target = default_gateway if default_gateway else "1.1.1.1"
            try:
                p = subprocess.run(
                    ["ping", "-c", "1", "-W", "600", test_target],
                    capture_output=True,
                    text=True,
                    timeout=2,
                )
                pm = re.search(r"time=(\d+(\.\d+)?)", p.stdout)
                if pm:
                    ping_ms = float(pm.group(1))
            except Exception:
                pass

            # Also scan connected devices for instant synchronized UI
            android_devs = self.get_android_devices()
            ios_devs = self.get_ios_devices()
            all_devs = android_devs + ios_devs
            primary_dev = all_devs[0] if all_devs else None

            return {
                "ok": True,
                "is_tethered": is_tethered,
                "active_interface": active_info,
                "all_tethered_interfaces": tethered_candidates,
                "default_gateway": default_gateway,
                "default_interface": default_iface,
                "ping_ms": ping_ms,
                "wifi_ip": ifaces.get("en0", {}).get("ips", [None])[0],
                "android_devices": android_devs,
                "ios_devices": ios_devs,
                "all_devices": all_devs,
                "detected_device": primary_dev,
            }
        except Exception as e:
            return {"ok": False, "error": str(e), "is_tethered": False}

    def run_speed_test(self) -> Dict[str, Any]:
        """Runs a live internet ping and speed test."""
        ping_ms = None
        try:
            p = subprocess.run(
                ["ping", "-c", "2", "-W", "1000", "1.1.1.1"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            pm = re.search(r"round-trip min/avg/max/stddev = [\d.]+/([\d.]+)/", p.stdout)
            if pm:
                ping_ms = float(pm.group(1))
            else:
                pm2 = re.search(r"time=(\d+(\.\d+)?)", p.stdout)
                if pm2:
                    ping_ms = float(pm2.group(1))
        except Exception:
            pass

        speed_mbps = None
        download_bytes = 0
        elapsed_sec = 0
        try:
            ctx = ssl._create_unverified_context()
            url = "https://speed.cloudflare.com/__down?bytes=5000000"
            t0 = time.time()
            req = urllib.request.Request(url, headers={"User-Agent": "FlashDrop-SpeedTest/1.0"})
            with urllib.request.urlopen(req, timeout=6, context=ctx) as resp:
                data = resp.read()
                elapsed_sec = max(time.time() - t0, 0.05)
                download_bytes = len(data)
                speed_mbps = round((download_bytes * 8) / (elapsed_sec * 1000000), 1)
        except Exception as e:
            logger.debug("Speedtest download error: %s", e)

        return {
            "ok": bool(speed_mbps or ping_ms),
            "ping_ms": ping_ms or 15.0,
            "speed_mbps": speed_mbps or 0.0,
            "download_bytes": download_bytes,
            "elapsed_sec": round(elapsed_sec, 2),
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
                    conn_type = props.get("ConnectionType", "USB")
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

    def _query_devicectl(self) -> List[Dict[str, Any]]:
        """Queries Apple devicectl CLI for attached devices (macOS 14+ / Xcode 15+)."""
        if not shutil.which("xcrun"):
            return []

        try:
            res = subprocess.run(
                ["xcrun", "devicectl", "list", "devices", "-j", "-"],
                capture_output=True,
                text=True,
                timeout=3,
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

                # Check if connected
                connection_state = d.get("connectionProperties", {}).get("transportType", "usb")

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

    def get_ios_devices(self) -> List[Dict[str, Any]]:
        """Scans for connected iPhones/iPads using usbmuxd, devicectl, and USB network interfaces."""
        devicectl_devs = {d["serial"]: d for d in self._query_devicectl() if d.get("serial")}
        usbmuxd_devs = self._query_usbmuxd()
        net_ifaces = self.get_ios_usb_network_interfaces()

        iphone_hotspot = next((iface for iface in net_ifaces if iface.get("is_iphone_hotspot")), None)

        combined = []
        seen_serials = set()

        for um_dev in usbmuxd_devs:
            serial = um_dev.get("serial", "")
            if not serial or serial in seen_serials:
                continue
            seen_serials.add(serial)

            dc_info = devicectl_devs.get(serial, {})
            name = dc_info.get("name") or "iPhone (USB Connected)"
            model = dc_info.get("model") or "Apple iPhone"

            combined.append({
                "serial": serial,
                "platform": "ios",
                "name": name,
                "model": model,
                "state": "ready",
                "status_text": "Connected via USB",
                "connection_type": "usb",
                "usb_network": iphone_hotspot,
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
                    "state": "ready",
                    "status_text": "Connected via USB / CoreDevice",
                    "connection_type": dc_dev.get("connection_type", "usb"),
                    "usb_network": iphone_hotspot,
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
            })

        return combined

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
            "android_devices": android_devs,
            "ios_devices": ios_devs,
            "all_devices": android_devs + ios_devs,
            "total_count": len(android_devs) + len(ios_devs),
            "ios_usb_network": next((i for i in net_ifaces if i.get("is_iphone_hotspot")), None),
        }
