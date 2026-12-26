import re
import shutil
import subprocess
from collections.abc import Callable
from io import BytesIO
from pathlib import Path
from zipfile import BadZipFile, ZipFile

import pymupdf
from docx import Document
from docx.table import Table
from PIL import Image

OCR = Callable[[Image.Image], str]
FORMATS = {
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".png": "PNG",
    ".webp": "WEBP",
    ".tiff": "TIFF",
    ".tif": "TIFF",
    ".bmp": "BMP",
}
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MAX_PIXELS = 16_000_000
MAX_PAGES = 100
MAX_EXPANDED = 40_000_000
MAX_FILES = 1000
MAX_TEXT = 500_000


class InvalidFileError(ValueError):
    pass


def check_image(image: Image.Image) -> None:
    if image.width * image.height > MAX_PIXELS or getattr(image, "n_frames", 1) != 1:
        raise InvalidFileError


def validate(name: str, raw: bytes, limit: int) -> str:
    if (
        not raw
        or len(raw) > limit
        or not re.fullmatch(r"[\w .()&+,'-]{1,180}", name)
        or name.startswith(".")
    ):
        raise InvalidFileError
    suffix = Path(name).suffix.lower()
    if suffix == ".pdf" and raw.startswith(b"%PDF-"):
        return "application/pdf"
    if (
        suffix == ".txt"
        and not raw.startswith(b"%PDF-")
        and not re.search(rb"[\x00-\x08\x0b\x0e-\x1f]", raw)
    ):
        try:
            raw.decode("utf-8-sig")
        except UnicodeError:
            raise InvalidFileError from None
        return "text/plain"
    if suffix == ".docx":
        try:
            with ZipFile(BytesIO(raw)) as archive:
                entries = archive.infolist()
                if (
                    len(entries) > MAX_FILES
                    or sum(item.file_size for item in entries) > MAX_EXPANDED
                    or not {"[Content_Types].xml", "word/document.xml"}.issubset(archive.namelist())
                    or any(
                        item.filename.lower().endswith(".bin") or item.flag_bits & 1
                        for item in entries
                    )
                ):
                    raise InvalidFileError
        except BadZipFile:
            raise InvalidFileError from None
        return DOCX
    if suffix in FORMATS:
        try:
            with Image.open(BytesIO(raw), formats=[FORMATS[suffix]]) as image:
                check_image(image)
                image.verify()
        except (OSError, Image.DecompressionBombError, SyntaxError, ValueError):
            raise InvalidFileError from None
        return "image/" + FORMATS[suffix].lower()
    raise InvalidFileError


def tesseract(image: Image.Image) -> str:
    binary = shutil.which("tesseract")
    if not binary:
        raise FileNotFoundError
    stream = BytesIO()
    image.save(stream, "PNG")
    result = subprocess.run(  # noqa: S603
        [binary, "stdin", "stdout"],
        input=stream.getvalue(),
        capture_output=True,
        timeout=25,
        check=True,
    )
    return result.stdout.decode()


def docx_text(raw: bytes) -> str:
    document = Document(BytesIO(raw))
    parts = []
    for block in document.iter_inner_content():
        if isinstance(block, Table):
            parts.extend(" | ".join(cell.text for cell in row.cells) for row in block.rows)
        else:
            parts.append(block.text)
    return "\n".join(parts)


def pdf_pages(raw: bytes, ocr: OCR | None) -> tuple[list[str], bool]:
    pages = []
    used = False
    with pymupdf.open(stream=raw, filetype="pdf") as pdf:
        if pdf.needs_pass or not 0 < pdf.page_count <= MAX_PAGES:
            raise InvalidFileError
        for page in pdf:
            try:
                text = page.get_text().strip()
            except (RuntimeError, ValueError):
                if not ocr:
                    raise
                text = ""
            if not text and ocr:
                if page.rect.get_area() * 4 > MAX_PIXELS:
                    raise InvalidFileError
                pix = page.get_pixmap(
                    matrix=pymupdf.Matrix(2, 2), colorspace=pymupdf.csRGB, alpha=False
                )
                text = ocr(Image.frombytes("RGB", (pix.width, pix.height), pix.samples))
                used = True
            pages.append(text)
            if sum(map(len, pages)) > MAX_TEXT:
                raise InvalidFileError
    return pages, used


def extract(raw: bytes, media: str, ocr: OCR | None) -> tuple[list[str], bool]:
    if media == "application/pdf":
        return pdf_pages(raw, ocr)
    if media == DOCX:
        return [docx_text(raw)], False
    if media == "text/plain":
        return [raw.decode("utf-8-sig")], False
    if ocr and media.startswith("image/"):
        with Image.open(BytesIO(raw)) as image:
            check_image(image)
            return [ocr(image)], True
    raise InvalidFileError
