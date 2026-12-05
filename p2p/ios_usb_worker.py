#!/usr/bin/env python3
"""
Async iOS USB worker powered by pymobiledevice3 over usbmuxd.
Provides device info, directory listing (AFC media + HouseArrest app Documents),
streaming file/folder pull to Mac, and streaming file push to iPhone.
"""

import argparse
import asyncio
import json
import os
import posixpath
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pymobiledevice3.exceptions import AfcException, AfcFileNotFoundError, PyMobileDevice3Exception
from pymobiledevice3.lockdown import create_using_usbmux
from pymobiledevice3.services.afc import AfcService
from pymobiledevice3.services.house_arrest import HouseArrestService
from pymobiledevice3.services.installation_proxy import InstallationProxyService

CHUNK_SIZE = 1024 * 1024  # 1 MB chunks for fast USB streaming & live progress
APPS_ROOT = "/Apps"
APP_PREFIX = "app://"


def _emit(payload: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _parse_app_path(remote_path: str) -> Tuple[Optional[str], str]:
    """
    Parses virtual app paths like 'app://com.google.chrome.ios/Documents/foo.pdf'.
    Returns (bundle_id, internal_afc_path) or (None, normalized_afc_path).
    """
    raw = (remote_path or "/").strip()
    if raw.startswith(APP_PREFIX):
        rest = raw[len(APP_PREFIX):].lstrip("/")
        if "/" in rest:
            bundle_id, sub = rest.split("/", 1)
            sub_path = "/" + sub.lstrip("/")
        else:
            bundle_id = rest
            sub_path = "/Documents"
        return bundle_id, sub_path

    norm = posixpath.normpath("/" + raw.lstrip("/"))
    return None, norm


def _format_app_path(bundle_id: str, internal_path: str) -> str:
    clean = "/" + internal_path.lstrip("/")
    if clean != "/":
        clean = clean.rstrip("/")
    return f"{APP_PREFIX}{bundle_id}{clean}"


async def _connect_lockdown(udid: Optional[str]):
    if udid and udid != "iphone-usb-tether":
        return await create_using_usbmux(serial=udid)
    return await create_using_usbmux()


async def _open_house_arrest(lockdown, bundle_id: str) -> HouseArrestService:
    try:
        svc = await HouseArrestService.create(lockdown, bundle_id, documents_only=True)
        await svc.__aenter__()
        return svc
    except Exception:
        svc = await HouseArrestService.create(lockdown, bundle_id, documents_only=False)
        await svc.__aenter__()
        return svc


async def cmd_device_info(udid: Optional[str]) -> Dict[str, Any]:
    ld = await _connect_lockdown(udid)
    try:
        return {
            "ok": True,
            "serial": ld.udid,
            "name": ld.display_name or "Apple iPhone",
            "model": ld.product_type or "Apple iPhone",
            "os_version": ld.product_version or "",
        }
    finally:
        await ld.close()


async def _list_sharing_apps(lockdown) -> List[Dict[str, Any]]:
    ip = InstallationProxyService(lockdown)
    apps = await ip.get_apps(application_type="User", calculate_sizes=False)
    items: List[Dict[str, Any]] = []
    for bundle_id, info in apps.items():
        if not (info.get("UIFileSharingEnabled") or info.get("LSSupportsOpeningDocumentsInPlace")):
            continue
        display_name = (
            info.get("CFBundleDisplayName")
            or info.get("CFBundleName")
            or bundle_id
        )
        # Strip bidirectional control chars sometimes present in app titles (e.g. WhatsApp)
        clean_name = "".join(ch for ch in str(display_name) if ch not in ("\u200e", "\u200f")).strip()
        items.append({
            "name": clean_name or bundle_id,
            "bundle_id": bundle_id,
            "path": _format_app_path(bundle_id, "/Documents"),
            "size": 0,
            "is_dir": True,
            "is_app": True,
        })
    items.sort(key=lambda x: x["name"].lower())
    return items


async def _stat_entries(afc: AfcService, base_dir: str, entries: List[str], path_formatter) -> List[Dict[str, Any]]:
    sem = asyncio.Semaphore(16)

    async def _inspect(name: str) -> Optional[Dict[str, Any]]:
        if name in (".", ".."):
            return None
        full_afc = posixpath.join(base_dir, name)
        async with sem:
            try:
                st = await afc.stat(full_afc)
            except Exception:
                return {
                    "name": name,
                    "path": path_formatter(full_afc),
                    "size": 0,
                    "is_dir": False,
                }
        ifmt = st.get("st_ifmt", "")
        is_dir = ifmt in ("S_IFDIR", "S_IFLNK")
        size = 0 if is_dir else int(st.get("st_size") or 0)
        mtime = st.get("st_mtime")
        mtime_ts = mtime.timestamp() if hasattr(mtime, "timestamp") else 0
        return {
            "name": name,
            "path": path_formatter(full_afc),
            "size": size,
            "is_dir": is_dir,
            "mtime": mtime_ts,
        }

    results = await asyncio.gather(*(_inspect(e) for e in entries))
    items = [r for r in results if r is not None]
    return items


async def cmd_list(udid: Optional[str], remote_path: str) -> Dict[str, Any]:
    raw_path = (remote_path or "/DCIM").strip() or "/"
    ld = await _connect_lockdown(udid)
    try:
        # Virtual /Apps root showing File-Sharing / Files-compatible apps
        if raw_path.rstrip("/") == APPS_ROOT:
            items = await _list_sharing_apps(ld)
            return {
                "ok": True,
                "path": APPS_ROOT,
                "parent_path": "/",
                "items": items,
            }

        bundle_id, afc_path = _parse_app_path(raw_path)

        if bundle_id:
            ha = await _open_house_arrest(ld, bundle_id)
            try:
                entries = await ha.listdir(afc_path)
                items = await _stat_entries(
                    ha,
                    afc_path,
                    entries,
                    lambda p: _format_app_path(bundle_id, p),
                )
                items.sort(key=lambda x: (0 if x["is_dir"] else 1, x["name"].lower()))
                norm_sub = afc_path.rstrip("/") or "/"
                if norm_sub in ("/", "/Documents"):
                    parent_path = APPS_ROOT
                else:
                    parent_sub = posixpath.dirname(norm_sub)
                    parent_path = _format_app_path(bundle_id, parent_sub)
                return {
                    "ok": True,
                    "path": _format_app_path(bundle_id, norm_sub),
                    "parent_path": parent_path,
                    "items": items,
                }
            finally:
                await ha.aclose()

        # Standard AFC (/var/mobile/Media)
        async with AfcService(ld) as afc:
            clean_path = "/" + afc_path.strip("/")
            if clean_path != "/":
                clean_path = clean_path.rstrip("/")
            entries = await afc.listdir(clean_path)
            items = await _stat_entries(
                afc,
                clean_path,
                entries,
                lambda p: p,
            )

            # In /DCIM, sort newest folders (e.g. 117APPLE) first for quick access
            if clean_path == "/DCIM":
                items.sort(key=lambda x: (0 if x["is_dir"] else 1, x["name"].lower()), reverse=False)
                dirs = [i for i in items if i["is_dir"] and not i["name"].startswith(".")]
                hidden_dirs = [i for i in items if i["is_dir"] and i["name"].startswith(".")]
                files = [i for i in items if not i["is_dir"]]
                dirs.sort(key=lambda x: x["name"].lower(), reverse=True)
                files.sort(key=lambda x: x.get("mtime", 0), reverse=True)
                items = dirs + hidden_dirs + files
            else:
                items.sort(key=lambda x: (0 if x["is_dir"] else 1, x["name"].lower()))

            if clean_path == "/":
                items.insert(0, {
                    "name": "Apps (Files & Downloads)",
                    "path": APPS_ROOT,
                    "size": 0,
                    "is_dir": True,
                    "is_virtual": True,
                })

            parent_path = None
            if clean_path != "/":
                parent_path = posixpath.dirname(clean_path) or "/"

            return {
                "ok": True,
                "path": clean_path,
                "parent_path": parent_path,
                "items": items,
            }
    finally:
        await ld.close()


async def _collect_remote_files(afc: AfcService, afc_path: str, rel_prefix: str = "") -> List[Tuple[str, str, int]]:
    """Recursively expands a remote AFC file or directory into (afc_file_path, relative_local_name, size)."""
    st = await afc.stat(afc_path)
    ifmt = st.get("st_ifmt", "")
    base_name = posixpath.basename(afc_path.rstrip("/")) or "file"
    if ifmt not in ("S_IFDIR", "S_IFLNK"):
        rel = posixpath.join(rel_prefix, base_name) if rel_prefix else base_name
        return [(afc_path, rel, int(st.get("st_size") or 0))]

    collected: List[Tuple[str, str, int]] = []
    next_prefix = posixpath.join(rel_prefix, base_name) if rel_prefix else base_name
    for entry in await afc.listdir(afc_path):
        if entry in (".", ".."):
            continue
        child_path = posixpath.join(afc_path, entry)
        try:
            collected.extend(await _collect_remote_files(afc, child_path, next_prefix))
        except Exception:
            continue
    return collected


def _unique_local_path(dest_dir: Path, rel_name: str) -> Path:
    safe_parts = [p for p in Path(rel_name).parts if p not in ("", ".", "..", "/")]
    if not safe_parts:
        safe_parts = ["iphone_file"]
    target = dest_dir.joinpath(*safe_parts)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        return target
    stem = target.stem
    ext = target.suffix
    counter = 1
    while target.exists():
        target = target.with_name(f"{stem}_{counter}{ext}")
        counter += 1
    return target


async def _stream_pull_file(afc: AfcService, remote_afc_path: str, local_target: Path, size: int, on_chunk) -> int:
    if size <= 0:
        data = await afc.get_file_contents(remote_afc_path)
        with open(local_target, "wb") as f:
            f.write(data)
        await on_chunk(len(data))
        return len(data)

    handle = await afc.fopen(remote_afc_path, "r")
    written = 0
    try:
        with open(local_target, "wb") as f:
            while written < size:
                to_read = min(CHUNK_SIZE, size - written)
                chunk = await afc.fread(handle, to_read)
                if not chunk:
                    break
                f.write(chunk)
                written += len(chunk)
                await on_chunk(len(chunk))
    finally:
        await afc.fclose(handle)
    return written


async def cmd_pull(udid: Optional[str], dest_dir_str: str, items_json: str) -> None:
    dest_dir = Path(dest_dir_str)
    dest_dir.mkdir(parents=True, exist_ok=True)
    raw_items = json.loads(items_json)

    ld = await _connect_lockdown(udid)
    try:
        afc_media = AfcService(ld)
        await afc_media.__aenter__()
        ha_cache: Dict[str, HouseArrestService] = {}

        async def get_service(bundle_id: Optional[str]) -> AfcService:
            if not bundle_id:
                return afc_media
            if bundle_id not in ha_cache:
                ha_cache[bundle_id] = await _open_house_arrest(ld, bundle_id)
            return ha_cache[bundle_id]

        try:
            # Expand any selected folders into individual files so every file lands in Mac Inbox
            plan: List[Tuple[Optional[str], str, str, str, int]] = []
            for item in raw_items:
                orig_path = item.get("path", "") if isinstance(item, dict) else str(item)
                if not orig_path or orig_path.rstrip("/") == APPS_ROOT:
                    continue
                bundle_id, afc_path = _parse_app_path(orig_path)
                svc = await get_service(bundle_id)
                try:
                    expanded = await _collect_remote_files(svc, afc_path)
                    for sub_afc, rel_name, fsize in expanded:
                        orig_remote = _format_app_path(bundle_id, sub_afc) if bundle_id else sub_afc
                        plan.append((bundle_id, sub_afc, orig_remote, rel_name, fsize))
                except Exception as e:
                    _emit({
                        "event": "file_error",
                        "file": os.path.basename(orig_path) or orig_path,
                        "remote_path": orig_path,
                        "error": str(e),
                    })

            total_bytes = sum(max(0, p[4]) for p in plan)
            _emit({
                "event": "start",
                "total_files": len(plan),
                "total_bytes": total_bytes,
            })

            completed_bytes = 0
            for idx, (bundle_id, sub_afc, orig_remote, rel_name, fsize) in enumerate(plan, start=1):
                fname = os.path.basename(rel_name) or rel_name
                local_target = _unique_local_path(dest_dir, fname)
                _emit({
                    "event": "file_start",
                    "index": idx,
                    "total_files": len(plan),
                    "name": local_target.name,
                    "remote_path": orig_remote,
                    "size": fsize,
                    "dest_path": str(local_target),
                })

                current_file_bytes = 0

                async def on_chunk(delta: int):
                    nonlocal current_file_bytes
                    current_file_bytes += delta
                    _emit({
                        "event": "progress",
                        "bytes_transferred": completed_bytes + current_file_bytes,
                        "current_file_bytes": current_file_bytes,
                        "total_bytes": total_bytes,
                    })

                svc = await get_service(bundle_id)
                try:
                    actual_size = await _stream_pull_file(svc, sub_afc, local_target, fsize, on_chunk)
                    completed_bytes += actual_size
                    _emit({
                        "event": "file_done",
                        "index": idx,
                        "name": local_target.name,
                        "stored_path": str(local_target),
                        "size": actual_size,
                        "remote_path": orig_remote,
                        "bytes_transferred": completed_bytes,
                    })
                except Exception as e:
                    if local_target.exists():
                        try:
                            local_target.unlink()
                        except OSError:
                            pass
                    _emit({
                        "event": "file_error",
                        "index": idx,
                        "file": fname,
                        "remote_path": orig_remote,
                        "error": str(e),
                    })

            _emit({"event": "done", "bytes_transferred": completed_bytes})
        finally:
            await afc_media.aclose()
            for ha in ha_cache.values():
                try:
                    await ha.aclose()
                except Exception:
                    pass
    finally:
        await ld.close()


async def _stream_push_file(afc: AfcService, local_path: Path, remote_afc_path: str, on_chunk) -> int:
    size = local_path.stat().st_size
    if size <= 0:
        await afc.set_file_contents(remote_afc_path, b"")
        return 0

    handle = await afc.fopen(remote_afc_path, "w")
    sent = 0
    try:
        with open(local_path, "rb") as f:
            while True:
                chunk = f.read(CHUNK_SIZE)
                if not chunk:
                    break
                await afc.fwrite(handle, chunk)
                sent += len(chunk)
                await on_chunk(len(chunk))
    finally:
        await afc.fclose(handle)
    return sent


async def cmd_push(udid: Optional[str], target_dir: str, items_json: str) -> None:
    raw_items = json.loads(items_json)
    bundle_id, afc_dir = _parse_app_path(target_dir or "/Downloads")

    ld = await _connect_lockdown(udid)
    try:
        if bundle_id:
            svc = await _open_house_arrest(ld, bundle_id)
        else:
            svc = AfcService(ld)
            await svc.__aenter__()

        try:
            try:
                if not await svc.exists(afc_dir):
                    await svc.makedirs(afc_dir)
            except Exception:
                pass

            total_bytes = 0
            valid_items = []
            for item in raw_items:
                p = Path(item["path"])
                if p.exists() and p.is_file():
                    sz = p.stat().st_size
                    total_bytes += sz
                    valid_items.append({"path": p, "name": item.get("name") or p.name, "size": sz})

            _emit({
                "event": "start",
                "total_files": len(valid_items),
                "total_bytes": total_bytes,
            })

            completed_bytes = 0
            for idx, item in enumerate(valid_items, start=1):
                local_path: Path = item["path"]
                fname = os.path.basename(item["name"])
                fsize = item["size"]
                remote_dest = posixpath.join(afc_dir, fname)

                _emit({
                    "event": "file_start",
                    "index": idx,
                    "total_files": len(valid_items),
                    "name": fname,
                    "size": fsize,
                })

                current_file_bytes = 0

                async def on_chunk(delta: int):
                    nonlocal current_file_bytes
                    current_file_bytes += delta
                    _emit({
                        "event": "progress",
                        "bytes_transferred": completed_bytes + current_file_bytes,
                        "current_file_bytes": current_file_bytes,
                        "total_bytes": total_bytes,
                    })

                try:
                    sent = await _stream_push_file(svc, local_path, remote_dest, on_chunk)
                    completed_bytes += sent
                    display_dest = _format_app_path(bundle_id, remote_dest) if bundle_id else remote_dest
                    _emit({
                        "event": "file_done",
                        "index": idx,
                        "name": fname,
                        "size": sent,
                        "remote_path": display_dest,
                        "bytes_transferred": completed_bytes,
                    })
                except Exception as e:
                    _emit({
                        "event": "file_error",
                        "index": idx,
                        "file": fname,
                        "error": str(e),
                    })

            _emit({"event": "done", "bytes_transferred": completed_bytes})
        finally:
            await svc.aclose()
    finally:
        await ld.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="FlashDrop iOS USB Worker")
    sub = parser.add_subparsers(dest="command", required=True)

    p_info = sub.add_parser("device-info")
    p_info.add_argument("--udid", default=None)

    p_list = sub.add_parser("list")
    p_list.add_argument("--udid", default=None)
    p_list.add_argument("--path", default="/DCIM")

    p_pull = sub.add_parser("pull")
    p_pull.add_argument("--udid", default=None)
    p_pull.add_argument("--dest", required=True)
    p_pull.add_argument("--items", required=True)

    p_push = sub.add_parser("push")
    p_push.add_argument("--udid", default=None)
    p_push.add_argument("--target", default="/Downloads")
    p_push.add_argument("--items", required=True)

    args = parser.parse_args()

    try:
        if args.command == "device-info":
            res = asyncio.run(cmd_device_info(args.udid))
            _emit(res)
        elif args.command == "list":
            res = asyncio.run(cmd_list(args.udid, args.path))
            _emit(res)
        elif args.command == "pull":
            asyncio.run(cmd_pull(args.udid, args.dest, args.items))
        elif args.command == "push":
            asyncio.run(cmd_push(args.udid, args.target, args.items))
        return 0
    except (PyMobileDevice3Exception, AfcException, AfcFileNotFoundError) as e:
        _emit({"ok": False, "event": "error", "error": str(e)})
        return 1
    except Exception as e:
        _emit({"ok": False, "event": "error", "error": str(e)})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
