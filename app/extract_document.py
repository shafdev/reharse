"""Run only in a short-lived child process. Input is a bounded upload on stdin."""
import json
import sys
from io import BytesIO
from zipfile import ZipFile

MAX_TEXT_BYTES = 24_000
TOO_LONG = "Too much text for this interview. Select a shorter excerpt."


class DocumentError(ValueError):
    pass


def pdf_pages(data: bytes):
    from pypdf import PdfReader

    reader = PdfReader(BytesIO(data))
    if reader.is_encrypted:
        raise DocumentError("Password-protected PDF. Upload an unlocked copy.")
    if len(reader.pages) > 60:
        raise DocumentError("PDF exceeds 60 pages. Upload a shorter excerpt.")
    for number, page in enumerate(reader.pages, 1):
        text = page.extract_text().strip()
        if text:
            yield f"[Page {number}]\n{text}"


def word_blocks(data: bytes):
    from docx import Document
    from docx.table import Table

    with ZipFile(BytesIO(data)) as archive:
        if sum(item.file_size for item in archive.infolist()) > 40 * 1024 * 1024:
            raise DocumentError("DOCX expands beyond 40 MB. Upload a smaller document.")
    for block in Document(BytesIO(data)).iter_inner_content():
        if isinstance(block, Table):
            for row in block.rows:
                yield " | ".join(cell.text for cell in row.cells)
        else:
            yield block.text


def extract(extension: str, data: bytes) -> str:
    if extension == "pdf":
        blocks = pdf_pages(data)
    elif extension == "docx":
        blocks = word_blocks(data)
    elif extension in ("txt", "md", "markdown"):
        try:
            decoded = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise DocumentError("Save this file as UTF-8 text and try again.") from None
        if any(ord(ch) < 32 and ch not in "\t\r\n\f" for ch in decoded):
            raise DocumentError("This file contains binary data. Upload a plain text file.")
        blocks = decoded.splitlines()
    else:
        raise DocumentError("Unsupported file type.")
    parts = []
    length = 0
    for block in blocks:
        block = block.replace("\x00", "").strip()
        if not block:
            continue
        length += len(block.encode("utf-8")) + (2 if parts else 0)
        if length > MAX_TEXT_BYTES:
            raise DocumentError(TOO_LONG)
        parts.append(block)
    if not parts:
        if extension == "pdf":
            raise DocumentError("No readable text. Run OCR on scanned PDFs before uploading.")
        raise DocumentError("No readable text. Upload a document containing text.")
    return "\n\n".join(parts)


if __name__ == "__main__":
    if sys.platform.startswith("linux"):
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (512 * 1024**2, 512 * 1024**2))
        resource.setrlimit(resource.RLIMIT_CPU, (15, 16))
    try:
        result = {"text": extract(sys.argv[1], sys.stdin.buffer.read())}
    except DocumentError as exc:
        result = {"error": str(exc)}
    except Exception:
        result = {"error": "Could not read this file. Check the format or export a fresh copy."}
    print(json.dumps(result))
