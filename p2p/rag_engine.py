import json
import logging
import math
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pypdf
from google import genai

from .config import DATA_DIR, RAG_DIR

logger = logging.getLogger("FlashDrop.RAG")

CONFIG_PATH = DATA_DIR / "rag_config.json"
DB_PATH = RAG_DIR / "flashdrop_rag.db"

DEFAULT_CHAT_MODEL = "gemini-3.5-flash-lite"
DEFAULT_EMBED_MODEL = "gemini-embedding-001"

SUPPORTED_EXTENSIONS = {
    ".pdf", ".txt", ".md", ".markdown", ".py", ".js", ".ts", ".html", ".css",
    ".json", ".csv", ".sh", ".bash", ".zsh", ".xml", ".log", ".yaml", ".yml",
    ".c", ".cpp", ".h", ".java", ".go", ".rs", ".sql", ".rst",
    ".pptx", ".ppt", ".docx", ".doc", ".xlsx", ".xls",
    ".png", ".jpg", ".jpeg", ".webp", ".bmp"
}


def _cosine_similarity(v1: List[float], v2: List[float]) -> float:
    dot = 0.0
    norm1 = 0.0
    norm2 = 0.0
    for a, b in zip(v1, v2):
        dot += a * b
        norm1 += a * a
        norm2 += b * b
    if norm1 <= 0.0 or norm2 <= 0.0:
        return 0.0
    return dot / (math.sqrt(norm1) * math.sqrt(norm2))


class RAGEngine:
    def __init__(self):
        self._lock = threading.RLock()
        self._db_path = DB_PATH
        self._config_path = CONFIG_PATH
        self.chat_model = DEFAULT_CHAT_MODEL
        self.embed_model = DEFAULT_EMBED_MODEL
        self._api_key: Optional[str] = None
        self._client: Optional[genai.Client] = None

        self._init_db()
        self._load_config()

    def _init_db(self):
        with sqlite3.connect(self._db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS rag_chunks (
                    id TEXT PRIMARY KEY,
                    file_id TEXT,
                    filename TEXT,
                    chunk_index INTEGER,
                    page_number INTEGER,
                    text_content TEXT,
                    embedding TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_file_id ON rag_chunks(file_id);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_filename ON rag_chunks(filename);")
            conn.commit()

    def _load_config(self):
        # 1. Environment variable
        env_key = os.environ.get("GEMINI_API_KEY", "").strip()

        # 2. Check .env file in project root
        dotenv_key = ""
        dotenv_path = DATA_DIR.parent / ".env"
        if dotenv_path.exists():
            try:
                for line in dotenv_path.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if line.startswith("GEMINI_API_KEY="):
                        dotenv_key = line.split("=", 1)[1].strip().strip('"').strip("'")
            except Exception:
                pass

        # 3. Saved UI config
        saved_key = ""
        if self._config_path.exists():
            try:
                data = json.loads(self._config_path.read_text(encoding="utf-8"))
                saved_key = str(data.get("api_key", "")).strip()
                self.chat_model = str(data.get("model", DEFAULT_CHAT_MODEL)).strip() or DEFAULT_CHAT_MODEL
            except Exception as e:
                logger.warning(f"Failed to read RAG config: {e}")

        key = env_key or dotenv_key or saved_key
        if key:
            self._set_key_internal(key)

    def _set_key_internal(self, key: str):
        cleaned = (key or "").strip()
        if not cleaned:
            self._api_key = None
            self._client = None
            return
        self._api_key = cleaned
        try:
            self._client = genai.Client(api_key=cleaned)
        except Exception as e:
            logger.error(f"Failed to initialize Gemini client: {e}")
            self._client = None

    def set_config(self, api_key: str, model: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            key = (api_key or "").strip()
            if model:
                self.chat_model = model.strip()

            if key:
                self._set_key_internal(key)
            elif api_key == "":
                self._set_key_internal("")

            # Persist to JSON file
            try:
                data = {
                    "api_key": self._api_key or "",
                    "model": self.chat_model,
                    "updated_at": time.time(),
                }
                self._config_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
            except Exception as e:
                logger.error(f"Failed to persist RAG config: {e}")

            return self.get_status()

    def is_configured(self) -> bool:
        return bool(self._api_key and self._client)

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            masked_key = ""
            if self._api_key:
                masked_key = self._api_key[:4] + "..." + self._api_key[-4:] if len(self._api_key) > 8 else "***"

            indexed_files = []
            try:
                with sqlite3.connect(self._db_path) as conn:
                    cur = conn.cursor()
                    cur.execute("""
                        SELECT file_id, filename, COUNT(*) as chunks, MIN(created_at) as created_at
                        FROM rag_chunks
                        GROUP BY file_id, filename
                        ORDER BY created_at DESC
                    """)
                    for row in cur.fetchall():
                        indexed_files.append({
                            "file_id": row[0],
                            "filename": row[1],
                            "chunks": row[2],
                            "created_at": row[3],
                        })
            except Exception as e:
                logger.warning(f"Failed to query indexed files: {e}")

            return {
                "configured": self.is_configured(),
                "masked_api_key": masked_key,
                "model": self.chat_model,
                "embed_model": self.embed_model,
                "indexed_files": indexed_files,
                "total_indexed": len(indexed_files),
            }

    def is_file_indexed(self, file_id: str) -> bool:
        if not file_id:
            return False
        with sqlite3.connect(self._db_path) as conn:
            cur = conn.cursor()
            cur.execute("SELECT 1 FROM rag_chunks WHERE file_id = ? OR filename = ? LIMIT 1", (file_id, file_id))
            return cur.fetchone() is not None

    def is_supported(self, filename: str) -> bool:
        return Path(filename).suffix.lower() in SUPPORTED_EXTENSIONS

    def extract_text_pages(self, file_path: Path) -> List[Tuple[str, int]]:
        """Returns a list of (text_content, page_number) tuples."""
        suffix = file_path.suffix.lower()
        pages: List[Tuple[str, int]] = []

        if suffix == ".pdf":
            try:
                reader = pypdf.PdfReader(str(file_path))
                for page_idx, page in enumerate(reader.pages, start=1):
                    txt = page.extract_text() or ""
                    if txt.strip():
                        pages.append((txt.strip(), page_idx))
            except Exception as e:
                logger.error(f"Error parsing PDF {file_path}: {e}")
                raise RuntimeError(f"Could not read PDF: {e}")
        elif suffix in {".pptx", ".ppt"}:
            try:
                import zipfile
                import xml.etree.ElementTree as ET
                import re

                with zipfile.ZipFile(str(file_path), "r") as zf:
                    slide_files = [f for f in zf.namelist() if f.startswith("ppt/slides/slide") and f.endswith(".xml")]
                    def slide_num(name):
                        m = re.search(r"slide(\d+)\.xml", name)
                        return int(m.group(1)) if m else 0
                    slide_files.sort(key=slide_num)
                    for s in slide_files:
                        num = slide_num(s)
                        content = zf.read(s)
                        root = ET.fromstring(content)
                        texts = [elem.text for elem in root.iter() if elem.tag.endswith("}t") and elem.text and elem.text.strip()]
                        combined = " ".join(texts).strip()
                        if combined:
                            pages.append((f"[Slide {num}]:\n{combined}", num))
            except Exception as e:
                logger.error(f"Error parsing presentation {file_path}: {e}")
                raise RuntimeError(f"Could not read presentation: {e}")
        elif suffix in {".docx", ".doc"}:
            try:
                import zipfile
                import xml.etree.ElementTree as ET
                with zipfile.ZipFile(str(file_path), "r") as zf:
                    xml_content = zf.read("word/document.xml")
                    root = ET.fromstring(xml_content)
                    texts = [elem.text for elem in root.iter() if elem.tag.endswith("}t") and elem.text and elem.text.strip()]
                    combined = " ".join(texts).strip()
                    if combined:
                        pages.append((combined, 1))
            except Exception as e:
                logger.error(f"Error parsing Word doc {file_path}: {e}")
                raise RuntimeError(f"Could not read Word document: {e}")
        elif suffix in {".xlsx", ".xls"}:
            try:
                import openpyxl
                wb = openpyxl.load_workbook(str(file_path), data_only=True)
                for sheet_idx, sheet_name in enumerate(wb.sheetnames, start=1):
                    sheet = wb[sheet_name]
                    rows_text = []
                    for row in sheet.iter_rows(values_only=True):
                        row_vals = [str(cell) for cell in row if cell is not None]
                        if row_vals:
                            rows_text.append(" | ".join(row_vals))
                    if rows_text:
                        pages.append((f"[Sheet: {sheet_name}]:\n" + "\n".join(rows_text[:500]), sheet_idx))
            except Exception as e:
                logger.error(f"Error reading Excel file {file_path}: {e}")
                raise RuntimeError(f"Could not read Excel file: {e}")
        elif suffix in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
            try:
                img_bytes = file_path.read_bytes()
                from google.genai import types
                mime_map = {
                    ".png": "image/png",
                    ".jpg": "image/jpeg",
                    ".jpeg": "image/jpeg",
                    ".webp": "image/webp",
                    ".bmp": "image/bmp",
                }
                mime = mime_map.get(suffix, "image/jpeg")
                img_part = types.Part.from_bytes(data=img_bytes, mime_type=mime)
                ocr_prompt = "Transcribe and extract all text, headings, diagrams, code, and details in this image thoroughly so it can be indexed and queried."
                ocr_text = self._generate_with_fallback([img_part, ocr_prompt])
                if ocr_text.strip():
                    pages.append((f"Content of {file_path.name}:\n{ocr_text.strip()}", 1))
                else:
                    pages.append((f"[Image file: {file_path.name}]", 1))
            except Exception as e:
                logger.warning(f"Image analysis error on {file_path.name}: {e}")
                pages.append((f"[Image file: {file_path.name}]", 1))
        elif suffix in SUPPORTED_EXTENSIONS:
            try:
                content = file_path.read_text(encoding="utf-8", errors="ignore")
                if content.strip():
                    pages.append((content.strip(), 1))
            except Exception as e:
                logger.error(f"Error reading file {file_path}: {e}")
                raise RuntimeError(f"Could not read document: {e}")

        return pages

    def _embed_with_fallback(self, contents: Any, max_retries: int = 3) -> Any:
        import re
        models_to_try = [self.embed_model, "gemini-embedding-001", "gemini-embedding-2", "text-embedding-004"]
        last_err = None
        for attempt in range(max_retries):
            for m in models_to_try:
                if not m:
                    continue
                try:
                    res = self._client.models.embed_content(model=m, contents=contents)
                    self.embed_model = m
                    return res
                except Exception as e:
                    last_err = e
                    err_str = str(e).lower()
                    if "404" in err_str or "not found" in err_str or "not supported" in err_str:
                        continue
                    if "429" in err_str or "resource_exhausted" in err_str or "quota" in err_str:
                        wait_sec = 4.0 * (attempt + 1)
                        m_delay = re.search(r"retry in (\d+(?:\.\d+)?)s", str(e), re.IGNORECASE)
                        if m_delay:
                            wait_sec = min(float(m_delay.group(1)) + 1.0, 32.0)
                        logger.warning(f"Embedding rate limited (429). Retrying in {wait_sec:.1f}s (attempt {attempt + 1}/{max_retries})...")
                        time.sleep(wait_sec)
                        break
                    raise
        raise RuntimeError(f"Failed to generate embedding: {last_err}")

    def _generate_with_fallback(self, contents: Any, max_retries: int = 3) -> str:
        import re
        models_to_try = [self.chat_model, "gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-flash-latest", "gemini-2.5-flash-lite"]
        last_err = None
        for attempt in range(max_retries):
            for m in models_to_try:
                if not m:
                    continue
                try:
                    res = self._client.models.generate_content(model=m, contents=contents)
                    if res and res.text:
                        self.chat_model = m
                        return res.text
                except Exception as e:
                    last_err = e
                    err_str = str(e).lower()
                    if "404" in err_str or "503" in err_str or "not found" in err_str or "unavailable" in err_str:
                        continue
                    if "429" in err_str or "resource_exhausted" in err_str or "quota" in err_str:
                        wait_sec = 4.0 * (attempt + 1)
                        m_delay = re.search(r"retry in (\d+(?:\.\d+)?)s", str(e), re.IGNORECASE)
                        if m_delay:
                            wait_sec = min(float(m_delay.group(1)) + 1.0, 32.0)
                        logger.warning(f"Generation rate limited (429). Retrying in {wait_sec:.1f}s (attempt {attempt + 1}/{max_retries})...")
                        time.sleep(wait_sec)
                        break
                    raise
        res = self._client.models.generate_content(model="gemini-3.5-flash-lite", contents=contents)
        return res.text or "No response generated."

    def chunk_document(
        self, pages: List[Tuple[str, int]], chunk_size_words: int = 400, overlap_words: int = 80
    ) -> List[Dict[str, Any]]:
        chunks: List[Dict[str, Any]] = []
        chunk_idx = 0

        for text, page_num in pages:
            words = text.split()
            if not words:
                continue

            if len(words) <= chunk_size_words:
                chunks.append({
                    "chunk_index": chunk_idx,
                    "page_number": page_num,
                    "text": text,
                })
                chunk_idx += 1
                continue

            start = 0
            while start < len(words):
                end = min(start + chunk_size_words, len(words))
                chunk_text = " ".join(words[start:end])
                if chunk_text.strip():
                    chunks.append({
                        "chunk_index": chunk_idx,
                        "page_number": page_num,
                        "text": chunk_text,
                    })
                    chunk_idx += 1

                if end >= len(words):
                    break
                start += (chunk_size_words - overlap_words)

        return chunks

    def index_file(self, file_path: Path, file_id: str, filename: str) -> Dict[str, Any]:
        if not self.is_configured():
            raise ValueError("Gemini API key is not configured. Please enter your API key first.")

        if not file_path.is_file():
            raise FileNotFoundError(f"File not found: {file_path}")

        # 1. Extract text
        pages = self.extract_text_pages(file_path)
        if not pages:
            raise ValueError(f"No readable text could be extracted from {filename}.")

        # 2. Chunk text
        chunks = self.chunk_document(pages)
        if not chunks:
            raise ValueError("Document was empty after processing.")

        # 3. Generate embeddings with Gemini in batches
        texts = [c["text"] for c in chunks]
        embeddings: List[List[float]] = []

        batch_size = 25
        for i in range(0, len(texts), batch_size):
            batch = texts[i : i + batch_size]
            try:
                res = self._embed_with_fallback(batch)
                for emb in res.embeddings:
                    embeddings.append(list(emb.values))
            except Exception as e:
                logger.error(f"Gemini embedding error: {e}")
                raise RuntimeError(f"Embedding failed via Gemini API: {e}")
            if i + batch_size < len(texts):
                time.sleep(0.3)

        # 4. Store in SQLite
        with sqlite3.connect(self._db_path) as conn:
            conn.execute("DELETE FROM rag_chunks WHERE file_id = ? OR filename = ?", (file_id, filename))
            for c, emb in zip(chunks, embeddings):
                chunk_id = str(uuid.uuid4())
                conn.execute(
                    """
                    INSERT INTO rag_chunks (id, file_id, filename, chunk_index, page_number, text_content, embedding)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        chunk_id,
                        file_id,
                        filename,
                        c["chunk_index"],
                        c["page_number"],
                        c["text"],
                        json.dumps(emb),
                    ),
                )
            conn.commit()

        return {
            "file_id": file_id,
            "filename": filename,
            "chunks_indexed": len(chunks),
            "pages": len(pages),
        }

    def query(
        self,
        question: str,
        file_id: Optional[str] = None,
        file_ids: Optional[List[str]] = None,
        top_k: int = 8,
    ) -> Dict[str, Any]:
        if not self.is_configured():
            raise ValueError("Gemini API key is not configured. Please enter your API key first.")

        cleaned_q = question.strip()
        if not cleaned_q:
            raise ValueError("Question cannot be empty.")

        # Normalize target file identifiers
        targets: List[str] = []
        raw_candidates = (file_ids or []) + ([file_id] if file_id else [])
        for candidate in raw_candidates:
            if not candidate:
                continue
            if isinstance(candidate, str):
                parts = [p.strip() for p in candidate.split(",") if p.strip()]
            else:
                parts = [str(candidate).strip()]
            for p in parts:
                if p and p.lower() not in ("none", "null", "undefined") and p not in targets:
                    targets.append(p)

        q_lower = cleaned_q.lower()
        is_system_q = any(w in q_lower for w in ("iphone", "ios", "android", "phone", "connect", "how to", "transfer", "wifi", "hotspot", "usb", "help", "with this", "flashdrop", "airdrop", "download"))

        def _get_flashdrop_guide() -> str:
            return (
                f"You are FlashDrop AI Assistant built into FlashDrop — a high-speed peer-to-peer file transfer platform for macOS, iOS (iPhone/iPad), Android, and PC.\n\n"
                f"=== FLASHDROP CAPABILITIES & CONNECTION GUIDE ===\n"
                f"1. How to connect iPhone / iPad:\n"
                f"   • Option A (Wi-Fi / Local Network):\n"
                f"     - Ensure iPhone is connected to the same Wi-Fi as this Mac.\n"
                f"     - Open Safari on iPhone and navigate to the Mac's IP (e.g. http://<Mac-IP>:5001 as shown on the Mac dashboard).\n"
                f"     - You can now upload or download files directly in Safari!\n"
                f"   • Option B (Direct USB Cable - Ultra Fast, Works without Wi-Fi):\n"
                f"     - Step 1: Connect your iPhone to Mac with a Lightning or USB-C cable.\n"
                f"     - Step 2: Tap 'Trust This Computer' on the iPhone screen.\n"
                f"     - Step 3: On iPhone, open Settings > Personal Hotspot and turn ON 'Allow Others to Join' (choose 'USB Only').\n"
                f"     - Step 4: Open Safari on iPhone and navigate to http://172.20.10.2:5001 (or the IP listed in FlashDrop's USB Cable tab).\n"
                f"   • Option C (Native Apple AirDrop / Share Sheet):\n"
                f"     - In FlashDrop, go to the 'USB Cable' tab > '🍏 iPhone (iOS)', select files, and click 'Share Selected Files to iPhone'.\n\n"
                f"2. How to connect Android:\n"
                f"   • Wi-Fi: Open Chrome on Android and visit http://<Mac-IP>:5001.\n"
                f"   • USB Cable: Enable USB Debugging in Android Developer Settings, plug into USB, and transfer files via FlashDrop's USB tab.\n\n"
                f"3. AI Chat & Document Analysis:\n"
                f"   • Select files in Inbox or Outbox and click 'Ask FlashDrop AI' to search, ask questions, or locate specific slides/pages.\n\n"
                f"=== USER QUESTION ===\n"
                f"{cleaned_q}\n\n"
                f"=== INSTRUCTIONS ===\n"
                f"Provide a clear, helpful, and friendly step-by-step response to the user's question."
            )

        # If no specific documents are targeted and the user asks a system or connection question, answer with FlashDrop's built-in system guide directly
        if not targets and is_system_q:
            try:
                answer = self._generate_with_fallback(_get_flashdrop_guide())
                return {
                    "answer": answer,
                    "sources": [],
                    "model": self.chat_model,
                }
            except Exception as e:
                logger.error(f"Gemini generation error: {e}")
                raise RuntimeError(f"Gemini generation failed: {e}")

        # 1. Retrieve candidates from SQLite
        candidates = []
        with sqlite3.connect(self._db_path) as conn:
            cur = conn.cursor()
            if targets:
                placeholders = ",".join("?" for _ in targets)
                cur.execute(
                    f"SELECT id, file_id, filename, chunk_index, page_number, text_content, embedding FROM rag_chunks WHERE file_id IN ({placeholders}) OR filename IN ({placeholders})",
                    tuple(targets + targets),
                )
            else:
                cur.execute(
                    "SELECT id, file_id, filename, chunk_index, page_number, text_content, embedding FROM rag_chunks"
                )

            rows = cur.fetchall()

        # If no chunks match
        if not rows:
            if not is_system_q:
                if targets:
                    target_names = ", ".join(f"'{t}'" for t in targets[:4])
                    more_txt = f" and {len(targets) - 4} more" if len(targets) > 4 else ""
                    return {
                        "answer": f"The selected document(s) ({target_names}{more_txt}) have not been indexed yet. Please click 'Index Document' to prepare them for questions.",
                        "sources": [],
                        "model": self.chat_model,
                    }
                else:
                    return {
                        "answer": "No documents are currently indexed in FlashDrop AI. Memory has been cleared and no previous task or document data is available. Please select or receive a file and index it to ask questions.",
                        "sources": [],
                        "model": self.chat_model,
                    }

            general_prompt = _get_flashdrop_guide()
            try:
                answer = self._generate_with_fallback(general_prompt)
                return {
                    "answer": answer,
                    "sources": [],
                    "model": self.chat_model,
                }
            except Exception as e:
                logger.error(f"Gemini generation error: {e}")
                raise RuntimeError(f"Gemini generation failed: {e}")

        # 2. Embed question with fallback
        try:
            q_res = self._embed_with_fallback(cleaned_q)
            q_vector = list(q_res.embeddings[0].values)
        except Exception as e:
            logger.error(f"Failed to embed query: {e}")
            raise RuntimeError(f"Failed to generate query embedding: {e}")

        # 3. Compute cosine similarities
        for row in rows:
            chunk_emb = json.loads(row[6])
            score = _cosine_similarity(q_vector, chunk_emb)
            candidates.append({
                "id": row[0],
                "file_id": row[1],
                "filename": row[2],
                "chunk_index": row[3],
                "page_number": row[4],
                "text": row[5],
                "score": score,
            })

        # Sort highest similarity first
        candidates.sort(key=lambda x: x["score"], reverse=True)
        effective_k = min(max(top_k, len(targets) * 3 if targets else top_k), 16)
        top_chunks = candidates[:effective_k]

        # 4. Formulate Prompt with explicit multi-document context and citations
        context_parts = []
        sources = []
        for idx, ch in enumerate(top_chunks, start=1):
            page_info = (
                f"Slide {ch['page_number']}"
                if ch['filename'].lower().endswith(('.pptx', '.ppt'))
                else (f"Page {ch['page_number']}" if ch["page_number"] else f"Chunk #{ch['chunk_index'] + 1}")
            )
            context_parts.append(f"[Excerpt {idx} - Document: '{ch['filename']}' ({page_info})]:\n{ch['text']}")
            sources.append({
                "filename": ch["filename"],
                "page": ch["page_number"],
                "chunk_index": ch["chunk_index"],
                "score": round(ch["score"], 4),
                "snippet": ch["text"][:160] + "...",
            })

        context_str = "\n\n---\n\n".join(context_parts)
        unique_docs = list(dict.fromkeys([ch["filename"] for ch in top_chunks]))
        if not unique_docs and targets:
            unique_docs = targets
        doc_summary = ", ".join(f"'{d}'" for d in unique_docs) if unique_docs else "the selected document(s)"

        prompt = (
            f"You are FlashDrop AI Assistant analyzing the following document(s): {doc_summary}.\n"
            f"Below are the most relevant excerpts retrieved from these documents:\n\n"
            f"=== DOCUMENT CONTEXT ===\n"
            f"{context_str}\n\n"
            f"=== USER QUESTION ===\n"
            f"{cleaned_q}\n\n"
            f"=== INSTRUCTIONS ===\n"
            f"1. Answer the user's question directly, accurately, and thoroughly based on the document excerpts provided above.\n"
            f"2. Explicitly cite WHICH document and WHICH slide or page number contains the answer or questions (e.g. '[8. AVERAGE_Vivek.pptx - Slide 12]').\n"
            f"3. If the user asks whether questions, formulas, or concepts for a specific topic (e.g. 'average') exist, search the excerpts. If found in one of the documents, highlight which document and slide numbers they are on. If not found in any of the excerpts, clearly state that none of the provided documents appear to contain that topic.\n"
            f"4. If the user asks for a specific file (e.g. 'give me remainder theorem ppt' or 'which one is the remainder one'), clearly state the matching file name prominently at the start of your response (e.g. '**The document you are looking for is: 7. REMAINDER THEOREM_Vivek.pptx**') and summarize its structure.\n\n"
            f"=== ASSISTANT RESPONSE ==="
        )

        # 5. Call Gemini LLM with fallback
        try:
            answer_text = self._generate_with_fallback(prompt)
        except Exception as e:
            logger.error(f"Gemini generation error: {e}")
            raise RuntimeError(f"Gemini generation failed: {e}")

        return {
            "answer": answer_text,
            "sources": sources,
            "matched_documents": unique_docs,
            "model": self.chat_model,
        }

    def delete_file_index(self, file_id: str) -> int:
        with sqlite3.connect(self._db_path) as conn:
            cur = conn.cursor()
            cur.execute("DELETE FROM rag_chunks WHERE file_id = ? OR filename = ?", (file_id, file_id))
            deleted = cur.rowcount
            conn.commit()
            return deleted

    def clear_all_index(self) -> int:
        with sqlite3.connect(self._db_path) as conn:
            cur = conn.cursor()
            cur.execute("DELETE FROM rag_chunks")
            deleted = cur.rowcount
            conn.commit()
            return deleted
