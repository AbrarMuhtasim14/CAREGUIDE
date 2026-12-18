"""Multi-format streaming document processor for PDF, images/TIFF, Excel, and CSV."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import pandas as pd
import pdfplumber
from PIL import Image, ImageSequence

from p2p_flow.tools.pdf_parser import (
    SUPPORTED_IMAGE_SUFFIXES,
    SUPPORTED_SPREADSHEET_SUFFIXES,
    DocumentCorruptedError,
    assess_image_quality,
    compute_file_sha256,
    has_unreadable_font_glyphs,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ParsedPage:
    """Extracted content and quality metadata for a single PDF page or image frame."""

    page_number: int
    raw_text: str
    tables_text: str
    needs_vision: bool
    quality_warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ParsedSheet:
    """Parsed spreadsheet sheet with normalized records and text representation."""

    sheet_name: str
    columns: list[str]
    rows: list[dict[str, Any]]
    text_summary: str


@dataclass(frozen=True)
class ProcessedDocument:
    """Unified output of parsing PDF, image/TIFF, XLSX, XLS, or CSV files."""

    file_path: str
    filename: str
    sha256: str
    source_kind: str  # "pdf" | "image" | "spreadsheet"
    page_count: int
    pages: list[ParsedPage]
    sheets: list[ParsedSheet]
    raw_text: str
    tables_text: str
    vision_page_indices: list[int]
    quality_warnings: list[str]

    @property
    def sheet_names(self) -> list[str]:
        return [s.sheet_name for s in self.sheets]

    @property
    def all_spreadsheet_rows(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for s in self.sheets:
            for r in s.rows:
                rows.append({"_sheet": s.sheet_name, **r})
        return rows


def _clean_cell_value(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, float) and pd.isna(val):
        return None
    if hasattr(val, "isoformat"):
        return val.isoformat()
    if isinstance(val, str):
        cleaned = val.strip()
        return cleaned if cleaned else None
    return val


def _dataframe_to_sheet(df: pd.DataFrame, sheet_name: str) -> ParsedSheet:
    cleaned = df.dropna(how="all").dropna(axis=1, how="all")
    if cleaned.empty:
        return ParsedSheet(sheet_name=sheet_name, columns=[], rows=[], text_summary=f"[Sheet {sheet_name}: empty]")

    columns = [str(col).strip() for col in cleaned.columns]
    cleaned.columns = columns

    rows: list[dict[str, Any]] = []
    text_lines: list[str] = [f"--- SHEET: {sheet_name} ---", " | ".join(columns)]
    for _, row in cleaned.iterrows():
        record = {col: _clean_cell_value(row[col]) for col in columns}
        if any(v is not None for v in record.values()):
            rows.append(record)
            text_lines.append(
                " | ".join("" if record[c] is None else str(record[c]) for c in columns)
            )

    return ParsedSheet(
        sheet_name=sheet_name,
        columns=columns,
        rows=rows,
        text_summary="\n".join(text_lines),
    )


def parse_spreadsheet_document(file_path: str | Path) -> ProcessedDocument:
    """Parse multi-sheet XLSX, XLS, or CSV files into structured rows and searchable text."""
    path = Path(file_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Spreadsheet file not found: {path}")

    sha256 = compute_file_sha256(path)
    suffix = path.suffix.lower()
    sheets: list[ParsedSheet] = []

    try:
        if suffix == ".csv":
            df: pd.DataFrame | None = None
            last_err: Exception | None = None
            for enc in ("utf-8", "utf-8-sig", "latin-1"):
                try:
                    df = pd.read_csv(path, encoding=enc)
                    break
                except Exception as exc:
                    last_err = exc
            if df is None:
                raise DocumentCorruptedError(f"Failed to parse CSV '{path.name}': {last_err}")
            sheets.append(_dataframe_to_sheet(df, "csv"))
        elif suffix in (".xlsx", ".xls"):
            engine = "openpyxl" if suffix == ".xlsx" else "xlrd"
            excel_file = pd.ExcelFile(path, engine=engine)
            try:
                if not excel_file.sheet_names:
                    raise DocumentCorruptedError(f"Workbook '{path.name}' has no sheets.")
                for name in excel_file.sheet_names:
                    sheet_df = pd.read_excel(excel_file, sheet_name=name)
                    sheets.append(_dataframe_to_sheet(sheet_df, str(name)))
            finally:
                excel_file.close()
        else:
            raise ValueError(f"Unsupported spreadsheet extension: {suffix}")
    except DocumentCorruptedError:
        raise
    except Exception as exc:
        raise DocumentCorruptedError(f"Corrupted spreadsheet '{path.name}': {exc}") from exc

    raw_text = "\n\n".join(s.text_summary for s in sheets if s.text_summary)
    return ProcessedDocument(
        file_path=str(path),
        filename=path.name,
        sha256=sha256,
        source_kind="spreadsheet",
        page_count=max(1, len(sheets)),
        pages=[],
        sheets=sheets,
        raw_text=raw_text,
        tables_text=raw_text,
        vision_page_indices=[],
        quality_warnings=[],
    )


def parse_image_document(file_path: str | Path) -> ProcessedDocument:
    """Validate and inspect single or multi-frame image documents (PNG, JPG, WEBP, TIFF)."""
    path = Path(file_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Image file not found: {path}")

    sha256 = compute_file_sha256(path)
    pages: list[ParsedPage] = []
    all_warnings: list[str] = []

    try:
        with Image.open(path) as img:
            img.verify()
        with Image.open(path) as img:
            for idx, frame in enumerate(ImageSequence.Iterator(img)):
                _, frame_warnings = assess_image_quality(frame)
                for w in frame_warnings:
                    if w not in all_warnings:
                        all_warnings.append(w)
                pages.append(
                    ParsedPage(
                        page_number=idx + 1,
                        raw_text="",
                        tables_text="",
                        needs_vision=True,
                        quality_warnings=frame_warnings,
                    )
                )
    except DocumentCorruptedError:
        raise
    except Exception as exc:
        raise DocumentCorruptedError(f"Corrupted image '{path.name}': {exc}") from exc

    if not pages:
        raise DocumentCorruptedError(f"Image '{path.name}' contains no readable frames.")

    return ProcessedDocument(
        file_path=str(path),
        filename=path.name,
        sha256=sha256,
        source_kind="image",
        page_count=len(pages),
        pages=pages,
        sheets=[],
        raw_text="",
        tables_text="",
        vision_page_indices=list(range(len(pages))),
        quality_warnings=all_warnings,
    )


def parse_pdf_streaming(
    file_path: str | Path,
    *,
    progress_cb: Callable[[int, int], None] | None = None,
) -> ProcessedDocument:
    """Stream-parse multi-page PDFs (supports ~1,000+ pages) with per-page Vision routing."""
    path = Path(file_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"PDF file not found: {path}")

    sha256 = compute_file_sha256(path)
    pages: list[ParsedPage] = []
    raw_chunks: list[str] = []
    table_chunks: list[str] = []
    vision_indices: list[int] = []

    try:
        with pdfplumber.open(path) as pdf:
            total_pages = len(pdf.pages)
            if total_pages == 0:
                raise DocumentCorruptedError(f"PDF '{path.name}' contains zero pages.")

            for idx, page in enumerate(pdf.pages):
                page_num = idx + 1
                text = (page.extract_text() or "").strip()
                tables = page.extract_tables() or []

                page_table_lines: list[str] = []
                for t_idx, table in enumerate(tables, start=1):
                    rows = [
                        " | ".join((cell or "").replace("\n", " ").strip() for cell in row)
                        for row in table
                        if any((cell or "").strip() for cell in row)
                    ]
                    if rows:
                        block = f"[Page {page_num} Table {t_idx}]\n" + "\n".join(rows)
                        page_table_lines.append(block)
                        table_chunks.append(block)

                if text:
                    raw_chunks.append(f"--- PAGE {page_num} ---\n{text}")

                compact_len = len(re.sub(r"\s+", "", text))
                garbled = has_unreadable_font_glyphs(text)
                needs_vision = compact_len < 60 or garbled
                page_warnings = ["garbled_font_glyphs"] if garbled else []
                if needs_vision:
                    vision_indices.append(idx)

                pages.append(
                    ParsedPage(
                        page_number=page_num,
                        raw_text=text,
                        tables_text="\n\n".join(page_table_lines),
                        needs_vision=needs_vision,
                        quality_warnings=page_warnings,
                    )
                )

                # Free pdfplumber per-page cached layout objects immediately on large PDFs.
                page.flush_cache()

                if progress_cb is not None and (page_num % 10 == 0 or page_num == total_pages):
                    progress_cb(page_num, total_pages)
    except DocumentCorruptedError:
        raise
    except Exception as exc:
        raise DocumentCorruptedError(f"Corrupted PDF '{path.name}': {exc}") from exc

    return ProcessedDocument(
        file_path=str(path),
        filename=path.name,
        sha256=sha256,
        source_kind="pdf",
        page_count=len(pages),
        pages=pages,
        sheets=[],
        raw_text="\n\n".join(raw_chunks),
        tables_text="\n\n".join(table_chunks),
        vision_page_indices=vision_indices,
        quality_warnings=(["scanned_or_sparse_pages_detected"] if vision_indices else []),
    )


def process_any_document(
    file_path: str | Path,
    *,
    progress_cb: Callable[[int, int], None] | None = None,
) -> ProcessedDocument:
    """Dispatch PDF, image/TIFF, XLSX, XLS, or CSV to the appropriate deterministic parser."""
    path = Path(file_path).resolve()
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return parse_pdf_streaming(path, progress_cb=progress_cb)
    if suffix in SUPPORTED_IMAGE_SUFFIXES:
        return parse_image_document(path)
    if suffix in SUPPORTED_SPREADSHEET_SUFFIXES:
        return parse_spreadsheet_document(path)
    raise DocumentCorruptedError(f"Unsupported file extension '{suffix}' for '{path.name}'.")
