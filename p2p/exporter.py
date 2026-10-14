import io
import os
import struct
import zipfile
from pathlib import Path


def create_zip_archive(files: list[tuple[str, Path]]) -> bytes:
    """Create in-memory zip archive for files."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        used_names = set()
        for original_name, path in files:
            if not path.is_file():
                continue
            name = os.path.basename(original_name)
            base, ext = os.path.splitext(name)
            counter = 1
            unique_name = name
            while unique_name in used_names:
                unique_name = f"{base}_{counter}{ext}"
                counter += 1
            used_names.add(unique_name)
            zf.write(path, arcname=unique_name)
    return buf.getvalue()


def _get_jpeg_size(data: bytes) -> tuple[int, int]:
    try:
        idx = 2
        while idx < len(data) - 8:
            if data[idx] != 0xFF:
                idx += 1
                continue
            marker = data[idx + 1]
            length = struct.unpack(">H", data[idx + 2:idx + 4])[0]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3):
                height, width = struct.unpack(">HH", data[idx + 5:idx + 9])
                return max(width, 100), max(height, 100)
            idx += 2 + length
    except Exception:
        pass
    return 600, 800


def create_pdf_document(files: list[tuple[str, Path]]) -> bytes:
    """Pure Python PDF builder compiling images and text into a multi-page PDF document."""
    buf = io.BytesIO()
    objects = []

    def add_obj(content: bytes) -> int:
        objects.append(content)
        return len(objects)

    page_obj_ids = []

    for name, path in files:
        if not path.is_file():
            continue
        ext = path.suffix.lower()
        try:
            data = path.read_bytes()
        except OSError:
            continue

        if ext in (".jpg", ".jpeg"):
            w, h = _get_jpeg_size(data)
            img_obj_id = add_obj(
                f"<</Type /XObject /Subtype /Image /Width {w} /Height {h} /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length {len(data)}>>\nstream\n".encode("utf-8")
                + data
                + b"\nendstream"
            )
            content = f"q {w} 0 0 {h} 0 0 cm /Img{img_obj_id} Do Q".encode("utf-8")
            content_obj_id = add_obj(f"<</Length {len(content)}>>\nstream\n".encode("utf-8") + content + b"\nendstream")
            page_obj_id = add_obj(
                f"<</Type /Page /Parent 3 0 R /MediaBox [0 0 {w} {h}] /Contents {content_obj_id} 0 R /Resources <</XObject <</Img{img_obj_id} {img_obj_id} 0 R>>>> >>".encode("utf-8")
            )
            page_obj_ids.append(page_obj_id)
        else:
            header_text = f"FlashDrop Export: {name}\nFile Size: {len(data)} bytes\n\n"
            text_body = ""
            if ext in (".txt", ".md", ".py", ".js", ".json", ".html", ".css", ".xml", ".sh", ".csv"):
                text_body = data.decode("utf-8", errors="ignore")[:2500]

            lines = (header_text + text_body).replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)").split("\n")
            pdf_ops = ["BT /F1 12 Tf 40 750 Td 14 TL"]
            for line in lines[:45]:
                safe_line = line[:85]
                pdf_ops.append(f"({safe_line}) '")
            pdf_ops.append("ET")
            content = "\n".join(pdf_ops).encode("utf-8")

            font_obj_id = add_obj(b"<</Type /Font /Subtype /Type1 /BaseFont /Helvetica>>")
            content_obj_id = add_obj(f"<</Length {len(content)}>>\nstream\n".encode("utf-8") + content + b"\nendstream")
            page_obj_id = add_obj(
                f"<</Type /Page /Parent 3 0 R /MediaBox [0 0 595 842] /Contents {content_obj_id} 0 R /Resources <</Font <</F1 {font_obj_id} 0 R>>>> >>".encode("utf-8")
            )
            page_obj_ids.append(page_obj_id)

    if not page_obj_ids:
        content = b"BT /F1 16 Tf 50 750 Td (FlashDrop Export - No files selected) Tj ET"
        font_obj_id = add_obj(b"<</Type /Font /Subtype /Type1 /BaseFont /Helvetica>>")
        content_obj_id = add_obj(f"<</Length {len(content)}>>\nstream\n".encode("utf-8") + content + b"\nendstream")
        page_obj_id = add_obj(
            f"<</Type /Page /Parent 3 0 R /MediaBox [0 0 595 842] /Contents {content_obj_id} 0 R /Resources <</Font <</F1 {font_obj_id} 0 R>>>> >>".encode("utf-8")
        )
        page_obj_ids.append(page_obj_id)

    pages_refs = " ".join(f"{pid + 3} 0 R" for pid in page_obj_ids)
    pages_obj = f"<</Type /Pages /Kids [{pages_refs}] /Count {len(page_obj_ids)}>>".encode("utf-8")

    all_objects = [
        b"<</Type /Catalog /Pages 3 0 R>>",
        b"<</Type /Outlines /Count 0>>",
        pages_obj,
    ] + objects

    buf.write(b"%PDF-1.4\n")
    offsets = []

    for idx, obj in enumerate(all_objects, start=1):
        offsets.append(buf.tell())
        buf.write(f"{idx} 0 obj\n".encode("utf-8"))
        buf.write(obj)
        buf.write(b"\nendobj\n")

    xref_offset = buf.tell()
    buf.write(f"xref\n0 {len(all_objects) + 1}\n0000000000 65535 f \n".encode("utf-8"))
    for off in offsets:
        buf.write(f"{off:010d} 00000 n \n".encode("utf-8"))

    buf.write(f"trailer\n<</Size {len(all_objects) + 1} /Root 1 0 R>>\nstartxref\n{xref_offset}\n%%EOF\n".encode("utf-8"))
    return buf.getvalue()
