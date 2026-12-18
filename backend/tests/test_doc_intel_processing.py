"""Task 7 automated tests for multi-format processing, 1000-page PDF streaming, extraction, validation, and cross-verification."""

from __future__ import annotations

import zlib
from pathlib import Path

import openpyxl
from PIL import Image, ImageDraw
import pytest

from p2p_flow.doc_intel.cross_verifier import cross_verify_documents
from p2p_flow.doc_intel.embeddings import chunk_document_content, embed_text
from p2p_flow.doc_intel.extractor import extract_document_structured
from p2p_flow.doc_intel.schemas import ExtractedDocumentData, ExtractedDocumentLineItem
from p2p_flow.doc_intel.validator import validate_document_data
from p2p_flow.db.models import DocumentRecord
from p2p_flow.llm.subq_factory import sanitize_json_schema_for_subq
from p2p_flow.tools.document_processor import (
    parse_image_document,
    parse_pdf_streaming,
    parse_spreadsheet_document,
    process_any_document,
)
from p2p_flow.tools.pdf_parser import (
    DocumentCorruptedError,
    detect_upload_media_type,
    has_unreadable_font_glyphs,
    iter_document_image_batches,
    preprocess_image_for_vision,
)


def _build_minimal_n_page_pdf(path: Path, num_pages: int) -> None:
    """Write a valid N-page digital PDF quickly without heavy layout overhead."""
    objects: list[bytes] = []
    # 1: Catalog, 2: Pages, 3: Font
    page_ids = [4 + i * 2 for i in range(num_pages)]
    kids_str = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
    objects.append(f"2 0 obj\n<< /Type /Pages /Count {num_pages} /Kids [{kids_str}] >>\nendobj\n".encode())
    objects.append(b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n")

    for i in range(num_pages):
        p_id = 4 + i * 2
        c_id = p_id + 1
        stream_txt = (
            f"BT /F1 11 Tf 40 740 Td "
            f"(Invoice Number: INV-1000-PAGE-{i + 1} Supplier: Acme Corp Customer: CareGuide Ltd "
            f"Total: $125.00 USD Page {i + 1} of {num_pages}) Tj ET"
        ).encode("latin-1")
        comp = zlib.compress(stream_txt)
        objects.append(
            f"{p_id} 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {c_id} 0 R >>\nendobj\n".encode()
        )
        objects.append(
            f"{c_id} 0 obj\n<< /Length {len(comp)} /Filter /FlateDecode >>\nstream\n".encode()
            + comp
            + b"\nendstream\nendobj\n"
        )

    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.extend(f"{off:010d} 00000 n \n".encode())
    out.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode()
    )
    path.write_bytes(bytes(out))


def test_1000_page_pdf_streaming_and_chunking(tmp_path: Path) -> None:
    pdf_path = tmp_path / "thousand_pages.pdf"
    _build_minimal_n_page_pdf(pdf_path, 1000)

    progress_updates: list[tuple[int, int]] = []
    processed = parse_pdf_streaming(
        pdf_path,
        progress_cb=lambda done, total: progress_updates.append((done, total)),
    )
    assert processed.page_count == 1000
    assert processed.source_kind == "pdf"
    assert len(processed.pages) == 1000
    assert progress_updates[-1] == (1000, 1000)
    assert "INV-1000-PAGE-1000" in processed.pages[-1].raw_text

    chunks = chunk_document_content(processed)
    assert len(chunks) >= 1000
    vec = embed_text(chunks[0].content_text)
    assert len(vec) == 384


def test_multiframe_tiff_and_poor_image_preprocessing(tmp_path: Path) -> None:
    # 1. Multi-frame TIFF
    tiff_path = tmp_path / "scan_multipage.tiff"
    f1 = Image.new("RGB", (600, 800), color=(245, 245, 245))
    f2 = Image.new("RGB", (600, 800), color=(240, 240, 240))
    ImageDraw.Draw(f1).text((40, 40), "Page 1 Invoice", fill=(10, 10, 10))
    ImageDraw.Draw(f2).text((40, 40), "Page 2 Line Items", fill=(10, 10, 10))
    f1.save(tiff_path, format="TIFF", save_all=True, append_images=[f2])

    assert detect_upload_media_type("scan.tiff", tiff_path.read_bytes()) == "image/tiff"
    parsed_tiff = parse_image_document(tiff_path)
    assert parsed_tiff.page_count == 2
    assert parsed_tiff.vision_page_indices == [0, 1]

    batches = list(iter_document_image_batches(tiff_path, batch_size=1))
    assert len(batches) == 2

    # 2. Low-resolution, low-contrast noisy PNG
    low_png = tmp_path / "poor_scan.png"
    poor = Image.new("RGB", (240, 180), color=(130, 130, 130))
    ImageDraw.Draw(poor).text((20, 40), "INV-99", fill=(142, 142, 142))
    poor.save(low_png, format="PNG")

    parsed_poor = parse_image_document(low_png)
    assert "low_resolution_image" in parsed_poor.quality_warnings
    assert "low_contrast_image" in parsed_poor.quality_warnings

    enhanced, warnings = preprocess_image_for_vision(poor)
    assert max(enhanced.size) >= 900
    assert warnings


def test_multisheet_xlsx_and_csv_parsing_and_extraction(tmp_path: Path) -> None:
    xlsx_path = tmp_path / "ledger.xlsx"
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "Invoices"
    ws1.append(
        ["invoice_number", "invoice_date", "supplier_name", "customer_name", "currency", "subtotal", "tax", "total"]
    )
    ws1.append(["INV-2026-501", "2026-12-01", "Apex Logistics", "CareGuide Inc", "USD", 1000.0, 80.0, 1080.0])
    ws2 = wb.create_sheet("LineItems")
    ws2.append(["sku", "description", "quantity", "unit_price", "line_total"])
    ws2.append(["LOG-10", "Freight pallet", 10, 100.0, 1000.0])
    wb.save(xlsx_path)

    assert (
        detect_upload_media_type("ledger.xlsx", xlsx_path.read_bytes())
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    proc = parse_spreadsheet_document(xlsx_path)
    assert proc.sheet_names == ["Invoices", "LineItems"]
    assert len(proc.all_spreadsheet_rows) == 2

    extracted, mode, _, _ = extract_document_structured(proc, use_live_llm=False)
    assert mode == "spreadsheet_parser"
    assert extracted.invoice_number == "INV-2026-501"
    assert extracted.supplier_name == "Apex Logistics"
    assert extracted.customer_name == "CareGuide Inc"
    assert extracted.total == 1080.0

    # CSV with missing customer_name -> stays None, not invented
    csv_path = tmp_path / "partial.csv"
    csv_path.write_text(
        "invoice_number,invoice_date,supplier_name,currency,subtotal,tax,total\n"
        "INV-CSV-1,2026-12-02,Beta Cloud,USD,500.00,0.00,500.00\n",
        encoding="utf-8",
    )
    assert detect_upload_media_type("partial.csv", csv_path.read_bytes()) == "text/csv"
    csv_proc = process_any_document(csv_path)
    csv_ext, _, _, _ = extract_document_structured(csv_proc, use_live_llm=False)
    assert csv_ext.customer_name is None
    assert "customer_name" in csv_ext.missing_fields


def test_corrupted_files_raise_cleanly(tmp_path: Path) -> None:
    bad_pdf = tmp_path / "corrupt.pdf"
    bad_pdf.write_bytes(b"%PDF-1.4\nnot-actually-valid-xref")
    with pytest.raises(DocumentCorruptedError):
        process_any_document(bad_pdf)

    bad_xlsx = tmp_path / "corrupt.xlsx"
    bad_xlsx.write_bytes(b"PK\x03\x04corrupted_zip_payload")
    with pytest.raises(DocumentCorruptedError):
        process_any_document(bad_xlsx)


def test_nullable_schema_sanitizer_and_validation_rules() -> None:
    sanitized = sanitize_json_schema_for_subq(ExtractedDocumentData.model_json_schema())
    assert sanitized["additionalProperties"] is False
    assert "customer_name" in sanitized["required"]

    bad_doc = ExtractedDocumentData(
        invoice_number="INV-ERR-1",
        invoice_date="12/01/2026",
        supplier_name="Acme",
        customer_name=None,
        currency="USD",
        subtotal=100.0,
        tax=10.0,
        total=150.0,  # 100 + 10 != 150
        line_items=[
            ExtractedDocumentLineItem(
                description="Widget",
                quantity=2,
                unit_price=40.0,
                line_total=90.0,  # 2*40 != 90
            )
        ],
    )
    issues, needs_review = validate_document_data(bad_doc)
    codes = {i.code for i in issues}
    assert needs_review is True
    assert "missing_field" in codes
    assert "invalid_date_format" in codes
    assert "line_item_math_mismatch" in codes
    assert "subtotal_mismatch" in codes
    assert "total_math_mismatch" in codes


def test_pdf_to_pdf_and_pdf_to_excel_cross_verification() -> None:
    pdf_a = DocumentRecord(
        id=1,
        doc_uuid="a",
        filename="inv_a.pdf",
        file_kind="pdf",
        storage_path="/tmp/a.pdf",
        sha256="a",
        invoice_number="INV-900",
        invoice_date="2026-12-01",
        supplier_name="Acme Corp",
        customer_name="CareGuide",
        currency="USD",
        subtotal_cents=100_00,
        tax_cents=8_00,
        total_cents=108_00,
        extracted_json={"subtotal": 100.0, "tax": 8.0, "total": 108.0},
    )
    pdf_b = DocumentRecord(
        id=2,
        doc_uuid="b",
        filename="inv_b.pdf",
        file_kind="pdf",
        storage_path="/tmp/b.pdf",
        sha256="b",
        invoice_number="INV-900",
        invoice_date="2026-12-01",
        supplier_name="Acme Corp",
        customer_name="CareGuide",
        currency="USD",
        subtotal_cents=100_00,
        tax_cents=8_00,
        total_cents=118_00,
        extracted_json={"subtotal": 100.0, "tax": 8.0, "total": 118.0},
    )
    res_pdf = cross_verify_documents(pdf_a, pdf_b)
    assert res_pdf.mode == "pdf_to_pdf"
    assert res_pdf.status == "discrepancy"
    assert res_pdf.total_variance_cents == 10_00

    xlsx_doc = DocumentRecord(
        id=3,
        doc_uuid="c",
        filename="ledger.xlsx",
        file_kind="spreadsheet",
        storage_path="/tmp/c.xlsx",
        sha256="c",
        spreadsheet_rows_json=[
            {
                "_sheet": "Invoices",
                "invoice_number": "INV-900",
                "invoice_date": "2026-12-01",
                "supplier_name": "Acme Corp",
                "subtotal": 100.0,
                "tax": 8.0,
                "total": 108.0,
            }
        ],
    )
    res_xlsx = cross_verify_documents(pdf_a, xlsx_doc)
    assert res_xlsx.mode == "pdf_to_excel"
    assert res_xlsx.status == "matched"
    assert res_xlsx.total_variance_cents == 0


def test_unreadable_font_glyphs_trigger_vision_routing() -> None:
    from p2p_flow.doc_intel.extractor import _needs_doc_intel_vision_recovery

    assert has_unreadable_font_glyphs("INV-EVAL-\ue071\ue071\ue073") is True
    assert has_unreadable_font_glyphs("Subtotal (cid:42)") is True
    assert has_unreadable_font_glyphs("Invoice INV-EVAL-002 Total $1,350.00") is False

    partial = ExtractedDocumentData(
        invoice_number=None,
        supplier_name="Meridian Hardware Supply Ltd.",
        uncertain_fields=["invoice_number", "total"],
    )
    assert _needs_doc_intel_vision_recovery(partial) is True

    complete = ExtractedDocumentData(
        invoice_number="INV-EVAL-002",
        invoice_date="2026-11-14",
        supplier_name="Meridian Hardware Supply Ltd.",
        total=1350.0,
    )
    assert _needs_doc_intel_vision_recovery(complete) is False


def test_goods_receipt_gpu_mismatch_4_received_vs_10_billed() -> None:
    from p2p_flow.db.engine import get_session_factory
    from scripts.seed_neon import seed_database

    seed_database()
    gpu_inv = ExtractedDocumentData(
        invoice_number="INV-2026-3001",
        invoice_date="2026-12-17",
        supplier_name="Acme Cloud Infrastructure Corp.",
        customer_name="CareGuide Systems",
        vendor_code="VND-ACME",
        po_number="PO-2026-3001",
        currency="USD",
        subtotal=25000.0,
        tax=0.0,
        total=25000.0,
        line_items=[
            ExtractedDocumentLineItem(
                sku="GPU-H100-NV",
                description="NVIDIA H100 Enterprise GPU Accelerator",
                quantity=10.0,
                unit_price=2500.0,
                line_total=25000.0,
                category="hardware",
            )
        ],
    )
    with get_session_factory()() as db:
        issues, needs_review = validate_document_data(gpu_inv, db=db)

    assert needs_review is True
    codes = {i.code for i in issues}
    assert "unreceived_goods_overcharge" in codes
    overcharge = next(i for i in issues if i.code == "unreceived_goods_overcharge")
    assert overcharge.amount_impact_cents == 1_500_000  # 6 unreceived GPUs * $2,500 = $15,000
    assert overcharge.expected_value == "4"
    assert overcharge.actual_value == "10"
