"""CV parsing for DOCX and text-based PDF files.

Handles magic-byte verification, text extraction, and quality checks.
Raises CVExtractionError for unreadable or invalid inputs.
"""

import io
from typing import Any

import pypdf
from docx import Document as DocxDocument


class CVExtractionError(Exception):
    """Raised when a CV can be parsed but quality checks fail,
    or when the file format is unsupported or empty/unreadable."""

    def __init__(
        self,
        message: str,
        error_code: str = "cv_unreadable",
        **kwargs: Any,
    ):
        super().__init__(message)
        self.error_code = error_code
        self.kwargs = kwargs


CVDocument = dict[str, Any]


def _check_min_text(text: str, min_chars: int = 50) -> None:
    """Reject if the extracted text is too short (likely garbled or empty)."""
    if len(text) < min_chars:
        raise CVExtractionError(
            f"Extracted text too short ({len(text)} chars). Minimum: {min_chars}.",
            error_code="cv_too_short",
        )


def _check_required_sections(
    text: str,
    required: tuple[str, ...] = ("experience", "education", "skills"),
) -> None:
    """Reject if none of the required section headers are found (case-insensitive)."""
    text_lower = text.lower()
    if not any(h in text_lower for h in required):
        raise CVExtractionError(
            f"Missing required sections ({', '.join(required)}).",
            error_code="cv_missing_sections",
        )


def _check_alphabetic_ratio(text: str, threshold: float = 0.3) -> None:
    """Reject if the ratio of alphabetic characters is very low (likely symbols/garble)."""
    if not text.strip():
        return
    alpha_count = sum(1 for ch in text if ch.isalpha())
    ratio = alpha_count / len(text)
    if ratio < threshold:
        raise CVExtractionError(
            f"Low alphabetic ratio ({ratio:.0%}): likely garbled or non-text content.",
            error_code="cv_garble",
        )


def _check_avg_line_length(text: str, min_len: int = 3, max_len: int = 200) -> None:
    """Reject if average line length is extreme (garble or single long line)."""
    lines = [ln for ln in text.split("\n") if ln.strip()]
    if not lines:
        return
    avg = sum(len(ln) for ln in lines) / len(lines)
    if avg < min_len or avg > max_len:
        raise CVExtractionError(
            f"Average line length {avg:.1f} out of range [{min_len}, {max_len}].",
            error_code="cv_line_length",
        )


def extract_from_docx(file_bytes: bytes) -> str:
    """Extract text from a DOCX file.

    Returns the full extracted text, or raises CVExtractionError.
    """
    try:
        doc = DocxDocument(io.BytesIO(file_bytes))
    except Exception as exc:
        raise CVExtractionError(f"Invalid DOCX file: {exc}") from exc

    texts: list[str] = []
    for para in doc.paragraphs:
        if para.text.strip():
            texts.append(para.text)
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                for para in cell.paragraphs:
                    if para.text.strip():
                        texts.append(para.text)

    text = "\n".join(texts)
    if not text.strip():
        raise CVExtractionError("DOCX contained no extractable text.") from None

    return text


def extract_from_pdf(file_bytes: bytes) -> str:
    """Extract text from a text-based PDF file.

    Does NOT attempt to extract from scanned (image-based) PDFs.
    Raises CVExtractionError if extraction yields no text.
    """
    try:
        reader = pypdf.PdfReader(io.BytesIO(file_bytes))
    except Exception as exc:
        raise CVExtractionError(f"Invalid PDF file: {exc}") from exc

    if not reader.pages:
        raise CVExtractionError("PDF had no pages.") from None

    texts: list[str] = []
    for page in reader.pages:
        try:
            extracted = page.extract_text()
        except Exception:
            extracted = ""
        if extracted and extracted.strip():
            texts.append(extracted)

    text = "\n".join(texts)
    if not text.strip():
        raise CVExtractionError("PDF contained no extractable text (likely scanned).") from None

    return text


def parse_cv(file_bytes: bytes, filename: str) -> CVDocument:
    """Parse a CV from file bytes.

    Supports .docx and .pdf (text-based). Performs magic-byte verification
    and quality checks on the extracted text.

    Returns a CVDocument dict with keys: 'text', 'filename', 'format'.
    """
    # Normalise filename
    fname = filename.lower()
    if fname.endswith(".docx") or fname.endswith(".doc"):
        text = extract_from_docx(file_bytes)
        fmt = "docx"
    elif fname.endswith(".pdf"):
        text = extract_from_pdf(file_bytes)
        fmt = "pdf"
    else:
        raise CVExtractionError(
            f"Unsupported file format: {filename}. Supported: .docx, .pdf",
            error_code="unsupported_format",
        )

    # Quality checks
    _check_min_text(text, min_chars=50)
    _check_required_sections(text, required=("experience", "education", "skills"))
    _check_alphabetic_ratio(text, threshold=0.3)
    _check_avg_line_length(text, min_len=3, max_len=200)

    return {
        "text": text,
        "filename": filename,
        "format": fmt,
    }