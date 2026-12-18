from __future__ import annotations

from pathlib import Path

import pytest

from p2p_flow.config import Settings
from p2p_flow.db.engine import get_session_factory
from p2p_flow.flow.p2p_flow import (
    _has_duplicate_row_stutter,
    _needs_vision_recovery,
    deterministic_offline_extract,
)
from p2p_flow.flow.policy import (
    compute_line_expected_cents,
    dollars_to_cents,
    run_deterministic_three_way_match,
)
from p2p_flow.flow.schemas import ExtractedInvoice, ExtractedLineItem
from p2p_flow.llm.subq_factory import (
    build_subq_llm,
    detect_prompt_injection,
    sanitize_json_schema_for_subq,
)
from p2p_flow.tools.pdf_parser import (
    detect_upload_media_type,
    parse_invoice_document,
    parse_pdf_document,
    render_document_to_image_data_uris,
)

SAMPLE_DIR = Path(__file__).resolve().parents[1] / "data" / "sample_invoices"


def test_decimal_cents_conversions() -> None:
    assert dollars_to_cents(1850.00) == 185000
    assert dollars_to_cents("475.00") == 47500
    assert compute_line_expected_cents(19, 50000) == 950000
    assert compute_line_expected_cents(2.5, 10000) == 25000


def test_subq_llm_factory_enforces_savant_constraints(offline_settings: Settings) -> None:
    with pytest.raises(ValueError):
        build_subq_llm(max_tokens=8000, settings=offline_settings)

    llm = build_subq_llm(
        reasoning_effort="low",
        prompt_cache_key="test-cache-key",
        settings=offline_settings,
    )
    assert llm.model == "subq-savant-1.4"
    assert llm.max_tokens >= 16000
    assert getattr(llm, "temperature", None) is None

    schema = sanitize_json_schema_for_subq(ExtractedInvoice.model_json_schema())
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"].keys())


def test_prompt_injection_detector_catches_adversarial_pdf() -> None:
    parsed = parse_pdf_document(SAMPLE_DIR / "inv_08_prompt_injection_attack.pdf")
    suspicion = detect_prompt_injection(parsed.raw_text)
    assert suspicion.detected is True
    assert "system_override" in suspicion.matched_rules
    assert "forced_approval" in suspicion.matched_rules


def test_three_way_match_overbilled_qty_and_prohibited_surcharge() -> None:
    sf = get_session_factory()
    with sf() as db:
        overbilled = ExtractedInvoice(
            vendor_code="VND-ACME",
            vendor_name="Acme Cloud Infrastructure Corp.",
            po_number="PO-2026-1002",
            invoice_number="INV-UNIT-OVERBILL",
            invoice_date="2026-11-16",
            due_date="2026-12-16",
            currency="USD",
            line_items=[
                ExtractedLineItem(
                    sku="HW-SRV-G5",
                    description="Enterprise Rack Compute Blade G5",
                    quantity=48,
                    unit_price=125.00,
                    line_total=6000.00,
                    category="hardware",
                )
            ],
            subtotal=6000.00,
            tax_amount=0.00,
            total_amount=6000.00,
            payment_terms="2/10 Net 30",
            notes="",
        )
        res = run_deterministic_three_way_match(db, overbilled)
        assert res.matched is False
        assert res.leakage_cents == 100_000
        assert any(f.finding_type == "overbilled_qty" for f in res.deterministic_findings)


def test_duplicate_row_stutter_detector() -> None:
    stuttered = ExtractedInvoice(
        vendor_code="VND-ACME",
        vendor_name="Acme",
        po_number="PO-2026-1001",
        invoice_number="INV-STUTTER",
        invoice_date="2026-11-15",
        due_date="2026-12-15",
        currency="USD",
        line_items=[
            ExtractedLineItem(
                sku="HW-RACK-42U",
                description="Rack",
                quantity=2,
                unit_price=850.0,
                line_total=1700.0,
                category="hardware",
            )
            for _ in range(5)
        ],
        subtotal=1700.0,
        tax_amount=150.0,
        total_amount=1850.0,
        payment_terms="Net 30",
        notes="",
    )
    assert _has_duplicate_row_stutter(stuttered) is True

    valid_single = stuttered.model_copy(update={"line_items": [stuttered.line_items[0]]})
    assert _has_duplicate_row_stutter(valid_single) is False


def test_pdfplumber_and_multimodal_sample_invoices(offline_settings: Settings, tmp_path: Path) -> None:
    pdfs = sorted(SAMPLE_DIR.glob("*.pdf"))
    assert len(pdfs) == 10
    for pdf in pdfs[:8]:
        parsed = parse_pdf_document(pdf)
        assert parsed.page_count >= 1
        assert len(parsed.sha256) == 64
        assert parsed.needs_vision is False
        extracted, _ = deterministic_offline_extract(
            parsed.raw_text, parsed.tables_text, offline_settings
        )
        assert extracted.vendor_code.startswith("VND-")
        assert extracted.po_number.startswith("PO-")
        assert len(extracted.line_items) >= 1

    # Case 9: Rasterized scanned-image PDF triggers Vision routing + renders valid PNG data URI.
    scanned = parse_invoice_document(SAMPLE_DIR / "inv_09_scanned_image_receipt.pdf")
    assert scanned.source_kind == "pdf"
    assert scanned.needs_vision is True
    assert scanned.raw_text == ""
    uris = render_document_to_image_data_uris(SAMPLE_DIR / "inv_09_scanned_image_receipt.pdf")
    assert len(uris) == 1
    assert uris[0].startswith("data:image/png;base64,")

    # Case 10: Messy synonym prose PDF has text layer but zero tables -> eligible for Vision recovery.
    synonym_doc = parse_invoice_document(SAMPLE_DIR / "inv_10_synonym_messy_layout.pdf")
    assert synonym_doc.needs_vision is False
    assert synonym_doc.tables_text == ""
    assert "Remittance Doc" in synonym_doc.raw_text

    # Upload validation accepts genuine PNG/PDF magic bytes and rejects spoofed extensions.
    from scripts.generate_sample_pdfs import render_scanned_receipt_png

    png_path = render_scanned_receipt_png(tmp_path / "receipt.png")
    assert detect_upload_media_type("receipt.png", png_path.read_bytes()) == "image/png"
    assert detect_upload_media_type("spoofed.png", b"not really a png") is None
    assert _needs_vision_recovery(
        ExtractedInvoice(
            vendor_code="UNKNOWN",
            vendor_name="Acme",
            po_number="PO-2026-1010",
            invoice_number="INV-X",
            invoice_date="2026-11-23",
            due_date="2026-12-23",
            currency="USD",
            line_items=[],
            subtotal=1475.0,
            tax_amount=0.0,
            total_amount=1475.0,
            payment_terms="Net 30",
            notes="",
        )
    ) is True


def test_vendor_name_fallback_matches_without_vendor_code() -> None:
    sf = get_session_factory()
    with sf() as db:
        ext = ExtractedInvoice(
            vendor_code="",
            vendor_name="Acme Cloud Infrastructure Corp.",
            po_number="PO-2026-1009",
            invoice_number="INV-NAME-MATCH-TEST",
            invoice_date="2026-11-22",
            due_date="2026-12-22",
            currency="USD",
            line_items=[
                ExtractedLineItem(
                    sku="HW-NVME-4TB",
                    description="Enterprise NVMe Drive 4TB",
                    quantity=4,
                    unit_price=350.0,
                    line_total=1400.0,
                    category="hardware",
                )
            ],
            subtotal=1400.0,
            tax_amount=0.0,
            total_amount=1400.0,
            payment_terms="2/10 Net 30",
            notes="",
        )
        res = run_deterministic_three_way_match(db, ext)
        assert res.vendor_found is True
        assert res.vendor_code == "VND-ACME"
        assert res.matched is True
