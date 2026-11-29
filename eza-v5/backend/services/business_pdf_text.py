"""Bounded PDF text-layer extraction for Business simple creation (07I.5B.1).

Text-layer only via pypdf. No OCR. No external document services.
"""
from __future__ import annotations

import io
from typing import Any

from backend.services.business_yansi.service import fail

# Hard limits — fail closed before unbounded work.
MAX_PDF_BYTES = 8 * 1024 * 1024  # 8 MiB
MAX_PDF_PAGES = 40
MAX_EXTRACTED_CHARS = 50_000
MIN_EXTRACTED_CHARS = 8


def pdf_extraction_limits() -> dict[str, Any]:
    return {
        "maxBytes": MAX_PDF_BYTES,
        "maxPages": MAX_PDF_PAGES,
        "maxExtractedChars": MAX_EXTRACTED_CHARS,
        "minExtractedChars": MIN_EXTRACTED_CHARS,
        "ocrEnabled": False,
        "externalProcessing": False,
        "library": "pypdf",
    }


def extract_pdf_text_layer(pdf_bytes: bytes) -> tuple[str, dict[str, Any]]:
    """Extract embedded text from a PDF. Controlled errors for bad inputs."""
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        fail("pdf_empty", 422)
    data = bytes(pdf_bytes)
    if len(data) > MAX_PDF_BYTES:
        fail("pdf_too_large", 422)
    if not data.startswith(b"%PDF"):
        fail("unsupported_document_type", 422)

    try:
        from pypdf import PdfReader
        from pypdf.errors import FileNotDecryptedError, PdfReadError
    except ImportError as exc:  # pragma: no cover — dependency required in this phase
        fail("pdf_extractor_unavailable", 503)
        raise exc

    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
    except PdfReadError:
        fail("pdf_malformed", 422)
    except Exception:
        fail("pdf_malformed", 422)

    if getattr(reader, "is_encrypted", False):
        # Try empty-password unlock; otherwise controlled error (no brute force).
        try:
            unlocked = reader.decrypt("")  # type: ignore[attr-defined]
        except Exception:
            unlocked = 0
        if not unlocked:
            fail("pdf_encrypted", 422)

    try:
        pages = reader.pages
        page_count = len(pages)
    except Exception:
        fail("pdf_malformed", 422)

    if page_count == 0:
        fail("pdf_empty", 422)
    if page_count > MAX_PDF_PAGES:
        fail("pdf_too_many_pages", 422)

    chunks: list[str] = []
    total = 0
    try:
        for page in pages:
            try:
                text = page.extract_text() or ""
            except Exception:
                text = ""
            text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
            if not text:
                continue
            remaining = MAX_EXTRACTED_CHARS - total
            if remaining <= 0:
                break
            if len(text) > remaining:
                text = text[:remaining]
            chunks.append(text)
            total += len(text)
            if total >= MAX_EXTRACTED_CHARS:
                break
    except FileNotDecryptedError:
        fail("pdf_encrypted", 422)
    except PdfReadError:
        fail("pdf_malformed", 422)

    combined = "\n\n".join(chunks).strip()
    if len(combined) < MIN_EXTRACTED_CHARS:
        # Typical for scanned/image-only PDFs — no OCR fallback.
        fail("pdf_no_text_layer", 422)
    if len(combined) > MAX_EXTRACTED_CHARS:
        combined = combined[:MAX_EXTRACTED_CHARS]

    meta = {
        "pageCount": page_count,
        "extractedChars": len(combined),
        "truncated": total >= MAX_EXTRACTED_CHARS and len("\n\n".join(chunks)) >= MAX_EXTRACTED_CHARS,
        "ocrUsed": False,
        **pdf_extraction_limits(),
    }
    return combined, meta
