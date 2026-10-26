"""Tests for app.services.cv_parser.

Coverage: DOCX extraction, PDF extraction, CVDocument return,
CVExtractionError codes, and all quality checks.
"""

from pathlib import Path

import pytest

from app.services.cv_parser import (
    CVExtractionError,
    extract_from_docx,
    extract_from_pdf,
    parse_cv,
)

# ─── Fixture data ────────────────────────────────────────────────────────────

GODDOCX = Path("tests/fixtures/good_cv.docx").read_bytes()
TWODOCX = Path("tests/fixtures/two_column_cv.docx").read_bytes()
SCANED_PDF = Path("tests/fixtures/scaned_empty.pdf").read_bytes()
GARBLED_PDF = Path("tests/fixtures/garbled.pdf").read_bytes()


# ─── Tests: successful parses ────────────────────────────────────────────────

def test_good_cv_docx_parse():
    """A well-formed DOCX CV should parse into CVDocument."""
    result = parse_cv(GODDOCX, "good_cv.docx")
    assert isinstance(result, dict)
    assert result["format"] == "docx"
    assert len(result["text"]) > 50
    assert "experience" in result["text"].lower()
    assert "education" in result["text"].lower()
    assert "skills" in result["text"].lower()


def test_two_column_cv_docx_parse():
    """A two-column DOCX CV should parse successfully."""
    result = parse_cv(TWODOCX, "two_column_cv.docx")
    assert isinstance(result, dict)
    assert result["format"] == "docx"
    assert len(result["text"]) > 50


# ─── Tests: rejection ────────────────────────────────────────────────────────

def test_scanned_pdf_rejected():
    """A scanned/empty PDF should raise CVExtractionError."""
    with pytest.raises(CVExtractionError) as excinfo:
        parse_cv(SCANED_PDF, "scaned_empty.pdf")
    # extract_from_pdf raises with default error_code "cv_unreadable"
    # when PDF has no extractable text
    assert excinfo.value.error_code == "cv_unreadable"


def test_garbled_pdf_rejected():
    """A PDF with no extractable text should raise CVExtractionError."""
    with pytest.raises(CVExtractionError) as excinfo:
        parse_cv(GARBLED_PDF, "garbled.pdf")
    # Same as scanned: extract_from_pdf raises cv_unreadable
    assert excinfo.value.error_code == "cv_unreadable"


def test_unsupported_format_rejected():
    """An unsupported extension should raise CVExtractionError."""
    with pytest.raises(CVExtractionError) as excinfo:
        parse_cv(b"some bytes", "test.txt")
    assert excinfo.value.error_code == "unsupported_format"


# ─── Tests: quality checks (isolated) ────────────────────────────────────────

def test_min_text_length_trigger_isolated():
    """_check_min_text should raise CVExtractionError with cv_too_short."""
    from app.services.cv_parser import _check_min_text

    with pytest.raises(CVExtractionError) as excinfo:
        _check_min_text("hi", min_chars=50)
    assert excinfo.value.error_code == "cv_too_short"


def test_required_sections_trigger_isolated():
    """_check_required_sections should raise CVExtractionError with cv_missing_sections."""
    from app.services.cv_parser import _check_required_sections

    with pytest.raises(CVExtractionError) as excinfo:
        _check_required_sections("just some random text")
    assert excinfo.value.error_code == "cv_missing_sections"


def test_alphabetic_ratio_trigger_isolated():
    """_check_alphabetic_ratio should raise CVExtractionError with cv_garble."""
    from app.services.cv_parser import _check_alphabetic_ratio

    # Normal text should pass
    _check_alphabetic_ratio("abc def ghi", threshold=0.3)
    # Very low ratio → should raise
    with pytest.raises(CVExtractionError) as excinfo:
        _check_alphabetic_ratio("1234567890!@#$%^&*()", threshold=0.3)
    assert excinfo.value.error_code == "cv_garble"


def test_avg_line_length_trigger_isolated():
    """_check_avg_line_length should raise CVExtractionError with cv_line_length."""
    from app.services.cv_parser import _check_avg_line_length

    # Normal line lengths → pass
    _check_avg_line_length("short line", min_len=3, max_len=200)
    _check_avg_line_length("a" * 100, min_len=3, max_len=200)
    # Too short lines → should raise
    with pytest.raises(CVExtractionError) as excinfo:
        _check_avg_line_length("a\nb\nc", min_len=3, max_len=200)  # avg=1
    assert excinfo.value.error_code == "cv_line_length"

    # Too long lines → should raise
    with pytest.raises(CVExtractionError) as excinfo:
        _check_avg_line_length("x" * 300, min_len=3, max_len=200)  # avg=300
    assert excinfo.value.error_code == "cv_line_length"


# ─── Tests: extraction functions ─────────────────────────────────────────────

def test_extract_from_docx_returns_text():
    """extract_from_docx should return non-empty text from a valid DOCX."""
    text = extract_from_docx(GODDOCX)
    assert isinstance(text, str)
    assert len(text) > 0


def test_extract_from_pdf_raises_on_scanned():
    """extract_from_pdf should raise CVExtractionError on scanned/empty PDF."""
    with pytest.raises(CVExtractionError) as excinfo:
        extract_from_pdf(SCANED_PDF)
    assert excinfo.value.error_code == "cv_unreadable"


# ─── Tests: CVExtractionError details ────────────────────────────────────────

def test_cverror_has_error_code():
    """CVExtractionError should carry an error_code attribute."""
    try:
        raise CVExtractionError("test message", error_code="cv_unreadable")
    except CVExtractionError as e:
        assert e.error_code == "cv_unreadable"


def test_cverror_is_exception():
    """CVExtractionError should be catchable as Exception."""
    try:
        raise CVExtractionError("bad format", error_code="unsupported_format")
    except Exception as e:
        assert isinstance(e, CVExtractionError)