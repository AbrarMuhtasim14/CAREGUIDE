from __future__ import annotations

import base64
import hashlib
import io
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import pdfplumber
import pypdfium2 as pdfium
from PIL import Image, ImageEnhance, ImageFilter, ImageOps, ImageSequence, ImageStat

SUPPORTED_IMAGE_SUFFIXES: frozenset[str] = frozenset(
    {".png", ".jpg", ".jpeg", ".webp", ".tiff", ".tif"}
)
SUPPORTED_SPREADSHEET_SUFFIXES: frozenset[str] = frozenset({".xlsx", ".xls", ".csv"})
SUPPORTED_UPLOAD_SUFFIXES: frozenset[str] = frozenset(
    {".pdf", *SUPPORTED_IMAGE_SUFFIXES, *SUPPORTED_SPREADSHEET_SUFFIXES}
)


class DocumentCorruptedError(ValueError):
    """Raised when a document fails structural validation or cannot be decoded."""


_UNREADABLE_GLYPH_RE = re.compile(r"[\uE000-\uF8FF\uFFFD]|[\U000F0000-\U0010FFFF]|\(cid:\d+\)")


def has_unreadable_font_glyphs(text: str) -> bool:
    """Detect Private Use Area, replacement chars, or CID artifacts from broken PDF font mappings."""
    return bool(text and _UNREADABLE_GLYPH_RE.search(text))


@dataclass(frozen=True)
class ParsedPdfDocument:
    """Extracted text, structured tables, Vision routing metadata, and SHA-256 digest."""

    file_path: str
    sha256: str
    page_count: int
    raw_text: str
    tables_text: str
    source_kind: str = "pdf"
    needs_vision: bool = False
    vision_reason: str = ""


def compute_file_sha256(file_path: str | Path) -> str:
    """Compute SHA-256 hex digest of a file on disk."""
    digest = hashlib.sha256()
    with Path(file_path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def detect_upload_media_type(filename: str, payload: bytes) -> str | None:
    """Validate upload extension against real magic bytes / content and return MIME type or None."""
    if not payload:
        return None
    suffix = Path(filename or "").suffix.lower()
    if suffix == ".pdf":
        return "application/pdf" if len(payload) >= 8 and payload.startswith(b"%PDF") else None
    if suffix == ".png":
        return "image/png" if payload.startswith(b"\x89PNG\r\n\x1a\n") else None
    if suffix in (".jpg", ".jpeg"):
        return "image/jpeg" if payload.startswith(b"\xff\xd8\xff") else None
    if suffix == ".webp":
        return (
            "image/webp"
            if len(payload) >= 12 and payload[:4] == b"RIFF" and payload[8:12] == b"WEBP"
            else None
        )
    if suffix in (".tiff", ".tif"):
        if len(payload) >= 4 and (
            payload.startswith(b"II*\x00") or payload.startswith(b"MM\x00*")
        ):
            return "image/tiff"
        return None
    if suffix == ".xlsx":
        return (
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            if payload.startswith(b"PK\x03\x04")
            else None
        )
    if suffix == ".xls":
        return (
            "application/vnd.ms-excel"
            if payload.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")
            else None
        )
    if suffix == ".csv":
        if b"\x00" in payload[:8192]:
            return None
        try:
            payload[:8192].decode("utf-8")
            return "text/csv"
        except UnicodeDecodeError:
            try:
                payload[:8192].decode("latin-1")
                return "text/csv"
            except UnicodeDecodeError:
                return None
    return None


def assess_image_quality(img: Image.Image) -> tuple[float, list[str]]:
    """Return a heuristic [0..1] quality score and warning flags for a scanned/captured image."""
    warnings: list[str] = []
    gray = img.convert("L")
    width, height = gray.size
    stat = ImageStat.Stat(gray)
    stddev = float(stat.stddev[0]) if stat.stddev else 0.0
    mean = float(stat.mean[0]) if stat.mean else 128.0
    lo, hi = gray.getextrema()
    dynamic_range = int(hi) - int(lo)

    score = 1.0
    if min(width, height) < 400:
        warnings.append("low_resolution_image")
        score -= 0.30
    if dynamic_range < 90 or stddev < 6.0:
        warnings.append("low_contrast_image")
        score -= 0.30
    if mean < 45.0 or mean > 248.0:
        warnings.append("extreme_brightness_exposure")
        score -= 0.20

    return max(0.0, round(score, 3)), warnings


def preprocess_image_for_vision(
    img: Image.Image,
    *,
    max_dim_px: int = 1600,
    min_dim_px: int = 900,
    enhance_low_quality: bool = True,
) -> tuple[Image.Image, list[str]]:
    """Normalize orientation, upscale small scans, and enhance low-contrast images."""
    rgb = ImageOps.exif_transpose(img).convert("RGB")
    _, warnings = assess_image_quality(rgb)

    if enhance_low_quality and warnings:
        if max(rgb.size) < min_dim_px:
            scale = min_dim_px / max(1, max(rgb.size))
            new_size = (int(rgb.width * scale), int(rgb.height * scale))
            rgb = rgb.resize(new_size, Image.Resampling.LANCZOS)
        if "low_contrast_image" in warnings or "extreme_brightness_exposure" in warnings:
            rgb = ImageOps.autocontrast(rgb, cutoff=1)
            rgb = ImageEnhance.Contrast(rgb).enhance(1.35)
        rgb = rgb.filter(ImageFilter.SHARPEN)

    if max(rgb.size) > max_dim_px:
        rgb.thumbnail((max_dim_px, max_dim_px), Image.Resampling.LANCZOS)

    return rgb, warnings


def _encode_pil_image_data_uri(
    img: Image.Image,
    *,
    max_dim_px: int = 1600,
    enhance_low_quality: bool = True,
) -> str:
    processed, _ = preprocess_image_for_vision(
        img,
        max_dim_px=max_dim_px,
        enhance_low_quality=enhance_low_quality,
    )
    buf = io.BytesIO()
    processed.save(buf, format="PNG", optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{b64}"


def iter_document_image_batches(
    file_path: str | Path,
    *,
    batch_size: int = 4,
    page_indices: list[int] | None = None,
    max_dim_px: int = 1600,
    scale: float = 2.0,
) -> Iterator[tuple[list[int], list[str]]]:
    """Stream rendered PNG data URIs page-by-page in bounded batches to stay low-memory."""
    path = Path(file_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Document file not found: {path}")

    suffix = path.suffix.lower()
    if suffix in SUPPORTED_IMAGE_SUFFIXES:
        try:
            with Image.open(path) as img:
                n_frames = int(getattr(img, "n_frames", 1))
                selected = page_indices if page_indices is not None else list(range(n_frames))
                batch_pages: list[int] = []
                batch_uris: list[str] = []
                for idx in selected:
                    if 0 <= idx < n_frames:
                        img.seek(idx)
                        frame_copy = img.copy()
                        try:
                            batch_pages.append(idx + 1)
                            batch_uris.append(
                                _encode_pil_image_data_uri(frame_copy, max_dim_px=max_dim_px)
                            )
                        finally:
                            frame_copy.close()
                        if len(batch_uris) >= batch_size:
                            yield batch_pages, batch_uris
                            batch_pages, batch_uris = [], []
                if batch_uris:
                    yield batch_pages, batch_uris
        except Exception as exc:
            raise DocumentCorruptedError(f"Corrupted image file '{path.name}': {exc}") from exc
        return

    if suffix != ".pdf":
        raise ValueError(f"Unsupported document extension for Vision rendering: {suffix}")

    try:
        pdf = pdfium.PdfDocument(str(path))
    except Exception as exc:
        raise DocumentCorruptedError(f"Corrupted PDF file '{path.name}': {exc}") from exc

    try:
        total = len(pdf)
        selected = page_indices if page_indices is not None else list(range(total))
        batch_pages = []
        batch_uris = []
        for idx in selected:
            if not (0 <= idx < total):
                continue
            page = pdf[idx]
            try:
                bitmap = page.render(scale=scale)
                pil_img = bitmap.to_pil()
                try:
                    batch_pages.append(idx + 1)
                    batch_uris.append(_encode_pil_image_data_uri(pil_img, max_dim_px=max_dim_px))
                finally:
                    pil_img.close()
                    bitmap.close()
            finally:
                page.close()

            if len(batch_uris) >= batch_size:
                yield batch_pages, batch_uris
                batch_pages, batch_uris = [], []

        if batch_uris:
            yield batch_pages, batch_uris
    finally:
        pdf.close()


def render_document_to_image_data_uris(
    file_path: str | Path,
    *,
    max_pages: int = 4,
    max_dim_px: int = 1600,
    scale: float = 2.0,
) -> list[str]:
    """Render up to ``max_pages`` pages/frames into base64 PNG data URIs."""
    indices = list(range(max_pages)) if max_pages > 0 else None
    uris: list[str] = []
    for _, batch_uris in iter_document_image_batches(
        file_path,
        batch_size=max(1, max_pages),
        page_indices=indices,
        max_dim_px=max_dim_px,
        scale=scale,
    ):
        uris.extend(batch_uris)
        if max_pages > 0 and len(uris) >= max_pages:
            return uris[:max_pages]
    return uris


def parse_invoice_document(file_path: str | Path) -> ParsedPdfDocument:
    """Parse a digital PDF, scanned-image PDF, or image receipt deterministically."""
    path = Path(file_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Document file not found: {path}")

    sha256 = compute_file_sha256(path)
    suffix = path.suffix.lower()

    if suffix in SUPPORTED_IMAGE_SUFFIXES:
        try:
            with Image.open(path) as img:
                img.verify()
            with Image.open(path) as img:
                frame_count = getattr(img, "n_frames", 1)
        except Exception as exc:
            raise DocumentCorruptedError(f"Corrupted image file '{path.name}': {exc}") from exc

        return ParsedPdfDocument(
            file_path=str(path),
            sha256=sha256,
            page_count=int(frame_count),
            raw_text="",
            tables_text="",
            source_kind="image",
            needs_vision=True,
            vision_reason="image_receipt_upload",
        )

    page_texts: list[str] = []
    table_blocks: list[str] = []

    try:
        with pdfplumber.open(path) as pdf:
            page_count = len(pdf.pages)
            if page_count == 0:
                raise DocumentCorruptedError(f"PDF '{path.name}' contains zero pages.")
            for idx, page in enumerate(pdf.pages, start=1):
                text = (page.extract_text() or "").strip()
                if text:
                    page_texts.append(f"--- PAGE {idx} ---\n{text}")

                tables = page.extract_tables() or []
                for t_idx, table in enumerate(tables, start=1):
                    rows = [
                        " | ".join((cell or "").replace("\n", " ").strip() for cell in row)
                        for row in table
                        if any((cell or "").strip() for cell in row)
                    ]
                    if rows:
                        table_blocks.append(f"[Page {idx} Table {t_idx}]\n" + "\n".join(rows))
    except DocumentCorruptedError:
        raise
    except Exception as exc:
        raise DocumentCorruptedError(f"Corrupted PDF '{path.name}': {exc}") from exc

    raw_text = "\n\n".join(page_texts)
    tables_text = "\n\n".join(table_blocks)
    compact_text_len = len(re.sub(r"\s+", "", raw_text))

    garbled = has_unreadable_font_glyphs(raw_text)
    needs_vision = compact_text_len < 60 or garbled
    vision_reason = (
        "garbled_font_glyphs"
        if garbled
        else ("scanned_or_sparse_pdf_text" if needs_vision else "")
    )

    return ParsedPdfDocument(
        file_path=str(path),
        sha256=sha256,
        page_count=page_count,
        raw_text=raw_text,
        tables_text=tables_text,
        source_kind="pdf",
        needs_vision=needs_vision,
        vision_reason=vision_reason,
    )


def parse_pdf_document(file_path: str | Path) -> ParsedPdfDocument:
    """Backwards-compatible alias for parse_invoice_document."""
    return parse_invoice_document(file_path)
