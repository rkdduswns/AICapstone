
"""Extract text from supported local document files."""

import os
from io import BytesIO
from pathlib import Path

from docx import Document
from pypdf import PdfReader

MAX_DOCUMENT_SIZE = 20 * 1024 * 1024
SUPPORTED_EXTENSIONS = {".pdf", ".docx"}


def extract_document_text(file_path: str | Path) -> str:
    """Extract text from a PDF or DOCX file.

    Raises:
        FileNotFoundError: If the source file does not exist.
        ValueError: If the file is unsupported, too large, unreadable,
            encrypted, or contains no extractable text.
    """
    path = Path(file_path)

    if not path.is_file():
        raise FileNotFoundError(f"Document not found: {path}")

    if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
        raise ValueError("Only PDF and DOCX files are supported.")

    if path.stat().st_size > MAX_DOCUMENT_SIZE:
        raise ValueError("Document exceeds the 20 MiB size limit.")

    return _extract(path, path.suffix.lower())


def file_version(stat):
    """열람 확인 당시 파일과 읽은 파일의 식별자·크기·수정 시각을 대조한다."""
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def extract_observed_document(path: str, expected):
    """검증한 파일 핸들에서 제한된 바이트만 읽어 같은 스냅샷을 추출한다."""
    with open(path, "rb") as stream:
        version = file_version(os.fstat(stream.fileno()))
        if version != expected or version[2] > MAX_DOCUMENT_SIZE:
            raise ValueError("Document changed or too large")
        data = stream.read(MAX_DOCUMENT_SIZE + 1)
        if len(data) != version[2] or file_version(os.fstat(stream.fileno())) != expected:
            raise ValueError("Document changed during capture")
    return _extract(BytesIO(data), Path(path).suffix.lower())


def _extract(source, suffix):
    """파일과 검증된 메모리 스냅샷에 동일한 PDF·DOCX 본문 규칙을 적용한다."""
    try:
        text = _extract_pdf_text(source) if suffix == ".pdf" else _extract_docx_text(source)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("Unable to read document contents.") from exc

    text = text.strip()
    if not text:
        raise ValueError("Document contains no extractable text.")

    return text


def _extract_pdf_text(path) -> str:
    """Extract text from all pages of a PDF."""
    reader = PdfReader(path)

    if reader.is_encrypted:
        try:
            if not reader.decrypt(""):
                raise ValueError("Encrypted PDF is not supported.")
        except Exception as exc:
            raise ValueError("Encrypted PDF is not supported.") from exc

    page_texts = [page.extract_text() or "" for page in reader.pages]
    return "\n\n".join(page_texts)


def _extract_docx_text(path) -> str:
    """Extract paragraphs and table cell text from a DOCX file."""
    document = Document(path)
    parts = [
        paragraph.text
        for paragraph in document.paragraphs
        if paragraph.text.strip()
    ]

    for table in document.tables:
        for row in table.rows:
            cells = [
                cell.text.strip()
                for cell in row.cells
                if cell.text.strip()
            ]
            if cells:
                parts.append(" | ".join(cells))

    return "\n".join(parts)
